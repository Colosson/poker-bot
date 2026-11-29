"""Five synthetic player tendencies for short-stack practice and held-out evaluation."""
import random

from experiments.cash_opponents import choose_opponent


ROSTER = ("novice_loose", "novice_station", "novice_tight", "novice_erratic", "regular_selective")
BASE_STYLE = dict(zip(ROSTER, ("loose_passive", "loose_passive", "tight_aggressive",
                               "loose_aggressive", "tight_aggressive")))
# Evaluation labels never enter the decision policy or the public observer.
OBSERVABLE_STYLE = dict(zip(ROSTER, ("loose_passive", "calling_station", "tight_passive",
                                     "erratic_aggressive", "selective_aggressive")))


def choose_training_opponent(view, seed, style):
    base = choose_opponent(view, seed, BASE_STYLE[style])
    if style in ("regular_selective", "novice_loose"):
        return base
    rng = random.Random(f"simulation-tendencies/1/{seed}/{view['hand']}/{view['actor']}/{view['seq']}")
    menu = {a["id"]: a for a in view["legal"]}
    owing = view["to_call"] > 0
    passive = "call" if owing else "check"
    affordable = view["to_call"] <= 3 * view["big_blind_amount"]
    roll = rng.random()
    if style == "novice_station":
        if base == "fold" and roll < (.59 if affordable else .22):
            return "call"
        if base.startswith("raise_to_") and roll < .50:
            return passive
    elif style == "novice_tight":
        if base.startswith("raise_to_") and roll < .63:
            return passive
        if base == "call" and roll < .32:
            return "fold"
    elif style == "novice_erratic":
        raises = sorted((a for a in menu.values() if a["id"].startswith("raise_to_")), key=lambda a:a["amount"])
        if raises and roll < (.16 if affordable else .07):
            return raises[min(1,len(raises)-1)]["id"]
        if base == "fold" and affordable and .16 <= roll < .36:
            return "call"
    return base
