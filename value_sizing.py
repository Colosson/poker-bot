"""Evidence-gated first value-bet sizes for the local cash simulator."""
from collections import Counter
from functools import lru_cache
import json
from pathlib import Path

from table.engine import CARD_VALUES, rank_hand


PARAMETERS = Path(__file__).with_name("value_sizing_parameters.json")
TAGS = ("minimum", "half_pot", "pot", "all_in")
# Trained atlas depths (Paso 7.1: 40/60/100 added to the calibrated 10/20).
TRAINED_DEPTHS = (10, 20, 40, 60, 100)


def _depth_cell(depth_bb):
    """Map a live depth to its trained cell (Paso 7.2): 10 up to 15 BB, 20 up
    to 30 BB, 40 up to 50 BB, 60 up to 80 BB and 100 above."""
    for cell, cap in zip(TRAINED_DEPTHS, (15, 30, 50, 80, float("inf"))):
        if depth_bb <= cap:
            return cell
    return TRAINED_DEPTHS[-1]


def value_class(hole, board):
    """Require a hand made with private ranks, not a passenger on a shared made board."""
    hole_ranks = [CARD_VALUES[c] for c in hole]
    board_ranks = Counter(CARD_VALUES[c] for c in board)
    hand = rank_hand((*hole, *board))
    shared = rank_hand(board) if len(board) == 5 else None
    if shared and shared == hand:
        return None
    category = hand[0]
    if category >= 4:
        # Board quads with a better kicker still use the shared four-of-a-kind.
        if category == 7 and board_ranks[hand[1]] == 4:
            return None
        return "two_pair_plus"
    if category == 3:
        return "two_pair_plus" if hand[1] in hole_ranks else None
    if category == 2:
        # A shared pair plus one hole-made pair does not count as two private pairs.
        if len(set(hole_ranks)) == 2 and all(rank in hole_ranks for rank in hand[1:3]):
            return "two_pair_plus"
    if category in (1, 2):
        if hole_ranks[0] == hole_ranks[1] and hole_ranks[0] > max(board_ranks):
            return "top_pair_overpair"
        singletons = [r for r, count in board_ranks.items() if count == 1]
        if singletons and max(singletons) in hole_ranks and max(singletons) in hand[1:1+category]:
            return "top_pair_overpair"
    return None


def size_options(view):
    """Map semantic sizes to the posted legal menu; targets include chips already bet."""
    raises = [a for a in view["legal"] if a["id"].startswith("raise_to_")]
    if not raises or view["to_call"] or any(s["bet"] for s in view["seats"]):
        return {}
    def near(chips):
        return min(raises, key=lambda a: (abs(a["amount"] - chips), a["amount"]))["id"]
    return {"check":"check", "minimum": near(0), "half_pot": near(view["pot"]/2),
            "pot": near(view["pot"]), "all_in": max(raises,key=lambda a:a["amount"])["id"]}


def features(view, plan):
    if view.get("street") not in ("flop","turn","river") or view["actor"] != view["hero"]:
        return None
    me = view["seats"][view["hero"]]
    rivals = [s for s in view["seats"] if s["seat"] != me["seat"] and s["status"] in ("active","all_in")]
    if not rivals or any(s["status"] == "all_in" for s in rivals):
        return None
    if not any(k.startswith("raise_to_") and w > 0 for k,w in plan["action_weights"].items()):
        return None
    options = size_options(view)
    if not options or plan.get("raise_target") not in options.values():
        return None
    if not (len(me["cards"]) == 2 and len(view["board"]) in (3,4,5)):
        return None
    strength = value_class(me["cards"], view["board"])
    if strength is None:
        return None
    bb = view["big_blind_amount"]
    start = lambda s: s.get("start_stack", s["stack"]+s["committed"])
    depth_bb = min(start(me), max(start(s) for s in rivals))/bb
    cell_depth = _depth_cell(depth_bb)
    if cell_depth not in TRAINED_DEPTHS:
        return None
    action_order = lambda s: (s["seat"]-view["button"]-1)%len(view["seats"])
    position = "IP" if all(action_order(me) > action_order(s) for s in rivals) else "OOP"
    players = "HU" if len(rivals)==1 else "multiway"
    key = f"{cell_depth}|{position}|{strength}|{players}"
    spr = min(me["stack"], max(s["stack"] for s in rivals))/view["pot"]
    return dict(key=key, depth_bb=cell_depth,position=position,strength=strength,players=players,
                spr=spr, options=options)


@lru_cache(maxsize=1)
def _parameters():
    try:
        return json.loads(PARAMETERS.read_text())["cells"]
    except FileNotFoundError:
        return {}


def apply_value_sizing(view, plan):
    """Move existing aggressive probability to one evidence-backed legal size, preserving each family."""
    state = features(view, plan)
    current = plan.get("raise_target")
    if not state:
        return plan
    cell = _parameters().get(state["key"], {})
    tag = cell.get("selected")
    result = dict(plan)
    if tag not in TAGS or not cell["spr_range"][0] <= state["spr"] <= cell["spr_range"][1]:
        result["value_sizing"] = dict(cell=state["key"], applied=False, reason="insufficient_paired_evidence_or_spr")
        return result
    target = state["options"][tag]
    weights = plan["action_weights"]
    supported = [a for a,w in weights.items() if a.startswith("raise_to_") and w>0]
    if supported != [current]:
        return result
    # A heterogeneous cash stack can exceed every live stack. No training cell covers that overbet.
    if tag == "all_in" and view["seats"][view["hero"]]["stack"] > max(
            s["stack"] for s in view["seats"] if s["seat"]!=view["hero"] and s["status"]=="active"):
        return result
    result["value_sizing"] = dict(cell=state["key"], applied=target!=current, original=current,
                                  target=target, size=tag, reason="paired_training_evidence")
    if target != current:
        result["action_weights"] = {a:w for a,w in weights.items() if a!=current}
        result["action_weights"][target] = weights[current]
        result["raise_target"] = target
        for name in ("chosen","local"):
            if result.get(name)==current:
                result[name] = target
    return result
