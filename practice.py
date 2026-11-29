"""Local poker practice. Native and in-memory hosts share the same optical reader."""

import argparse
import json
import math
import os
import random
import select
import secrets
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from pathlib import Path

from PIL import Image

from credentials import enable_jev
from cash_strategy.opponent_reads import TableReads
from cash_strategy.read_policy import decide_with_reads
from cash_strategy.short_stack import decide_study
from cash_strategy.training_pool import ROSTER, choose_training_opponent
from cash_strategy.studied_jev import decide as decide_hybrid, family_action_draw, local_control, needs_jev
from experiments.new_opponents import choose_opponent as choose_cash_opponent, session_roster
from tuned_policy import decide_tuned
from tuned_advice import decide_calibrated, model_share_for
from display.board import read, render, targets
from storage.journal import Journal
from storage.sync import sync
from strategy.policy import decide
from table.engine import BIG_BLIND, Game


ROOT = Path(__file__).resolve().parent


class SessionStopped(Exception):
    """The panel requested a stop, or the panel process that started us exited."""


class SessionControl:
    def __init__(self, stop_file=None, parent_pid=None):
        self.stop_file = stop_file
        self.parent_pid = parent_pid
        self.enabled = stop_file is not None or parent_pid is not None

    def check(self):
        if ((self.stop_file is not None and self.stop_file.exists())
                or (self.parent_pid is not None and os.getppid() != self.parent_pid)):
            raise SessionStopped()

    def wait(self, seconds):
        if not self.enabled:
            time.sleep(seconds)
            return
        deadline = time.monotonic() + seconds
        while True:
            self.check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(.08, remaining))


class FrameHost:
    """In-memory pixel surface for unattended QA without a window server."""

    def show(self, view):
        self.frame = render(view)
        self.version = view["hand"], view["seq"]

    def capture(self):
        return self.frame.copy()

    def observe(self):
        return read(self.capture())

    def click(self, point, version):
        if version != self.version:
            raise ValueError("El turno cambió antes del clic.")
        return point

    def close(self):
        pass


class MacHost:
    """Isolated native window. No external window identifier is accepted."""

    def __init__(self, directory, control=None):
        self.control = control or SessionControl()
        # Only pass platform and toolchain settings to the renderer and compiler.
        native_env = {key: value for key, value in os.environ.items() if key in {
            "PATH", "HOME", "TMPDIR", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE",
            "DEVELOPER_DIR", "SDKROOT", "XDG_CACHE_HOME", "PYTHONPATH", "__CF_USER_TEXT_ENCODING"
        }}
        binary = subprocess.check_output(
            [sys.executable, "-m", "native.build"], cwd=ROOT, text=True, env=native_env
        ).strip().splitlines()[-1]
        self.directory = directory
        self.process = subprocess.Popen([binary], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, text=True, bufsize=1, env=native_env)

    def request(self, op, **fields):
        if op != "quit":
            self.control.check()
        self.process.stdin.write(json.dumps(dict(op=op, **fields)) + "\n")
        self.process.stdin.flush()
        deadline = time.monotonic() + 20
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(f"La ventana tardó demasiado en responder a {op}.")
            # An already-dispatched click must be acknowledged before its hand is settled.
            interruptible = self.control.enabled and op in ("capture", "show")
            if select.select([self.process.stdout], [], [], min(.08, remaining) if interruptible else remaining)[0]:
                break
            if interruptible:
                try:
                    self.control.check()
                except SessionStopped:
                    # A cancelled native operation may still have an outstanding reply.
                    # Close this exclusively owned window instead of reusing its channel.
                    self.process.terminate()
                    self.process.wait(timeout=2)
                    raise
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("Se cerró la ventana de práctica.")
        result = json.loads(line)
        if not result.get("ok"):
            raise RuntimeError(result.get("error", "La ventana no pudo realizar la operación."))
        return result

    def show(self, view):
        path = self.directory / "mesa.png"
        render(view).save(path)
        self.request("show", png=str(path), hand=view["hand"], seq=view["seq"])

    def capture(self):
        path = self.directory / "captura.png"
        deadline = time.monotonic() + 25
        reported = False
        while True:
            try:
                self.request("capture", path=str(path))
                break
            except RuntimeError as exc:
                if "Pausa por foco" not in str(exc) or time.monotonic() >= deadline:
                    raise
                if not reported:
                    print("Esperando que la ventana Mesa de práctica esté al frente…", flush=True)
                    reported = True
                self.control.wait(.25)
        with Image.open(path) as image:
            return image.copy()

    def observe(self):
        # WindowServer may still be compositing the first frame after show/focus.
        # Re-sample without calling a policy or sending input during transitions.
        for attempt in range(6):
            image = self.capture()
            try:
                return read(image)
            except ValueError:
                if attempt == 5:
                    diagnostic = ROOT / "native" / ".build" / "diagnostics"
                    diagnostic.mkdir(parents=True, exist_ok=True)
                    image.save(diagnostic / "last-unreadable.png")
                    (diagnostic / "last-expected.png").write_bytes((self.directory / "mesa.png").read_bytes())
                    raise
                self.control.wait(.13)

    def click(self, point, version):
        result = self.request("click", x=point[0], y=point[1], hand=version[0], seq=version[1])
        return tuple(result["click"])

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


