"""Winrate del motor en vivo: lee los eventos hand_result del journal.

Uso: python3 -m pppoker.winrate [ruta sqlite3]
Imprime fichas ganadas/perdidas por mano, BB/100 y la muestra por sesión.
"""

import argparse
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "runs" / "pppoker.sqlite3"


def hand_results(db_path):
    db = sqlite3.connect(db_path)
    rows = db.execute(
        "SELECT payload FROM events WHERE kind='hand_result' ORDER BY id"
    ).fetchall()
    return [json.loads(payload) for payload, in rows]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path, nargs="?", default=DEFAULT_DB)
    args = parser.parse_args()
    if not args.db.exists():
        parser.error(f"No existe {args.db}")
    results = hand_results(args.db)
    if not results:
        print("Sin manos registradas todavía.")
        return 0
    total = sum(r.get("delta") or 0 for r in results)
    with_bb = [r for r in results if r.get("big_blind")]
    if with_bb:
        bb_total = sum((r.get("delta") or 0) / r["big_blind"] for r in with_bb)
        print(f"Manos: {len(results)}")
        print(f"Chips: {total:+.1f}  ({total / len(results):+.2f} por mano)")
        print(f"BB/100: {bb_total / len(with_bb) * 100:+.1f}")
    else:
        print(f"Manos: {len(results)}  Chips: {total:+.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
