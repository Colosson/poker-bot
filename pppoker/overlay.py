"""Floating status panel for the PPPoker auto mode.

Shows what the engine chose, the live table state it read (cards, board, pot,
position) and the last few hands, in a non-activating always-on-top window.
"""

import json
import os
import subprocess
import sys
from collections import deque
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
            raise RuntimeError("El panel se cerró sin responder.")
        result = json.loads(line)
        if not result.get("ok"):
            raise RuntimeError(result.get("error", "El panel no pudo realizar la operación."))
        return result

    def show(self, text, subtitle="", body=""):
        return self.request("show", text=text, subtitle=subtitle, body=body)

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


def _fmt(value, scale=1):
    if value is None:
        return "—"
    if isinstance(value, (int, float)):
        return f"{value / scale:g}"
    return str(value)


def _hand_line(ctx):
    """The hero's made hand + draws from the live read, or ''."""
    cards = ctx.get("hero_cards") or []
    board = ctx.get("board") or []
    if len(cards) != 2:
        return ""
    try:
        from .hand_display import hand_summary
        return hand_summary(cards, board)
    except (ValueError, KeyError):
        return ""


def make_status_callback(overlay, hands=5):
    """Return an on_advice callback that pushes the live state to the panel."""
    history = deque(maxlen=hands)

    def show(turn):
        ctx = turn.get("context") or {}
        if turn.get("chosen") is None:
            # No decision yet: show the live read so the panel always reflects
            # what the machine sees right now, not a stale state.
            cards = " ".join(ctx.get("hero_cards") or [])
            board = " ".join(ctx.get("board") or [])
            if not cards and not board:
                return
            scale = ctx.get("scale") or 1
            lines = []
            if cards:
                lines.append(f"mano  {cards}")
            lines.append(f"board {board or '—'}")
            strength = _hand_line(ctx)
            if strength:
                lines.append(strength)
            lines.append(f"pot {_fmt(ctx.get('pot'), scale)} · call {_fmt(ctx.get('to_call'), scale)}")
            lines.append("─" * 26)
            lines.extend(f"{h:<5} {p:<4} {a}" for h, p, a in history)
            overlay.show("Esperando…", "mesa leída", "\n".join(lines))
            return
        plan = turn.get("plan", {}) or {}
        scale = ctx.get("scale") or 1
        action = turn.get("label", "")
        target = plan.get("raise_target")
        if target and isinstance(target, str) and target.startswith("raise_to_"):
            action = f"Subir a {int(target.removeprefix('raise_to_')) / scale:g}"
        hc = plan.get("hand_class") or "?"
        pos = plan.get("position") or "?"
        bb = plan.get("effective_bb")
        cards = " ".join(ctx.get("hero_cards") or [])
        board = " ".join(ctx.get("board") or [])
        pot = ctx.get("pot")
        to_call = ctx.get("to_call")
        eq = plan.get("equity")
        odds = plan.get("pot_odds")
        subtitle = f"{hc} · {pos}" + (f" · {bb} BB" if bb else "")
        lines = []
        if cards:
            lines.append(f"mano  {cards}")
        lines.append(f"board {board or '—'}")
        strength = _hand_line(ctx)
        if strength:
            lines.append(strength)
        lines.append(f"pot {_fmt(pot, scale)} · call {_fmt(to_call, scale)}")
        if eq is not None:
            lines.append(f"eq {eq:.2f} · odds {_fmt(odds)}")
        history.append((hc, pos, action))
        lines.append("─" * 26)
        lines.extend(f"{h:<5} {p:<4} {a}" for h, p, a in history)
        overlay.show(action, subtitle, "\n".join(lines))

    return show


def make_advice_callback(overlay):
    """Back-compat: the simple two-line advisor callback."""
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
