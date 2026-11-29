"""Complete simulated matches with duplicate deals and paired, seed-level uncertainty."""

import hashlib
import math
import os
import random
import statistics
from collections import Counter
from pathlib import Path

from table.engine import BIG_BLIND, Game
from .match_checkpoint import Ledger, MatchPaused, usd
from .policy import MODEL, decide


HOLDOUT_START = 1_000_000


def actor_view(game):
    return game.view(observer=game.actor)


def opponent(view, deal_seed):
    # Use the same seeded opponent in both halves of a duplicate deal.
    rng = random.Random(f"{deal_seed}:{view['street']}:{view['seq']}:{view['actor']}")
    moves = view["legal"]
    raises = [a for a in moves if a["id"].startswith("raise_to_")]
    r = rng.random()
    if r < 0.12 and raises:
        return min(raises, key=lambda a: a["amount"])["id"]
    available = {a["id"] for a in moves}
    if "check" in available:
        return "check"
    if r > 0.82 and "fold" in available:
        return "fold"
    return "call" if "call" in available else moves[0]["id"]


def bootstrap95(blocks, confidence=.95):
    """Percentile bootstrap, resampling complete independent deal blocks."""
    if len(blocks) < 2:
        return None
    rng = random.Random(519)
    means = sorted(sum(rng.choices(blocks, k=len(blocks))) / len(blocks) for _ in range(1000))
    tail = round((1 - confidence) * len(means) / 2)
    return [means[max(0, tail - 1)], means[min(len(means)-1, len(means)-tail-1)]]


PROFILES = {
    "legacy": {},
    "study": dict(small_blind=50, big_blind=100, buy_in_bb=100, rake_bps=500, rake_cap_bb=3),
}


def strategy_fingerprint():
    root = Path(__file__).resolve().parents[1]
    paths = [root / "table" / "engine.py", root / "strategy" / "match.py"]
    for path in sorted((root / "strategy").rglob("*")):
        if (path.suffix in (".py", ".csv", ".json") and not path.name.startswith("test_")
                and not path.stem.startswith(("benchmark", "estimate", "match"))):
            paths.append(path)
    digest = hashlib.sha256()
    for path in paths:
        digest.update(str(path.relative_to(root)).encode() + b"\x00" + path.read_bytes())
    return digest.hexdigest()


def _play(seats, seed, hero, choose, profile="legacy"):
    game = Game(seats, seed, **PROFILES[profile])
    initial = game.view(observer=hero)["seats"][hero]["start_stack"]
    while not game.done:
        view = actor_view(game)
        choice = choose(view) if game.actor == hero else opponent(view, seed)
        game.act(choice)
    end = game.view(observer=hero)
    return end["seats"][hero]["stack"] - initial, end["rake"]


