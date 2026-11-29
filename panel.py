"""Bridge the native macOS session panel to the local practice table and manual journal."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from uuid import UUID, uuid4

from panel_metrics import ManualJournal, snapshot as practice_snapshot


ROOT = Path(__file__).resolve().parent
HAND_KIND = {"folded": "fold", "vpip": "call", "pfr": "raise", "unknown": "unknown"}
ACTIVE = {"running", "stopping"}


def positive_chips(value, minimum=1):
    if type(value) is not int or not minimum <= value <= 2**63-1:
        raise ValueError("Introduce un importe entero válido en fichas.")
    return value


def elapsed(start, end):
    if not start:
        return None
    begin = datetime.fromisoformat(start.replace("Z", "+00:00"))
    finish = datetime.fromisoformat(end.replace("Z", "+00:00")) if end else datetime.now(timezone.utc)
    return max(0, int((finish - begin).total_seconds()))


class Controller:
    def __init__(self, folder, surface="mac", hands=500, delay=.35):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.practice_folder = self.folder / "practica"
        self.practice_folder.mkdir(exist_ok=True)
        self.manual = ManualJournal(self.folder / "manual.sqlite3")
        self.state_path = self.folder / "ultima.json"
        self.surface, self.hands, self.delay = surface, hands, delay
        self.session_id = self.mode = self.child = None
        self.status = "idle"
        self.detail = ""
        self.closed_utc = None
        if self.state_path.is_file():
            last = json.loads(self.state_path.read_text())
            if last.get("mode") in ("practice", "manual"):
                self.mode = last["mode"]
                self.session_id = str(UUID(last["id"]))
                self.status = last.get("status", "stopped")
                self.detail = last.get("detail", "")
                self.closed_utc = last.get("closed_utc")
                if self.mode == "practice" and self.status in ACTIVE:
                    # The old worker also checks its parent before every click.
                    self.stop_path.touch()
                    self.status = "stopped"
                    self.detail = "Se cerró el panel. Se conservan las manos registradas."
                    self.remember()
        # The ledger transaction can commit immediately before interruption of the marker update.
        latest = self.manual.latest()
        if latest and (self.session_id != latest or self.mode != "manual"):
            active = self.manual.snapshot(latest)
            if active["status"] == "running":
                self.mode, self.session_id, self.status, self.detail = "manual", latest, "running", ""
                self.remember()
        if self.mode == "manual":
            self.status = self.manual.snapshot(self.session_id)["status"]

    @property
    def stop_path(self):
        return self.practice_folder / (self.session_id + ".stop")

    def remember(self):
        if self.status in ACTIVE:
            self.closed_utc = None
        elif self.closed_utc is None:
            self.closed_utc = datetime.now(timezone.utc).isoformat()
        data = {"mode": self.mode, "id": self.session_id, "status": self.status,
                "detail": self.detail, "closed_utc": self.closed_utc}
        temp = self.state_path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False))
        temp.replace(self.state_path)

    def start(self, cmd):
        if self.status in ACTIVE:
            raise ValueError("Ya hay una sesión activa.")
        mode = cmd.get("mode")
        if mode not in ("manual", "practice"):
            raise ValueError("Selecciona una mesa.")
        sid = str(uuid4())
        if mode == "manual":
            entry = positive_chips(cmd.get("entry", 100_000))
            bb = positive_chips(cmd.get("big_blind", 10_000))
            self.manual.start(sid, entry, bb)
        self.mode, self.session_id, self.status, self.detail = mode, sid, "running", ""
        self.remember()
        if mode == "practice":
            try:
                args = [sys.executable, "-u", str(ROOT / "practice.py"),
                        "--session-id", sid, "--stop-file", str(self.stop_path), "--panel-parent-pid", str(os.getpid()),
                        "--runs", str(self.practice_folder), "--surface", self.surface, "--offline",
                        "--policy", "tuned-jev", "--temperature", "0.35", "--max-calls", "0",
                        "--hands", str(self.hands), "--delay", str(self.delay), "--seats", "6",
                        "--small-blind", "5000", "--big-blind", "10000", "--buy-in-bb", "10",
                        "--rake-percent", "5", "--rake-cap-bb", "3"]
                with (self.practice_folder / (sid + ".log")).open("wb") as logfile:
                    self.child = subprocess.Popen(args, cwd=ROOT, stdin=subprocess.DEVNULL,
                                                  stdout=logfile, stderr=subprocess.STDOUT, close_fds=True)
            except OSError as exc:
                self.status, self.detail = "error", str(exc)
                self.remember()
                raise

    def stop(self, cmd):
        if self.status not in ACTIVE:
            return
        if self.mode == "practice":
            self.stop_path.touch()
            self.status = "stopping"
        else:
            stack = cmd.get("stack")
            if stack is not None:
                stack = positive_chips(stack, 0)
            self.manual.stop(self.session_id, final_stack=stack)
            self.status = "stopped"
        self.remember()

    def command(self, cmd):
        kind = cmd.get("cmd")
        if kind == "refresh":
            return
        self.update_worker()
        if kind == "start":
            self.start(cmd)
        elif kind == "stop":
            self.stop(cmd)
        elif kind in ("hand", "stack", "rebuy"):
            if self.mode != "manual" or self.status != "running":
                raise ValueError("Inicia una sesión de registro manual.")
            if kind == "hand":
                if cmd.get("kind") not in HAND_KIND:
                    raise ValueError("Elige cómo jugaste el preflop.")
                self.manual.hand(self.session_id, HAND_KIND[cmd["kind"]])
            elif kind == "stack":
                self.manual.balance(self.session_id, positive_chips(cmd.get("amount"), 0))
            else:
                self.manual.rebuy(self.session_id, positive_chips(cmd.get("amount")))
        else:
            raise ValueError("Comando desconocido.")

    def update_worker(self):
        if self.child is None or self.child.poll() is None:
            return
        code = self.child.returncode
        self.child = None
        metrics = practice_snapshot(self.practice_folder / "poker.sqlite3", self.session_id)
        if code or metrics.get("status") == "error":
            self.status = "error"
            path = self.practice_folder / (self.session_id + ".log")
            lines = path.read_text(errors="replace").splitlines() if path.exists() else []
            reason = next((line for line in reversed(lines) if "Sesión detenida" in line),
                          next((line for line in reversed(lines) if not line.startswith("Informe:")), ""))
            self.detail = reason[:250] or "La mesa terminó con un error."
        else:
            self.status = "stopped" if metrics.get("status") == "stopped" or (
                self.status == "stopping" and metrics.get("status") != "completed") else "completed"
        self.remember()

    def view(self, message=""):
        self.update_worker()
        data = {}
        if self.mode == "manual":
            data = self.manual.snapshot(self.session_id)
        elif self.mode == "practice":
            data = practice_snapshot(self.practice_folder / "poker.sqlite3", self.session_id)
        report = self.practice_folder / (str(self.session_id) + ".html") if self.mode == "practice" else None
        stop_time = data.get("ended_utc") or self.closed_utc
        metrics = {key: data.get(key) for key in ("vpip_pct", "pfr_pct", "stack", "invested", "cost_usd", "partial_hand")}
        metrics.update({key: data.get(key, 0) for key in ("hands", "classified_hands", "rebuys", "decisions", "jev_calls")})
        metrics.update(net=data.get("net_chips"), bb100=data.get("bb100"),
                       duration_s=elapsed(data.get("started_utc"), stop_time),
                       stale_balance=self.mode == "manual" and data.get("net_chips") is None)
        return dict(status=self.status, mode=self.mode or "practice", message=message or self.detail,
                    session_id=self.session_id, metrics=metrics,
                    report_path=str(report) if report and report.is_file() and self.status not in ACTIVE else None)

    def shutdown(self):
        self.update_worker()
        if self.status in ACTIVE:
            self.stop({})
        if self.child is not None:
            try:
                self.child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                # Parent exit is itself a stop condition, including if the worker is still initializing.
                return
            self.update_worker()


def write_view(state):
    print(json.dumps(state, ensure_ascii=False, allow_nan=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=ROOT / "runs" / "panel")
    parser.add_argument("--surface", choices=("mac", "pixels"), default="mac")
    parser.add_argument("--hands", type=int, default=500)
    parser.add_argument("--delay", type=float, default=.35)
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    with (args.folder / "panel.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            write_view(dict(status="error", mode="practice", message="Ya hay otro panel abierto.", metrics={}))
            return 1
        ctl = Controller(args.folder, args.surface, args.hands, args.delay)
        try:
            write_view(ctl.view())
            for line in sys.stdin:
                try:
                    cmd = json.loads(line)
                    if not isinstance(cmd, dict):
                        raise ValueError("Se esperaba un comando.")
                    if cmd.get("cmd") == "shutdown":
                        break
                    ctl.command(cmd)
                    state = ctl.view()
                except (ValueError, OSError, sqlite3.Error) as exc:
                    state = ctl.view(str(exc))
                write_view(state)
        except BrokenPipeError:
            pass
        finally:
            ctl.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
