"""Engine raise executor: clicks Raise/Bet and picks the preset closest to the
engine's target size.

The vision decision loop (Jev decides by looking at the table) lived here and
was removed: the local engine decides everything; Jev only reads.
"""

import re
import tempfile
import time
from pathlib import Path

from .parse import _number, button_points, size_presets

_PRESET_MULT_RE = re.compile(r"^(\d+(?:\.\d+)?)x$")
_PRESET_FRAC_RE = re.compile(r"^(\d+)/(\d+)$")


def preset_amount(label, pot, to_call, hero_street=0):
    """Implied raise-to amount of a size preset label, or None.

    Multipliers (``2x``...) apply to the current bet (``to_call + hero_street``,
    the same base the reader uses for the legal menu); fractions apply to the
    pot. Units match the client's display units (real money).
    """
    low = (label or "").lower()
    match = _PRESET_MULT_RE.match(low)
    if match:
        return float(match.group(1)) * (to_call + hero_street)
    match = _PRESET_FRAC_RE.match(low)
    if match:
        return float(match.group(1)) / float(match.group(2)) * pot
    if low == "pot":
        return pot
    return None


def preset_for_target(presets, target, pot, to_call, stack, hero_street=0,
                      threshold=0.9):
    """Pick the size preset whose implied amount is closest to ``target``."""
    if not presets:
        return None
    if target >= threshold * stack and "allin" in presets:
        return "allin"
    best, best_gap = None, None
    for label in presets:
        amount = preset_amount(label, pot, to_call, hero_street)
        if amount is None:
            continue
        gap = abs(amount - target)
        if best_gap is None or gap < best_gap:
            best, best_gap = label, gap
    return best


def _panel_amount(items):
    """The actual amount shown on the raise panel's confirm label, or None."""
    for item in items:
        low = (item.get("text") or "").strip().lower()
        if low.startswith("raise") or low.startswith("bet"):
            value = _number(low)
            if value is not None:
                return value
    return None


def execute_engine_raise(scout, window_id, *, raise_point, target, pot, to_call,
                         stack, control=None, wait=0.35, hero_street=0):
    """Click Raise/Bet and pick the preset closest to the engine's target.

    After picking, the panel's displayed amount is read back and one
    correction is made when it deviates from the target (the client's own
    preset semantics are the ground truth). Reports the actual amount.
    """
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
    chosen = preset_for_target(presets, target, pot, to_call, stack,
                               hero_street=hero_street)
    if chosen is None:
        return {"acted": True, "raise": "no_preset_for_target", "target": target,
                "presets": list(presets)}

    def click_preset(label):
        scout.click(window_id, int(presets[label][0]), int(presets[label][1]))
        if control is not None:
            control.check()
        time.sleep(wait)
        panel_items, _ = snapshot()
        return _panel_amount(panel_items)

    actual = click_preset(chosen)
    # One correction: the client's presets may not match the implied formula.
    if actual is not None and abs(actual - target) > max(0.20 * target, to_call):
        ranked = sorted((label for label in presets
                         if preset_amount(label, pot, to_call, hero_street) is not None),
                        key=lambda label: preset_amount(label, pot, to_call, hero_street))
        corrected = next((label for label in ranked
                          if abs((preset_amount(label, pot, to_call, hero_street) or 0)
                                 - (target + (target - actual))) < abs(actual - target) / 2),
                         None)
        if corrected is not None and corrected != chosen:
            actual = click_preset(corrected)
            chosen = corrected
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
            "amount": actual, "presets": list(presets)}
