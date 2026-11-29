"""Durable decisions and cumulative budget reservations for a single match runner."""

import fcntl
import json
import math
import sqlite3
from contextlib import ExitStack, closing
from decimal import Decimal
from pathlib import Path

from .policy import USD_PER_MILLION_INPUT


# TypeSafe's standard request context limit. Long-context headers are never sent.
# This is a billing bound independent of unknown tokenizer overhead, not an estimate.
MAX_INPUT = 65536
RATE = Decimal(str(USD_PER_MILLION_INPUT)) / Decimal(1_000_000)
RETRYABLE = {"timeout", "network_error", "http_408", "http_429", "pending"}


def usd(tokens):
    return float(Decimal(tokens) * RATE)


class MatchPaused(Exception):
    pass


class Ledger:
    def __init__(self, path, config, max_calls, max_usd, retry_transient):
        self.resources = ExitStack()
        if not math.isfinite(max_usd) or max_usd <= 0:
            raise ValueError("max_usd must be positive and finite")
        self.max_tokens = int(Decimal(str(max_usd)) / RATE)
        self.max_calls = max_calls
        self.retry_transient = retry_transient
        try:
            if path is not None:
                path = Path(path)
                path.parent.mkdir(exist_ok=True, parents=True)
                lock = self.resources.enter_context(open(str(path) + ".lock", "a+b"))
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as error:
                    raise ValueError("Checkpoint already has an active runner") from error
            self.db = self.resources.enter_context(closing(sqlite3.connect(path or ":memory:")))
            self.db.row_factory = sqlite3.Row
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), config TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS decision (
                    n INTEGER, deal INTEGER, hero INTEGER, seq INTEGER, attempt INTEGER,
                    status TEXT NOT NULL, chosen TEXT, inputs INTEGER, outputs INTEGER, latency REAL,
                    street TEXT, pot INTEGER, equity REAL, pot_odds REAL,
                    PRIMARY KEY(n,deal,hero,seq,attempt));
                CREATE TABLE IF NOT EXISTS block (
                    n INTEGER, deal INTEGER, rules_net INTEGER, jev_net INTEGER, base_calls INTEGER,
                    rules_rake INTEGER, jev_rake INTEGER,
                    PRIMARY KEY(n,deal));
            """)
            encoded = json.dumps(config, sort_keys=True)
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO settings VALUES(1, ?)", (encoded,))
                if self.db.execute("SELECT config FROM settings").fetchone()[0] != encoded:
                    raise ValueError("Checkpoint strategy, deals, or game configuration changed")
            self.calls, self.reserved = self.db.execute(
                "SELECT count(*), coalesce(sum(coalesce(inputs,?)),0) FROM decision", (MAX_INPUT,)
            ).fetchone()
        except BaseException:
            self.resources.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.resources.close()

    def decide(self, turn, view, send):
        prev = self.db.execute("""
            SELECT * FROM decision WHERE n=? AND deal=? AND hero=? AND seq=?
            ORDER BY attempt DESC LIMIT 1""", turn).fetchone()
        if prev and prev["status"] == "ok":
            return prev["chosen"]
        attempt = prev["attempt"] + 1 if prev else 1
        if prev:
            status = prev["status"]
            if (not self.retry_transient or attempt > 3 or
                    (status not in RETRYABLE and not status.startswith("http_5"))):
                raise MatchPaused("provider_fallback")
        if self.calls >= self.max_calls:
            raise MatchPaused("call_budget_exhausted")
        if self.reserved + MAX_INPUT > self.max_tokens:
            raise MatchPaused("usd_budget_exhausted")
        with self.db:
            self.db.execute("""INSERT INTO decision(n,deal,hero,seq,attempt,status,street,pot)
                VALUES(?,?,?,?,?,'pending',?,?)""", (*turn, attempt, view["street"], view["pot"]))
        self.calls += 1
        self.reserved += MAX_INPUT
        # A process interruption after this point keeps the full worst-case reservation.
        result = send()
        status = result["fallback"] or "ok"
        inputs = result["input_tokens"] if result["usage_known"] else None
        outputs = result["output_tokens"] if result["usage_known"] else None
        if inputs is not None and inputs > MAX_INPUT:
            status = "provider_context_bound_exceeded"
        with self.db:
            self.db.execute("""UPDATE decision SET status=?, chosen=?, inputs=?, outputs=?, latency=?, equity=?, pot_odds=?
                WHERE n=? AND deal=? AND hero=? AND seq=? AND attempt=?""",
                (status, result["chosen"] if status == "ok" else None, inputs, outputs,
                 result["latency_ms"], result.get("equity"), result.get("pot_odds"), *turn, attempt))
        if inputs is not None:
            self.reserved += inputs - MAX_INPUT
        if status != "ok":
            raise MatchPaused("provider_fallback")
        return result["chosen"]

    def blocks(self, n, first, count):
        return self.db.execute("SELECT * FROM block WHERE n=? AND deal>=? AND deal<? ORDER BY deal",
                               (n, first, first + count)).fetchall()

    def complete(self, n, deal, rules_net, jev_net, base_calls, rules_rake, jev_rake):
        with self.db:
            self.db.execute("INSERT INTO block VALUES(?,?,?,?,?,?,?)",
                            (n, deal, rules_net, jev_net, base_calls, rules_rake, jev_rake))

    def attempts(self, n, first, count):
        return self.db.execute("SELECT * FROM decision WHERE n=? AND deal>=? AND deal<?",
                               (n, first, first + count)).fetchall()
