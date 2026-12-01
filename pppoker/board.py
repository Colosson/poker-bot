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
    """Return community-card dicts ``{"rank", "suit_color", "x", "y"}``.

    The board is the densest horizontal row of single-rank letters in the
    table's middle band, which makes the reader independent of the window
    layout (the board moves when the client is resized).
    """
    if table and table.get("board_region"):
        return _board_cards_in(image, items, *table["board_region"])
    height = image.height if image is not None else 949
    width = image.width if image is not None else 1512
    y0, y1 = 0.30 * height, 0.88 * height
    x0, x1 = 0.38 * width, 0.62 * width
    rows = {}
    for item in items:
        text = (item.get("text") or "").strip()
        x, y = item.get("x", 0), item.get("y", 0)
        if (len(text) != 1 or text not in RANKS
                or not (y0 <= y <= y1) or not (x0 <= x <= x1)):
            continue
        placed = False
        for key in list(rows):
            if abs(key - y) <= 25:
                rows[key].append((x, y, text))
                placed = True
                break
        if not placed:
            rows[y] = [(x, y, text)]
    if not rows:
        return []
    best = sorted(max(rows.values(), key=len))
    cards = []
    for x, y, rank in best:
        box = (max(0, x - 4), max(0, y - 4), x + 44, y + 50)
        color = "red" if _red_fraction(image, box) > 0.02 else "black"
        cards.append({"rank": rank, "suit_color": color, "x": x, "y": y})
    return cards


def _board_cards_in(image, items, x0, y0, x1, y1):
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


<<<<<<< HEAD
def zoomed_board_cards(image, scout, table=None):
    """Re-read the board region zoomed 4x and re-OCR it (for missed ranks)."""
    import tempfile
    from pathlib import Path
    x0, y0, x1, y1 = board_region(table)
    crop = image.crop((x0, y0, x1, y1))
    crop = crop.resize(((x1 - x0) * 4, (y1 - y0) * 4), Image.Resampling.LANCZOS)
=======
def zoomed_board_cards(image, scout, table=None, anchor=None):
    """Re-read the board zoomed 6x and re-OCR it (for missed ranks).

    ``anchor`` are the cards found by the first scan; the crop hugs their row.
    """
    import tempfile
    from pathlib import Path
    if anchor:
        xs = [c["x"] for c in anchor]
        ys = [c["y"] for c in anchor]
        x0 = max(0, int(min(xs) - 30))
        y0 = max(0, int(min(ys) - 20))
        x1 = min(image.width, int(max(xs) + 80))
        y1 = min(image.height, int(max(ys) + 66))
    else:
        x0, y0, x1, y1 = board_region(table)
    factor = 6
    crop = image.crop((x0, y0, x1, y1))
    crop = crop.resize(((x1 - x0) * factor, (y1 - y0) * factor),
                       Image.Resampling.LANCZOS)
>>>>>>> feature/pppoker-control
    with tempfile.TemporaryDirectory(prefix="pppoker-board-") as tmp:
        path = Path(tmp) / "board.png"
        crop.save(path)
        items = scout.ocr(str(path))["items"]
    cards, seen = [], set()
    for item in items:
        text = (item.get("text") or "").strip()
        if len(text) != 1 or text not in RANKS:
            continue
<<<<<<< HEAD
        x = x0 + (item.get("x", 0) + item.get("w", 0) / 2) / 4
        y = y0 + (item.get("y", 0) + item.get("h", 0) / 2) / 4
        key = round(x / 24)
=======
        x = x0 + (item.get("x", 0) + item.get("w", 0) / 2) / factor
        y = y0 + (item.get("y", 0) + item.get("h", 0) / 2) / factor
        key = round(x / 26)
>>>>>>> feature/pppoker-control
        if key in seen:
            continue
        seen.add(key)
        box = (max(0, int(x) - 4), max(0, int(y) - 4), int(x) + 44, int(y) + 50)
        color = "red" if _red_fraction(image, box) > 0.02 else "black"
        cards.append({"rank": text, "suit_color": color, "x": x, "y": y})
    return sorted(cards, key=lambda c: c["x"])
