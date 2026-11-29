"""Preflop showdown equity vs random opponents for all 169 Hold'em hand classes."""

import csv
import random
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

from table.engine import DECK, RANKS, rank_hand


DATA = Path(__file__).parent / "data" / "preflop_equity.csv"
TRIALS = 10000
SEED = 7065129


def class_name(hole):
    a, b = sorted(hole, key=lambda c: RANKS.index(c[0]), reverse=True)
    return a[0] + b[0] + ("" if a[0] == b[0] else "s" if a[1] == b[1] else "o")


@lru_cache(maxsize=1)
def _rows():
    with DATA.open(encoding="utf-8") as source:
        return {row["hand"]: tuple(float(row[f"equity_{i}_opponents"]) for i in range(1, 6))
                for row in csv.DictReader(source)}


def lookup(hole, opponents):
    if not 1 <= opponents <= 5:
        raise ValueError("Se requieren entre uno y cinco rivales.")
    return _rows()[class_name(hole)][opponents - 1]


def _estimate(args):
    index, name = args
    hole = (name[0] + "s", name[1] + ("s" if name.endswith("s") else "h"))
    deck = [c for c in DECK if c not in hole]
    rng = random.Random(SEED + index)
    shares = [0.0] * 5
    for _ in range(TRIALS):
        drawn = rng.sample(deck, 15)
        board = drawn[:5]
        hero = rank_hand([*hole, *board])
        ties = 1
        for i in range(5):
            offset = 5 + 2 * i
            rival = rank_hand(board + drawn[offset:offset + 2])
            if rival > hero:
                break
            ties += rival == hero
            shares[i] += 1 / ties
    combos = 6 if len(name) == 2 else 4 if name.endswith("s") else 12
    return [name, combos, TRIALS, *(f"{share / TRIALS:.6f}" for share in shares)]


def generate():
    names = []
    descending = RANKS[::-1]
    for i, rank in enumerate(descending):
        names.append(rank * 2)
        for lower in descending[i + 1:]:
            names.extend((rank + lower + "s", rank + lower + "o"))
    with ProcessPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(_estimate, enumerate(names)))
    DATA.parent.mkdir(exist_ok=True)
    with DATA.open("w", encoding="utf-8", newline="") as target:
        writer = csv.writer(target, lineterminator="\n")
        writer.writerow(["hand", "combinations", "runouts", *(f"equity_{i}_opponents" for i in range(1, 6))])
        writer.writerows(rows)
    print(f"{len(rows)} clases, {TRIALS} repartos por clase. {DATA}")


if __name__ == "__main__":
    generate()
