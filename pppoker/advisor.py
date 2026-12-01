"""Advisory flow for a consented PPPoker table, and the calibration harness.

The advisor watches for PPPoker, captures the table, rebuilds the game state
and prints the action the tuned policy recommends; the human clicks. The only
automated click target remains the local simulator. Auto-play against a real
table requires an explicitly enabled, known club/table profile and consent of
everyone at that table.

Commands
--------
--watch              Print when PPPoker appears or disappears.
--snapshot PATH      Capture the current PPPoker window once to PATH.
--calibrate DIR      Capture N samples of the table into DIR plus a manifest.
"""

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .scout import PPPokerScout, detect, ScoutError


def _now():
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")


def watch(interval=1.0):
    print("Esperando a que PPPoker se abra… (Ctrl-C para salir)", flush=True)
    seen = False
    try:
        while True:
            info = detect()
            present = bool(info["windows"]) or bool(info["apps"])
            if present and not seen:
                print("PPPoker detectado:", json.dumps(info, ensure_ascii=False), flush=True)
                seen = True
            elif not present and seen:
                print("PPPoker cerrado.", flush=True)
                seen = False
            time.sleep(interval)
    except KeyboardInterrupt:
        print("Detenido.", flush=True)


def snapshot(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with PPPokerScout() as scout:
        reply = scout.capture(path)
    print(json.dumps(reply, ensure_ascii=False, indent=2), flush=True)
    print(f"Captura guardada en {path.resolve()}", flush=True)


def calibrate(directory, count=6, interval=2.0):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    manifest = []
    with PPPokerScout() as scout:
        for i in range(count):
            name = f"muestra-{i + 1:02d}-{_now()}.png"
            path = directory / name
            reply = scout.capture(path)
            entry = {"file": name, "captured_utc": datetime.now(timezone.utc).isoformat(),
                     "window": reply}
            manifest.append(entry)
            print(f"[{i + 1}/{count}] {name}", flush=True)
            if i + 1 < count:
                time.sleep(interval)
    (directory / "manifest.json").write_text(
        json.dumps({"samples": manifest}, ensure_ascii=False, indent=2))
    print(f"Manifiesto en {directory / 'manifest.json'}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--watch", action="store_true", help="Avisar cuando PPPoker se abra/cierre")
    parser.add_argument("--snapshot", type=Path, help="Capturar una vez a esta ruta PNG")
    parser.add_argument("--calibrate", type=Path, help="Capturar muestras de calibración a esta carpeta")
    parser.add_argument("--count", type=int, default=6, help="Número de muestras de calibración")
    parser.add_argument("--interval", type=float, default=2.0, help="Segundos entre muestras")
    args = parser.parse_args()
    if not any((args.watch, args.snapshot, args.calibrate)):
        parser.error("Indica una operación: --watch, --snapshot o --calibrate.")
    try:
        if args.watch:
            watch()
        if args.snapshot:
            snapshot(args.snapshot)
        if args.calibrate:
            calibrate(args.calibrate, args.count, args.interval)
    except ScoutError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
