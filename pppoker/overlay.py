"""Floating advisor overlay that shows the recommended action over PPPoker."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE_ENV_KEYS = {
    "PATH", "HOME", "TMPDIR", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE",
    "DEVELOPER_DIR", "SDKROOT", "XDG_CACHE_HOME", "PYTHONPATH", "__CF_USER_TEXT_ENCODING",
}


class Overlay:
    """A non-activating always-on-top panel driven over stdin/stdout."""

    def __init__(self):
        env = {key: value for key, value in os.environ.items() if key in NATIVE_ENV_KEYS}
        binary = subprocess.check_output(
            [sys.executable, "-m", "native.build_overlay"], cwd=ROOT, text=True, env=env
        ).strip().splitlines()[-1]
        self.process = subprocess.Popen([binary], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, text=True, bufsize=1, env=env)

    def request(self, op, **fields):
        self.process.stdin.write(json.dumps(dict(op=op, **fields)) + "\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("El overlay se cerró sin responder.")
        result = json.loads(line)
        if not result.get("ok"):
            raise RuntimeError(result.get("error", "El overlay no pudo realizar la operación."))
        return result

    def show(self, text, subtitle=""):
        return self.request("show", text=text, subtitle=subtitle)

    def hide(self):
        return self.request("hide")

    def close(self):
        if self.process.poll() is None:
            try:
                self.request("quit")
            except (OSError, RuntimeError):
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


def make_advice_callback(overlay):
    """Return an on_advice callback that pushes a turn result to the overlay."""
    def show(turn):
        if turn.get("acted") is False and turn.get("reason") == "not_hero_turn":
            overlay.hide()
            return
        text = turn.get("label", "")
        plan = turn.get("plan", {}) or {}
        bits = []
        for key, name in (("equity", "equity"), ("pot_odds", "odds"), ("context", "contexto")):
            if plan.get(key) is not None:
                bits.append(f"{name} {plan[key]}")
        overlay.show(text, " · ".join(bits))
    return show
