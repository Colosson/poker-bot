"""Paired single-decision rollouts in the local table. Run with python -m strategy.benchmark."""

import argparse
import copy
import json
import math
import os
import random
import statistics
from collections import Counter

from table.engine import BIG_BLIND, Game
from .match import HOLDOUT_START, actor_view, bootstrap95, opponent, run_match
from .policy import MODEL, _encode, _facts, _request_body, decide


def _spot(seats, deal_seed, hero, trials):
    game = Game(seats, deal_seed)
    initial = game.view()["seats"][hero]
    start = initial["stack"] + initial["committed"]
    # Vary the target hero turn while preserving an actual reachable position.
    target = random.Random(f"spot:{deal_seed}").randrange(4)
    last = None
    while not game.view()["done"]:
        view = actor_view(game)
        if view["actor"] == hero:
            last = copy.deepcopy(game)
            if not target:
                break
            target -= 1
            action = decide(view, trials=trials)["chosen"]
        else:
            action = opponent(view, deal_seed)
        game.act(action)
    return last, start


def _rollout(game, first, deal_seed, hero, start, trials):
    game = copy.deepcopy(game)
    game.act(first)
    while not game.view()["done"]:
        view = actor_view(game)
        if view["actor"] == hero:
            action = decide(view, trials=trials)["chosen"]
        else:
            action = opponent(view, deal_seed)
        game.act(action)
    return game.view()["seats"][hero]["stack"] - start


def _summary(rows):
    if not rows:
        return {"decisions": 0}
    times = sorted(r["latency_ms"] for r in rows)
    known = [r for r in rows if r["usage_known"]]
    called = [r for r in rows if r["fallback"] is None]
    complete = len(called) == len(rows)
    deltas = [r["paired_delta"] / BIG_BLIND for r in rows] if complete else []
    return {
        "decisions": len(rows), "provider_or_rules_decisions": len(called),
        "fallbacks": dict(Counter(r["fallback"] for r in rows if r["fallback"])),
        "unmetered_decisions": len(rows) - len(known),
        "known_input_tokens": sum(r["input_tokens"] for r in known),
        "known_output_tokens": sum(r["output_tokens"] for r in known),
        "known_cost_usd": round(sum(r["cost_usd"] for r in known), 8),
        "latency_p95_ms": times[math.ceil(.95 * len(times)) - 1],
        "mean_paired_chip_delta_vs_rules": (statistics.mean(r["paired_delta"] for r in rows)
                                           if complete else None),
        "mean_paired_bb_delta_per_spot": statistics.mean(deltas) if complete else None,
        "bootstrap_95pct_bb_delta_per_spot": bootstrap95(deltas),
        "action_agreement_with_rules": sum(r["agrees"] for r in called) / len(rows) if complete else None,
    }


