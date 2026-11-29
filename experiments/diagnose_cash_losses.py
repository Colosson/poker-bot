"""Forensic cash accounting, conditional all-in adjustments and visible-information decision replay."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import copy
from hashlib import sha256
from itertools import combinations
import json
import math
from pathlib import Path
import random
import statistics

from cash_strategy.ranges import VILLAIN
from cash_strategy.short_stack import action_context, decide_study, position_of
from experiments import postflop_cash500 as cash
from experiments.new_opponents import FAMILIES, choose_opponent, make_individual
from experiments.postflop_advice import assess
from strategy.preflop import class_name
from table.engine import DECK, rake_allocation, rank_hand


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT/"runs/ajuste-cash-20261128/diagnostico-caja.json"
BB = cash.BB
TARGETS = {(461,16):"largest loss; deep river re-raise with top pair",
           (203,8):"second largest loss; deep flop facing a pot-sized bet",
           (53,12):"third largest loss; river call after flush completes",
           (94,8):"short-stack overpair facing a flop raise; all-in runout comparison"}
SEED = 261128997
PREFLOP_RUNOUTS = 8192
COUNTERFACTUAL_DRAWS = 2048
HISTORY_REPLICATES = 8
LAPSE = .05


def encode(data):
    return json.dumps(data,sort_keys=True,separators=(",",":")).encode()


def bucket(chips):
    bb=chips/BB
    if bb<10: return "<10"
    if bb==10: return "10"
    if bb<=20: return "(10,20]"
    if bb<=30: return "(20,30]"
    return ">30"


def pots(endgame):
    """Exact engine side-pot grouping including folded contributions, refunds already settled."""
    pots={}
    lower=0
    for level in sorted({p.committed for p in endgame.seats if p.committed}):
        contributors=[i for i,p in enumerate(endgame.seats) if p.committed>=level]
        eligible=tuple(i for i in contributors if not endgame.seats[i].folded)
        pots[eligible]=pots.get(eligible,0)+(level-lower)*len(contributors)
        lower=level
    fees=rake_allocation(pots,endgame.rake)
    return {s:a-fees[s] for s,a in pots.items()}


def hero_award(board, holes, eligible, button):
    ranks={s:rank_hand((*cards,*board)) for s,cards in holes.items()}
    paid=0
    for players,amount in eligible.items():
        if 0 not in players:
            continue
        if any(ranks[s]>ranks[0] for s in players):
            continue
        winners=sorted((s for s in players if ranks[s]==ranks[0]),key=lambda s:(s-button-1)%6)
        each,odd=divmod(amount,len(winners))
        paid+=each+(winners.index(0)<odd)
    return paid


def lock_adjustment(endgame,known_board,number):
    live={i:tuple(p.cards) for i,p in enumerate(endgame.seats) if not p.folded}
    if 0 not in live or len(live)<2 or len(known_board)==5:
        return None
    eligible=pots(endgame)
    observed=endgame.payouts[0]
    if hero_award(endgame.board,live,eligible,endgame.button)!=observed:
        raise ValueError("Showdown reconstruction disagrees with recorded award")
    hidden=set(c for cs in live.values() for c in cs)
    remaining=[c for c in DECK if c not in hidden and c not in known_board]
    missing=5-len(known_board)
    if missing<=2:
        boards=combinations(remaining,missing)
    else:
        rng=random.Random(cash.seed_for("loss-audit/allin",SEED,number))
        boards=(rng.sample(remaining,missing) for _ in range(PREFLOP_RUNOUTS))
    scores=[hero_award((*known_board,*board),live,eligible,endgame.button) for board in boards]
    ev=statistics.mean(scores)
    se=0. if missing<=2 else statistics.stdev(scores)/math.sqrt(len(scores))
    net_pot=sum(amount for players,amount in eligible.items() if 0 in players)
    return dict(hand=number,street={0:"preflop",3:"flop",4:"turn"}[len(known_board)],board=list(known_board),
                exposed_showdown_hands=live,runouts=len(scores),exact=missing<=2,eligible_net_pot_cop=net_pot,
                expected_prorated_pot_share=ev/net_pot if net_pot else None,expected_award_cop=ev,
                realized_award_cop=observed,runout_residual_cop=observed-ev,mc_se_cop=se)


def public_trace(view):
    return {**view,"seats":[{**s,"cards":[]} for s in view["seats"]]}


def cases_and_accounts(source):
    study=json.loads((source/"cash500.json").read_text())
    raw=(source/study["hand_log"]).read_bytes()
    if sha256(raw).hexdigest()!=study["hand_log_sha256"] or study["status"]!="complete":
        raise ValueError("Incomplete session or changed hand log")
    for path,digest in study["settings"]["sources"].items():
        if sha256((ROOT/path).read_bytes()).hexdigest()!=digest:
            raise ValueError("Historical source changed: "+path)
    rows=[json.loads(l) for l in raw.splitlines()]
    if len(rows)!=study["hands_per_arm"] or study["hands_with_different_hero_net"]!=0:
        raise ValueError("This audit requires the shared action trajectory of both historical arms")
    master=study["settings"]["master_seed"]
    g=cash.Game(6,cash.seed_for("cash500-deck",master),stacks=[cash.ENTRY]*6,
                small_blind=BB//2,big_blind=BB,buy_in_bb=cash.MAX_ENTRY//BB,rake_bps=500,rake_cap_bb=3)
    result,locks,cases=[],[],[]
    loops=Counter()
    assumed=Counter()
    outside=Counter()
    unique_ranges=set()
    unique_misses=set()
    range_hands=set()
    for row in rows:
        h=row["control"]
        number=h["hand"]
        if number!=len(result)+1 or h["opening"]!=row["jev"]["opening"] or h["closing"]!=row["jev"]["closing"]:
            raise ValueError("Invalid seat ledger")
        if [(a["seat"],a["chosen"]) for a in h["actions"]]!=[(a["seat"],a["chosen"]) for a in row["jev"]["actions"]]:
            raise ValueError("The two arms took different actions")
        if number>1:
            prior=rows[number-2]["control"]["closing"]
            if h["opening"]!=[p+r for p,r in zip(prior,h["rebuys"])]:
                raise ValueError("Reload cashflow mismatch")
            g.next_hand(stacks=h["opening"])
        start=g.view(observer=0)
        pos=position_of(start,0)
        if start["seats"][0]["cards"]!=h["hero_cards"] or start["button"]!=h["button"]:
            raise ValueError("Saved deal mismatch")
        trace=[]
        decision=[]
        blind=g.seats[0].bet
        voluntary=0
        for i,action in enumerate(h["actions"]):
            seat=g.actor
            view=g.view(observer=seat)
            if (action["seq"],action["seat"],action["street"],action["pot"],action["board"],action["legal"],
                action["stack"],action["to_call"])!=(g.seq,seat,g.street,view["pot"],view["board"],
                    [m["id"] for m in view["legal"]],view["seats"][seat]["stack"],view["to_call"]):
                raise ValueError("Historical decision mismatch")
            chosen=action["chosen"]
            if (number,i) in TARGETS:
                cases.append((number,i,copy.deepcopy(g),view,list(trace),action))
            trace.append((public_trace(view),chosen))
            if seat==0:
                decision.append(action)
                voluntary+=action["paid"]
                loops[action["context"]]+=1
                if action["context"] in ("facing_open","facing_reraise"):
                    view["preflop_history"]=[{"seat":v["actor"],"chosen":c} for v,c in trace[:-1]
                                              if v["street"]=="preflop"]
                    plan=decide_study(view,seed=cash.seed_for("cash500-hero",master,number))
                    label=plan["opponent_range"]
                    aggressor=action_context(view,BB)[0][-1]
                    seq=next(v["seq"] for v,c in reversed(trace[:-1]) if c.startswith("raise_to_"))
                    key=(number,seq)
                    assumed[label]+=1
                    range_hands.add(number)
                    unique_ranges.add(key)
                    if class_name(g.seats[aggressor].cards) not in VILLAIN[label]:
                        outside[label]+=1
                        unique_misses.add(key)
            if i==len(h["actions"])-1:
                before=tuple(g.board)
                gross=copy.deepcopy(g)
                gross.rake_bps=0
                gross.act(chosen)
            g.act(chosen)
        if not g.done or g.board!=h["board"] or [p.stack for p in g.seats]!=h["closing"] or g.rake!=h["table_rake_cop"]:
            raise ValueError("Realized settlement failed to replay")
        contributed=g.seats[0].committed
        returned=g.refunds[0]
        payout=g.payouts[0]
        fee=gross.payouts[0]-payout
        net=h["hero_net_cop"]
        if blind+voluntary-returned!=contributed or payout-contributed!=net:
            raise ValueError("Hero commitment and award do not reconcile")
        if sum(n.stack-p.stack for n,p in zip(gross.seats,g.seats))!=g.rake:
            raise ValueError("Realized fee incidence failed to balance")
        last=decision[-1] if decision else None
        eff=min(h["opening"][0],max(h["opening"][1:]))
        if last:
            contexts={a["context"] for a in decision}
            regime="deep_only" if contexts=={"legacy_deep"} else "deep_and_short" if "legacy_deep" in contexts else "short_only"
        else:
            regime="no_action"
        result.append(dict(hand=number,position=pos,opening_cop=h["opening"][0],initial_effective_cop=eff,
                           stack_bucket=bucket(h["opening"][0]),effective_bucket=bucket(eff),regime=regime,
                           terminal_hero_street=last["street"] if last else "no_action",
                           terminal_hero_action=last["chosen"] if last else None,
                           folded=g.seats[0].folded,showdown=g.street=="showdown" and not g.seats[0].folded,
                           cards=h["hero_cards"],board=h["board"],blinds_cop=blind,voluntary_paid_cop=voluntary,
                           visible_at_showdown={p["seat"]:p["cards"] for p in g.view()["seats"]
                                                if g.street=="showdown" and p["cards"] and p["status"]!="folded"},
                           uncalled_refund_cop=returned,contested_contribution_cop=contributed,
                           winner_rake_cop=fee,net_payout_cop=payout,net_cop=net,table_rake_cop=g.rake,
                           sunk_before_last_hero_action_cop=(blind+voluntary-last["paid"]) if last else blind))
        if g.street=="showdown" and before!=tuple(g.board):
            lock=lock_adjustment(g,before,number)
            if lock: locks.append(lock)
    if sum(r["net_cop"] for r in result)!=study["control"]["hero"]["net_cop"]:
        raise ValueError("Session total did not reconcile")
    range_audit={"decisions":sum(assumed.values()),"hands":len(range_hands),"outside":sum(outside.values()),
                 "unique_aggressions":len(unique_ranges),"unique_aggressions_outside":len(unique_misses),
                 "by_assumed_range":{k:{"decisions":v,"outside":outside[k]} for k,v in sorted(assumed.items())}}
    return study,result,locks,cases,dict(loops),range_audit


def aggregate(rows):
    keys=("net_cop","net_payout_cop","winner_rake_cop","contested_contribution_cop","blinds_cop",
          "voluntary_paid_cop","uncalled_refund_cop","table_rake_cop")
    return {"hands":len(rows),**{k:sum(r[k] for r in rows) for k in keys},
            "bb100":100*sum(r["net_cop"] for r in rows)/(BB*len(rows)) if rows else None,
            "hands_won_net":sum(r["net_cop"]>0 for r in rows),"showdowns":sum(r["showdown"] for r in rows)}


def breakdown(rows, field):
    return {k:aggregate([r for r in rows if r[field]==k]) for k in sorted({r[field] for r in rows})}


def public_posterior(view, trace, number):
    """Infer one live opponent's private hand from PUBLIC betting, integrating anonymous simulated families."""
    hero=view["hero"]
    rivals=[s["seat"] for s in view["seats"] if s["seat"]!=hero and s["status"] in ("active","all_in")]
    if len(rivals)!=1 or view["street"]=="preflop":
        raise ValueError("Selected decision requires a postflop heads-up pot")
    rival=rivals[0]
    public_cards=set(view["seats"][hero]["cards"]+view["board"])
    pairs=list(combinations((c for c in DECK if c not in public_cards),2))
    roster=[make_individual(f,["loss-audit-anonymous",SEED,number,j]) for f in FAMILIES for j in range(2)]
    observed=[(v,choice) for v,choice in trace if v["actor"]==rival]
    weighted=[]
    for person in roster:
        likelihoods=[1.]*len(pairs)
        for state,chosen in observed:
            v={**state,"seats":[dict(s) for s in state["seats"]]}
            actions=len(v["legal"])
            memo={}
            for i,hand in enumerate(pairs):
                key=hand if v["board"] else class_name(hand)
                if key not in memo:
                    v["seats"][rival]["cards"]=list(hand)
                    hits=sum(choose_opponent(v,61013+j,person)==chosen for j in range(HISTORY_REPLICATES))
                    memo[key]=(1-LAPSE)*hits/HISTORY_REPLICATES+LAPSE/actions
                likelihoods[i]*=memo[key]
        weighted.extend((hand,person,w) for hand,w in zip(pairs,likelihoods))
    total=sum(w for _,_,w in weighted)
    masses=Counter()
    for hand,_,w in weighted:
        masses[hand]+=w/total
    return rival, weighted, dict(original_combo_count=len(pairs),effective_hand_combos=1/sum(p*p for p in masses.values()),
                                  rival_public_actions=[dict(seq=v["seq"],street=v["street"],action=c) for v,c in observed])


