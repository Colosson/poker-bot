"""Vigía del bot: registra anomalías del estado en vivo en runs/watch.log.

Cada 30s consulta el panel y anota transiciones (arranque/pausa), errores del
log del lanzador, cambios de posición entre manos y saltos del contador de
manos. Solo escribe cuando hay algo nuevo.
"""

import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, ".")
ROOT = Path(__file__).resolve().parents[1]
WATCH = ROOT / "runs" / "watch.log"


def fetch():
    with urllib.request.urlopen("http://127.0.0.1:8765/api/state", timeout=10) as response:
        return json.load(response)


def main():
    last_running = None
    last_hand = None
    last_pos = None
    last_log_tail = ""
    seen_errors = set()
    while True:
        try:
            state = fetch()
        except Exception as error:
            with open(WATCH, "a") as log:
                log.write(f"{time.strftime('%H:%M:%S')} PANEL_INACCESIBLE {error}\n")
            time.sleep(30)
            continue
        running = state.get("running")
        live = state.get("live") or {}
        hand = live.get("hand_no")
        turn = live.get("last_turn") or {}
        position = turn.get("position")
        entries = []
        if running != last_running and last_running is not None:
            entries.append(f"BOT {'ARRANCÓ' if running else 'PAUSADO'}")
        last_running = running
        if running and hand != last_hand:
            if last_hand is not None and hand < last_hand:
                entries.append(f"mano retrocedió: {last_hand} -> {hand}")
            if position and position != last_pos:
                entries.append(f"mano {hand}: posición {last_pos} -> {position}")
            last_hand, last_pos = hand, position or last_pos
        if not running:
            log_tail = state.get("log") or ""
            if log_tail and log_tail != last_log_tail:
                last_log_tail = log_tail
                for line in log_tail.splitlines()[-6:]:
                    key = line.strip()[:80]
                    if ("Error" in line or "Traceback" in line) and key not in seen_errors:
                        seen_errors.add(key)
                        entries.append(f"ERROR_LANZADOR: {line.strip()[:120]}")
        if entries:
            with open(WATCH, "a") as log:
                for entry in entries:
                    log.write(f"{time.strftime('%H:%M:%S')} {entry}\n")
        time.sleep(30)


if __name__ == "__main__":
    main()