def run(hands=12, seed=42, seats=2, live_jev=False, max_calls=24, trials=72,
        min_confidence=0.0):
    if hands < 1 or not 2 <= seats <= 6 or trials < 1:
        raise ValueError("Require positive hands and trials, and 2 to 6 seats")
    if seed >= HOLDOUT_START or seed + hands > HOLDOUT_START:
        raise ValueError("Diagnostic seeds must stay below the match holdout (1,000,000)")
    if not 0 <= min_confidence <= 1:
        raise ValueError("Invalid minimum confidence")
    if live_jev and not os.getenv("TYPESAFE_API_KEY"):
        raise ValueError("Live Jev requires TYPESAFE_API_KEY")
    if live_jev and max_calls < hands * 2:
        raise ValueError("--max-calls must cover both formats for every requested hand")
    rows = {"rules": [], "compact": [], "expanded": []}
    samples = []
    sizes = Counter()
    for index in range(hands):
        deal_seed = seed + index
        hero = index % seats
        game, start = _spot(seats, deal_seed, hero, trials)
        if game is None:
            continue  # A walk can finish before the chosen hero acts.
        view = actor_view(game)
        facts = _facts(view, trials)
        choices = {"rules": decide(view, trials=trials, cache_equity=False)}
        formats = ("compact", "expanded") if index % 2 == 0 else ("expanded", "compact")
        for fmt in formats:
            sizes[fmt] += len(_encode(_request_body(facts, view["legal"], fmt)))
            if live_jev:
                choices[fmt] = decide(view, "jev", state_format=fmt, trials=trials,
                                      min_confidence=min_confidence, cache_equity=False)
        net = {
            choice: _rollout(game, choice, deal_seed, hero, start, trials)
            for choice in dict.fromkeys(x["chosen"] for x in choices.values())
        }
        baseline = choices["rules"]["chosen"]
        for variant, result in choices.items():
            choice = result["chosen"]
            rows[variant].append({
                **result, "agrees": choice == baseline,
                "paired_delta": net[choice] - net[baseline],
            })
        samples.append({
            "seed": deal_seed, "hero": hero, "seq": view["seq"], "street": view["street"],
            "chosen": {label: result["chosen"] for label, result in choices.items()},
            "net_chips_by_action": net,
        })
    return {
        "seed": seed, "seats": seats, "deals": hands, "paired_spots": len(samples),
        "equity_trials": trials, "model": MODEL, "live_jev": live_jev,
        "min_confidence": min_confidence, "request_bytes_by_format": dict(sizes),
        "policies": {label: _summary(values) for label, values in rows.items()},
        "quality_metric": "One decision changed per deal, same continuation policy, net chip delta.",
        "samples": samples,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hands", type=int, default=12, help="Deals in the single-decision diagnostic")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--match", action="store_true", help="Run full hands, rotating the hero across all seats")
    mode.add_argument("--estimate", action="store_true", help="Project full-match cost and duration locally")
    parser.add_argument("--calibration-seeds", type=int, default=50)
    parser.add_argument("--profile", choices=("legacy", "study"), help="Study: blinds 50/100, 100 BB, 5%% rake capped at 3 BB")
    parser.add_argument("--checkpoint", help="Match SQLite checkpoint for safe, cumulative-budget resumption")
    parser.add_argument("--max-usd", type=float, default=.05, help="Cumulative USD ceiling for a match")
    parser.add_argument("--retry-transient", action="store_true", help="Retry an interrupted or transiently failed turn on resume")
    parser.add_argument("--timeout", type=float, default=15.0, help="Socket timeout in seconds for each match request")
    parser.add_argument("--seeds", type=int, default=1000, help="Reserved duplicate deals per occupancy in match mode")
    parser.add_argument("--seed", type=int, help="Diagnostic starting seed or offset into the match holdout")
    parser.add_argument("--seats", type=int, choices=range(2, 7), help="Default: all occupancies in match, two otherwise")
    parser.add_argument("--state-format", default="compact", choices=("compact", "expanded"),
                        help="Jev encoding for the full-match comparison")
    parser.add_argument("--trials", type=int, default=72)
    parser.add_argument("--live-jev", action="store_true", help="Send billable TypeSafe requests")
    parser.add_argument("--max-calls", type=int, default=24)
    parser.add_argument("--min-confidence", type=float, default=0)
    args = parser.parse_args()
    try:
        if args.estimate and args.live_jev:
            parser.error("--estimate is offline; remove --live-jev")
        if args.live_jev:
            from credentials import enable_jev
            enable_jev()
        shared = dict(live_jev=args.live_jev, max_calls=args.max_calls, trials=args.trials,
                      min_confidence=args.min_confidence)
        if args.estimate:
            from .estimate_match import estimate
            report = estimate(args.calibration_seeds, args.seats, args.trials, args.profile or "study", args.state_format)
        elif args.match:
            report = run_match(args.seeds, args.seats, args.seed or 0,
                               state_format=args.state_format, max_usd=args.max_usd,
                               checkpoint=args.checkpoint, profile=args.profile or "legacy",
                               retry_transient=args.retry_transient, timeout=args.timeout, **shared)
        else:
            report = run(args.hands, 42 if args.seed is None else args.seed, args.seats or 2, **shared)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
