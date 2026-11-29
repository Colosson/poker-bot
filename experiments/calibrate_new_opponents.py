"""Describe the new synthetic families before using them in any poker intervention."""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import random

from experiments.new_opponents import FAMILIES, choose_opponent, entropy, make_individual, session_roster
from table.engine import Game

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "runs/postflop-nuevos-20261128/calibracion-perfiles.json"
SEED = 261129819


def rates(row):
    def percentage(numerator, denominator):
        return round(100*row[numerator]/row[denominator],3) if row[denominator] else None
    return {"hands":row["hands"], "vpip_pct":percentage("vpip","hands"),"pfr_pct":percentage("pfr","hands"),
            "rfi_pct":percentage("rfi","first_in"), "threebet_pct":percentage("threebet","vs_single_raise"),
            "post_free_bet_pct":percentage("bet_free","can_bet_free"),
            "post_call_when_priced_pct":percentage("paid","priced"),"post_fold_when_priced_pct":percentage("fold","priced"),
            "post_raise_when_priced_pct":percentage("raised","priced")}


def play_table(depth, number, hands, seed):
    session_seed = ["phenotype-calibration/v1",seed,depth,number]
    roster = session_roster(session_seed)
    roster[0] = make_individual(FAMILIES[number%len(FAMILIES)],[session_seed,"unscored"])
    stats = {i:Counter(hands=hands) for i in range(1,6)}
    for hand in range(hands):
        shift = hand%6
        deck = int.from_bytes(entropy("calibration-deck",session_seed,hand),"big")
        noise = int.from_bytes(entropy("calibration-actions",session_seed,hand),"big")
        game = Game(6,deck,small_blind=5000,big_blind=10000,buy_in_bb=depth,rake_bps=500,rake_cap_bb=3)
        entered,raised = set(),set()
        first_in = True
        raises = 0
        while not game.done:
            identity = (game.actor-shift)%6
            v = game.view(observer=game.actor)
            action = choose_opponent(v,noise,roster[identity])
            inc = action.startswith("raise_to_")
            if game.street=="preflop":
                if identity in stats:
                    if first_in and v["to_call"]:
                        stats[identity]["first_in"] += 1
                        stats[identity]["rfi"] += inc
                    if raises==1 and any(a["id"].startswith("raise_to_") for a in v["legal"]):
                        stats[identity]["vs_single_raise"] += 1
                        stats[identity]["threebet"] += inc
                if inc or action=="call":
                    entered.add(identity)
                    first_in=False
                if inc:
                    raised.add(identity)
                    raises+=1
            elif identity in stats:
                if v["to_call"]:
                    stats[identity].update(priced=1,paid=int(action=="call"),fold=int(action=="fold"),raised=int(inc))
                elif any(a["id"].startswith("raise_to_") for a in v["legal"]):
                    stats[identity].update(can_bet_free=1,bet_free=int(inc))
            game.act(action)
        for i in stats:
            stats[i]["vpip"] += i in entered
            stats[i]["pfr"] += i in raised
    return {roster[i].family:stats[i] for i in stats}


def aggregate(tables):
    result = {}
    for family in FAMILIES:
        rows = [t[family] for t in tables]
        summary = rates(sum(rows,Counter()))
        summary["individuals"] = len(rows)
        summary["denominators"] = {k:sum(r[k] for r in rows) for k in
                                   ("hands","first_in","vs_single_raise","can_bet_free","priced")}
        # Empirical individual interquartile spreads, including finite-hand sampling noise.
        for field in ("vpip_pct","pfr_pct","post_free_bet_pct","post_call_when_priced_pct"):
            values = sorted(n for r in rows if (n:=rates(r)[field]) is not None)
            if values:
                summary[field+"_p25_p75"] = [values[math.floor(.25*(len(values)-1))],values[math.ceil(.75*(len(values)-1))]]
        result[family] = summary
    return result


def run(tables=32,hands=96,seed=SEED):
    if tables < 1 or hands < 1:
        raise ValueError("Se requieren números positivos de mesas y manos")
    by_depth = {d:[play_table(d,i,hands,seed) for i in range(tables)] for d in (10,20)}
    return {"seed":seed,"tables_per_depth":tables,"hands_per_table":hands,"tables":tables*2,
            "total_hands":tables*hands*2,"seats_scored_per_hand":5,
            "source_sha256":{f:hashlib.sha256((ROOT/f).read_bytes()).hexdigest()
                             for f in ("experiments/new_opponents.py","experiments/calibrate_new_opponents.py",
                                       "strategy/data/preflop_equity.csv","strategy/policy.py","table/engine.py")},
            "method":"Independent calibration seed family. At each new 6-seat table, score five persistent individuals, one per family, over rotating positions with 10 or 20 BB stacks reset every hand. The unscored sixth player's family varies by table. VPIP/PFR count distinct hands; postflop free bets and priced calls have distinct opportunity denominators. Empirical individual quartiles include sampling noise. These labels and rates describe synthetic behavior, not humans, skill or profitability.",
            "pooled":aggregate([t for group in by_depth.values() for t in group]),
            "by_depth":{str(d):aggregate(group) for d,group in by_depth.items()},
            "inference_calls":0,"cost_usd":0}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tables-per-depth",type=int,default=32)
    p.add_argument("--hands",type=int,default=96)
    p.add_argument("--output",type=Path,default=OUTPUT)
    args=p.parse_args()
    report=run(args.tables_per_depth,args.hands)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    tmp=args.output.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(args.output)
    print(f'{report["total_hands"]} calibration hands; {args.output}')


if __name__=="__main__":
    main()
