"""Consented auto-play for a known club table, plus the advisory loop.

The loop is: capture → read → decide → (re-verify) → click. It refuses to run
unless the profile declares a club id and explicit consent of everyone at that
table. A stop file or a lost parent process aborts at the next safe point.

The reader and the decision function are injectable so the loop can be unit
tested and so calibration can land in ``reader.read_pppoker`` independently.
"""

import argparse
import itertools
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .reader import CalibrationRequired, read_pppoker, pppoker_targets
from .scout import PPPokerScout, ScoutError

_view_seq = itertools.count(1)

ROOT = Path(__file__).resolve().parents[1]

__all__ = ["ConsentError", "SessionStopped", "StopControl", "validate_profile",
           "same_turn", "action_label", "decide_action", "pick_window",
           "play_turn", "run"]


class ConsentError(ValueError):
    """The profile does not authorize auto-play for this table."""


class SessionStopped(Exception):
    """A stop condition aborted the loop."""


class StopControl:
    """Poll a stop file and an optional parent PID between actions."""

    def __init__(self, stop_file=None, parent_pid=None):
        self.stop_file = Path(stop_file) if stop_file else None
        self.parent_pid = parent_pid
        self.enabled = self.stop_file is not None or parent_pid is not None

    def check(self):
        if (self.stop_file is not None and self.stop_file.exists()) or (
                self.parent_pid is not None and os.getppid() != self.parent_pid):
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
            time.sleep(min(0.08, remaining))


def validate_profile(profile):
    """Return the normalized profile or raise ConsentError."""
    if not isinstance(profile, dict):
        raise ConsentError("El perfil debe ser un objeto JSON.")
    if profile.get("consented") is not True:
        raise ConsentError("El perfil no declara consentimiento explícito de la mesa.")
    club = str(profile.get("club_id", "")).strip()
    if not club:
        raise ConsentError("El perfil no identifica el club.")
    targets = profile.get("targets")
    if not isinstance(targets, dict) or not targets:
        raise ConsentError("El perfil no define las coordenadas de los botones.")
    normalized = dict(profile)
    normalized["club_id"] = club
    normalized["consented"] = True
    normalized["targets"] = {
        action: (int(point[0]), int(point[1]))
        for action, point in targets.items() if isinstance(point, (list, tuple)) and len(point) == 2
    }
    if not normalized["targets"]:
        raise ConsentError("El perfil no define coordenadas válidas para los botones.")
    return normalized


def _action_families(view):
    """fold/check/call/raise families of a legal menu (raise_to_N collapses to raise)."""
    families = set()
    for action in view.get("legal", []):
        ident = action.get("id") or ""
        families.add("raise" if ident.startswith("raise_to_") else ident)
    return sorted(families)


def same_turn(a, b):
    """True when two reads describe the same decision to act on."""
    for key in ("actor", "hero", "street", "done", "to_call", "pot"):
        if a.get(key) != b.get(key):
            return False
    if a.get("board") != b.get("board"):
        return False
    return _action_families(a) == _action_families(b)


def action_label(chosen):
    if isinstance(chosen, str) and chosen.startswith("raise_to_"):
        return f"Subir a {chosen.removeprefix('raise_to_')}"
    return {"fold": "Retirarse", "check": "Pasar", "call": "Igualar"}.get(chosen, chosen)


def decide_action(view, *, seed=0, temperature=0.35, trials=72):
    from tuned_policy import decide_tuned
    plan = decide_tuned(view, seed=seed, temperature=temperature, trials=trials)
    return plan["chosen"], plan


