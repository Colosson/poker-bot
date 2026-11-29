"""Preregistered offline validation of a frozen local strategy in persistent and fixed-depth cash."""
import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import random
import sqlite3
import statistics
import time
from collections import Counter, defaultdict
from pathlib import Path

from cash_strategy import studied_jev
from cash_strategy.opponent_reads import TableReads
from experiments.new_opponents import choose_opponent, session_roster
from experiments.postflop_advice import assess
from experiments.short_stack_ab import BB, DEPTHS, ROOT, SEATS, TEMP, TRIALS, encoded, save_json, seed_for
from experiments.short_stack_study import POSITIONS, _observe_turn
from strategy.match import strategy_fingerprint
from table.engine import Game


OUT = ROOT/"runs/ajuste-cash-20261128"
PREREG = OUT/"prerregistro-validacion.json"
CASH_SEED, FIXED_SEED, PLACEBO_CASH, PLACEBO_FIXED = 281131801,281131802,281131803,281131804
SESSIONS, HANDS, BLOCKS, BOOT = 96,500,384,4000
ENTRY, MAX_ENTRY = 100000,300000
BUCKETS = ("up_to_10","10_to_20","20_to_30","30_to_100","over_100")


def bucket(value):
    if not math.isfinite(value) or value<0:
        raise ValueError("Invalid visible stack depth")
    for limit,label in zip((10,20,30,100),BUCKETS):
        if value<=limit:
            return label
    return BUCKETS[-1]


