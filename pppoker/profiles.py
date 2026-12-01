"""Perfiles persistentes de rivales (se acumulan entre sesiones).

La memoria del entrenador: contadores de acciones por nombre de rival. Se
fusiona al cerrar cada sesión y solo se resetea a pedido explícito.
"""

import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / "runs" / "rival-profiles.json"


def load():
    try:
        data = json.loads(STORE.read_text())
        return data.get("profiles", {})
    except (FileNotFoundError, ValueError):
        return {}


def merge(session_profiles):
    """session_profiles: {name: {"hands": n, "actions": {action: count}}}."""
    if not session_profiles:
        return
    profiles = {}
    for name, info in load().items():
        profiles.setdefault(name.rstrip("."), {"hands": 0, "actions": {}})
        entry = profiles[name.rstrip(".")]
        entry["hands"] += info.get("hands", 0)
        for action, count in (info.get("actions") or {}).items():
            entry["actions"][action] = entry["actions"].get(action, 0) + count
    for name, info in session_profiles.items():
        entry = profiles.setdefault(name.rstrip("."), {"hands": 0, "actions": {}})
        entry["hands"] = entry.get("hands", 0) + info.get("hands", 0)
        actions = dict(entry.get("actions") or {})
        for action, count in (info.get("actions") or {}).items():
            actions[action] = actions.get(action, 0) + count
        entry["actions"] = actions
    STORE.write_text(json.dumps({"profiles": profiles}, ensure_ascii=False, indent=2))


def reset():
    try:
        STORE.unlink()
    except FileNotFoundError:
        pass


def summaries():
    """Per-name VPIP/PFR from the accumulated counters."""
    out = []
    for name, info in sorted(load().items()):
        actions = Counter(info.get("actions") or {})
        hands = info.get("hands", 0) or 1
        involved = sum(actions.get(a, 0) for a in
                       ("call", "call any", "raise", "raise to", "bet", "all-in", "allin"))
        aggressive = sum(actions.get(a, 0) for a in
                         ("raise", "raise to", "bet", "all-in", "allin"))
        out.append({
            "name": name, "hands": info.get("hands", 0),
            "vpip": round(involved / hands, 3),
            "pfr": round(aggressive / hands, 3),
            "actions": dict(actions),
        })
    return out
