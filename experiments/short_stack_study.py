"""Duplicate-deal evaluation of a local cash policy at 10, 20 and 30 BB."""

import argparse
import hashlib
import json
import math
import os
import random
import statistics
import time
from collections import Counter
from pathlib import Path

from experiments.cash_opponents import choose_opponent
from strategy.match import bootstrap95, strategy_fingerprint
from strategy.policy import decide
from table.engine import Game


SEATS = 6
BB = 100
DEPTHS = (10, 20, 30)
POSITIONS = ("BTN", "SB", "BB", "UTG", "HJ", "CO")
STYLES_CLOCKWISE_FROM_HERO = (None, "tight_aggressive", "loose_passive", "loose_aggressive",
                              "tight_aggressive", "loose_passive")
SITUATIONS = ("unopened", "limped", "facing_open", "facing_reraise", "postflop_free", "postflop_facing")
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "runs" / "estudio-short-stack-20261128" / "evaluacion.json"


def _source_hashes():
    modules = sorted(p for p in (ROOT / "cash_strategy").rglob("*") if
                     p.suffix in (".py", ".json", ".csv") and not p.name.startswith("test_")
                     and p.name != "studied_jev.py")
    paths = [Path(__file__), ROOT / "experiments" / "cash_opponents.py", *modules]
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def _deal_stream(seed, blocks):
    # Independent domain-separated streams prevent passing the deck seed as a policy parameter.
    deck = random.Random(f"short-stack-holdout/deck/{seed}")
    opponent = random.Random(f"short-stack-holdout/opponents/{seed}")
    mixed = random.Random(f"short-stack-holdout/mixed-actions/{seed}")
    return [(deck.getrandbits(63), opponent.getrandbits(63), mixed.getrandbits(63)) for _ in range(blocks)]


def _spot(street, raises, limped, cost):
    if street != "preflop":
        return "postflop_facing" if cost else "postflop_free"
    if raises >= 2:
        return "facing_reraise"
    if raises:
        return "facing_open"
    return "limped" if limped else "unopened"


def _empty_counts():
    return {"overall": Counter(),
            "positions": {p: Counter() for p in POSITIONS},
            "situations": {s: Counter() for s in SITUATIONS},
            "price_setter": {s: Counter() for s in STYLES_CLOCKWISE_FROM_HERO[1:]}}


def _observe_turn(view, action):
    opts = {move["id"]: move for move in view["legal"]}
    if action not in opts:
        raise ValueError(f"Illegal study action {action!r}")
    raised = action.startswith("raise_to_")
    can_raise = any(move.startswith("raise_to_") for move in opts)
    actor = view["seats"][view["actor"]]
    paid = opts[action]["amount"] - (actor["bet"] if raised else 0)
    jam = paid > 0 and paid == actor["stack"]
    street = "preflop" if view["street"] == "preflop" else "postflop"
    return Counter({"turns": 1, "raise_opportunities": int(can_raise), "raises": int(raised),
                    "calls": int(action == "call"), "folds": int(action == "fold"), "checks": int(action == "check"),
                    street + "_opportunities": int(can_raise), street + "_raises": int(raised),
                    "allin_raises": int(jam and raised), "allin_calls": int(jam and action == "call")})


def _play(policy, chooser, hero, depth, noise, trials, temperature, stats):
    deck, opposition, mixed = noise
    game = Game(SEATS, deck, small_blind=BB//2, big_blind=BB, buy_in_bb=depth,
                rake_bps=500, rake_cap_bb=3)
    position = POSITIONS[(hero - game.button) % SEATS]
    seat_counts = stats["positions"][position]
    hand_counts = Counter(hands=1)
    preflop_history = []
    last_raise = None
    raises, limped, vpip, pfr = 0, False, False, False
    while not game.done:
        actor = game.actor
        v = game.view(observer=actor)
        if actor == hero:
            v["preflop_history"] = list(preflop_history)
            if policy == "candidate":
                # The same turn/role uses the same independent mixing seed across stack profiles.
                mix = (mixed << 32) | (hero << 24) | v["seq"]
                action = chooser(v, seed=mix, temperature=temperature, trials=trials)["chosen"]
            else:
                action = decide(v, policy="rules", trials=trials)["chosen"]
            counters = _observe_turn(v, action)
            hand_counts.update(counters)
            spot = _spot(v["street"], raises, limped, v["to_call"])
            stats["situations"][spot].update(counters)
            if v["to_call"] and last_raise and last_raise[0] == v["street"] and last_raise[1] != hero:
                raiser_style = STYLES_CLOCKWISE_FROM_HERO[(last_raise[1] - hero) % SEATS]
                stats["price_setter"][raiser_style].update(counters)
            if v["street"] == "preflop":
                pfr |= bool(counters["raises"])
                vpip |= bool(counters["raises"]) or action == "call"
        else:
            style = STYLES_CLOCKWISE_FROM_HERO[(actor - hero) % SEATS]
            action = choose_opponent(v, opposition, style)
        if action.startswith("raise_to_"):
            last_raise = (v["street"], actor)
        if v["street"] == "preflop":
            preflop_history.append({"seat": actor, "chosen": action})
            if action.startswith("raise_to_"):
                raises += 1
            elif action == "call" and not raises:
                limped = True
        game.act(action)
    end = game.view(observer=hero)
    delta = [p["stack"] - p["start_stack"] for p in end["seats"]]
    if sum(delta) != -end["rake"]:
        raise ValueError("Cash settlement did not conserve chips and table rake")
    hand_counts.update(vpip=int(vpip), pfr=int(pfr), net_chips=delta[hero],
                       table_rake_chips=end["rake"])
    seat_counts.update(hand_counts)
    stats["overall"].update(hand_counts)
    return delta[hero]


