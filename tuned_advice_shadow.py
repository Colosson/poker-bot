"""Predeclared, paired shadow test on fresh mixed postflop spots. Only 'live' contacts TypeSafe."""
import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import copy
from functools import partial
import hashlib
import json
import math
import os
from pathlib import Path
import random
import statistics

from cash_strategy import studied_jev as advisor
from experiments import postflop_ab as ab
from experiments.new_opponents import FAMILIES, choose_opponent
from strategy import policy
from strategy.match_checkpoint import MAX_INPUT, MatchPaused, usd
from tuned_advice import OUT, OLD, prompt, send_shadow


SEED = 281132901
DRAWS = 64
SPOTS, MAX_CALLS, MAX_USD = 48, 102, .012
MODES = ("historical","context")
SHARE = .25
BANK = "banco-sombra.json"
REPORT = "sombra-jev.json"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def stamp():
    import tuned_advice
    import tuned_policy
    root = Path(__file__).resolve().parent
    files = [Path(path) for path in (__file__, tuned_advice.__file__, tuned_policy.__file__)]
    files.extend(root / name for name in ("tuned_frequencies.json", "value_sizing.py", "value_sizing_parameters.json"))
    historical = ab.settings()
    return {**historical["sources"],"engine_and_equity":historical["engine_and_equity_sha256"],
            **{p.name:sha(p.read_bytes()) for p in files}}


def sample_candidate(view, seed, reads):
    from tuned_policy import decide_tuned
    plan = decide_tuned(view, seed=seed, reads=reads, temperature=.35, trials=72)
    u = advisor.family_action_draw(view, seed=seed)
    control = advisor.local_control(plan, uniform_draw=u)["chosen"]
    return plan, u, control


def rollout(origin, first, deck, roster, hero, seeds, reads, history, previous):
    game = copy.deepcopy(origin)
    game._deck = list(deck)
    pressure=[*previous, {"street":game.street,"seat":hero,"chosen":first}]
    game.act(first)
    while not game.done:
        v = game.view(observer=game.actor)
        if game.actor == hero:
            v["preflop_history"] = history
            v["pressure_history"] = list(pressure)
            action = sample_candidate(v, seeds[0], reads)[2]
        else:
            action = choose_opponent(v, seeds[1], roster[game.actor])
        pressure.append({"street":game.street, "seat":game.actor, "chosen":action})
        game.act(action)
    return game.seats[hero].stack


def action_values(origin, plan, roster, hero, seeds, reads, history, previous):
    # Only the offline simulator sees the actual private holding and remaining deck.
    # Neither branch, policy, nor provider receives future cards or other players' hole cards.
    rng = random.Random(ab.common.seed_for("shadow-q", SEED, *seeds))
    cards = sorted(origin._deck)
    origin_stack = origin.seats[hero].stack
    passive, aggressive = [], []
    for _ in range(DRAWS):
        rng.shuffle(cards)
        sample_seeds = (rng.getrandbits(64), rng.getrandbits(64))
        paths = [rollout(origin, first, cards, roster, hero, sample_seeds, reads, history, previous)
                 for first in ("check", plan["raise_target"])]
        passive.append((paths[0]-origin_stack)/origin.big_blind_amount)
        aggressive.append((paths[1]-origin_stack)/origin.big_blind_amount)
    gaps = [b-a for a,b in zip(passive,aggressive)]
    return dict(check_net_bb=statistics.mean(passive), bet_net_bb=statistics.mean(aggressive),
                bet_minus_check_bb=statistics.mean(gaps), paired_mc_se_bb=statistics.stdev(gaps)/math.sqrt(DRAWS))


def collect(depth, focal, needed):
    selected = []
    for block in range(2000):
        roster0, reads0 = ab.lineup(depth,focal,block,SEED)
        seat_order = list(range(ab.SEATS))
        random.Random(ab.common.seed_for("shadow-seat-order",SEED,depth,focal,block)).shuffle(seat_order)
        found = False
        for hero in seat_order:
            members = ab.seat_map(roster0,hero)
            reads = ab.seat_map(reads0,hero)
            mix = ab.common.seed_for("shadow-local",SEED,depth,focal,block,hero)
            noise = ab.common.seed_for("shadow-opponents",SEED,depth,focal,block,hero)
            g = ab.common.table(depth,ab.common.seed_for("shadow-deck",SEED,depth,focal,block))
            history, pressure = [], []
            while not g.done:
                v=g.view(observer=g.actor)
                if g.actor==hero:
                    v["preflop_history"] = list(history)
                    v["pressure_history"] = list(pressure)
                    plan,uniform,chosen = sample_candidate(v,mix,reads)
                    support = advisor.family_weights(plan)
                    if v["street"] in ab.STREETS and v["to_call"]==0 and set(support)=={"raise","check"}:
                        if any(s["cards"] for s in v["seats"] if s["seat"]!=hero):
                            raise ValueError("Hidden card in study payload")
                        q = action_values(g,plan,members,hero,(depth,focal,block,hero,g.seq),reads,history,pressure)
                        selected.append(dict(depth=depth,focal=focal,block=block,hero=hero,seq=g.seq,
                                             view=v,plan=plan,uniform_draw=uniform,seed=mix,local=chosen,q=q))
                        found=True
                        break
                else:
                    chosen=choose_opponent(v,noise,members[g.actor])
                if v["street"]=="preflop":
                    history.append(dict(seat=g.actor,chosen=chosen))
                pressure.append(dict(street=v["street"],seat=g.actor,chosen=chosen))
                g.act(chosen)
            if found:
                break
        if len(selected)==needed:
            return selected
    raise ValueError("Not enough eligible opportunities in the predeclared blocks")


