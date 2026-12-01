"""Turn PPPoker OCR items into the table fields the policies need (first pass).

The Vision OCR in the native scout returns items of ``{text, x, y, w, h, conf}``
in logical pixel coordinates (top-left origin). This module extracts the fields
that PPPoker renders as text: blinds, ante, pot, the call amount, the action
buttons and the hero's hole cards (shown as text such as ``5d 6h``). Board cards
and per-seat stacks are layered on in ``reader.py`` once the flop/turn/river
captures are available.
"""

import re

RANKS = r"(?:10|[2-9TJQKA])"
SUITS = r"[cdhs]"
CARD_RE = re.compile(rf"{RANKS}{SUITS}", re.IGNORECASE)

# Hero action buttons sit at the bottom of the table; the same words ("Check",
# "Fold", "All-in"…) appear next to seats as action labels and must be ignored.
BUTTON_Y_MIN = 850

# The hero's hole cards are the two face-up cards at the bottom. Anything in the
# header strip (y < 780) — e.g. the bonus-timer "5d 6h" — is not a hole card.
HERO_CARDS_Y_MIN = 780

# Button labels that do not carry an explicit amount (and are not "Call N").
PASSIVE_BUTTONS = {"f/c", "fold", "check", "all-in", "all in"}
FREE_BUTTONS = {"call any", "raise", "raise to", "bet", "allin", "all in"}


def _number(text):
    cleaned = (text or "").replace(",", "").strip()
    match = re.search(r"\d+(?:\.\d+)?", cleaned)
    if not match:
        return None
    value = match.group(0)
    return float(value) if "." in value else int(value)


def parse_table(items):
    """Parse OCR items into a partial view. Missing keys mean "not yet read"."""
    result = {"buttons": [], "hero_cards": []}
    card_items = []  # (x, [cards in text order]) for bottom-region hole cards
    for item in items:
        text = (item.get("text") or "").strip()
        low = text.lower()
        y = item.get("y", 0)
        x = item.get("x", 0)
        if low.startswith("blinds:"):
            m = re.search(r"([\d.,]+)\s*/\s*([\d.,]+)(?:\s*ante\s*:\s*([\d.,]+))?", low)
            if m:
                result["blinds"] = {"small": _number(m.group(1)),
                                    "big": _number(m.group(2)),
                                    "ante": _number(m.group(3))}
        elif low.startswith("pot:"):
            result["pot"] = _number(text)
            result["pot_raw"] = text
        elif y >= BUTTON_Y_MIN and low.startswith("call") and not low.startswith("call any"):
            result["to_call"] = _number(text)
            result["buttons"].append({"text": text, "amount": _number(text)})
        elif y >= BUTTON_Y_MIN and (
                low in PASSIVE_BUTTONS or any(low.startswith(p) for p in FREE_BUTTONS)):
            result["buttons"].append({"text": text, "amount": _number(text)})
        if y >= HERO_CARDS_Y_MIN and y < BUTTON_Y_MIN:
            found = CARD_RE.findall(text)
            if found:
                card_items.append((x, found))
    seen = set()
    hero = []
    for _, found in sorted(card_items):
        for card in found:
            if card not in seen:
                seen.add(card)
                hero.append(card)
    result["hero_cards"] = hero[:2]
    return result


DESCRIPTIONS = {
    "fold": "Fold: release the hand and invest no more.",
    "fold_to_check": "Fold if facing a bet, otherwise check.",
    "check": "Check: pass without betting.",
    "call": "Call: match the current bet.",
    "bet": "Bet: make a bet.",
    "raise": "Raise: increase the bet.",
    "allin": "All-in: bet the entire stack.",
}


def _action_id(low):
    """Map a normalized button label to its clickable action family."""
    if low == "fold":
        return "fold"
    if low == "f/c":
        return "fold_to_check"
    if low == "check":
        return "check"
    if low.startswith("call") and not low.startswith("call any"):
        return "call"
    if low == "bet":
        return "bet"
    if low.startswith("raise"):
        return "raise"
    if low in ("all-in", "all in", "allin"):
        return "allin"
    # "Call Any" is a pre-select button, not a clickable action.
    return None


def _button_y_min(height):
    """Bottom band where size presets appear (layout-agnostic)."""
    return BUTTON_Y_MIN if height is None else int(height * 0.72)