class PositionReader:
    """Per-hand Jev position read, constrained by the poker rotation.

    The button advances one seat per hand while the table composition is the
    same, so within a hand the cached position never changes and a fresh read
    is accepted only when the hero's cards changed (a new hand). Jev is asked
    three times per hand and the majority vote filters its oscillation; the
    rotation rule overrides votes that do not follow the button. When the
    roster changes (a player joins or leaves), the rotation no longer anchors:
    the majority vote is trusted again to re-sync.
    """

    ROTATION = ("BTN", "SB", "BB", "UTG", "HJ", "CO")

    def __init__(self):
        self._position = None
        self._key = None
        self._table = None

    def get(self):
        return self._position

    def update(self, image, cards_key, table_key=None):
        """Refresh when the hand changed; returns the position to use."""
        if not cards_key or cards_key == self._key:
            return self._position
        self._key = cards_key
        try:
            from .jev_vision import read_position_majority
            receipt = read_position_majority(image, samples=3, timeout=15)
        except (ValueError, OSError):
            receipt = {"fallback": "no_key", "position": None}
        read = receipt.get("position")
        unanimous = receipt.get("unanimous", False)
        table_changed = bool(table_key) and table_key != self._table
        self._table = table_key
        if self._position is None or table_changed or read not in self.ROTATION:
            # Cold start, roster change or an unreadable answer: re-sync with
            # the majority vote (or hold the last known position on failure).
            if read in self.ROTATION:
                self._position = read
        else:
            # The button advances one seat per hand. A two-seat jump is only
            # accepted when every sample agreed on it (a truly sat-out hand);
            # anything else is vision noise and the rotation wins.
            index = self.ROTATION.index(self._position)
            expected = self.ROTATION[(index + 1) % 6]
            skipped = self.ROTATION[(index + 2) % 6]
            if read == expected or read == skipped and unanimous:
                self._position = read
            else:
                self._position = expected
        return self._position


def _jev_board_reader(image):
    """Jev reads the board ranks (vision), best effort."""
    try:
        from .jev_vision import read_board
        return read_board(image, timeout=20)
    except (ValueError, OSError):
        return {"fallback": "no_key"}


def _jev_hero_reader(image):
    """Jev reads the hero's hole cards (vision), best effort."""
    try:
        from .jev_vision import read_hero_cards_jev
        return read_hero_cards_jev(image, timeout=20)
    except (ValueError, OSError):
        return {"fallback": "no_key"}


def pick_window(scout):
    windows = scout.windows()
    if not windows:
        raise ScoutError("No hay una ventana de PPPoker visible.")
    return max(windows, key=lambda w: w.get("width", 0) * w.get("height", 0))["window_id"]


