"""Estimate full-match budgets locally using the actual request builder and rules trajectories."""

import math
import statistics

from .match import PROFILES, _play, strategy_fingerprint
from .match_checkpoint import MAX_INPUT, usd
from .policy import _encode, _facts, _request_body, _rule_choice


# Actual usage from runs/jev-comparison.json and four measured compact calls
# in the pilot journal. Per-format output is free. This proxy is not billing evidence.
REFERENCE = {
    "compact": {"input_tokens": 2658 + 572 + 572 + 612 + 638,
                "request_bytes": 3393 + 730 + 730 + 785 + 813},
    "expanded": {"input_tokens": 3050, "request_bytes": 4165},
}
LATENCY_SECONDS = (7.486030, .902964, 1.074021, .522781)
CALIBRATION_START = 73000


def estimate(calibration_seeds=50, seats=None, trials=72, profile="study", state_format="compact"):
    if not 1 <= calibration_seeds <= 5000 or trials < 1 or profile not in PROFILES:
        raise ValueError("Use 1 to 5000 calibration seeds, positive trials, and a valid profile")
    if seats is not None and not 2 <= seats <= 6:
        raise ValueError("Invalid occupancy")
    reference = REFERENCE[state_format]
    ratio = reference["input_tokens"] / reference["request_bytes"]
    sizes = (20, 50, 100, 250, 1000)
    report = {"mode": "estimate", "profile": profile, "state_format": state_format,
              "table_settings": PROFILES[profile], "strategy_sha256": strategy_fingerprint(),
              "calibration_start": CALIBRATION_START, "calibration_seeds": calibration_seeds,
              "reference": reference, "reference_mean_latency_seconds": statistics.mean(LATENCY_SECONDS),
              "per_request_reserve_usd": usd(MAX_INPUT), "occupancies": {}, "combined": {}}
    combined = {n: [0, 0, 0] for n in sizes}
    for occupancy in ([seats] if seats is not None else range(2, 7)):
        turns, lengths = [], []
        for deal_seed in range(CALIBRATION_START, CALIBRATION_START + calibration_seeds):
            before = len(lengths)

            def count(view):
                facts = _facts(view, trials)
                lengths.append(len(_encode(_request_body(facts, view["legal"], state_format))))
                return _rule_choice(facts, view["legal"])

            for hero in range(occupancy):
                _play(occupancy, deal_seed, hero, count, profile)
            turns.append(len(lengths) - before)
        report["occupancies"][occupancy] = {
            "sample_hands": calibration_seeds * occupancy, "observed_decisions": len(lengths),
            "mean_request_bytes": round(statistics.mean(lengths), 2),
            "estimated_mean_input_tokens": round(statistics.mean(lengths) * ratio, 1), "tiers": {},
        }
        for seeds in sizes:
            # Report exact prefix counts if they were measured, otherwise project.
            count = round(sum(turns[:seeds]) * seeds / min(calibration_seeds, seeds))
            measured_turns = sum(turns[:seeds])
            total_bytes = sum(lengths[:measured_turns]) * seeds / min(seeds, calibration_seeds)
            tokens = math.ceil(total_bytes * ratio)
            hands = seeds * occupancy
            report["occupancies"][occupancy]["tiers"][seeds] = _tier(hands, count, tokens)
            group = combined[seeds]
            group[0] += hands
            group[1] += count
            group[2] += tokens
    for seeds, (hands, count, tokens) in combined.items():
        report["combined"][seeds] = _tier(hands, count, tokens)
    return report


def _tier(hands, calls, estimated_tokens):
    return {
        "hands_per_policy": hands, "calls": calls, "estimated_input_tokens": estimated_tokens,
        "estimated_usd": round(usd(estimated_tokens), 6),
        "sequential_hours_at_measured_mean": round(calls * statistics.mean(LATENCY_SECONDS) / 3600, 3),
        "sequential_hours_at_1_to_5_4_s": [round(calls / 3600, 3), round(calls * 5.4 / 3600, 3)],
    }