def prepare(folder=OUT):
    # 5 cases per cell except the last family at each depth, which contributes 4.
    starting_sources=stamp()
    with ProcessPoolExecutor(max_workers=min(3,os.cpu_count() or 1)) as pool:
        tasks = [pool.submit(collect,depth,focal,4 if focal==FAMILIES[-1] else 5)
                 for depth in (10,20) for focal in FAMILIES]
        rows = [r for task in tasks for r in task.result()]
    if stamp()!=starting_sources:
        raise ValueError("La política cambió durante la generación del banco")
    if len(rows)!=SPOTS or len({(r["depth"],r["focal"],r["block"]) for r in rows})!=SPOTS:
        raise ValueError("Shadow cases must have disjoint lineup and deck groups")
    for spot,row in enumerate(rows):
        row["spot"] = spot
    inputs = json.loads((OLD/"ab.json").read_text())["usage"]
    with ab.ReceiptReader(OLD/"ab.sqlite3") as reader:
        historical = [json.loads(r[0]) for r in reader.db.execute("SELECT receipt FROM ab_turn WHERE receipt IS NOT NULL")]
    token_per_byte = sum(r["input_tokens"] for r in historical)/sum(r["request_bytes"] for r in historical)
    byte_counts = {mode:[] for mode in MODES}
    for r in rows:
        for mode in MODES:
            prior = sorted(advisor.family_weights(r["plan"]))
            byte_counts[mode].append(len(policy._encode(prompt(r["view"],r["plan"],prior,mode))))
    estimate_tokens = math.ceil(sum(sum(v) for v in byte_counts.values())*token_per_byte)
    summary = dict(phase="prespecified_offline_bank", seed=SEED, spots=len(rows), expected_calls=2*len(rows),
                   expected_input_tokens=estimate_tokens, expected_usd=usd(estimate_tokens), max_calls=MAX_CALLS,
                   max_usd=MAX_USD, unknown_attempt_reserve_usd=usd(MAX_INPUT), q_draws_per_action=DRAWS,
                   rollout_paths=len(rows)*2*DRAWS, historical_reference_calls=inputs["ok"],
                   request_bytes={k:dict(mean=statistics.mean(v),min=min(v),max=max(v)) for k,v in byte_counts.items()},
                   history_input_tokens_per_body_byte=token_per_byte, actual_new_provider_calls=0,
                   design="First free mixed check/bet reached in each independent lineup/deck, "
                          "with hero seats in a reproducibly shuffled order. Same 48 states and action sizes for both prompts. "
                          "Neither prompt alters its trajectory. Q holds prior burns/private cards fixed, rerandomizes "
                          "undealt cards and future policy noise, and thereafter follows the adjusted local candidate. "
                          "Hypothetical 25% mixtures evaluated against candidate and each other using identical Q. "
                          "No tuning or selection on the shadow outcomes.", sources=starting_sources)
    bank = {**summary,"rows":rows}
    ab.common.save_json(folder/BANK,bank)
    summary["bank_sha256"] = sha((folder/BANK).read_bytes())
    ab.common.save_json(folder/"cotizacion-sombra.json",summary)
    return summary


def estimate(rows, field):
    grouped=defaultdict(list)
    for r in rows:
        grouped[r["depth"],r["focal"]].append(r[field])
    n=len(rows)
    mean=statistics.mean(r[field] for r in rows)
    se = math.sqrt(sum(len(v)*statistics.variance(v) for v in grouped.values()))/n
    # Welch-Satterthwaite df for independent stratum sample means under fixed planned sample shares.
    terms = [(len(v)*statistics.variance(v)/n**2,len(v)-1) for v in grouped.values()]
    df = (sum(v for v,_ in terms)**2/sum(v*v/d for v,d in terms)) if se else None
    crit = student_critical(df) if df else 0.
    mc_variance=0.
    for r in rows:
        if field=="context_minus_historic":
            shift=r["context"]["shift"]-r["historical"]["shift"]
        else:
            shift=r["context" if field=="context_gain" else "historical"]["shift"]
        mc_variance+=(shift*r["q"]["paired_mc_se_bb"])**2
    return dict(mean_bb=mean, stratified_se_bb=se, welch_df=df,
                conditional_mc_se_bb=math.sqrt(mc_variance)/n,
                simultaneous_interval_bb=[mean-crit*se, mean+crit*se])


