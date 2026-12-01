"""Digest del journal para el entrenador: perfil de rivales + salud de lectura.

Agrega las decisiones registradas (contexto con el anillo de rivales y sus
acciones) en un resumen compacto que una LLM de texto puede analizar barato.
Uso: python3 -m pppoker.digest [ruta sqlite3]
"""

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "runs" / "pppoker.sqlite3"

PREFLOP_ACTIONS = {"call", "call any", "raise", "raise to", "bet", "all-in", "allin"}
AGGRESSIVE = {"raise", "raise to", "bet", "all-in", "allin"}


def _connect(db_path):
    return sqlite3.connect(db_path, timeout=5)


def build(db_path):
    db = _connect(db_path)
    rows = db.execute(
        "SELECT payload FROM events WHERE kind='decision' ORDER BY id"
    ).fetchall()
    rivals = defaultdict(Counter)
    rival_hands = defaultdict(int)
    reading = Counter()
    hero_actions = Counter()
    for (payload,) in rows:
        turn = json.loads(payload)
        ctx = turn.get("context") or {}
        street = ctx.get("street")
        for rival in ctx.get("rivals") or []:
            name = (rival.get("name") or "").strip()
            if not name:
                continue
            rival_hands[name] += 1
            action = rival.get("action")
            if action:
                rivals[name][action] += 1
        reading["assumed_" + str(len(ctx.get("assumed") or []))] += 1
        if turn.get("reason"):
            reading["reason_" + turn["reason"]] += 1
        if turn.get("chosen") and turn.get("acted"):
            hero_actions[turn["chosen"]] += 1
    profiles = []
    for name, counts in sorted(rivals.items()):
        observed = sum(counts.values())
        vpip = sum(counts[a] for a in PREFLOP_ACTIONS if a in counts) / max(1, rival_hands[name])
        pfr = sum(counts[a] for a in AGGRESSIVE if a in counts) / max(1, rival_hands[name])
        profiles.append({
            "name": name, "observations": observed, "hands": rival_hands[name],
            "vpip": round(vpip, 3), "pfr": round(pfr, 3),
            "actions": dict(counts),
        })
    hand_results = db.execute(
        "SELECT payload FROM events WHERE kind='hand_result' ORDER BY id"
    ).fetchall()
    results = [json.loads(payload) for payload, in hand_results]
    bb_won = sum((r.get("delta") or 0) / r["big_blind"] for r in results if r.get("big_blind"))
    return {
        "decisions": len(rows),
        "hands_with_result": len(results),
        "bb_won": round(bb_won, 1),
        "bb_per_100": round(bb_won / max(1, len(results)) * 100, 1),
        "rival_profiles": profiles,
        "reading_health": dict(reading),
        "hero_actions": dict(hero_actions),
    }


def session_list(db_path):
    """Per-session summary: hands, chips and BB/100 for each session."""
    db = _connect(db_path)
    rows = db.execute(
        "SELECT session_id, payload FROM events WHERE kind='hand_result' ORDER BY id"
    ).fetchall()
    sessions = defaultdict(lambda: {"hands": 0, "delta": 0, "bb": 0.0})
    for session_id, payload in rows:
        result = json.loads(payload)
        sessions[session_id]["hands"] += 1
        sessions[session_id]["delta"] += result.get("delta") or 0
        if result.get("big_blind"):
            sessions[session_id]["bb"] += (result.get("delta") or 0) / result["big_blind"]
    out = []
    for session_id, stats in sorted(sessions.items()):
        hands = stats["hands"]
        out.append({
            "session": session_id[:13],
            "hands": hands,
            "chips": round(stats["delta"], 1),
            "bb_per_100": round(stats["bb"] / max(1, hands) * 100, 1),
        })
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path, nargs="?", default=DEFAULT_DB)
    args = parser.parse_args()
    if not args.db.exists():
        parser.error(f"No existe {args.db}")
    print(json.dumps(build(args.db), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
