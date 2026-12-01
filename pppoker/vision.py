"""Vision-driven turn and loop for PPPoker.

The loop is: capture → OCR (legal buttons) → Jev vision decides → re-verify →
click. Advisory mode (click=False) only recommends. Auto mode requires the
same consented club profile as ``auto.run``.
"""

import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from .auto import SessionStopped, StopControl, pick_window, validate_profile
from .jev_vision import decide_with_vision
from .board import board_cards
from .card_reader import hand_summary, read_hero_cards
from .local_strategy import local_preflop
from .parse import button_points, hero_stack, legal_actions, parse_table, size_presets
from .reviewer import review_decision
from .scout import ScoutError


def vision_turn(scout, *, window_id=None, click=True, control=None, key=None,
                timeout=25, decide=decide_with_vision, review=review_decision):
    """Capture, OCR, decide with Jev vision, and (optionally) click once."""
    with tempfile.TemporaryDirectory(prefix="pppoker-vision-") as tmp:
        tmp = Path(tmp)

        def capture(name):
            path = tmp / name
            scout.capture(path, window_id=window_id)
            return path

        path = capture("mesa.png")
        ocr = scout.ocr(str(path))
        items = ocr["items"]
        height = ocr.get("height")
        legal = legal_actions(items, height=height)
        result = {"acted": False, "chosen": None, "legal": legal}
        parsed = parse_table(items)
        result["context"] = {k: parsed[k] for k in ("pot", "to_call", "blinds", "hero_cards") if k in parsed}
        if not legal:
            result["reason"] = "not_hero_turn"
            return result
        # Only "fold" detected is almost always an OCR miss (the call/all-in
        # button was not read), so re-read once instead of acting blind.
        if set(legal) == {"fold"}:
            retry_path = capture("releer.png")
            retry_ocr = scout.ocr(str(retry_path))
            retry_items = retry_ocr["items"]
            retry_height = retry_ocr.get("height")
            retry_legal = legal_actions(retry_items, height=retry_height)
            if set(retry_legal) != {"fold"}:
                items, height, legal = retry_items, retry_height, retry_legal
                parsed = parse_table(items)
                result["legal"] = legal
                result["context"] = {k: parsed[k] for k in ("pot", "to_call", "blinds", "hero_cards") if k in parsed}
            else:
                result["reason"] = "fold_only_suspect"
                return result
        # Pre-select state: only generic F/C + Check buttons (no specific action).
        if not (set(legal) & {"fold", "call", "bet", "raise", "allin"}):
            result["reason"] = "pre_select"
            return result
        # When checking is free, folding is dominated: never offer fold.
        decision_legal = legal
        if "check" in legal and not parsed.get("to_call"):
            decision_legal = {k: v for k, v in legal.items() if k != "fold"}
        with Image.open(path) as im:
            image = im.convert("RGB")
            board = board_cards(image, items)
            hero_cards = read_hero_cards(image, scout)
        context = dict(parsed)
        if hero_cards:
            context["hero_cards"] = hero_cards
            summary = hand_summary(hero_cards)
            if summary:
                context["hand_summary"] = summary
        if board:
            context["board"] = board
        stack = hero_stack(items, width=ocr.get("width"), height=height)
        if stack:
            context["hero_stack"] = stack
            big = (parsed.get("blinds") or {}).get("big")
            if big:
                context["depth_bb"] = round(stack / big, 1)
        if hero_cards:
            local = local_preflop(hero_cards, depth_bb=context.get("depth_bb"))
            if local:
                context["local"] = local
        if context.get("to_call") and context.get("pot"):
            context["call_pot_odds"] = round(
                context["to_call"] / (context["pot"] + context["to_call"]), 3)
        result["context"] = context
        receipt = decide(image, decision_legal, key=key, timeout=timeout, context=context)
        result.update(receipt)
        chosen = receipt.get("chosen")
        if chosen is None:
            result["reason"] = "vision_fallback"
            return result
        if os.environ.get("PPOKER_REVIEW", "0").lower() in ("1", "on", "yes", "true"):
            try:
                review_receipt = review(context, decision_legal, chosen, timeout=15)
            except (ValueError, OSError):
                review_receipt = {"request_attempted": False, "verdict": None,
                                  "override": None, "fallback": "no_key"}
        else:
            review_receipt = {"request_attempted": False, "verdict": None,
                              "override": None, "fallback": "disabled"}
        result["review"] = review_receipt
        override = review_receipt.get("override")
        if override and override != chosen and override in decision_legal:
            result["review_overrode"] = chosen
            chosen = override
            result["chosen"] = chosen
        if not click:
            result["reason"] = "advisory"
            return result
        if control is not None:
            control.check()
        fresh_path = capture("reverifica.png")
        fresh_ocr = scout.ocr(str(fresh_path))
        fresh_items = fresh_ocr["items"]
        fresh_height = fresh_ocr.get("height")
        if legal_actions(fresh_items, height=fresh_height) != legal:
            result["reason"] = "table_changed"
            return result
        point = button_points(fresh_items, height=fresh_height).get(chosen)
        if point is None:
            result["reason"] = "no_click_point"
            return result
        if chosen in ("bet", "raise"):
            default_size = "2/3" if chosen == "bet" else "3x"
            exec_result = execute_raise(scout, window_id, raise_point=point,
                                        control=control, size=default_size)
            result["acted"] = True
            result["raise"] = exec_result
        else:
            scout.click(window_id, int(point[0]), int(point[1]))
            result.update(acted=True, point=point, window_id=window_id)
        return result