def action_at(view, point):
    for action, (x, y) in targets(view).items():
        if abs(point[0] - x) <= 73 and abs(point[1] - y) <= 20:
            return action
    raise ValueError("El clic quedó fuera de los controles.")


def execute_turn(host, observed, choice, control=None):
    fresh = host.observe()
    if fresh != observed:
        raise ValueError("La mesa cambió durante la decisión.")
    version = fresh["hand"], fresh["seq"]
    point = targets(fresh)[choice]
    if control is not None:
        control.check()
    return host.click(point, version)


def collect_decision(host, game, policy, max_calls, calls, delay, trials, timeout, *,
                     seed=0, temperature=.35, preflop_history=None, opponent_reads=None,
                     apply_read_adjustments=False, pressure_history=None, control=None):
    control = control or SessionControl()
    view = game.view()
    result = {"executed": None, "chosen": None, "policy": policy, "read_error": None,
              "occupancy": len(view["seats"]), "observed": None}
    try:
        observed = host.observe()
        control.check()
        result["observed"] = observed
        if (observed["hand"], observed["seq"]) != (view["hand"], view["seq"]):
            raise ValueError("La captura pertenece a otro turno.")
        if observed["actor"] != observed["hero"] or observed["done"]:
            raise ValueError("La captura no muestra el turno del agente.")
        if policy in ("tuned", "tuned-jev"):
            state = dict(observed, pressure_history=list(pressure_history or []))
            if preflop_history is not None:
                state["preflop_history"] = list(preflop_history)
            plan = decide_tuned(state, seed=seed, reads=opponent_reads, temperature=temperature, trials=trials)
            decision = dict(plan, model_share=0.0, provider_used=False)
            share = model_share_for(state, plan) if policy == "tuned-jev" else 0.
            if share and calls < max_calls and temperature > 0:
                enable_jev()
                decision.update(decide_calibrated(state, plan=plan, seed=seed, temperature=temperature, timeout=timeout))
            elif share and calls >= max_calls:
                decision["fallback"] = "session_call_limit"
        elif policy in ("study","studied-jev"):
            state = dict(observed)
            state.setdefault("big_blind_amount", BIG_BLIND)
            if preflop_history is not None:
                state["preflop_history"] = list(preflop_history)
            state["opponent_reads"] = opponent_reads or {}
            options = dict(seed=seed, temperature=temperature, trials=trials)
            if apply_read_adjustments:
                plan = decide_with_reads(state, **options)
            else:
                plan = decide_study(state, **options)
                plan["observed_rivals"] = [
                    dict(state["opponent_reads"][seat["seat"]], seat=seat["seat"])
                    for seat in state["seats"] if seat["status"] in ("active", "all_in")
                    and seat["seat"] in state["opponent_reads"] and seat["seat"] != state["hero"]
                ]
                plan["read_adjustment"] = None
            if policy == "studied-jev" and (calls < max_calls or not needs_jev(plan, temperature)):
                decision = decide_hybrid(state, seed=seed, temperature=temperature, trials=trials,
                                         timeout=timeout, plan=plan)
            else:
                decision = plan
                if temperature > 0:
                    uniform = family_action_draw(state, seed=seed)
                    decision["chosen"] = local_control(plan, uniform_draw=uniform)["chosen"]
                if policy == "studied-jev":
                    decision["fallback"] = "session_call_limit"
        else:
            use = policy
            if len(observed["legal"]) == 1 or (policy == "jev" and calls >= max_calls):
                use = "rules"
            decision = decide(observed, use, trials=trials, timeout=timeout)
            if policy == "jev" and use == "rules" and len(observed["legal"]) > 1:
                decision["fallback"] = "session_call_limit"
        result.update(decision)
        if policy in ("study","studied-jev"):
            result["observed_rivals"] = plan["observed_rivals"]
            result["read_adjustment"] = plan["read_adjustment"]
        if delay:
            control.wait(delay)
        control.check()
        click = execute_turn(host, observed, result["chosen"], control)
        # This is the table's hit test, independent of the agent's OCR recognition.
        executed = action_at(game.view(), click)
        if executed != result["chosen"]:
            raise ValueError("El botón que recibió el clic corresponde a otra jugada.")
        game.act(executed)
        result["executed"] = executed
    except SessionStopped:
        # Preserve any paid policy receipt, even when the action was not sent.
        result["stopped_before_execution"] = True
    except (OSError, RuntimeError, ValueError) as exc:
        result["read_error"] = str(exc)
    return result


