"""Classify a card's suit (♠♥♦♣) from its pip, by color and top shape.

Simple and fast: color splits red (♥/♦) from black (♠/♣); the pip's top shape
splits "pointed" (♠, ♦) from "cleft/lobed" (♥, ♣).
"""

import numpy as np
from PIL import Image


def _color_mask(a):
    r = a[:, :, 0].astype(int)
    g = a[:, :, 1].astype(int)
    b = a[:, :, 2].astype(int)
    red = (r > 140) & (r - g > 50) & (r - b > 50)
    dark = (r < 90) & (g < 90) & (b < 90)
    if red.sum() >= dark.sum():
        return "red", red
    return "black", dark


def classify_suit(card):
    """Return ``(suit, color)`` for a cropped single-card RGB image.

    ``suit`` is one of ``s/h/d/c`` or ``None`` when it cannot be read.
    """
    if not isinstance(card, Image.Image):
        card = Image.fromarray(card)
    a = np.array(card.convert("RGB"))
    color, mask = _color_mask(a)
    ys, xs = np.where(mask)
    if len(xs) < 20:
        return None, color
    # The rank is the top block of colored pixels; the pip sits below it.
    top = ys.min()
    split = top + int((ys.max() - top) * 0.5)
    lower = mask.copy()
    lower[:split, :] = False
    ys2, xs2 = np.where(lower)
    if len(xs2) < 10:
        return None, color
    ptop, pbot = ys2.min(), ys2.max()
    height = max(1, pbot - ptop + 1)
    top_band = lower[ptop:ptop + height // 4, :].any(axis=0).sum()
    mid_band = lower[ptop + height // 4:ptop + 3 * height // 4, :].any(axis=0).sum()
    pointy = top_band < mid_band * 0.7  # narrow at the top: spade/diamond
    if color == "red":
        suit = "d" if pointy else "h"
    else:
        suit = "s" if pointy else "c"
    return suit, color