def _percent(n, total):
    return round(100*n/total, 4) if total else None


def _rates(count, per_hand=True):
    summary = {k: count[k] for k in ("turns", "raises", "calls", "checks", "folds", "raise_opportunities", "preflop_raises",
                                      "preflop_opportunities", "postflop_raises", "postflop_opportunities",
                                      "allin_raises", "allin_calls")}
    summary.update(raise_pct=_percent(count["raises"], count["raise_opportunities"]),
                   preflop_raise_pct=_percent(count["preflop_raises"], count["preflop_opportunities"]),
                   postflop_raise_pct=_percent(count["postflop_raises"], count["postflop_opportunities"]))
    if per_hand:
        hands = count["hands"]
        summary.update(hands=hands, vpip_hands=count["vpip"], pfr_hands=count["pfr"],
                       vpip_pct=_percent(count["vpip"], hands), pfr_pct=_percent(count["pfr"], hands),
                       net_bb100=round(100*count["net_chips"]/(hands*BB), 4),
                       table_rake_bb100=round(100*count["table_rake_chips"]/(hands*BB), 4))
    return summary


def _uncertainty(deltas):
    return {"delta_bb100": round(statistics.mean(deltas), 4),
            "paired_95pct_ci_bb100": [round(x, 4) for x in bootstrap95(deltas)]}


def run(blocks=256, seed=28_112_637, temperature=.35, trials=72, *, chooser=None):
    if type(blocks) is not int or blocks < 2 or type(trials) is not int or trials < 1:
        raise ValueError("At least two independent deals and one equity trial are required")
    if type(seed) is not int or seed < 0 or not math.isfinite(temperature) or temperature < 0:
        raise ValueError("Invalid seed or temperature")
    if chooser is None:
        from cash_strategy.short_stack import decide_study
        chooser = decide_study
    source_hashes = _source_hashes()
    baseline_hash = strategy_fingerprint()
    deals = _deal_stream(seed, blocks)
    report = {
        "seed": seed, "blocks_per_depth": blocks, "big_blind": BB, "small_blind": BB//2,
        "ante": 0, "seats": SEATS, "rake_bps": 500, "rake_cap_bb": 3,
        "trials": trials, "temperature": temperature, "inference_calls": 0,
        "source_hashes": source_hashes, "control_strategy_sha256": baseline_hash,
        "clockwise_from_hero": list(STYLES_CLOCKWISE_FROM_HERO[1:]),
        "design": "Each independent deck is played at all three depths. Each policy takes all six seats with five rotating opponents. Stacks reset before every hand.",
        "rates": "VPIP and PFR count distinct dealt hands. Raise rates count bets or raises per decision where a raise was legal. Situation rows count turns reached under each policy.",
        "interval": "Pointwise 95% percentile bootstrap over complete deal blocks, 1,000 replicates. The pooled result resamples complete blocks shared across all depths.",
        "depths": [],
    }
    started = time.monotonic()
    combined = [0.0] * blocks
    scale = 100 / (SEATS * BB)
    for depth in DEPTHS:
        counts = {k: _empty_counts() for k in ("control", "candidate")}
        records, deltas = [], []
        for index, noise in enumerate(deals):
            returns = {}
            for policy, stats in counts.items():
                returns[policy] = sum(_play(policy, chooser, hero, depth, noise, trials, temperature, stats)
                                      for hero in range(SEATS))
            delta = (returns["candidate"] - returns["control"]) * scale
            deltas.append(delta)
            combined[index] += delta / len(DEPTHS)
            records.append([noise[0], returns["control"], returns["candidate"]])
        row = {"depth_bb": depth, "hands_per_policy": SEATS*blocks, **_uncertainty(deltas),
               "block_columns": ["deck_seed", "control_net_chips_six_seats", "candidate_net_chips_six_seats"],
               "blocks": records}
        for key, value in counts.items():
            row[key] = {**_rates(value["overall"]),
                        "positions": {k: _rates(v) for k, v in value["positions"].items()},
                        "situations": {k: _rates(v, per_hand=False) for k, v in value["situations"].items()},
                        "facing_bet_by_rival_style": {k: _rates(v, per_hand=False)
                                                      for k, v in value["price_setter"].items()}}
        report["depths"].append(row)
    if _source_hashes() != source_hashes or strategy_fingerprint() != baseline_hash:
        raise RuntimeError("Study inputs changed during execution. Re-run using the final sources.")
    elapsed = time.monotonic() - started
    hands = blocks * SEATS * len(DEPTHS) * 2
    report.update(pooled_equal_depths=_uncertainty(combined), hands_across_policies=hands,
                  elapsed_seconds=round(elapsed, 3), hands_per_second=round(hands / elapsed, 2))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blocks", type=int, default=256)
    parser.add_argument("--seed", type=int, default=28_112_637)
    parser.add_argument("--temperature", type=float, default=.35)
    parser.add_argument("--trials", type=int, default=72)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    result = run(args.blocks, args.seed, args.temperature, args.trials)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temp = args.output.with_suffix(f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    temp.replace(args.output)
    print(f"{result['hands_across_policies']} hands in {result['elapsed_seconds']} s.")