def play(args, host, journal, session_id, control=None):
    control = control or SessionControl(getattr(args, "stop_file", None), getattr(args, "panel_parent_pid", None))
    seats = args.seats
    table = dict(small_blind=getattr(args, "small_blind", 1),
                 big_blind=getattr(args, "big_blind", 2),
                 buy_in_bb=getattr(args, "buy_in_bb", 100),
                 rake_bps=getattr(args, "rake_bps", 0),
                 rake_cap_bb=getattr(args, "rake_cap_bb", 3))
    game = Game(seats[0], args.seed, **table)

    def log(kind, body, view=None):
        hand, seq = (view["hand"], view["seq"]) if view is not None else (game.hand, game.seq)
        journal.append(session_id, hand, seq, kind, body)

    temperature = getattr(args, "temperature", .35)
    apply_read_adjustments = getattr(args, "apply_read_adjustments", False)
    preflop_history = []
    pressure_history = []
    tuned = args.policy in ("tuned", "tuned-jev")
    training = tuned or args.policy in ("study", "studied-jev")
    reads = None
    styles = []
    log("session", {"seed": args.seed, "seats": seats, "policy": args.policy, "temperature": temperature,
                    "surface": args.surface, "table": table, "target_hands": args.hands,
                    "apply_read_adjustments": apply_read_adjustments,
                    "started_utc": datetime.now(timezone.utc).isoformat()})
    calls = decisions = 0
    next_sync = time.monotonic() + 15
    while True:
        if not game.done:
            control.check()
        view = game.view()
        occupancy = len(view["seats"])
        if game.seq == 0:
            if training:
                if reads is None or reads.seats != occupancy:
                    reads = TableReads(occupancy)
                    rng = random.Random(f"training-table/{args.seed}/{game.hand}/{occupancy}")
                    if tuned:
                        roster = session_roster(rng.getrandbits(64))
                        styles = [roster[s] for s in range(1, occupancy)]
                    elif occupancy == 2:
                        styles = rng.sample(ROSTER, 1)
                    else:
                        styles = rng.sample(ROSTER[:-1], occupancy - 2) + [ROSTER[-1]]
                        rng.shuffle(styles)
                reads.start_hand(game.hand)
            log("hand_start", {"occupancy": occupancy, "observed": view})
        if game.done:
            hero = view["seats"][0]
            if reads is not None:
                reads.finish_hand()
                log("opponent_reads", {"by_seat": reads.for_hero(0)})
            log("hand_end", {"occupancy": occupancy, "net_chips": hero["stack"] - hero["start_stack"],
                             "big_blind": view["big_blind_amount"], "table_rake": view["rake"],
                             "observed": view})
            control.check()
            host.show(view)
            if args.surface == "mac" and args.delay:
                control.wait(min(2.0, args.delay * 3))
            if not args.offline and time.monotonic() >= next_sync and game.hand < args.hands:
                print(try_sync(journal), flush=True)
                next_sync = time.monotonic() + 15
            if game.hand >= args.hands:
                return decisions, calls
            seen = host.observe()
            confirmed = execute_turn(host, seen, "next", control)
            if action_at(view, confirmed) != "next":
                raise ValueError("No se confirmó la siguiente mano.")
            game.next_hand(n=seats[game.hand % len(seats)])
            preflop_history.clear()
            pressure_history.clear()
        elif game.actor == 0:
            host.show(view)
            result = collect_decision(host, game, args.policy, args.max_calls, calls, args.delay,
                                      args.trials, args.timeout, seed=args.seed, temperature=temperature,
                                      preflop_history=preflop_history, opponent_reads=reads.for_hero(0) if reads else None,
                                      apply_read_adjustments=apply_read_adjustments, pressure_history=pressure_history,
                                      control=control)
            if result.get("stopped_before_execution"):
                if result.get("request_attempted"):
                    log("decision", result, view)
                raise SessionStopped()
            log("decision", result, view)
            calls += int(result.get("request_attempted", False))
            if result["read_error"]:
                raise RuntimeError(result["read_error"])
            if reads is not None:
                reads.observe(view, result["executed"])
            pressure_history.append({"street": view["street"], "seat": 0, "chosen": result["executed"]})
            if view["street"] == "preflop":
                preflop_history.append({"seat": 0, "chosen": result["executed"]})
            decisions += 1
        else:
            if args.surface == "mac":
                host.show(view)
                if args.delay:
                    control.wait(args.delay)
            rival_view = game.view(observer=game.actor)
            if training:
                opponent = choose_cash_opponent if tuned else choose_training_opponent
                rival = opponent(rival_view, args.seed, styles[game.actor - 1])
            else:
                rival = decide(rival_view, "rules", trials=args.trials)["chosen"]
            control.check()
            pressure_history.append({"street": view["street"], "seat": game.actor, "chosen": rival})
            log("action", {"actor": game.actor, "street": game.street, "chosen": rival,
                           "observed": view, "occupancy": occupancy})
            game.act(rival)
            if reads is not None:
                reads.observe(view, rival)
            if view["street"] == "preflop":
                preflop_history.append({"seat": view["actor"], "chosen": rival})


