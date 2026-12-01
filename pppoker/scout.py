"""Detect, capture and (optionally) click the local PPPoker macOS client.

The native work lives in native/PPPokerScout.swift, a small JSON-lines helper
compiled on demand by native/build_scout.py. Detection needs no permission;
capture needs Screen Recording and click needs Accessibility, both granted to
the process that launches the scout (usually Terminal or iTerm).

This module is intentionally advisory by default: it reads windows and can
capture/click them, but the *decision to play automatically* belongs to a
separate caller that has explicitly enabled a known club/table.
"""

import argparse
import json
import os
import select
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE_ENV_KEYS = {
    "PATH", "HOME", "TMPDIR", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE",
    "DEVELOPER_DIR", "SDKROOT", "XDG_CACHE_HOME", "PYTHONPATH", "__CF_USER_TEXT_ENCODING",
}


class ScoutError(RuntimeError):
    """The native scout could not satisfy a request."""


class PPPokerScout:
    """A subprocess that lists, locates, captures and clicks PPPoker windows."""

    def __init__(self):
        env = {key: value for key, value in os.environ.items() if key in NATIVE_ENV_KEYS}
        binary = subprocess.check_output(
            [sys.executable, "-m", "native.build_scout"], cwd=ROOT, text=True, env=env
        ).strip().splitlines()[-1]
        self.process = subprocess.Popen([binary], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, text=True, bufsize=1, env=env)

    def request(self, op, **fields):
        self.process.stdin.write(json.dumps(dict(op=op, **fields)) + "\n")
        self.process.stdin.flush()
        timeout = 45 if op == "ocr" else 15
        ready, _, _ = select.select([self.process.stdout], [], [], timeout)
        if not ready:
            # A hung capture/OCR must not freeze the auto loop forever.
            self.process.kill()
            self.process.wait()
            raise ScoutError(f"El detector no respondió a '{op}' en {timeout}s.")
        line = self.process.stdout.readline()
        if not line:
            raise ScoutError("El detector de ventanas se cerró sin responder.")
        result = json.loads(line)
        if not result.get("ok"):
            raise ScoutError(result.get("error", "El detector no pudo realizar la operación."))
        return result

    def apps(self, all=False):
        return self.request("apps", all=all)["apps"]

    def windows(self, all=False):
        return self.request("list", all=all)["windows"]

    def frontmost(self):
        return self.request("frontmost")

    def permissions(self):
        return self.request("permissions")

    def ocr(self, path):
        return self.request("ocr", path=str(Path(path).resolve()))

    def capture(self, path, window_id=None):
        fields = {"path": str(Path(path).resolve())}
        if window_id is not None:
            fields["window_id"] = int(window_id)
        return self.request("capture", **fields)

    def click(self, window_id, x, y):
        return self.request("click", window_id=int(window_id), x=int(x), y=int(y))

    def close(self):
        if self.process.poll() is None:
            try:
                self.request("quit")
            except (OSError, ScoutError):
                self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process.stdin.close()
        self.process.stdout.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def detect(all_windows=False):
    """One-shot detection: running apps, on-screen windows and frontmost status."""
    with PPPokerScout() as scout:
        return {
            "apps": scout.apps(all=all_windows),
            "windows": scout.windows(all=all_windows),
            "frontmost": scout.frontmost(),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apps", action="store_true", help="Listar apps de PPPoker en ejecución")
    parser.add_argument("--list", action="store_true", help="Listar ventanas de PPPoker en pantalla")
    parser.add_argument("--all", action="store_true", help="Incluir todas las ventanas, no solo PPPoker")
    parser.add_argument("--frontmost", action="store_true", help="Indicar si PPPoker está al frente")
    parser.add_argument("--check", action="store_true", help="Comprobar permisos de Grabación de pantalla y Accesibilidad")
    parser.add_argument("--capture", type=Path, help="Guardar una captura PNG de la ventana")
    parser.add_argument("--ocr", type=Path, help="Extraer texto y posiciones de una captura PNG")
    parser.add_argument("--window-id", type=int, help="Ventana concreta para la captura")
    args = parser.parse_args()
    if not any((args.apps, args.list, args.all, args.frontmost, args.check, args.capture, args.ocr)):
        parser.error("Indica una operación: --apps, --list, --frontmost, --check, --capture o --ocr.")
    with PPPokerScout() as scout:
        if args.apps:
            print(json.dumps(scout.apps(all=args.all), ensure_ascii=False, indent=2))
        if args.list or args.all:
            print(json.dumps(scout.windows(all=args.all), ensure_ascii=False, indent=2))
        if args.frontmost:
            print(json.dumps(scout.frontmost(), ensure_ascii=False, indent=2))
        if args.check:
            print(json.dumps(scout.permissions(), ensure_ascii=False, indent=2))
        if args.capture:
            print(json.dumps(scout.capture(args.capture, args.window_id), ensure_ascii=False, indent=2))
        if args.ocr:
            print(json.dumps(scout.ocr(args.ocr), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