def fresh_world(view, rival, rival_cards, rng):
    used=set(view["board"]+view["seats"][0]["cards"]+list(rival_cards))
    deck=[c for c in DECK if c not in used]
    rng.shuffle(deck)
    hands={0:list(view["seats"][0]["cards"]),rival:list(rival_cards)}
    for seat in range(6):
        if seat not in hands:
            hands[seat]=[deck.pop(),deck.pop()]
    for _ in range({3:1,4:2,5:3}[len(view["board"])]):
        deck.pop()
    return hands,deck


def complete_branch(origin, hands, deck, rival, individual, first, seed):
    game=copy.copy(origin)
    game.seats=[copy.copy(s) for s in origin.seats]
    for seat,s in enumerate(game.seats):
        s.cards=list(hands[seat])
    game._deck=list(deck)
    game._pending=set(origin._pending)
    game._acted_at=dict(origin._acted_at)
    game.board=list(origin.board)
    game.refunds=list(origin.refunds)
    game.payouts=list(origin.payouts)
    start=game.seats[0].stack
    game.act(first)
    while not game.done:
        actor=game.actor
        v=game.view(observer=actor)
        if actor==0:
            choice=assess(v,seed=seed,reads={})["local"]
        elif actor==rival:
            choice=choose_opponent(v,seed,individual)
        else:
            raise ValueError("A previously folded seat acted")
        game.act(choice)
    return game.seats[0].stack-start


