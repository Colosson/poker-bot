"""Meter and replay single Jev decisions during a continuous local cash session."""

import hashlib
import json
import math
import os
from collections import Counter
from pathlib import Path

from strategy import policy
from strategy.match import strategy_fingerprint
from strategy.match_checkpoint import Ledger, MAX_INPUT, MatchPaused, usd


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def estimate_cash_jev(hands=500):
    """Scale the observed six-seat pilot to a new number of hands."""
    if type(hands) is not int or hands < 1:
        raise ValueError("hands must be a positive integer")
    # Pilot: 282 calls, 267176 input tokens and 120 completed hero hands at six seats.
    # The effective stacks and opponents in the continuous cash session are different.
    calls = 282 * hands / 120
    tokens = round(267176 * hands / 120)
    return {"hands": hands, "estimated_calls": round(calls), "estimated_input_tokens": tokens,
            "estimated_usd": usd(tokens), "estimated_api_minutes": round(calls * .459231 / 60, 2),
            "reference_hands": 120, "reference_calls": 282, "reference_input_tokens": 267176,
            "reserve_per_attempt_usd": usd(MAX_INPUT)}


class CashJev:
    """One actor, one request per uncached turn. Leaves TypeSafe credentials in the caller's environment.

    A MatchPaused exception means no new game action should be applied. Preserve the
    checkpoint across restarts, including after a timeout with unknown server-side usage.
    """

    def __init__(self, path, session_config, *, max_usd, max_calls=3000, trials=72,
                 timeout=15, retry_transient=False):
        if path is None or not session_config:
            raise ValueError("Provide a persistent checkpoint and the seeded session configuration")
        if type(max_calls) is not int or max_calls < 1 or type(trials) is not int or trials < 1:
            raise ValueError("Positive integer call and equity trial limits required")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Timeout must be finite and positive")
        self.max_usd, self.max_calls, self.trials, self.timeout = max_usd, max_calls, trials, timeout
        config = {
            "scope": "continuous_simulated_cash", "version": 1,
            "seed_and_session_sha256": _digest(session_config),
            "strategy_and_engine_sha256": strategy_fingerprint(),
            "adapter_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "ledger_sha256": hashlib.sha256(Path(__file__).resolve().parents[1].joinpath(
                "strategy", "match_checkpoint.py").read_bytes()).hexdigest(),
            "model": policy.MODEL, "trials": trials, "format": "compact", "min_confidence": 0,
        }
        self.ledger = Ledger(path, config, max_calls, max_usd, retry_transient)
        try:
            self.ledger.db.executescript("""
                CREATE TABLE IF NOT EXISTS cash_turn (
                    n INTEGER, deal INTEGER, hero INTEGER, seq INTEGER,
                    view_sha256 TEXT NOT NULL, response TEXT,
                    PRIMARY KEY(n,deal,hero,seq));
            """)
        except BaseException:
            self.ledger.resources.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return self.ledger.__exit__(*exc)

    def decide(self, view, hand_no):
        """Return the original response and a per-invocation cached flag."""
        if type(hand_no) is not int or not 1 <= hand_no <= 500:
            raise ValueError("hand_no must be the session hand number from 1 to 500")
        if view["done"] or view["hero"] != 0 or view["hero"] != view["actor"] or not view["legal"]:
            raise ValueError("Expected the active hero's public view")
        turn = (len(view["seats"]), hand_no, view["hero"], view["seq"])
        digest = _digest(view)
        db = self.ledger.db
        with db:
            db.execute("INSERT OR IGNORE INTO cash_turn VALUES(?,?,?,?,?,NULL)", (*turn, digest))
        row = db.execute("SELECT view_sha256,response FROM cash_turn WHERE n=? AND deal=? AND hero=? AND seq=?",
                         turn).fetchone()
        if row["view_sha256"] != digest:
            raise ValueError("Session replay supplied different visible information for this turn")
        cached = row["response"] is not None
        if not cached and not os.getenv("TYPESAFE_API_KEY"):
            raise MatchPaused("missing_key")

        def send():
            response = policy.decide(view, "jev", trials=self.trials, timeout=self.timeout,
                                     state_format="compact", min_confidence=0)
            if not response["fallback"]:
                # Deliberately defer COMMIT: Ledger's status update commits this response
                # and the billed usage together. A crash leaves its prior reservation.
                db.execute("UPDATE cash_turn SET response=? WHERE n=? AND deal=? AND hero=? AND seq=?",
                           (_json(response), *turn))
            return response

        chosen = self.ledger.decide(turn, view, send)
        result = json.loads(db.execute(
            "SELECT response FROM cash_turn WHERE n=? AND deal=? AND hero=? AND seq=?", turn).fetchone()[0])
        if result["chosen"] != chosen or chosen not in {a["id"] for a in view["legal"]}:
            raise ValueError("Checkpoint action or receipt mismatch")
        return {**result, "cached": cached}

    def summary(self):
        rows = self.ledger.db.execute("SELECT status,inputs,outputs,latency FROM decision").fetchall()
        tokens = sum(r["inputs"] or 0 for r in rows)
        latency = sorted(r["latency"] for r in rows if r["latency"] is not None)
        committed = usd(self.ledger.reserved)
        return {
            "model": policy.MODEL, "max_calls": self.max_calls, "max_usd": self.max_usd,
            "calls_attempted": self.ledger.calls,
            "successful_decisions": sum(r["status"] == "ok" for r in rows),
            "input_tokens": tokens, "output_tokens": sum(r["outputs"] or 0 for r in rows),
            "known_cost_usd": usd(tokens), "committed_upper_usd": committed,
            "unknown_usage": sum(r["inputs"] is None for r in rows),
            "remaining_usd": max(0, self.max_usd - committed),
            "latency_p95_ms": (latency[math.ceil(.95 * len(latency)) - 1] if latency else None),
            "failed_attempts": dict(Counter(r["status"] for r in rows if r["status"] != "ok")),
        }