def occupancy_list(raw):
    try:
        seats = [int(x) for x in raw.split(",")]
    except ValueError:
        seats = []
    if not seats or any(n < 2 or n > 6 for n in seats):
        raise argparse.ArgumentTypeError("Indica ocupaciones de 2 a 6, por ejemplo 6,4,2.")
    return seats


def percent_to_bps(raw):
    try:
        points = Decimal(raw) * 100
        if points.is_finite() and 0 <= points <= 10000 and points == points.to_integral_value():
            return int(points)
    except InvalidOperation:
        pass
    raise argparse.ArgumentTypeError("Indica un porcentaje entre 0 y 100 con hasta dos decimales.")


def try_sync(journal):
    url_file = ROOT / "deploy" / ".local" / "ingest-url"
    token_file = url_file.with_name("ingest-token")
    try:
        url = os.getenv("POKER_INGEST_URL") or (url_file.read_text().strip() if url_file.is_file() else "")
        token = os.getenv("POKER_INGEST_TOKEN") or (token_file.read_text().strip() if token_file.is_file() else "")
        if url and token:
            return f"Eventos confirmados en PostgreSQL: {sync(journal, url, token)}"
    except (OSError, ValueError, HTTPException) as exc:
        return f"Envío pendiente en SQLite: {exc}"
    return "Eventos guardados en SQLite; la sincronización requiere URL y token de ingesta."