def student_critical(df):
    """Two-sided Bonferroni 95% family coverage for two comparisons: t(.9875, df)."""
    # Numerical integration avoids requiring a scientific package for a single positive quantile.
    normalizer=math.exp(math.lgamma((df+1)/2)-math.lgamma(df/2))/math.sqrt(df*math.pi)
    def density(x):
        return normalizer*(1+x*x/df)**(-(df+1)/2)
    lo,hi=0.,8.
    for _ in range(36):
        x=(lo+hi)/2
        step=x/128
        area=step/3*(density(0)+density(x)+sum((4 if i%2 else 2)*density(step*i) for i in range(1,128)))
        if .5+area < .9875:
            lo=x
        else:
            hi=x
    return (lo+hi)/2


def live(folder=OUT, *, sender=send_shadow):
    from credentials import enable_jev
    path=folder/BANK
    raw=path.read_bytes()
    bank=json.loads(raw)
    quote=json.loads((folder/"cotizacion-sombra.json").read_bytes())
    if (sha(raw)!=quote["bank_sha256"] or bank["sources"]!=stamp() or len(bank["rows"])!=SPOTS
            or bank["expected_calls"]!=2*SPOTS):
        raise ValueError("The preregistered bank or sources changed")
    if sender is send_shadow:
        enable_jev()
        if not os.getenv("TYPESAFE_API_KEY"):
            raise MatchPaused("missing_key")
    cfg=dict(scope="new-advice-shadow", paired_bank_sha256=quote["bank_sha256"], sources=bank["sources"],
             fixed_weight=SHARE, modes=list(MODES), model=ab.common.MODEL, max_calls=MAX_CALLS,max_usd=MAX_USD)
    rows=[]
    with ab.RecoveringMeter(folder/"sombra.sqlite3",cfg,MAX_CALLS,MAX_USD,sender=sender) as meter:
        try:
            for s in bank["rows"]:
                observed={}
                order = MODES if s["spot"]%2==0 else tuple(reversed(MODES))
                for mode in order:
                    meter.sender=partial(sender, prompt_mode=mode)
                    rec=meter.decision((MODES.index(mode),s["spot"],s["hero"],s["seq"]),
                                       s["view"],s["plan"],s["seed"],s["uniform_draw"])
                    if rec["prompt_mode"]!=mode or not rec["provider_used"] or rec["local_action_same_draw"]!=s["local"]:
                        raise ValueError("Mismatched advice receipt")
                    shift=rec["applied_family_weights"]["raise"]-rec["local_family_weights"]["raise"]
                    observed[mode]=dict(jev_bet=rec["jev_probabilities"]["raise"],hybrid_bet=rec["applied_family_weights"]["raise"],
                                        shift=shift, hypothesis_action=rec["chosen"], order=rec["option_order"],
                                        input_tokens=rec["input_tokens"], output_tokens=rec["output_tokens"])
                if observed[MODES[0]]["order"]!=observed[MODES[1]]["order"]:
                    raise ValueError("Paired prompts must present options in the same order")
                gap=s["q"]["bet_minus_check_bb"]
                old,new=[observed[k]["shift"]*gap for k in MODES]
                rows.append({k:s[k] for k in ("spot","depth","focal","block","hero","seq","local","q")} |
                            dict(historical=observed["historical"],context=observed["context"],historic_gain=old,
                                 context_gain=new,context_minus_historic=new-old))
        except MatchPaused as exc:
            paused=dict(status=str(exc),completed_pairs=len(rows),usage=meter.usage(),max_usd=MAX_USD,max_calls=MAX_CALLS)
            ab.common.save_json(folder/"sombra-estado.json",paused)
            return paused
        usage=meter.usage()
    if usage["ok"]!=2*SPOTS:
        raise ValueError("Missing or duplicate paid observations")
    result=dict(status="complete",spots=SPOTS, paired_responses=2*SPOTS, fixed_weight=SHARE, usage=usage,
                bank_sha256=quote["bank_sha256"], source_sha256=bank["sources"],
                historic_vs_local=estimate(rows,"historic_gain"), context_vs_local=estimate(rows,"context_gain"),
                context_vs_historic=estimate(rows,"context_minus_historic"), rows=rows,
                scope="Conditional incremental BB per selected free bet/check opportunity. The two primary contrasts "
                      "are revised prompt versus local and versus historical prompt; historical vs local is descriptive. "
                      "Independent spots clustered by sampled lineup/deck, fixed depth/composition weights. "
                      "This is a shadow test; all live decisions follow the caller's local policy.")
    ab.common.save_json(folder/REPORT,result)
    return result


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode",choices=("prepare","live"))
    cli.add_argument("--output",type=Path,default=OUT)
    args=cli.parse_args()
    output=prepare(args.output) if args.mode=="prepare" else live(args.output)
    print(json.dumps({k:v for k,v in output.items() if k not in ("rows","sources","source_sha256")},indent=2))
    if output.get("status","complete")!="complete":
        raise SystemExit(2)
