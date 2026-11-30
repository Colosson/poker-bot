"""Vision-driven turn and loop for PPPoker.

The loop is: capture → OCR (legal buttons) → Jev vision decides → re-verify →
click. Advisory mode (click=False) only recommends. Auto mode requires the
same consented club profile as ``auto.run``.
"""

import json
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from .auto import SessionStopped, StopControl, pick_window, validate_profile
from .jev_vision import decide_with_vision
from .parse import button_points, legal_actions, raise_presets
from .scout import ScoutError


def vision_turn(scout, *, window_id=None, click=True, control=None, key=None,
                timeout=25, decide=decide_with_vision):
    """Capture, OCR, decide with Jev vision, and (optionally) click once."""
    with tempfile.TemporaryDirectory(prefix="pppoker-vision-") as tmp:
        tmp = Path(tmp)

        def capture(name):
            path = tmp / name
            scout.capture(path, window_id=window_id)
            return path

        path = capture("mesa.png")
        items = scout.ocr(str(path))["items"]
        legal = legal_actions(items)
        result = {"acted": False, "chosen": None, "legal": legal}
        if not legal:
            result["reason"] = "not_hero_turn"
            return result
        with Image.open(path) as im:
            image = im.convert("RGB")
        receipt = decide(image, legal, key=key, timeout=timeout)
        result.update(receipt)
        chosen = receipt.get("chosen")
        if chosen is None:
            result["reason"] = "vision_fallback"
            return result
        if not click:
            result["reason"] = "advisory"
            return result
        if control is not None:
            control.check()
        fresh_path = capture("reverifica.png")
        fresh_items = scout.ocr(str(fresh_path))["items"]
        if legal_actions(fresh_items) != legal:
            result["reason"] = "table_changed"
            return result
        point = button_points(fresh_items).get(chosen)
        if point is None:
            result["reason"] = "no_click_point"
            return result
        if chosen in ("bet", "raise"):
            exec_result = execute_raise(scout, window_id, raise_point=point, control=control)
            result["acted"] = True
            result["raise"] = exec_result
        else:
            scout.click(window_id, int(point[0]), int(point[1]))
            result.update(acted=True, point=point, window_id=window_id)
        return result


def execute_raise(scout, window_id, *, raise_point, multiplier="3", control=None,
                  wait=0.35):
    """Click Raise, pick a preset multiplier, and confirm.

    ``raise_point`` is the (x, y) of the Raise/Bet button that opens the panel.
    Best-effort: if no presets are detected after opening, it stops after the
    first click and reports ``clicked_raise_only``.
    """
    scout.click(window_id, int(raise_point[0]), int(raise_point[1]))

    def snapshot():
        with tempfile.TemporaryDirectory(prefix="pppoker-raise-") as tmp:
            path = Path(tmp) / "panel.png"
            scout.capture(path, window_id=window_id)
            return scout.ocr(str(path))["items"]

    # The size panel takes a moment to appear; poll briefly for the presets.
    presets = {}
    for _ in range(6):
        time.sleep(wait)
        presets = raise_presets(snapshot())
        if presets:
            break
    if not presets:
        # Diagnostic: what does the main window show right after Raise/Bet?
        diag = Path(tempfile.gettempdir()) / "raise-diag.png"
        scout.capture(diag, window_id=window_id)
        diag_items = [i["text"] for i in scout.ocr(str(diag))["items"]]
        return {"acted": True, "raise": "clicked_raise_only", "presets": {},
                "diag": str(diag), "diag_items": diag_items}
    chosen = multiplier if multiplier in presets else sorted(presets, key=float)[0]
    point = presets[chosen]
    scout.click(window_id, int(point[0]), int(point[1]))
    if control is not None:
        control.check()
    confirm = None
    for _ in range(4):
        time.sleep(wait)
        confirm = button_points(snapshot()).get("raise")
        if confirm:
            break
    if confirm:
        scout.click(window_id, int(confirm[0]), int(confirm[1]))
    return {"acted": True, "raise": "preset", "multiplier": chosen,
            "presets": list(presets)}


def run_vision(scout, profile=None, *, click=True, window_id=None, control=None,
               key=None, timeout=25, interval=1.0, on_advice=None, journal=None,
               session_id=None, decide=decide_with_vision):
    if click:
        validate_profile(profile)
        if window_id is None:
            for _ in range(60):
                try:
                    window_id = pick_window(scout)
                    break
                except ScoutError:
                    time.sleep(1)
            else:
                raise ScoutError("No hay una ventana de PPPoker visible.")
    report = on_advice or (lambda turn: print(json.dumps(turn, ensure_ascii=False), flush=True))
    if journal is not None and session_id:
        journal.append(session_id, 0, 0, "session", {
            "mode": "auto" if click else "advise", "surface": "pppoker-vision",
            "started_utc": datetime.now(timezone.utc).isoformat(),
        })
    last = 0
    try:
        while True:
            if control is not None:
                control.check()
            try:
                turn = vision_turn(scout, window_id=window_id, click=click,
                                   control=control, key=key, timeout=timeout,
                                   decide=decide)
            except SessionStopped:
                break
            except (ScoutError, OSError, ValueError) as exc:
                turn = {"acted": False, "reason": "scout_error", "error": str(exc)}
            if journal is not None and session_id and turn.get("chosen") is not None:
                last += 1
                journal.append(session_id, 0, last, "decision", turn)
            report(turn)
            if control is not None:
                control.wait(interval)
            else:
                time.sleep(interval)
    except SessionStopped:
        pass
    finally:
        if journal is not None and session_id:
            journal.append(session_id, 0, last, "session_end", {
                "status": "stopped", "ended_utc": datetime.now(timezone.utc).isoformat(),
            })
