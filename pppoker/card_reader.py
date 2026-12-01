"""Read the hero's two hole cards by cropping, upscaling and OCRing them.

The hero's cards are rendered as small text bottom-left of the table, which the
full-screen OCR reads poorly ("10" without suit, and "10s" often read as "20s").
Cropping and upscaling that region, then OCRing it, gives far better results.
"""

import re
import tempfile
from pathlib import Path

from PIL import Image

from table.engine import RANKS

# Fractions of the table image where the hero's two cards sit (bottom-left).
HERO_CARDS_BOX = (0.30, 0.72, 0.55, 0.95)

_RANK = r"(?:10|[2-9TJQKA])"
_SUIT = r"[cdhs]"
_CARD_RE = re.compile(rf"{_RANK}{_SUIT}", re.IGNORECASE)
_RANK_ONLY_RE = re.compile(rf"^{_RANK}$", re.IGNORECASE)


def _normalize(text):
    # Common Vision OCR misreads on this small card text.
    out = text.replace("20", "10")  # "1" in "10" read as "2"
    out = out.replace("1O", "10").replace("lO", "10")  # "1" read as "l", "0" as "O"
    out = out.replace("O", "Q").replace("o", "q")
    # Ten is "T" in the repo's card code alphabet.
    out = out.replace("10", "T")
    return out


def read_hero_cards(image, scout, *, upscale=6):
    """Return up to two card codes (e.g. ``['T', 'Ts']``) from the hero area.

    ``scout`` is a PPPokerScout used to OCR the upscaled crop. Returns an empty
    list when the cards cannot be read.
    """
    w, h = image.size
    x0, y0, x1, y1 = HERO_CARDS_BOX
    crop = image.crop((int(w * x0), int(h * y0), int(w * x1), int(h * y1)))
    crop = crop.resize((crop.width * upscale, crop.height * upscale),
                       Image.Resampling.LANCZOS)
    with tempfile.TemporaryDirectory(prefix="pppoker-cards-") as tmp:
        path = Path(tmp) / "cards.png"
        crop.save(path)
        items = scout.ocr(str(path))["items"]
    cards = []
    for item in items:
        text = _normalize((item.get("text") or "").strip())
        if _RANK_ONLY_RE.match(text):
            cards.append(text.upper())
        for match in _CARD_RE.findall(text):
            cards.append(match[:-1].upper() + match[-1].lower())
    seen, out = set(), []
    for card in cards:
        if card not in seen:
            seen.add(card)
            out.append(card)
    return out[:2]


def hand_summary(cards):
    """Return a readable hand label such as ``pocket Ts`` or ``AK``."""
    if len(cards) < 2:
        return None
    r0, r1 = cards[0][0], cards[1][0]
    if r0 == r1:
        return f"pocket {r0}s"
    hi, lo = sorted([r0, r1], key=lambda r: RANKS.index(r), reverse=True)
    return f"{hi}{lo}"