def play_turn(scout, profile, *, click=True, window_id=None, control=None, seed=0,
              temperature=0.35, trials=72, reader=read_pppoker, decide=decide_action,
              targets_fn=pppoker_targets, position_reader=None, hero_committed=0):
    """Capture, read, decide, and — if requested — re-verify and click once."""
    from PIL import Image
    import tempfile

    def capture_state():
        with tempfile.TemporaryDirectory(prefix="pppoker-turn-") as tmp:
            path = Path(tmp) / "mesa.png"
            scout.capture(path, window_id=window_id)
            ocr = scout.ocr(str(path))
            return Image.open(path).copy(), ocr

    def _view_context(view):
        hero = next((s for s in view.get("seats", []) if s["seat"] == view.get("hero")), {})
        return {
            "hero_cards": hero.get("cards"), "board": view.get("board"),
            "pot": view.get("pot"), "to_call": view.get("to_call"),
            "assumed": view.get("assumed"), "street": view.get("street"),
            "scale": view.get("scale", 1), "big_blind": view.get("big_blind_amount"),
            "stack": hero.get("stack"), "bomb_pot": bool(view.get("bomb_pot")),
            "rivals": view.get("rivals"),
        }

    image, ocr = capture_state()
    position = None
    if position_reader is not None:
        from .parse import legal_actions
        if legal_actions(ocr["items"], height=ocr.get("height")):
            position = position_reader.get()
    view = reader(image, table=profile, scout=scout, items=ocr["items"],
                  width=ocr.get("width"), height=ocr.get("height"), position=position,
                  read_board_fn=_jev_board_reader, read_hero_fn=_jev_hero_reader,
                  hero_committed=hero_committed)
    view["hand"] = 0
    view["seq"] = next(_view_seq)
    ctx = _view_context(view)
    if position_reader is not None and len(ctx.get("hero_cards") or []) == 2:
        # The position is read once per hand: when the cards changed (a new
        # hand), refresh it and rebuild the view so the decision uses the
        # correct seat layout from the first moment. The roster signature
        # re-syncs the position when players join or leave.
        cards_key = tuple(sorted(ctx["hero_cards"]))
        table_key = tuple(sorted((r.get("name") or "").rstrip(".")
                                 for r in (ctx.get("rivals") or [])))
        new_position = position_reader.update(image, cards_key, table_key)
        if new_position and new_position != position:
            view = reader(image, table=profile, scout=scout, items=ocr["items"],
                          width=ocr.get("width"), height=ocr.get("height"),
                          position=new_position,
                          read_board_fn=_jev_board_reader, read_hero_fn=_jev_hero_reader,
                          hero_committed=hero_committed)
            view["hand"] = 0
            view["seq"] = next(_view_seq)
            ctx = _view_context(view)
    if view.get("done") or view.get("actor") != view.get("hero"):
        return {"acted": False, "reason": "not_hero_turn", "context": ctx,
                "hand": view.get("hand"), "seq": view.get("seq")}
    hero_cards = ctx.get("hero_cards") or []
    if len(hero_cards) != 2:
        return {"acted": False, "reason": "incomplete_reading", "context": ctx,
                "detail": "cartas del héroe incompletas",
                "hand": view.get("hand"), "seq": view.get("seq")}
    chosen, plan = decide(view, seed=seed, temperature=temperature, trials=trials)
    result = {"acted": False, "chosen": chosen, "label": action_label(chosen), "plan": plan,
              "hand": view.get("hand"), "seq": view.get("seq"),
              "context": ctx}
    if not click:
        result["reason"] = "advisory"
        return result
    if control is not None:
        control.check()
    fresh_image, fresh_ocr = capture_state()
    # The fresh re-read only re-verifies the OCR numbers and the button row:
    # the cards and the board stay as the first read (no second Jev round),
    # so OCR jitter on stylised glyphs can no longer abort the click.
    fresh = reader(fresh_image, table=profile, scout=scout, items=fresh_ocr["items"],
                   width=fresh_ocr.get("width"), height=fresh_ocr.get("height"),
                   hero_cards=ctx.get("hero_cards"), board_codes=view.get("board"),
                   read_board_fn=None, read_hero_fn=None)
    if not same_turn(view, fresh):
        result["reason"] = "table_changed"
        return result
    target_window = window_id if window_id is not None else fresh.get("window_id")
    if target_window is None:
        raise ScoutError("No se pudo determinar la ventana para el clic.")
    from .parse import button_points as ocr_button_points
    pts = ocr_button_points(fresh_ocr["items"], height=fresh_ocr.get("height"))
    # The button row is occasionally missed by one OCR pass (the row renders
    # progressively); retry the capture a couple of times instead of waiting a
    # full cooldown cycle.
    wanted = ("raise", "bet") if chosen.startswith("raise_to_") else (chosen,)
    for _ in range(2):
        if any(pts.get(key) for key in wanted):
            break
        time.sleep(0.4)
        retry_image, retry_ocr = capture_state()
        pts = ocr_button_points(retry_ocr["items"], height=retry_ocr.get("height"))
    if chosen.startswith("raise_to_"):
        from .vision import execute_engine_raise
        raise_point = pts.get("raise") or pts.get("bet")
        if raise_point is None:
            result["reason"] = "no_click_point"
            return result
        scale = view.get("scale", 1)
        exec_result = execute_engine_raise(
            scout, target_window, raise_point=raise_point,
            target=int(chosen.removeprefix("raise_to_")) / scale,
            pot=view["pot"] / scale, to_call=view["to_call"] / scale,
            stack=view["seats"][0]["stack"] / scale, control=control,
            hero_street=view["seats"][0]["bet"] / scale)
        result.update(exec_result)
        result.update(acted=True, point=raise_point, window_id=target_window)
        return result
    point = pts.get(chosen)
    if point is None:
        point = targets_fn(fresh, table=profile).get(chosen)
    if point is None or (int(point[0]) == 0 and int(point[1]) == 0):
        result["reason"] = "no_click_point"
        return result
    scout.click(target_window, int(point[0]), int(point[1]))
    result.update(acted=True, point=point, window_id=target_window)
    return result


def _live_status_path():
    return ROOT / "runs" / "live-status.json"


