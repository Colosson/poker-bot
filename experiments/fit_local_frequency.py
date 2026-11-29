"""Fit small bounded adjustments to first-bet frequencies from archived paired continuation values."""
import hashlib
import json
import math
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from statistics import mean, variance

from experiments.new_opponents import FAMILIES
from experiments.short_stack_ab import ROOT, save_json

ARCHIVE = ROOT / "runs/postflop-nuevos-20261128"


def bucket(prior, opponents):
    return ("value" if prior > .5 else "draw") + ("_multi" if opponents > 1 else "_hu")


def fit(rows):
    # Equal weight per reached decision, with uncertainty clustered by table/deal block.
    sums = defaultdict(list)
    for block, gain in rows:
        sums[block].append(gain)
    n = len(rows)
    slope = mean(gain for _,gain in rows)
    centered = [sum(v-slope for v in group) for group in sums.values()]
    stderr = math.sqrt(len(centered)*variance(centered))/n if len(centered)>1 else float("inf")
    # At most twelve points in either direction. Abstain if the direction is uncertain.
    move = .12 if slope-1.96*stderr > 0 else -.12 if slope+1.96*stderr < 0 else 0.
    return dict(n=n, blocks=len(sums), gap_bb=slope, gap_ci95=[slope-1.96*stderr,slope+1.96*stderr], shift=move)


def main():
    values = json.loads((ARCHIVE/"valor-postflop.json").read_text())
    groups = defaultdict(list)
    with closing(sqlite3.connect(f"file:{ARCHIVE}/ab.sqlite3?mode=ro",uri=True)) as db:
        for row in values["turns"]:
            cell = row["block"]*len(FAMILIES) + FAMILIES.index(row["focal"])
            key=(row["depth"],cell,row["hero"],row["seq"])
            receipt=json.loads(db.execute("SELECT receipt FROM ab_turn WHERE (depth,block,hero,seq)=(?,?,?,?)",key).fetchone()[0])
            which=bucket(receipt["local_family_weights"]["raise"],2 if row["rival"]=="multiway" else 1)
            groups[which].append((key[:2],row["action_gap_bb"]))
    fits={name:fit(rows) for name,rows in groups.items()}
    cf=[]
    def fold(block):
        return int.from_bytes(hashlib.sha256(str(block).encode()).digest()[:4],"big")%5
    for name,rows in groups.items():
        for k in range(5):
            train=[r for r in rows if fold(r[0])!=k]
            movement=fit(train)["shift"]
            cf.extend(movement*ev for block,ev in rows if fold(block)==k)
    settings={name:round((.82 if name.startswith("value") else .28)+r["shift"],2) for name,r in fits.items()}
    save_json(ROOT/"tuned_frequencies.json",settings)
    save_json(ROOT/"runs/ajuste-cash-20261128/frecuencias.json",dict(groups=fits,chosen=settings,
              crossfit_gain_per_training_decision_bb=mean(cf),crossfit_n=len(cf),archived_draws=values["draws_per_turn"],
              scope="First bet vs check in local mixed short-stack decisions; all tables in a block share the same fold."))
    print(settings)

if __name__=="__main__":
    main()