def roll_case(info):
    number,seq,origin,view,trace,actual=info
    rng=random.Random(cash.seed_for("loss-audit/world",SEED,number,seq))
    rival,weighted,descrip=public_posterior(view,trace,number)
    cumul,total=[],0.
    for _,_,w in weighted:
        total+=w
        cumul.append(total)
    target=actual["chosen"]
    actions=[m["id"] for m in view["legal"] if m["id"] in {"fold","call","check",target}]
    returns={k:[] for k in actions}
    showdown_shares=[]
    from bisect import bisect
    for _ in range(COUNTERFACTUAL_DRAWS):
        idx=bisect(cumul,rng.random()*total)
        hole,person,_=weighted[idx]
        hands,deck=fresh_world(view,rival,hole,rng)
        seed=rng.getrandbits(64)
        runout=list(view["board"])
        # Engine pops from the end, burning one card before each future street.
        if len(runout)==3:
            runout.extend([deck[-2],deck[-4]])
        elif len(runout)==4:
            runout.append(deck[-2])
        hi=rank_hand((*hands[0],*runout))
        other=rank_hand((*hole,*runout))
        showdown_shares.append((hi>other)+.5*(hi==other))
        for a in actions:
            returns[a].append(complete_branch(origin,hands,deck,rival,person,a,seed))
    paired={}
    for a in actions:
        delta=[b-c for b,c in zip(returns[a],returns[target])]
        mean=statistics.mean(delta)
        half=1.96*statistics.stdev(delta)/math.sqrt(len(delta))
        paired[a]={"from_decision_ev_cop":round(statistics.mean(returns[a]),2),
                   "delta_vs_historical_cop":round(mean,2),"paired_mc95_delta_cop":[round(mean-half,2),round(mean+half,2)]}
    share=statistics.mean(showdown_shares)
    h=1.96*statistics.stdev(showdown_shares)/math.sqrt(len(showdown_shares))
    return dict(hand=number,seq=seq,selection_reason=TARGETS[number,seq],street=view["street"],
                hero_cards=view["seats"][0]["cards"],board=view["board"],position=actual["position"],
                sunk_cop=view["seats"][0]["committed"],pot_cop=view["pot"],to_call_cop=view["to_call"],
                remaining_stack_cop=view["seats"][0]["stack"],recorded_action=target,context=actual["context"],
                historical_uniform_equity=actual["equity"],historical_net_pot_odds=actual["pot_odds"],
                range_conditioned_showdown_share=round(share,5),mc95_share=[round(share-h,5),round(share+h,5)],
                hidden_draws=COUNTERFACTUAL_DRAWS,range_details=descrip,actions=paired)