def _write_live_status(turn, session_id, hand_no, rivals_log):
    """Snapshot for the control centre: the last turn + session counters."""
    ctx = turn.get("context") or {}
    plan = turn.get("plan") or {}
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "pid": os.getpid(),
        "session_id": session_id,
        "hand_no": hand_no,
        "last_turn": {
            "chosen": turn.get("chosen"), "label": turn.get("label"),
            "reason": turn.get("reason"), "acted": turn.get("acted"),
            "detail": turn.get("detail"),
            "cards": ctx.get("hero_cards"), "board": ctx.get("board"),
            "pot": ctx.get("pot"), "to_call": ctx.get("to_call"),
            "street": ctx.get("street"), "stack": ctx.get("stack"),
            "assumed": ctx.get("assumed"), "bomb_pot": ctx.get("bomb_pot"),
            "hand_class": plan.get("hand_class"), "position": plan.get("position"),
            "effective_bb": plan.get("effective_bb"), "equity": plan.get("equity"),
            "pot_odds": plan.get("pot_odds"), "context": plan.get("context"),
            "raise_target": plan.get("raise_target"),
            "value_sizing": plan.get("value_sizing"),
            "amount": turn.get("amount"), "size": turn.get("size"),
        },
        "rivals_seen": sorted(rivals_log),
    }
    try:
        _live_status_path().write_text(
            json.dumps(payload, ensure_ascii=False, default=str))
    except OSError:
        pass


def run(scout, profile, *, click=True, window_id=None, control=None, seed=0,
        temperature=0.35, trials=72, interval=1.0, reader=read_pppoker,
        decide=decide_action, targets_fn=pppoker_targets, on_advice=None,
        journal=None, session_id=None, position_reader=None):
    if position_reader is None:
        position_reader = PositionReader()
    profile = validate_profile(profile)
    if click and window_id is None:
        window_id = pick_window(scout)
    report = on_advice or (lambda turn: print(json.dumps(turn, ensure_ascii=False), flush=True))
    if journal is not None and session_id:
        journal.append(session_id, 0, 0, "session", {
            "club_id": profile["club_id"], "mode": "auto" if click else "advise",
            "temperature": temperature, "surface": "pppoker",
            "started_utc": datetime.now(timezone.utc).isoformat(),
        })
    last = (0, 0)
    seq_counter = 0
    hand_no = 0
    last_cards = None
    hand_start_stack = None
    hero_committed = 0
    session_profiles = {}
    from .profiles import reset_epoch
    reset_seen = reset_epoch()
    try:
        while True:
            if control is not None:
                control.check()
            try:
                turn = play_turn(scout, profile, click=click, window_id=window_id, control=control,
                                 seed=seed, temperature=temperature, trials=trials,
                                 reader=reader, decide=decide, targets_fn=targets_fn,
                                 position_reader=position_reader, hero_committed=hero_committed)
            except SessionStopped:
                break
            except CalibrationRequired as exc:
                turn = {"acted": False, "reason": "incomplete_reading", "detail": str(exc)}
            except ScoutError as exc:
                turn = {"acted": False, "reason": "scout_error", "error": str(exc)}
            ctx = turn.get("context") or {}
            cards = ctx.get("hero_cards") or []
            stack = ctx.get("stack")
            had_cards = len(last_cards or []) == 2
            has_cards = len(cards) == 2
            if had_cards and not has_cards:
                # The hand just ended (cards hidden): record the stack delta.
                if (journal is not None and session_id and stack is not None
                        and hand_start_stack is not None):
                    journal.append(session_id, hand_no, seq_counter + 1, "hand_result",
                                   {"delta": stack - hand_start_stack,
                                    "start_stack": hand_start_stack,
                                    "end_stack": stack, "pot": ctx.get("pot"),
                                    "big_blind": ctx.get("big_blind")})
            if has_cards and not had_cards:
                hand_no += 1
                hand_start_stack = stack
                hero_committed = 0
            last_cards = cards
            if turn.get("acted"):
                chosen = turn.get("chosen") or ""
                if chosen == "call":
                    hero_committed += ctx.get("to_call") or 0
                elif chosen.startswith("raise_to_"):
                    hero_committed += int(chosen.removeprefix("raise_to_"))
            if journal is not None and session_id and turn.get("chosen") is not None:
                seq_counter += 1
                journal.append(session_id, 0, seq_counter, "decision", turn)
                last = (0, seq_counter)
            report(turn)
            if reset_epoch() != reset_seen:
                # The user reset the rival memory (new table): drop what this
                # session had accumulated so far, it belongs to the old table.
                session_profiles.clear()
                reset_seen = reset_epoch()
            rivals_seen = set()
            for rival in ctx.get("rivals") or []:
                name = rival.get("name")
                if not name:
                    continue
                rivals_seen.add(name)
                slot = session_profiles.setdefault(name, {"hands": 0, "actions": {}})
                # Count hands (not cycles): one hand per distinct hand_no, and
                # each observed action once per hand.
                if slot.get("_last_hand") != hand_no:
                    slot["_last_hand"] = hand_no
                    slot["hands"] += 1
                    slot["_seen"] = set()
                action = rival.get("action")
                if action and action not in slot["_seen"]:
                    slot["_seen"].add(action)
                    slot["actions"][action] = slot["actions"].get(action, 0) + 1
            if session_id:
                _write_live_status(turn, session_id, hand_no, rivals_seen)
            delay = max(interval, 5.0) if (turn.get("acted")
                                           or turn.get("reason") == "no_click_point") else interval
            if control is not None:
                control.wait(delay)
            else:
                time.sleep(delay)
    except SessionStopped:
        pass
    finally:
        if journal is not None and session_id:
            journal.append(session_id, last[0], last[1], "session_end", {
                "status": "stopped", "ended_utc": datetime.now(timezone.utc).isoformat(),
            })
        if session_profiles and reset_epoch() == reset_seen:
            from .profiles import merge
            merge(session_profiles)


