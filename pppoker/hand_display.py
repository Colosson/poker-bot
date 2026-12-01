"""Describe the hero's made hand and draws for the status panel."""

from collections import Counter

from table.engine import CARD_VALUES, _straight_high, rank_hand

CATEGORY_NAMES = {
    8: "Escalera de color",
    7: "Póker",
    6: "Full house",
    5: "Color",
    4: "Escalera",
    3: "Trío",
    2: "Dos pares",
    1: "Pareja",
    0: "Carta alta",
}
RANK_NAME = {value: rank[0] for rank, value in CARD_VALUES.items()}
SUIT_GLYPH = {"s": "♠", "h": "♥", "d": "♦", "c": "♣"}


def made_hand(cards, board):
    """'Pareja de 7s', 'Color', ... for hero cards + board (5-7 cards)."""
    total = cards + board
    if len(total) < 5:
        return ""
    try:
        category, *details = rank_hand(total)
    except ValueError:
        return ""
    name = CATEGORY_NAMES.get(category, "?")
    if not details:
        return name
    main = details[0]
    if category in (8, 5):
        return name
    if category == 7:
        return f"{name} de {RANK_NAME[main]}s"
    if category == 6:
        return f"{name}: {RANK_NAME[main]}s de {RANK_NAME[details[1]]}s"
    if category == 4:
        return f"{name} al {RANK_NAME[main]}"
    if category == 3:
        return f"{name} de {RANK_NAME[main]}s"
    if category == 2:
        return f"{name}: {RANK_NAME[main]}s y {RANK_NAME[details[1]]}s"
    if category == 1:
        return f"{name} de {RANK_NAME[main]}s"
    return f"{name} {RANK_NAME[main]}"


def draw_notes(cards, board):
    """Flush / straight draw notes with outs, on the flop or the turn."""
    total = cards + board
    if len(total) not in (5, 6):
        return []
    notes = []
    suits = Counter(card[1] for card in total)
    for suit, count in suits.items():
        if count == 4:
            notes.append(f"proyecto de color {SUIT_GLYPH.get(suit, suit)} (9 outs)")
            break
    values = [CARD_VALUES[card] for card in total]
    missing = [value for value in range(2, 15) if value not in values]
    outs = [value for value in missing
            if _straight_high(sorted(values + [value]))]
    out_count = 4 * len(outs)
    if out_count >= 8:
        notes.append(f"escalera abierta ({out_count} outs)")
    elif out_count >= 4:
        notes.append(f"escalera interna ({out_count} outs)")
    return notes


def hand_summary(cards, board):
    """One line: the made hand plus its draws, e.g. 'Pareja de 7s · proyecto de color ♠ (9 outs)'."""
    parts = []
    made = made_hand(cards, board)
    if made:
        parts.append(made)
    parts.extend(draw_notes(cards, board))
    return " · ".join(parts)
