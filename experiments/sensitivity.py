"""Local, paired sensitivity of the rules policy to cash depth and table rake."""

import argparse
import json
import statistics
import time
from pathlib import Path

from strategy.match import bootstrap95, opponent, strategy_fingerprint
from strategy.policy import decide
from table.engine import Game


BB = 100
CAP_BB = 3


def play(seats, depth_bb, fee_bps, deal, hero, trials):
    game = Game(seats, deal, small_blind=BB//2, big_blind=BB, buy_in_bb=depth_bb,
                rake_bps=fee_bps, rake_cap_bb=CAP_BB)
    decisions = comparisons = changed = 0
    examples = []
    while not game.done:
        view = game.view(observer=game.actor)
        if game.actor == hero:
            choice = decide(view, policy="rules", trials=trials)["chosen"]
            decisions += 1
            if fee_bps == 0:
                # Counterfactual on the identical board, price, legal menu and stacks:
                # adjust only the published rake schedule and re-evaluate the hand.
                alternate = decide(dict(view, rake_bps=500), policy="rules", trials=trials)["chosen"]
                comparisons += 1
                if alternate != choice:
                    changed += 1
                    if not examples:
                        examples.append({"deal": deal, "hero": hero, "step": view["seq"],
                                         "street": view["street"], "pot": view["pot"],
                                         "without_rake": choice, "with_rake": alternate})
        else:
            choice = opponent(view, deal)
        game.act(choice)
    end = game.view(observer=hero)
    changes = [p["stack"] - p["start_stack"] for p in end["seats"]]
    assert sum(changes) == -end["rake"]
    return changes[hero], end["rake"], decisions, comparisons, changed, examples


def interval(values):
    ci = bootstrap95(values)
    return [round(x, 3) for x in ci] if ci else None


def run(blocks=64, trials=72, seed=230_000):
    if min(blocks, trials) < 1 or seed < 0:
        raise ValueError("blocks and trials must be positive and seeds nonnegative")
    report = {"policy": "local-rules-v2", "opponents": "strategy.match.opponent",
              "purpose": "Exploratory sensitivity against the simulator's fixed opponents",
              "strategy_sha256": strategy_fingerprint(), "jev_calls": 0, "known_cost_usd": 0,
              "seed_start": seed, "seed_blocks_per_cell": blocks, "trials": trials,
              "small_blind_chips": BB//2, "big_blind_chips": BB, "rake_cap_bb": CAP_BB,
              "ci": "Pointwise 95% percentile bootstrap resampling complete deal blocks",
              "scenarios": [], "paired_rake_effects": []}
    started = time.monotonic()
    decisions_total = comparisons_total = hands_total = 0
    for n in (2, 4, 6):
        for depth in (40, 100, 200):
            paired = []
            for fee in (0, 500):
                hero_results, rake_results = [], []
                movement_examples = []
                decisions = comparisons = changed = 0
                for deal in range(seed, seed + blocks):
                    chips = rake = 0
                    for hero in range(n):
                        net, drop, calls, checks, swaps, examples = play(n, depth, fee, deal, hero, trials)
                        chips += net
                        rake += drop
                        decisions += calls
                        comparisons += checks
                        changed += swaps
                        if len(movement_examples) < 3:
                            movement_examples.extend(examples)
                    hero_results.append(chips * 100 / (BB * n))
                    rake_results.append(rake * 100 / (BB * n))
                paired.append(hero_results)
                hands = n * blocks
                hands_total += hands
                decisions_total += decisions
                comparisons_total += comparisons
                mean_rake = statistics.mean(rake_results)
                report["scenarios"].append({
                    "players": n, "depth_bb": depth, "rake_bps": fee, "hands": hands,
                    "hero_net_bb100": round(statistics.mean(hero_results), 3),
                    "hero_net_95pct_ci_bb100": interval(hero_results),
                    "table_rake_bb100": round(mean_rake, 3), "table_rake_bb_per_hand": round(mean_rake / 100, 5),
                    "baseline_decisions": decisions, "same_state_rake_comparisons": comparisons,
                    "same_state_actions_changed": changed, "changed_action_examples": movement_examples,
                })
            deltas = [paid - free for paid, free in zip(paired[1], paired[0])]
            report["paired_rake_effects"].append({
                "players": n, "depth_bb": depth, "rake_bps_change": [0, 500],
                "delta_hero_net_bb100": round(statistics.mean(deltas), 3),
                "paired_95pct_ci_bb100": interval(deltas),
            })
    elapsed = time.monotonic() - started
    report.update(hands=hands_total, baseline_decisions=decisions_total,
                  extra_counterfactual_decisions=comparisons_total, elapsed_seconds=round(elapsed, 2),
                  hands_per_second=round(hands_total / elapsed, 2))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blocks", type=int, default=64)
    parser.add_argument("--trials", type=int, default=72)
    parser.add_argument("--seed", type=int, default=230_000)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run(args.blocks, args.trials, args.seed)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{result['hands']} hands, {result['baseline_decisions']} baseline decisions in "
          f"{result['elapsed_seconds']} s; Jev calls: 0.")
