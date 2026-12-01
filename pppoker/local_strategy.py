"""Bridge the repo's own strategy engine into the vision decision context.

The local engine already knows basic poker: position-aware opening ranges,
169-hand preflop equity, SPR. We compute those here and hand them to Jev as
structured guidance instead of re-teaching basic poker in the prompt.
"""

from cash_strategy.short_stack import opening_frequency
from strategy.preflop import lookup
from table.engine import RANKS

POSITIONS = ("BTN", "SB", "BB", "UTG", "HJ", "CO", "BTN/SB")


def hand_class(cards):
    """Return the engine's hand class ("TT", "AKo", "T9s") from card codes.

    Handles rank-only cards (suit unknown) by assuming offsuit for non-pairs.
    """
    if len(cards) < 2:
        return None
    r0, r1 = cards[0][0], cards[1][0]
    if r0 == r1:
        return r0 + r1
    hi, lo = sorted([r0, r1], key=lambda r: RANKS.index(r), reverse=True)
    suited = (len(cards[0]) > 1 and len(cards[1]) > 1
              and cards[0][1] == cards[1][1])
    return hi + lo + ("s" if suited else "o")


def local_preflop(cards, position=None, depth_bb=None):
    """Return the local engine's preflop guidance, or None when cards are unknown."""
    hc = hand_class(cards)
    if not hc:
        return None
    out = {"hand_class": hc}
    for opponents in (1, 3):
        try:
            out[f"equity_vs_{opponents}"] = round(lookup(hc, opponents), 3)
        except (KeyError, ValueError):
            pass
    if position and position in POSITIONS:
        depth = depth_bb if depth_bb and depth_bb > 0 else 100
        out["position"] = position
        out["open_frequency"] = round(opening_frequency(hc, position, depth), 3)
    return out
