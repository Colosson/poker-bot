"""Read the community cards from a PPPoker capture (best effort).

Board cards are small white rectangles near the table center. The rank is text
and OCR-able; the suit is a graphical pip, so we classify it as red or black
from the card's pixels. Exact suit (heart vs diamond, spade vs club) needs a
richer calibration set and is left for a follow-up.
"""

from PIL import Image

RANKS = set("23456789TJQKA")


def board_region(table=None):
    """Return the (x0, y0, x1, y1) box containing the community cards."""
    if table and table.get("board_region"):
        return tuple(table["board_region"])
    return (650, 690, 980, 840)


def _red_fraction(image, box):
    crop = image.crop(box).convert("RGB")
    px = list(crop.getdata())
    if not px:
        return 0.0
    red = sum(1 for r, g, b in px if r > 140 and r - g > 60 and r - b > 60)
    return red / len(px)


def board_cards(image, items, table=None):
    """Return community-card dicts ``{"rank", "suit_color", "x", "y"}``."""
    x0, y0, x1, y1 = board_region(table)
    ranks = []
    for item in items:
        text = (item.get("text") or "").strip()
        x, y = item.get("x", 0), item.get("y", 0)
        if x0 <= x <= x1 and y0 <= y <= y1 and len(text) == 1 and text in RANKS:
            ranks.append((x, y, text))
    ranks.sort()
    cards = []
    for x, y, rank in ranks:
        box = (max(0, x - 4), max(0, y - 4), x + 44, y + 50)
        color = "red" if _red_fraction(image, box) > 0.02 else "black"
        cards.append({"rank": rank, "suit_color": color, "x": x, "y": y})
    return cards


def zoomed_board_cards(image, scout, table=None):
    """Re-read the board region zoomed 4x and re-OCR it (for missed ranks)."""
    import tempfile
    from pathlib import Path
    x0, y0, x1, y1 = board_region(table)
    crop = image.crop((x0, y0, x1, y1))
    crop = crop.resize(((x1 - x0) * 4, (y1 - y0) * 4), Image.Resampling.LANCZOS)
    with tempfile.TemporaryDirectory(prefix="pppoker-board-") as tmp:
        path = Path(tmp) / "board.png"
        crop.save(path)
        items = scout.ocr(str(path))["items"]
    cards, seen = [], set()
    for item in items:
        text = (item.get("text") or "").strip()
        if len(text) != 1 or text not in RANKS:
            continue
        x = x0 + (item.get("x", 0) + item.get("w", 0) / 2) / 4
        y = y0 + (item.get("y", 0) + item.get("h", 0) / 2) / 4
        key = round(x / 24)
        if key in seen:
            continue
        seen.add(key)
        box = (max(0, int(x) - 4), max(0, int(y) - 4), int(x) + 44, int(y) + 50)
        color = "red" if _red_fraction(image, box) > 0.02 else "black"
        cards.append({"rank": text, "suit_color": color, "x": x, "y": y})
    return sorted(cards, key=lambda c: c["x"])