def execute_raise(scout, window_id, *, raise_point, size=None, control=None,
                  wait=0.35):
    """Click Raise/Bet, pick a size preset, and confirm.

    ``raise_point`` is the (x, y) of the Raise/Bet button that opens the panel.
    ``size`` is an optional preset label such as ``"2/3"`` or ``"3x"``; when
    omitted a sensible default is chosen. Reports ``clicked_raise_only`` when
    no preset is detected after opening.
    """
    scout.click(window_id, int(raise_point[0]), int(raise_point[1]))

    def snapshot():
        with tempfile.TemporaryDirectory(prefix="pppoker-raise-") as tmp:
            path = Path(tmp) / "panel.png"
            scout.capture(path, window_id=window_id)
            ocr = scout.ocr(str(path))
            return ocr["items"], ocr.get("height")

    # The size panel takes a moment to appear; poll briefly for the presets.
    presets = {}
    for _ in range(6):
        time.sleep(wait)
        items, height = snapshot()
        presets = size_presets(items, height=height)
        if presets:
            break
    if not presets:
        # Diagnostic: what does the main window show right after Raise/Bet?
        diag = Path(tempfile.gettempdir()) / "raise-diag.png"
        scout.capture(diag, window_id=window_id)
        diag_items = [i["text"] for i in scout.ocr(str(diag))["items"]]
        return {"acted": True, "raise": "clicked_raise_only", "presets": {},
                "diag": str(diag), "diag_items": diag_items}
    order = ["2/3", "1/2", "3x", "2.5x", "pot", "2x", "4x", "1/3"]
    chosen = size if size in presets else next(
        (s for s in order if s in presets), sorted(presets)[0])
    point = presets[chosen]
    scout.click(window_id, int(point[0]), int(point[1]))
    if control is not None:
        control.check()
    confirm = None
    for _ in range(4):
        time.sleep(wait)
        items, height = snapshot()
        pts = button_points(items, height=height)
        confirm = pts.get("raise") or pts.get("bet")
        if confirm:
            break
    if confirm:
        scout.click(window_id, int(confirm[0]), int(confirm[1]))
    return {"acted": True, "raise": "preset", "size": chosen,
            "presets": list(presets)}


_PRESET_MULT_RE = re.compile(r"^(\d+(?:\.\d+)?)x$")
_PRESET_FRAC_RE = re.compile(r"^(\d+)/(\d+)$")


