"""Read the community cards from a PPPoker capture.

Robust approach: the board cards are white rectangles with a colored rank,
sitting between the ``Pot:`` text and the ``ID:`` text of the table. We find
those rectangles by pixel runs (independent of the window layout), OCR each
card's rank and classify its suit colour.
"""

from PIL import Image

RANKS = set("23456789TJQKA")


def board_region(table=None):
    """Back-compat: profile-provided board region, or None for visual detection."""
    if table and table.get("board_region"):
        return tuple(table["board_region"])
    return None


def _red_fraction(image, box):
    crop = image.crop(box).convert("RGB")
    px = list(crop.getdata())
    if not px:
        return 0.0
    red = sum(1 for r, g, b in px if r > 140 and r - g > 60 and r - b > 60)
    return red / len(px)


def _anchors(items, height, width):
    """Return the (y0, y1) band between the Pot: text and the ID: text."""
    pot_y = id_y = None
    for item in items:
        low = (item.get("text") or "").strip().lower()
        if pot_y is None and low.startswith("pot:"):
            pot_y = item.get("y", 0)
        elif id_y is None and low.startswith("id:"):
            id_y = item.get("y", 0)
    y0 = int(pot_y + 8) if pot_y else int(0.28 * height)
    y1 = int(id_y) if id_y else int(0.80 * height)
    return y0, y1


def _white_cards(image, y0, y1):
    """Card rectangles in the band, via red-channel run clustering.

    The cards are white with a coloured rank: the red channel is bright for
    both (white and red suits), so the card becomes a solid block regardless
    of its suit, and scales with the window.
    """
    red = image.convert("RGB").getchannel("R")
    runs = []
    for y in range(max(0, int(y0)), min(image.height, int(y1)), 2):
        row = red.crop((0, y, image.width, y + 1)).tobytes()
        start = None
        for x, value in enumerate(row):
            if value > 160 and start is None:
                start = x
            elif value <= 160 and start is not None:
                if 20 <= x - start <= 250:
                    runs.append((y, start, x))
                start = None
        if start is not None and 20 <= image.width - start <= 250:
            runs.append((y, start, image.width))
    groups = []
    for run in sorted(runs):
        y, x0, x1 = run
        for group in groups:
            gy0, gy1, gx0, gx1 = group
            if (y - gy1 <= 12 and max(x0, gx0) < min(x1, gx1)
                    and min(x1, gx1) - max(x0, gx0) >= 12):
                group[1] = y
                group[2] = min(x0, gx0)
                group[3] = max(x1, gx1)
                break
        else:
            groups.append([y, y, x0, x1])
    cards = []
    for gy0, gy1, gx0, gx1 in groups:
        gh = gy1 - gy0
        gw = gx1 - gx0
        if 28 <= gh <= 260 and 22 <= gw <= 220 and gh * 0.45 <= gw <= gh * 1.5:
            cards.append((gx0, gy0, gx1, gy1))
    cards.sort(key=lambda c: c[0])
    if not cards:
        return []
    # The board is one horizontal row: keep the y-cluster with the most cards.
    clusters = []
    for card in cards:
        for cluster in clusters:
            if abs(cluster[0][1] - card[1]) <= 60:
                cluster.append(card)
                break
        else:
            clusters.append([card])
    return sorted(max(clusters, key=len), key=lambda c: c[0])


def board_cards(image, items, table=None, exclude=None):
    """Return community-card dicts ``{"rank", "suit_color", "x", "y", "box"}``."""
    region = board_region(table)
    if region:
        return _board_cards_in(image, items, *region)
    y0, y1 = _anchors(items, image.height, image.width)
    rects = _white_cards(image, y0, y1)
    cards = []
    for rx0, ry0, rx1, ry1 in rects:
        rank = None
        for item in items:
            text = (item.get("text") or "").strip()
            x, y = item.get("x", 0), item.get("y", 0)
            if (len(text) == 1 and text in RANKS
                    and rx0 - 8 <= x <= rx1 + 8 and ry0 - 8 <= y <= ry1 + 8):
                rank = text
                break
        if exclude and any(rx0 - 45 <= hx <= rx1 + 45 and ry0 - 45 <= hy <= ry1 + 45
                           for hx, hy in exclude):
            continue
        color = "red" if _red_fraction(image, (rx0, ry0, rx1, ry1)) > 0.04 else "black"
        cards.append({"rank": rank or "?", "suit_color": color,
                      "x": (rx0 + rx1) / 2, "y": (ry0 + ry1) / 2,
                      "box": (rx0, ry0, rx1, ry1)})
    return sorted(cards, key=lambda c: c["x"])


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


def zoomed_board_cards(image, scout, table=None, anchor=None):
    """OCR each board card's rectangle individually (zoomed 6x) for missed ranks."""
    import tempfile
    from pathlib import Path
    rects = [c["box"] for c in anchor if c.get("box")] if anchor else []
    if not rects:
        y0, y1 = _anchors([], image.height, image.width)
        rects = _white_cards(image, y0, y1)
    cards = []
    for index, (rx0, ry0, rx1, ry1) in enumerate(rects):
        pad = 6
        crop = image.crop((max(0, rx0 - pad), max(0, ry0 - pad),
                           min(image.width, rx1 + pad), min(image.height, ry1 + pad)))
        factor = 6
        crop = crop.resize((crop.width * factor, crop.height * factor),
                           Image.Resampling.LANCZOS)
        with tempfile.TemporaryDirectory(prefix="pppoker-card-") as tmp:
            path = Path(tmp) / f"card-{index}.png"
            crop.save(path)
            items = scout.ocr(str(path))["items"]
        rank = None
        for item in items:
            text = (item.get("text") or "").strip()
            if len(text) == 1 and text in RANKS:
                rank = text
                break
        if rank is None:
            continue
        color = "red" if _red_fraction(image, (rx0, ry0, rx1, ry1)) > 0.04 else "black"
        cards.append({"rank": rank, "suit_color": color,
                      "x": (rx0 + rx1) / 2, "y": (ry0 + ry1) / 2,
                      "box": (rx0, ry0, rx1, ry1)})
    return sorted(cards, key=lambda c: c["x"])
