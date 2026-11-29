"""Visible-state cash Hold'em quantities common to both decision policies.

Checkdown chip EV is incremental to folding. Unknown live hands are uniform,
ties receive fractional pot shares, no further chips are added, and outstanding
actors who can still match the current bet are counted as possible challengers.
The projected call reaches a flop even when the decision is preflop. No implied
odds or fold equity are assumed. Short all-ins contest only their own layers.
"""

from collections import Counter
from functools import lru_cache
from math import comb

from table.engine import BIG_BLIND, CARD_VALUES, DECK, effective_stack, pot_rake, rake_allocation, rank_hand


def pots_on_call(view, hero, cost):
    seats = view["seats"]
    live = [p for p in seats if p["status"] in ("active", "all_in")]
    if not all("committed" in p for p in seats):
        # Older captured states exposed the pot without individual commitments.
        pots = {tuple(p["seat"] for p in live): view["pot"] + cost}
    else:
        paid = {p["seat"]: p["committed"] + (cost if p["seat"] == hero["seat"] else 0) for p in seats}
        street_bet = max(p["bet"] for p in live)
        cover = {p["seat"]: p["committed"] + min(p["stack"], max(0, street_bet - p["bet"]))
                 for p in live}
        previous, pots = 0, {}
        for level in sorted(set(paid.values()) - {0}):
            count = sum(value >= level for value in paid.values())
            gross = (level - previous) * count
            previous = level
            if count > 1:  # Excess from an unmatched wager is refunded.
                eligible = tuple(p["seat"] for p in live if cover[p["seat"]] >= level)
                pots[eligible] = pots.get(eligible, 0) + gross
    gross = sum(pots.values())
    fee = pot_rake(gross, view.get("rake_bps", 0), view.get("rake_cap", 0))
    fees = rake_allocation(pots, fee)
    return [(amount, amount - fees[eligible], len(eligible) - 1)
            for eligible, amount in pots.items() if hero["seat"] in eligible], fee


def position_depth(view, hero, gross_on_call, cost):
    """Position is postflop betting order. SPR uses chips behind after matching."""
    bb = view.get("big_blind_amount", BIG_BLIND)
    total = len(view["seats"])
    offset = (hero["seat"] - view["button"]) % total
    positions = {2: ("BTN/SB", "BB"), 3: ("BTN", "SB", "BB"),
                 4: ("BTN", "SB", "BB", "CO"), 5: ("BTN", "SB", "BB", "HJ", "CO"),
                 6: ("BTN", "SB", "BB", "UTG", "HJ", "CO")}
    rivals = [s for s in view["seats"] if s["seat"] != hero["seat"] and s["status"] in ("active", "all_in")]
    active = [s for s in rivals if s["status"] == "active"]
    hero_order = (offset - 1) % total
    earlier = sum((s["seat"] - view["button"] - 1) % total < hero_order for s in active)
    position_share = round(earlier / len(active), 3) if active else None
    current = max(p["bet"] for p in [hero, *rivals])
    depths = []
    for rival in rivals:
        street_ceiling = effective_stack(view, hero["seat"], rival["seat"])
        behind = min(hero["stack"] - cost, max(0, rival["stack"] - max(0, current - rival["bet"])))
        depths.append([rival["seat"], round(street_ceiling / bb, 2),
                       round(behind / gross_on_call, 3) if gross_on_call else None])
    return positions[total][offset], position_share, depths


_WINDOWS = tuple((high, frozenset((14 if n == 1 else n) for n in range(high-4, high+1)))
                 for high in range(14, 4, -1))


def _can_beat_draw(hole, board, hand):
    """Can *any* pair of unobserved hole cards beat this made straight/flush?

    Search feasible rank/suit combinations for the four categories that can beat
    a straight. For a flush draw outcome the same comparisons short circuit.
    """
    dealt = set(board + hole)
    ranks = Counter(CARD_VALUES[c] for c in board)
    public = set(ranks)
    blocked = Counter(CARD_VALUES[c] for c in hole)
    for suit in "cdhs":
        suited = [CARD_VALUES[c] for c in board if c[1] == suit]
        if len(suited) < 3:
            continue
        available = set(suited)
        private = {CARD_VALUES[c] for c in hole if c[1] == suit}
        for high, window in _WINDOWS:
            missing = window - available
            if len(missing) <= 2 and not (missing & private) and (8, high) > hand:
                return True
        top = [CARD_VALUES[c] for c in reversed(DECK) if c[1] == suit and c not in dealt][:2]
        if (5, *sorted(suited + top, reverse=True)[:5]) > hand:
            return True
    if hand[0] < 6 and any(n >= 2 for n in ranks.values()):
        for triple in ranks:
            to_trip = max(0, 3 - ranks[triple])
            if blocked[triple] > 1 or to_trip > 2:
                continue
            if ranks[triple] >= 2 and not blocked[triple]:
                return True  # Four of a kind.
            if any(other != triple and blocked[other] <= 2 and
                   to_trip + max(0, 2 - ranks[other]) <= 2 for other in range(2, 15)):
                return True
    if hand[0] == 4:
        return any(high > hand[1] and len(window - public) <= 2 for high, window in _WINDOWS)
    return False


def fixed_out_probability(unknown, outs, cards):
    """At least one hit on a fixed set of outs across draws without replacement."""
    return 1 - comb(unknown - outs, cards) / comb(unknown, cards)


@lru_cache(maxsize=8192)
def draw_features(hole, board):
    """Direct one-card straight/flush completions using at least one hero card.

    Unbeatable means nobody could already be ahead on that card; ties are
    possible and another river can reverse a turn lead. Completion probabilities
    below exclude runner-runner paths and do not predict showdown equity.
    """
    if len(board) not in (3, 4):
        return None
    old = rank_hand(hole + board)
    if old[0] >= 5:
        return None
    suits = Counter(c[1] for c in hole + board)
    ranks = {CARD_VALUES[c] for c in hole + board}
    straight_draw = old[0] < 4 and any(len(window - ranks) == 1 for _, window in _WINDOWS)
    flush_suits = {s for s, count in suits.items() if count == 4}
    if not straight_draw and not flush_suits:
        return None
    raw = clean = 0
    for card in DECK:
        if card in hole or card in board:
            continue
        nxt = board + (card,)
        if card[1] not in flush_suits and not straight_draw:
            continue
        made = rank_hand(hole + nxt)
        if made[0] not in (4, 5, 8) or made[0] <= old[0]:
            continue
        if len(nxt) == 5 and rank_hand(nxt) == made:
            continue
        raw += 1
        clean += not _can_beat_draw(hole, nxt, made)
    if not raw:
        return None
    unseen = 52 - len(hole) - len(board)
    return {"outs": raw, "unbeatable_next": clean,
            "p_next": round(raw / unseen, 5), "p_unbeatable_next": round(clean / unseen, 5),
            "p_fixed_by_river": round(fixed_out_probability(unseen, raw, 5 - len(board)), 5)}