def main():
    parser = argparse.ArgumentParser(description="Jugar en la mesa local de práctica con fichas.")
    parser.add_argument("--surface", choices=("mac", "pixels"), default="mac")
    parser.add_argument("--policy", choices=("rules", "jev", "study", "studied-jev", "tuned", "tuned-jev"), default="rules")
    parser.add_argument("--temperature", type=float, default=.35,
                        help="Mezcla de acciones de la política de stack corto (0–1, por defecto 0,35)")
    parser.add_argument("--apply-read-adjustments", action="store_true",
                        help="Activa la regla experimental que modifica los pesos locales según el estilo observado")
    parser.add_argument("--seats", type=occupancy_list, default=[6], help="Ocupaciones por mano, ej. 6,4,2")
    parser.add_argument("--hands", type=int, default=1)
    parser.add_argument("--small-blind", type=int, default=1, help="Ciega pequeña en fichas")
    parser.add_argument("--big-blind", type=int, default=2, help="Ciega grande en fichas")
    parser.add_argument("--buy-in-bb", type=int, default=100, help="Stack de entrada en ciegas grandes")
    parser.add_argument("--rake-percent", dest="rake_bps", type=percent_to_bps, default=0,
                        help="Porcentaje de comisión postflop, p. ej. 5")
    parser.add_argument("--rake-cap-bb", type=float, default=3, help="Comisión máxima por mano en ciegas grandes")
    parser.add_argument("--max-calls", type=int, default=20, help="Límite de consultas Jev para esta sesión")
    parser.add_argument("--timeout", type=float, default=8, help="Tiempo máximo de respuesta de Jev por turno")
    parser.add_argument("--seed", type=int, help="Semilla para repetir un reparto. Por omisión se genera una nueva.")
    parser.add_argument("--trials", type=int, default=72, help="Simulaciones por estimación de equity")
    parser.add_argument("--delay", type=float, default=0.35, help="Segundos antes del clic")
    parser.add_argument("--runs", type=Path, default=ROOT / "runs")
    parser.add_argument("--session-id", type=uuid.UUID, help="UUID único de esta sesión de panel")
    parser.add_argument("--stop-file", type=Path, help="Detener la práctica al aparecer este archivo")
    parser.add_argument("--panel-parent-pid", type=int,
                        help="Detener la práctica cuando deje de existir su proceso padre original")
    parser.add_argument("--offline", action="store_true", help="Mantener la cola en SQLite sin enviarla")
    args = parser.parse_args()
    if args.seed is None:
        args.seed = secrets.randbits(63)
    if (args.hands < 1 or args.max_calls < 0 or args.trials < 1 or not 0 <= args.delay <= 15
            or not 0 < args.timeout <= 25 or not 0 <= args.temperature <= 1):
        parser.error("Límites de sesión inválidos.")
    if (not 0 < args.small_blind <= args.big_blind or args.buy_in_bb < 1
            or not math.isfinite(args.rake_cap_bb) or args.rake_cap_bb < 0):
        parser.error("Comprueba las ciegas, el stack de entrada y el tope de comisión.")
    if args.panel_parent_pid is not None and args.panel_parent_pid < 1:
        parser.error("El PID del panel debe ser positivo.")
    if args.policy in ("jev", "studied-jev"):
        enable_jev()
    session_id = str(args.session_id) if args.session_id else datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    journal = Journal(args.runs / "poker.sqlite3")
    if args.session_id and journal.events(session_id):
        parser.error("El UUID corresponde a una sesión que ya existe.")
    control = SessionControl(args.stop_file, args.panel_parent_pid)
    report = args.runs / f"{session_id}.html"
    print(f"Sesión {session_id}", flush=True)
    with tempfile.TemporaryDirectory(prefix="poker-mesa-") as working:
        host = None
        status, error = "error", None
        try:
            control.check()
            host = FrameHost() if args.surface == "pixels" else MacHost(Path(working), control)
            decisions, calls = play(args, host, journal, session_id, control)
            status = "completed"
            print(f"Manos completadas: {args.hands}. Decisiones: {decisions}. Consultas Jev: {calls}.")
        except SessionStopped:
            status = "stopped"
            print("Práctica detenida por el panel.", flush=True)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            error = str(exc) or "Sesión interrumpida."
            print(f"Sesión detenida: {exc}", file=sys.stderr)
            return 1
        finally:
            if host is not None:
                host.close()
            recorded = journal.events(session_id)
            if control.enabled or args.session_id:
                terminal = {"status": status, "ended_utc": datetime.now(timezone.utc).isoformat()}
                if error:
                    terminal["error"] = error
                last = recorded[-1] if recorded else {"hand": 0, "seq": 0}
                journal.append(session_id, last["hand"], last["seq"], "session_end", terminal)
            if recorded:
                journal.report(session_id, report)
                print(f"Informe: {report.resolve()}")
            if not args.offline:
                print(try_sync(journal))
    return 0


if __name__ == "__main__":
    sys.exit(main())