def _button_row_items(items, height=None):
    """Return the button items of the bottom-most button row.

    The action row sits at the bottom of the window, but its exact band
    depends on the client layout (it moves with the window size), so we take
    the lowest row of button-shaped texts instead of a fixed band.
    """
    y_floor = 0.72 * height if height else 620
    rows = {}
    for item in items:
        text = (item.get("text") or "").strip()
        low = text.lower()
        y = item.get("y", 0)
        if y < y_floor or _action_id(low) is None:
            continue
        placed = False
        for key in list(rows):
            if abs(key - y) <= 30:
                rows[key].append(item)
                placed = True
                break
        if not placed:
            rows[y] = [item]
    if not rows:
        return []
    row = rows[max(rows)]
    if len(row) == 1 and _action_id((row[0].get("text") or "").strip().lower()) == "fold":
        return []  # a lone "Fold" near the avatar is a label, not a button
    return row


def legal_actions(items, height=None):
    """Map the bottom-most button row to ``{action_id: description}``.

    The ids are the clickable families the vision model may choose among, so a
    single button such as PPPoker's ``F/C`` stays one family rather than two.
    """
    legal = {}
    for item in _button_row_items(items, height):
        text = (item.get("text") or "").strip()
        low = text.lower()
        action = _action_id(low)
        if not action or action in legal:
            continue
        if action == "call":
            legal[action] = f"Call: match the current bet ({text})."
        else:
            legal[action] = DESCRIPTIONS[action]
    return legal


def button_points(items, height=None):
    """Return ``{action_id: (cx, cy)}`` click points for the bottom button row."""
    points = {}
    for item in _button_row_items(items, height):
        text = (item.get("text") or "").strip()
        low = text.lower()
        action = _action_id(low)
        if action:
            cx = item.get("x", 0) + item.get("w", 0) / 2
            cy = item.get("y", 0) + item.get("h", 0) / 2
            points[action] = (cx, cy)
    return points


SIZE_PRESET_RE = re.compile(r"^(\d+(?:\.\d+)?)x$", re.IGNORECASE)
POT_FRACTION_RE = re.compile(r"^(\d+)/(\d+)$")


def size_presets(items, height=None):
    """Return ``{label: (cx, cy)}`` for the bet/raise size preset buttons.

    PPPoker shows two kinds of preset:
      * multiplier presets (``2x``, ``2.5x``, ``3x``, ``4x``) when raising
        into an existing bet, and
      * pot-fraction presets (``1/3``, ``1/2``, ``2/3``, ``Pot``) when opening
        the betting.
    """
    y_min = _button_y_min(height)
    presets = {}
    for item in items:
        text = (item.get("text") or "").strip()
        low = text.lower()
        if item.get("y", 0) < y_min:
            continue
        if SIZE_PRESET_RE.match(text) or POT_FRACTION_RE.match(text) or low == "pot":
            cx = item.get("x", 0) + item.get("w", 0) / 2
            cy = item.get("y", 0) + item.get("h", 0) / 2
            presets[low] = (cx, cy)
    return presets


def raise_presets(items):
    """Back-compat alias: return only the multiplier presets (labels without x)."""
    return {k.rstrip("x"): v for k, v in size_presets(items).items() if k.endswith("x")}


TURN_TIMER_RE = re.compile(r"^\d{1,2}:\d{2}$")


def is_hero_turn(items):
    """True when a turn timer is visible, not just the pre-select buttons.

    PPPoker shows Fold/Check/Call as pre-select buttons before the hero's turn.
    The turn itself is signalled by a countdown timer (``00:15``) or a ``Delay``
    (time bank) indicator, so act only when one of those is present.
    """
    for item in items:
        text = (item.get("text") or "").strip()
        low = text.lower()
        if TURN_TIMER_RE.match(text) or low.startswith("delay"):
            return True
    return False


NUMERIC_RE = re.compile(r"^\d+(?:\.\d+)?$")


def dealer_button(items):
    """Return the (x, y) of the dealer button marker, or None."""
    for item in items:
        text = (item.get("text") or "").strip()
        if text in ("D", "D:", "BTN", "Dealer", "DEALER"):
            return (item.get("x", 0), item.get("y", 0))
    return None


def hero_stack(items, width=None, height=None):
    """Return the hero's stack: the number right below their name (bottom center)."""
    if not width or not height:
        return None
    candidates = []
    for item in items:
        text = (item.get("text") or "").strip()
        x, y = item.get("x", 0), item.get("y", 0)
        if (0.44 * width <= x <= 0.56 * width
                and 0.84 * height <= y <= 0.92 * height
                and NUMERIC_RE.match(text)):
            candidates.append((y, _number(text)))
    if not candidates:
        return None
    return max(candidates, key=lambda c: c[0])[1]