def preset_amount(label, pot, to_call):
    """Implied raise-to amount of a size preset label (chips), or None."""
    low = (label or "").lower()
    match = _PRESET_MULT_RE.match(low)
    if match:
        return float(match.group(1)) * to_call
    match = _PRESET_FRAC_RE.match(low)
    if match:
        return float(match.group(1)) / float(match.group(2)) * pot
    if low == "pot":
        return pot
    return None


def preset_for_target(presets, target, pot, to_call, stack, threshold=0.9):
    """Pick the size preset whose implied amount is closest to ``target``."""
    if not presets:
        return None
    if target >= threshold * stack and "allin" in presets:
        return "allin"
    best, best_gap = None, None
    for label in presets:
        amount = preset_amount(label, pot, to_call)
        if amount is None:
            continue
        gap = abs(amount - target)
        if best_gap is None or gap < best_gap:
            best, best_gap = label, gap
    return best


def execute_engine_raise(scout, window_id, *, raise_point, target, pot, to_call,
                         stack, control=None, wait=0.35):
    """Click Raise/Bet and pick the preset closest to the engine's target."""
    scout.click(window_id, int(raise_point[0]), int(raise_point[1]))

    def snapshot():
        with tempfile.TemporaryDirectory(prefix="pppoker-raise-") as tmp:
            path = Path(tmp) / "panel.png"
            scout.capture(path, window_id=window_id)
            ocr = scout.ocr(str(path))
            return ocr["items"], ocr.get("height")

    presets = {}
    for _ in range(6):
        time.sleep(wait)
        items, height = snapshot()
        presets = size_presets(items, height=height)
        if presets:
            break
    if not presets:
        return {"acted": True, "raise": "clicked_raise_only", "presets": {},
                "target": target}
    chosen = preset_for_target(presets, target, pot, to_call, stack)
    if chosen is None:
        return {"acted": True, "raise": "no_preset_for_target", "target": target,
                "presets": list(presets)}
    point = presets[chosen]
    scout.click(window_id, int(point[0]), int(point[1]))
    if control is not None:
        control.check()
    confirm = None
    for _ in range(4):
        time.sleep(wait)
        items, height = snapshot()
        pts = button_points(items, height=height)
        confirm = pts.get("raise") or pts.get("bet")
        if confirm:
            break
    if confirm:
        scout.click(window_id, int(confirm[0]), int(confirm[1]))
    return {"acted": True, "raise": "preset", "size": chosen, "target": target,
            "presets": list(presets)}


def run_vision(scout, profile=None, *, click=True, window_id=None, control=None,
               key=None, timeout=25, interval=1.0, on_advice=None, journal=None,
               session_id=None, decide=decide_with_vision, review=review_decision):
    if click:
        validate_profile(profile)
        if window_id is None:
            announced = False
            while True:
                try:
                    window_id = pick_window(scout)
                    break
                except ScoutError:
                    if not announced:
                        print("Esperando a que la ventana de PPPoker esté al frente…", flush=True)
                        announced = True
                    time.sleep(1)
    report = on_advice or (lambda turn: print(json.dumps(turn, ensure_ascii=False), flush=True))
    if journal is not None and session_id:
        journal.append(session_id, 0, 0, "session", {
            "mode": "auto" if click else "advise", "surface": "pppoker-vision",
            "started_utc": datetime.now(timezone.utc).isoformat(),
        })
    last = 0
    cooldown_until = 0.0
    COOLDOWN = 6.0
    try:
        while True:
            if control is not None:
                control.check()
            if time.monotonic() < cooldown_until:
                if control is not None:
                    control.wait(interval)
                else:
                    time.sleep(interval)
                continue
            try:
                turn = vision_turn(scout, window_id=window_id, click=click,
                                   control=control, key=key, timeout=timeout,
                                   decide=decide, review=review)
            except SessionStopped:
                break
            except (ScoutError, OSError, ValueError) as exc:
                turn = {"acted": False, "reason": "scout_error", "error": str(exc)}
            if turn.get("acted"):
                cooldown_until = time.monotonic() + COOLDOWN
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