def run_match(seeds=1000, seats=None, seed=0, live_jev=False, max_calls=24,
              trials=72, min_confidence=0.0, state_format="compact", *, profile="legacy",
              max_usd=.05, checkpoint=None, retry_transient=False, timeout=15):
    if seeds < 1 or seed < 0 or (seats is not None and not 2 <= seats <= 6):
        raise ValueError("Require positive seeds, a nonnegative seed offset, and 2 to 6 seats")
    if max_calls < 1 or trials < 1 or state_format not in ("compact", "expanded"):
        raise ValueError("Invalid call budget, trial count or state format")
    if (not 0 <= min_confidence <= 1 or not math.isfinite(timeout) or timeout <= 0
            or profile not in PROFILES):
        raise ValueError("Invalid confidence, timeout or table profile")
    if live_jev and not os.getenv("TYPESAFE_API_KEY"):
        raise ValueError("Live Jev requires TYPESAFE_API_KEY")
    occupancies = [seats] if seats is not None else range(2, 7)
    start = HOLDOUT_START + seed
    blind = PROFILES[profile].get("big_blind", BIG_BLIND)
    config = {"model": MODEL, "strategy_sha256": strategy_fingerprint(),
              "formula_version": 2, "live_jev": live_jev, "holdout_seed_start": start,
              "trials": trials, "min_confidence": min_confidence, "state_format": state_format,
              "profile": profile, "table_settings": PROFILES[profile]}
    report = {"mode": "match", **config, "requested_seeds_per_occupancy": seeds,
              "max_calls": max_calls, "max_usd": max_usd, "occupancies": {}}
    stopped = None
    with Ledger(checkpoint, config, max_calls, max_usd, retry_transient) as ledger:
        for n in occupancies:
            complete_deals = {b["deal"] for b in ledger.blocks(n, start, seeds)}
            try:
                for deal in range(start, start + seeds):
                    if stopped or deal in complete_deals:
                        continue
                    base_calls = 0

                    def baseline(view):
                        nonlocal base_calls
                        base_calls += 1
                        return decide(view, trials=trials)["chosen"]

                    def challenger(view):
                        slot = (n, deal, view["actor"], view["seq"])
                        return ledger.decide(slot, view, lambda: decide(
                            view, "jev", trials=trials, state_format=state_format,
                            min_confidence=min_confidence, cache_equity=False, timeout=timeout))

                    rules = [_play(n, deal, hero, baseline, profile) for hero in range(n)]
                    jev_net = jev_rake = None
                    if live_jev:
                        jev = [_play(n, deal, hero, challenger, profile) for hero in range(n)]
                        jev_net, jev_rake = map(sum, zip(*jev))
                    rules_net, rules_rake = map(sum, zip(*rules))
                    ledger.complete(n, deal, rules_net, jev_net, base_calls, rules_rake, jev_rake)
            except MatchPaused as exc:
                stopped = str(exc)
            blocks = ledger.blocks(n, start, seeds)
            attempts = ledger.attempts(n, start, seeds)
            complete = len(blocks) == seeds
            failures = Counter(a["status"] for a in attempts if a["status"] != "ok")
            latencies = sorted(a["latency"] for a in attempts if a["latency"] is not None)
            inputs = sum(a["inputs"] or 0 for a in attempts)
            result = {
                "completed_deal_blocks": len(blocks), "completed_hands_per_policy": len(blocks)*n,
                "status": ("complete" if live_jev else "baseline_only") if complete else stopped,
                "rules_bb100": None, "jev_bb100": None, "paired_delta_bb100": None,
                "paired_95pct_ci_bb100": None, "simultaneous_99pct_ci_bb100": None,
                "evidence": "inconclusive", "recommendation": None,
                "rules_table_rake_bb100": None, "jev_table_rake_bb100": None, "deal_results": [],
                "decision_examples": [
                    {key: a[key] for key in ("deal", "hero", "seq", "street", "pot", "chosen",
                                              "inputs", "latency", "equity", "pot_odds")}
                    for a in sorted((a for a in attempts if a["status"] == "ok"),
                                    key=lambda a: (a["deal"], a["hero"], a["seq"]))[:3]],
                "jev_calls": len(attempts), "fallbacks": dict(failures),
                "inputs": inputs, "outputs": sum(a["outputs"] or 0 for a in attempts),
                "known_cost_usd": usd(inputs), "unknown_usage": sum(a["inputs"] is None for a in attempts),
                "baseline_decisions": sum(b["base_calls"] for b in blocks),
                "jev_latency_p95_ms": (latencies[math.ceil(.95 * len(latencies))-1] if latencies else None),
            }
            if complete:
                scale = 100 / (blind * n)
                result["rules_bb100"] = statistics.mean(b["rules_net"] * scale for b in blocks)
                result["rules_table_rake_bb100"] = statistics.mean(b["rules_rake"] * scale for b in blocks)
                if live_jev:
                    deltas = [(b["jev_net"] - b["rules_net"]) * scale for b in blocks]
                    adjusted = bootstrap95(deltas, confidence=.99)
                    result.update(jev_bb100=statistics.mean(b["jev_net"] * scale for b in blocks),
                                  jev_table_rake_bb100=statistics.mean(b["jev_rake"] * scale for b in blocks),
                                  deal_results=[{"seed": b["deal"], "rules_bb100": b["rules_net"] * scale,
                                                 "jev_bb100": b["jev_net"] * scale, "delta_bb100": d}
                                                for b, d in zip(blocks, deltas)],
                                  paired_delta_bb100=statistics.mean(deltas),
                                  paired_95pct_ci_bb100=bootstrap95(deltas),
                                  simultaneous_99pct_ci_bb100=adjusted)
                    if seeds >= 1000 and adjusted is not None:
                        if adjusted[0] > 0:
                            result.update(evidence="jev_advantage", recommendation="jev")
                        elif adjusted[1] < 0:
                            result.update(evidence="rules_advantage", recommendation="rules")
            report["occupancies"][n] = result
        report.update(calls_attempted=ledger.calls, committed_upper_usd=usd(ledger.reserved))
    return report
