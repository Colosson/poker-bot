"""Run five independent duplicate-deal matches with one combined, durable spending cap."""

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

from credentials import enable_jev
from strategy.match import run_match


WEIGHTS = (16, 18, 21, 22, 23)


def run(directory, seeds, offset, max_usd):
    if not max_usd.is_finite() or max_usd <= 0 or seeds < 1 or offset < 0:
        raise ValueError("Comprueba el tope, las semillas y el desplazamiento.")
    directory.mkdir(parents=True, exist_ok=True)
    enable_jev()

    def match(n):
        limit = (max_usd * WEIGHTS[n - 2] / 100).quantize(Decimal(".00000001"), rounding=ROUND_DOWN)
        path = directory / f"mesa-{n}.json"
        for attempt in range(3):
            if attempt:
                time.sleep(3 * attempt)
            result = run_match(seeds=seeds, seats=n, seed=offset, live_jev=True,
                               profile="study", checkpoint=directory / f"mesa-{n}.sqlite3",
                               max_usd=float(limit), max_calls=seeds * (10 + n * 4),
                               retry_transient=True, timeout=15)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
            m = result["occupancies"][n]
            print(f"Mesa {n}: {m['completed_deal_blocks']}/{seeds}, {m['status']}, "
                  f"{m['jev_calls']} intentos, USD {m['known_cost_usd']:.6f}", flush=True)
            if m["status"] != "provider_fallback":
                break
        return m["status"] == "complete"

    with ThreadPoolExecutor(max_workers=5) as pool:
        return all(list(pool.map(match, range(2, 7))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-jev", required=True, action="store_true", help="Activa llamadas de pago")
    parser.add_argument("--max-usd", required=True, type=Decimal, help="Tope acumulado de las cinco mesas")
    parser.add_argument("--seeds", required=True, type=int)
    parser.add_argument("--seed-offset", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    a = parser.parse_args()
    raise SystemExit(0 if run(a.output, a.seeds, a.seed_offset, a.max_usd) else 2)
