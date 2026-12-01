"""Map the PPPoker seat ring to seats: names, stacks and the dealer button.

The hero always sits bottom-centre. The ring goes clockwise: bottom-left
(seat 1, the SB when the hero is the button), top-left (2, BB), top (3, UTG),
top-right (4, HJ), bottom-right (5, CO).

The slot centres are layout-independent fractions measured on real captures.
"""

import re

POSITIONS = ["BTN", "SB", "BB", "UTG", "HJ", "CO"]
SLOTS = [
    (0.30, 0.62),  # seat 1: bottom-left
    (0.30, 0.34),  # seat 2: top-left
    (0.50, 0.26),  # seat 3: top
    (0.70, 0.34),  # seat 4: top-right
    (0.70, 0.62),  # seat 5: bottom-right
]
NAME_RE = re.compile(r"^[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9._-]{2,}$")
UI_LABELS = {
    "fold", "check", "bet", "raise", "call", "pot", "blinds", "oppsr", "ppsr",
    "empty", "pair", "high", "two", "all", "any", "texas", "bomb", "delay",
    "ante", "hand", "id", "poker", "nlh", "pot fold", "call any", "f/c",
}
NUMBER_RE = re.compile(r"^\d+(?:[.,]\d+)?$")


def _slot_of(x, y, width, height):
    fx, fy = x / width, y / height
    best, best_gap = None, None
    for index, (sx, sy) in enumerate(SLOTS):
        gap = ((fx - sx) ** 2 + (fy - sy) ** 2) ** 0.5
        if best_gap is None or gap < best_gap:
            best, best_gap = index + 1, gap
    return best, best_gap


def _in_ring(x, y, width, height):
    fx, fy = x / width, y / height
    return 0.12 <= fx <= 0.88 and 0.18 <= fy <= 0.78


def read_ring(items, width, height):
    """Return ``{"seats": {seat: {"name":..., "stack":...}}, "button_seat":...,
    "position":...}`` or ``None`` when the ring cannot be mapped confidently.

    ``items`` are the OCR items of the table capture. The hero (seat 0) is not
    part of the returned seats: their data lives elsewhere.
    """
    width = width or 1920
    height = height or 1080
    names = []
    numbers = []
    button = None
    for item in items:
        text = (item.get("text") or "").strip()
        low = text.lower()
        x, y = item.get("x", 0), item.get("y", 0)
        if low == "d" or low == "btn":
            button = (x, y)
            continue
        if not _in_ring(x, y, width, height):
            continue
        if NAME_RE.match(text) and low not in UI_LABELS:
            names.append((x, y, text))
        elif NUMBER_RE.match(text):
            numbers.append((x, y, text))
    if len(names) < 3:
        return None
    seats = {}
    for x, y, name in names:
        seat, gap = _slot_of(x, y, width, height)
        if gap > 0.16:
            continue
        # The stack is the closest number below the name (within ~60px). A
        # name without a readable stack is unreliable (UI text, panel, etc.).
        stack = None
        for nx, ny, value in numbers:
            if abs(nx - x) <= 90 and 15 <= ny - y <= 65:
                stack = float(value.replace(",", "."))
                break
        if stack is None:
            continue
        seats.setdefault(seat, {"name": name, "stack": stack})
    if len(seats) < 3:
        return None
    button_seat = None
    if button:
        button_seat, gap = _slot_of(button[0], button[1], width, height)
        if gap > 0.20:
            button_seat = None
    position = POSITIONS[(-button_seat) % 6] if button_seat else None
    return {"seats": seats, "button_seat": button_seat, "position": position}