def fingerprint(candidate):
    paths = [Path(__file__),PREREG,ROOT/"experiments/postflop_advice.py",ROOT/"experiments/new_opponents.py",
             ROOT/"experiments/short_stack_ab.py",ROOT/"experiments/short_stack_study.py",ROOT/"experiments/cash_opponents.py"]
    paths += [ROOT/"cash_strategy"/name for name in ("short_stack.py","ranges.py","opponent_reads.py","studied_jev.py",
                                                      "data/short_cash_styles.json")]
    if candidate:
        paths += [ROOT/name for name in ("tuned_policy.py","tuned_frequencies.json","value_sizing.py",
                                         "value_sizing_parameters.json")]
    return dict(files={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
                evaluation_engine=strategy_fingerprint())


def arm_record():
    return dict(overall=Counter(),by_position=defaultdict(Counter),by_effective_stack=defaultdict(Counter),
                by_opening_stack=defaultdict(Counter),by_street=defaultdict(Counter),reasons=Counter())


def draw_from_plan(plan,legal,draw):
    weights = plan["action_weights"]
    if (not weights or not math.isclose(sum(weights.values()),1.,rel_tol=0.,abs_tol=1e-8)
            or any(not math.isfinite(p) or p<0 or (p>0 and a not in legal) for a,p in weights.items())):
        raise ValueError("The proposed policy has an illegal or unnormalized action distribution")
    if any(a.startswith("raise_to_") and p>0 and a!=plan["raise_target"] for a,p in weights.items()):
        raise ValueError("Multiple incompatible raise sizes in family draw")
    return studied_jev.local_control(plan,uniform_draw=draw)["chosen"]


def hand(game,hero,roster,reads,noise,mix,record,policy,*,placebo):
    history = []
    pressure_history = []
    reads.start_hand(game.hand)
    remembered = reads.for_hero(hero)
    pos = POSITIONS[(hero-game.button)%SEATS]
    opening = list(game.start_stacks)
    entered, raised = False,False
    changed_in_hand = False
    while not game.done:
        actor=game.actor
        view=game.view(observer=actor)
        if actor==hero:
            view["preflop_history"]=list(history)
            view["pressure_history"]=list(pressure_history)
            base=assess(view,seed=mix,reads=remembered,temperature=TEMP,trials=TRIALS)
            initial=base["plan"]
            chosen=base["local"]
            legal={move["id"] for move in view["legal"]}
            if initial["position"]!=pos or any(s["cards"] for s in view["seats"] if s["seat"]!=hero):
                raise ValueError("Incorrect position or unrevealed opposing cards in the observation")
            if draw_from_plan(initial,legal,base["uniform_draw"])!=chosen:
                raise ValueError("Baseline draw disagrees with its weights")
            plan=initial
            if policy=="candidate" and not placebo:
                from tuned_policy import decide_tuned
                plan=decide_tuned(view,seed=mix,reads=remembered,temperature=TEMP,trials=TRIALS)
                chosen=plan["chosen"]
                if chosen!=draw_from_plan(plan,legal,base["uniform_draw"]) or plan["position"]!=pos:
                    raise ValueError("Candidate draw or position differs from the experiment contract")
            changed=(chosen!=base["local"])
            weighted_change=any(abs(plan["action_weights"].get(a,0)-initial["action_weights"].get(a,0))>1e-9
                                for a in set(plan["action_weights"])|set(initial["action_weights"]))
            changed_in_hand |= changed
            counts=_observe_turn(view,chosen)
            counts.update(changed=int(changed),weights_changed=int(weighted_change),mixed=int(studied_jev.needs_jev(plan,TEMP)))
            if changed:
                counts["switch_"+studied_jev.family(base["local"])+"_to_"+studied_jev.family(chosen)] += 1
                reason=plan.get("tuning_reason")
                if reason is not None:
                    record["reasons"][str(reason)] += 1
            for dest in (record["overall"],record["by_position"][pos],record["by_street"][view["street"]],
                         record["by_effective_stack"][bucket(initial["effective_bb"])]):
                dest.update(counts)
            if game.street=="preflop":
                raised |= chosen.startswith("raise_to_")
                entered |= chosen=="call" or chosen.startswith("raise_to_")
        else:
            chosen=choose_opponent(view,noise,roster[actor])
        if not any(move["id"]==chosen for move in view["legal"]):
            raise ValueError("Action is not advertised in the current state")
        reads.observe({k:view[k] for k in ("seq","street","actor","done","to_call","legal")},chosen)
        pressure_history.append(dict(street=game.street,seat=actor,chosen=chosen))
        if game.street=="preflop":
            history.append(dict(seat=actor,chosen=chosen))
        game.act(chosen)
    reads.finish_hand()
    end=game.view(observer=hero)
    closing=[s["stack"] for s in end["seats"]]
    if (any(v<0 for v in closing) or sum(opening)-sum(closing)!=end["rake"]
            or not 0<=end["rake"]<=3*BB or sum(end["payouts"])+end["rake"]!=end["final_pot"]):
        raise ValueError("Settlement, rake cap, or chip conservation failure")
    c=Counter(hands=1,net_chips=closing[hero]-opening[hero],rake_chips=end["rake"],vpip=int(entered),pfr=int(raised),
              hands_with_changed_action=int(changed_in_hand))
    for dest in (record["overall"],record["by_position"][pos],record["by_opening_stack"][bucket(opening[hero]/BB)]):
        dest.update(c)
    return closing


def cash_arm(i,policy,master,hands,placebo):
    hero=i%SEATS
    roster=session_roster(seed_for("adjust-lineup",master,i),hero)
    g=Game(SEATS,seed_for("adjust-deck",master,i),stacks=[ENTRY]*SEATS,small_blind=BB//2,big_blind=BB,
           buy_in_bb=MAX_ENTRY//BB,rake_bps=500,rake_cap_bb=3)
    reads=TableReads(SEATS)
    record=arm_record()
    closing=[ENTRY]*SEATS
    total_deposits=Counter()
    for n in range(1,hands+1):
        if n>1:
            extra=[ENTRY if s==0 else 0 for s in closing]
            for seat,amount in enumerate(extra):
                total_deposits[seat]+=amount
            g.next_hand(stacks=[s+r for s,r in zip(closing,extra)])
        noise=seed_for("adjust-noise",master,i,n)
        mix=seed_for("adjust-mix",master,i,n)
        closing=hand(g,hero,roster,reads,noise,mix,record,policy,placebo=placebo)
    c=record["overall"]
    if (closing[hero]-ENTRY-total_deposits[hero]!=c["net_chips"] or
            sum(closing)!=SEATS*ENTRY+sum(total_deposits.values())-c["rake_chips"]):
        raise ValueError("Persistent ledger differs from the initial funds, deposits and net change")
    c.update(rebuys=total_deposits[hero]//ENTRY,extra_deposits=total_deposits[hero],ending_stack=closing[hero],
             table_extra_deposits=sum(total_deposits.values()))
    return record


def fixed_arm(depth,i,policy,master,placebo):
    record=arm_record()
    canonical=session_roster(seed_for("adjust-lineup",master,depth,i),0)
    for hero in range(SEATS):
        roster={(seat+hero)%SEATS:p for seat,p in canonical.items()}
        g=Game(SEATS,seed_for("adjust-deck",master,depth,i),small_blind=BB//2,big_blind=BB,
               buy_in_bb=depth,rake_bps=500,rake_cap_bb=3)
        reads=TableReads(SEATS)
        noise=seed_for("adjust-noise",master,depth,i,hero)
        mix=seed_for("adjust-mix",master,depth,i,hero)
        hand(g,hero,roster,reads,noise,mix,record,policy,placebo=placebo)
    return record


def plain(record):
    return json.loads(json.dumps(record,sort_keys=True))


def pair(job):
    section,idx,hands,placebo=job
    if section=="cash":
        run=lambda arm:cash_arm(idx,arm,PLACEBO_CASH if placebo else CASH_SEED,hands,placebo)
    else:
        run=lambda arm:fixed_arm(int(section),idx,arm,PLACEBO_FIXED if placebo else FIXED_SEED,placebo)
    return section,idx,{arm:plain(run(arm)) for arm in ("control","candidate")}


def detail(count):
    hands,turns=count["hands"],count["turns"]
    return dict(**count,bb100=100*count["net_chips"]/BB/hands if hands else None,
                vpip_pct=100*count["vpip"]/hands if hands else None,pfr_pct=100*count["pfr"]/hands if hands else None,
                change_pct=100*count["changed"]/turns if turns else None)


def aggregate(items,arm):
    record=arm_record()
    for item in items:
        other=item[arm]
        record["overall"].update(other["overall"])
        for key in ("by_position","by_effective_stack","by_opening_stack","by_street"):
            for name,counts in other[key].items():
                record[key][name].update(counts)
        record["reasons"].update(other["reasons"])
    result={"overall":detail(record["overall"]),"reasons":record["reasons"]}
    for key in ("by_position","by_effective_stack","by_opening_stack","by_street"):
        result[key]={name:detail(count) for name,count in record[key].items()}
    return result


def summary(strata):
    rng=random.Random(6779224)
    groups,rows=[],[]
    for items in strata:
        values=[]
        for item in items:
            a,b=item["control"]["overall"],item["candidate"]["overall"]
            if a["hands"]!=b["hands"] or not a["hands"]:
                raise ValueError("Broken paired sampling unit")
            values.append(100*(b["net_chips"]-a["net_chips"])/(BB*a["hands"]))
            rows.append(item)
        if values:
            groups.append(values)
    if not groups:
        return {}
    mean=statistics.mean(statistics.mean(group) for group in groups)
    ci95,ci975=None,None
    if all(len(group)>1 for group in groups):
        values=sorted(sum(sum(rng.choices(g,k=len(g)))/len(g) for g in groups)/len(groups) for _ in range(BOOT))
        last=len(values)-1
        ci95=[values[int(last*.025)],values[math.ceil(last*.975)]]
        ci975=[values[int(last*.0125)],values[math.ceil(last*.9875)]]
    return dict(control=aggregate(rows,"control"),candidate=aggregate(rows,"candidate"),delta_bb100=mean,
                ci95_bb100=ci95,ci97_5_bb100=ci975,units=sum(map(len,groups)),
                units_different_net=sum(v!=0 for g in groups for v in g),
                units_candidate_ahead=sum(v>0 for g in groups for v in g),
                units_candidate_behind=sum(v<0 for g in groups for v in g),
                unit_deltas_bb100=groups)


def run(folder, *, placebo, workers=4):
    if workers<1:
        raise ValueError("Se necesita al menos un trabajador")
    folder=Path(folder)
    folder.mkdir(exist_ok=True,parents=True)
    jobs=([( "cash",i,30 if placebo else HANDS,placebo) for i in range(2 if placebo else SESSIONS)]
          +[(str(d),i,1,placebo) for d in DEPTHS for i in range(3 if placebo else BLOCKS)])
    stamp=fingerprint(not placebo)
    checkpoint=folder/("placebo.sqlite3" if placebo else "validacion.sqlite3")
    start=time.monotonic()
    grouped=defaultdict(dict)
    with sqlite3.connect(checkpoint) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS metadata(id INTEGER PRIMARY KEY, fingerprint TEXT);
            CREATE TABLE IF NOT EXISTS units(section TEXT, i INTEGER, pair TEXT, PRIMARY KEY(section,i));
            CREATE TABLE IF NOT EXISTS runtime(id INTEGER PRIMARY KEY, seconds REAL);
        """)
        with db:
            db.execute("INSERT OR IGNORE INTO metadata VALUES(1,?)",(encoded(stamp),))
            if db.execute("SELECT fingerprint FROM metadata WHERE id=1").fetchone()[0]!=encoded(stamp):
                raise ValueError("Source fingerprint changed during validation")
            run_id=db.execute("INSERT INTO runtime(seconds) VALUES(0)").lastrowid
        for section,i,data in db.execute("SELECT section,i,pair FROM units"):
            grouped[section][i]=json.loads(data)
        todo=[job for job in jobs if job[1] not in grouped[job[0]]]
        def commit(result):
            section,i,data=result
            with db:
                db.execute("INSERT INTO units VALUES(?,?,?)",(section,i,encoded(data)))
                db.execute("UPDATE runtime SET seconds=? WHERE id=?",(time.monotonic()-start,run_id))
            grouped[section][i]=data
        if workers==1:
            for job in todo:
                commit(pair(job))
        elif todo:
            with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as pool:
                future=[pool.submit(pair,job) for job in todo]
                for done in concurrent.futures.as_completed(future):
                    commit(done.result())
        elapsed=db.execute("SELECT sum(seconds) FROM runtime").fetchone()[0]
        if db.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
            raise ValueError("Invalid validation checkpoint")
    ordered={k:[v[i] for i in sorted(v)] for k,v in grouped.items()}
    cash=summary([ordered["cash"]])
    fixed=summary([ordered[str(d)] for d in DEPTHS])
    by_depth={str(d):summary([ordered[str(d)]]) for d in DEPTHS}
    if placebo and any(a!=b for units in ordered.values() for record in units for a,b in [(record["control"],record["candidate"])]):
        raise ValueError("The placebo arms diverged")
    output=dict(status="complete",placebo=placebo,preregistration=json.loads(PREREG.read_text()),sources=stamp,
                cash=cash,fixed=fixed,fixed_by_depth=by_depth,
                processed_seconds=elapsed,elapsed_this_run_seconds=time.monotonic()-start,workers=workers,
                illegal_actions=0,hidden_card_observations=0,accounting_errors=0,api_calls=0,
                accounting="Balances and payouts were reconciled per hand, and final hero and table cash per session. "
                           "Deposits are recorded separately and do not increase winnings.",
                inference="Cash groups a full persistent session. Fixed-depth groups a duplicate deal's six seats "
                          "and assigns equal weight to 10 and 20 BB. Opening stack and per-action effective depth "
                          "are observed separately within each arm and can change after an earlier decision.")
    save_json(folder/("placebo.json" if placebo else "validacion.json"),output)
    return output


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=("placebo","evaluate"))
    parser.add_argument("--output",type=Path,default=OUT)
    parser.add_argument("--workers",type=int,default=min(4,os.cpu_count() or 1))
    args=parser.parse_args()
    result=run(args.output,placebo=args.mode=="placebo",workers=args.workers)
    print(json.dumps({k:{m:result[k][m] for m in ("units","delta_bb100","ci95_bb100")} for k in ("cash","fixed")}))


if __name__=="__main__":
    main()