def run(source=cash.OUT, *, workers=2):
    study,rows,locks,cases,contexts,range_audit=cases_and_accounts(source)
    total=aggregate(rows)
    total["same_actions_and_settlements_both_arms"]=True
    total["initial_and_reloads_cop"]=study["control"]["hero"]["total_invested_cop"]
    total["ending_cop"]=study["control"]["hero"]["ending_cop"]
    total["rebuys"]=study["control"]["hero"]["rebuys"]
    total["gross_same_actions_no_rake_cop"]=total["net_cop"]+total["winner_rake_cop"]
    luck=sum(v["runout_residual_cop"] for v in locks)
    total["adjusted_net_for_closed_allin_runouts_cop"]=round(total["net_cop"]-luck,2)
    total["allin_runout_residual_cop"]=round(luck,2)
    total["allin_adjustment_mc_se_cop"]=round(math.sqrt(sum(r["mc_se_cop"]**2 for r in locks)),2)
    total["allin_locked_hands"]=len(locks)
    if workers==1:
        counterfactual=list(map(roll_case,cases))
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            counterfactual=list(pool.map(roll_case,cases))
    ordered=sorted(rows,key=lambda r:r["net_cop"])
    total["three_largest_losses_cop"]=sum(r["net_cop"] for r in ordered[:3])
    total["remaining_497_hands_net_cop"]=sum(r["net_cop"] for r in ordered[3:])
    return {"seed":SEED,"session":study["settings"]["master_seed"],"hands":len(rows),
            "historical_trace_sha256":study["hand_log_sha256"],
            "source_sha256":sha256(Path(__file__).read_bytes()).hexdigest(),"hero":total,
            "by_position":breakdown(rows,"position"),"by_last_hero_action_street":breakdown(rows,"terminal_hero_street"),
            "by_opening_stack_bb":breakdown(rows,"stack_bucket"),"by_initial_effective_stack_bb":breakdown(rows,"effective_bucket"),
            "by_policy_regime":breakdown(rows,"regime"),"decision_context_counts":contexts,
            "top_losses":ordered[:12],"top_wins":list(reversed(ordered[-12:])),
            "allin_adjustments":locks,"decision_replays":counterfactual,"assumed_preflop_range_coverage":range_audit,
            "historical_api_calls":study["usage"]["ok"],"new_api_calls":0,"new_usd":0,
            "method":[
                "Exact action-by-action, pot, legal menu, stack, board, refund and settlement reproduction from the original simulated seed and trace. Both arms took identical actions. Net = net pot award minus contested contribution; forced blinds and voluntary investments are counted separately. The hero's winner-side rake incidence is the loss of that seat's award in a no-fee settlement of the same pot, with all actions fixed. Earlier contributions are sunk at each diagnostic decision.",
                "The terminal hero street is the street of its own last action, even if chips settled later. Effective opening stack is the smaller of hero's funded stack and the deepest opponent before folds; the actual policy can switch depth regimes as opponents leave.",
                "Preflop coverage is an offline simulator-only audit of the actual last aggressor's private holding versus the historical rule's assumed range at each range-based decision. An outside hand was assigned zero probability in that equity calculation. Counts measure range support, not win rate; choices and branches never receive the original hidden hand.",
                "Compute showdown-adjusted luck only where betting closed before river, the hero remained eligible and no further betting occurred. Condition retrospectively on all live showdown hands and the public board at closure. Uniform future cards omit only these visible cards; folded cards and earlier burns remain unknown. Enumerate turn/river completions exactly; sample 8,192 preflop completions per lock using independent seeds. Exact rake, side pots, ties and odd chips follow engine settlement. This adjustment does not remove variation in dealt hands, coolers, opponent decisions or play after a non-closing all-in.",
                "Decision examples were selected AFTER observing losses. Branches keep only the hero's hole cards, board and public betting situation. They discard and resample all other private cards and future runouts, including folded hands. Opponent posterior uses all their prior observed actions with the exact sizes, eight policy noise replicates per hand/individual and a 5% uniform action lapse. A uniform prior on five anonymous synthetic families uses two unseen individuals per family. Folded seat actions enter the public pot and prices, not their private-card likelihoods. No actual opponent identity or showdown holding enters the action evaluation.",
                "Alternative first moves use identical opponent, hidden cards, future board and policy noise per trial. Subsequent hero actions follow the frozen local policy. From-decision EV excludes sunk chips and includes real table fee rules. Pointwise paired Monte Carlo intervals measure uncertainty from 2,048 random completions; family priors, limited simulations in action-likelihood estimates and selection of diagnostic losses are outside them. The per-hand results and the all-in luck adjustment cannot be added as independent causal contributions."
            ]}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",type=Path,default=cash.OUT)
    parser.add_argument("--output",type=Path,default=OUTPUT)
    parser.add_argument("--workers",type=int,default=2)
    args=parser.parse_args()
    report=run(args.source,workers=args.workers)
    cash.save_json(args.output,report)
    print(report["hands"],"hands",report["hero"]["net_cop"],"COP",args.output)