def try_sync(journal):
    """Sync pending events to Dokploy; needs URL and token configured."""
    url_file = ROOT / "deploy" / ".local" / "ingest-url"
    token_file = url_file.with_name("ingest-token")
    try:
        url = os.getenv("POKER_INGEST_URL") or (url_file.read_text().strip() if url_file.is_file() else "")
        token = os.getenv("POKER_INGEST_TOKEN") or (token_file.read_text().strip() if token_file.is_file() else "")
        if url and token:
            from storage.sync import sync
            return f"Eventos confirmados en PostgreSQL: {sync(journal, url, token)}"
    except Exception as exc:  # noqa: BLE001 - best-effort sync
        return f"Envío pendiente en SQLite: {exc}"
    return "Eventos guardados en SQLite; configura la URL y el token de ingesta para Dokploy."


def _acquire_instance_lock():
    """flock on a temp file: only one auto process may click at a time."""
    import fcntl
    import tempfile
    handle = open(Path(tempfile.gettempdir()) / "pppoker-auto.lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise SystemExit("Ya hay una instancia del auto ejecutándose.")
    return handle


def main():
    _acquire_instance_lock()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True, help="Perfil JSON del club/mesa")
    parser.add_argument("--mode", choices=("advise", "auto"), default="advise",
                        help="advise solo recomienda; auto hace clic (requiere consentimiento)")
    parser.add_argument("--window-id", type=int, help="Ventana concreta de PPPoker")
    parser.add_argument("--stop-file", type=Path, help="Detener el bucle al aparecer este archivo")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--temperature", type=float, default=0.35)
    parser.add_argument("--interval", type=float, default=1.0, help="Segundos entre capturas")
    parser.add_argument("--overlay", action="store_true", help="Mostrar la recomendación en un overlay flotante")
    parser.add_argument("--runs", type=Path, default=ROOT / "runs" / "pppoker.sqlite3",
                        help="Archivo SQLite donde registrar la sesión")
    parser.add_argument("--session-id", type=str, help="UUID único de la sesión")
    args = parser.parse_args()
    try:
        profile = json.loads(args.profile.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        parser.exit(1, f"No se pudo leer el perfil: {exc}\n")
    from storage.journal import Journal
    session_id = args.session_id or datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    journal = Journal(args.runs)
    control = StopControl(args.stop_file) if args.stop_file else None
    try:
        with PPPokerScout() as scout:
            kwargs = dict(click=(args.mode == "auto"), window_id=args.window_id,
                          control=control, seed=args.seed, temperature=args.temperature,
                          interval=args.interval, journal=journal, session_id=session_id)
            if args.overlay:
                from .overlay import Overlay, make_status_callback
                with Overlay() as overlay:
                    run(scout, profile, on_advice=make_status_callback(overlay), **kwargs)
            else:
                run(scout, profile, **kwargs)
    except SessionStopped:
        return 0
    except (ConsentError, ScoutError) as exc:
        print(f"Error: {exc}")
        return 1
    print(try_sync(journal))
    print(f"Sesión {session_id} registrada en {args.runs}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
