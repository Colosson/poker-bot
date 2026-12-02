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
        if data.get("version") != 2:
            return {}  # la v1 contaba ciclos, no manos: se descarta
        return data.get("profiles", {})
    except (FileNotFoundError, ValueError):
        return {}


def merge(session_profiles):
    """session_profiles: {name: {"hands": n, "actions": {action: count}}}."""
    if not session_profiles:
        return
    profiles = {}
    for name, info in load().items():
        profiles.setdefault(name.rstrip(".").lower(), {"hands": 0, "actions": {}})
        entry = profiles[name.rstrip(".").lower()]
        entry["hands"] += info.get("hands", 0)
        for action, count in (info.get("actions") or {}).items():
            if action.startswith("_"):
                continue
            entry["actions"][action] = entry["actions"].get(action, 0) + count
    for name, info in session_profiles.items():
        entry = profiles.setdefault(name.rstrip(".").lower(), {"hands": 0, "actions": {}})
        entry["hands"] = entry.get("hands", 0) + info.get("hands", 0)
        actions = dict(entry.get("actions") or {})
        for action, count in (info.get("actions") or {}).items():
            if action.startswith("_"):
                continue
            actions[action] = actions.get(action, 0) + count
        entry["actions"] = actions
    STORE.write_text(json.dumps({"version": 2, "profiles": profiles},
                                ensure_ascii=False, indent=2))


RESET_MARKER = ROOT / "runs" / "rival-reset.json"


def reset():
    try:
        STORE.unlink()
    except FileNotFoundError:
        pass
    import json as _json
    from datetime import datetime, timezone as _tz
    RESET_MARKER.write_text(_json.dumps(
        {"at": datetime.now(_tz.utc).isoformat()}))


def reset_epoch():
    """The reset marker's mtime, or 0 when never reset."""
    try:
        return RESET_MARKER.stat().st_mtime
    except OSError:
        return 0.0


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


def classify(vpip, pfr):
    """Map observed frequencies to a style bucket for the read policy."""
    if vpip is None or pfr is None:
        return None
    if vpip >= 0.45 and pfr <= 0.15:
        return "calling_station"
    if vpip >= 0.45:
        return "erratic_aggressive" if pfr >= 0.25 else "loose_passive"
    if vpip <= 0.20 and pfr <= 0.08:
        return "tight_passive"
    if pfr >= 0.30:
        return "selective_aggressive"
    return None


def lookup(names, min_hands=8):
    """Profiles for the given rival names (only with enough observations)."""
    store = load()
    out = {}
    for name in names:
        info = store.get(name.rstrip(".").lower()) or {}
        hands = info.get("hands", 0)
        if hands < min_hands:
            continue
        actions = Counter(info.get("actions") or {})
        involved = sum(actions.get(a, 0) for a in
                       ("call", "call any", "raise", "raise to", "bet", "all-in", "allin"))
        aggressive = sum(actions.get(a, 0) for a in
                         ("raise", "raise to", "bet", "all-in", "allin"))
        vpip, pfr = involved / hands, aggressive / hands
        out[name.rstrip(".").lower()] = {
            "name": name.rstrip(".").lower(), "hands": hands,
            "vpip": round(vpip, 3), "pfr": round(pfr, 3),
            "style": classify(vpip, pfr),
        }
    return out
