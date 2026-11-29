"""Resume a frozen A/B checkpoint, retaining the full charge for an uncertain prior attempt."""
import argparse
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

from experiments import short_stack_ab as ab
from strategy.match_checkpoint import MAX_INPUT, MatchPaused, RETRYABLE, usd


def last_attempt(path):
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT n, deal, hero, seq, attempt, status FROM decision ORDER BY rowid DESC LIMIT 1").fetchone()
        return dict(row) if row else None


def resume(folder):
    folder = Path(folder).resolve()
    path = folder/"ab.sqlite3"
    prior = json.loads((folder/"ab.json").read_text())
    blocks, calls, dollars = prior["settings"]["blocks_per_depth"], prior["max_calls"], prior["max_usd"]
    settings = ab.config(blocks)
    if ab.encoded(settings) != ab.encoded(prior["settings"]):
        raise ValueError("El código, el modelo, el reparto o los parámetros congelados han cambiado")
    from credentials import enable_jev
    enable_jev()
    if not os.getenv("TYPESAFE_API_KEY"):
        raise MatchPaused("missing_key")
    stamp = folder/"recuperacion-ab.json"
    recovery = (json.loads(stamp.read_text()) if stamp.exists() else dict(
        runner_sha256=settings["sources"]["experiments/short_stack_ab.py"],
        recovery_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        unknown_attempt_reserved_usd=usd(MAX_INPUT), retries=[]))
    total_seconds = prior.get("elapsed_total_seconds", prior["elapsed_this_invocation_seconds"])
    clock = time.monotonic()
    while True:
        row = last_attempt(path)
        retryable = row and (row["status"] in RETRYABLE or row["status"].startswith("http_5"))
        exhausted = retryable and row["attempt"] >= 3
        reason = None
        if retryable and not exhausted:
            time.sleep(2 ** row["attempt"])
            with ab.Meter(path, settings, calls, dollars) as meter:
                meter.ledger.retry_transient = True
                before = meter.ledger.calls
                try:
                    # Reconstruct this single hand. Successful past nodes replay from local receipts.
                    ab.play(row["n"], row["deal"], row["hero"], ab.HOLDOUT, meter=meter, challenger=True)
                except MatchPaused as error:
                    reason = str(error)
                else:
                    reason = "resumed"
                recovery["retries"].append({**row, "after":reason, "new_attempts":meter.ledger.calls-before,
                                            "committed_upper_usd":meter.usage()["committed_upper_usd"]})
                ab.save_json(stamp, recovery)
        result = ab.live(folder, blocks=blocks, max_calls=calls, max_usd=dollars)
        if reason in ("call_budget_exhausted", "usd_budget_exhausted"):
            result["status"] = reason
        result["elapsed_total_seconds"] = total_seconds + time.monotonic()-clock
        result["recovery"] = recovery
        ch = [group["challenger"] for group in result["by_depth"].values()]
        if result["status"] == "complete":
            remaining = result["usage"]["committed_upper_usd"]
            result["upper_usd_per_1000_hero_turns"] = 1000*remaining/sum(c["turns"] for c in ch)
            result["upper_usd_per_1000_hands"] = 1000*remaining/sum(c["hands"] for c in ch)
        ab.save_json(folder/"ab.json", result)
        if result["status"] != "provider_fallback" or exhausted:
            return result
        last = last_attempt(path)
        if not last or not (last["status"] in RETRYABLE or last["status"].startswith("http_5")):
            return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ab.OUT)
    args = parser.parse_args()
    result = resume(args.output)
    print(json.dumps({k:result[k] for k in ("status","common_blocks","usage","elapsed_total_seconds")}))
    if result["status"] != "complete":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
