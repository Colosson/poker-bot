"""Rebuild a policy-ready `view` from a PPPoker table capture.

The view must match the schema consumed by the policies in ``strategy/`` and
``cash_strategy/`` (see ``table.engine.Game.view``). Amounts read by OCR can be
decimal (e.g. blinds 0.04/0.08): they are scaled to integer chips for the
engine, which requires integer ``raise_to_N`` ids.

Reading is honest about what it could not verify: ``assumed`` lists which
fields were filled with assumptions (Mateo's minimum reading, paso 2.2).
"""

import json
import time
from pathlib import Path

from .board import board_cards
from .card_reader import read_hero_cards
from .parse import hero_stack, is_hero_turn, legal_actions, parse_table
from .scout import ScoutError

__all__ = ["CalibrationRequired", "read_pppoker", "pppoker_targets"]

POSITIONS = ("BTN", "SB", "BB", "UTG", "HJ", "CO")
RANKS = "23456789TJQKA"
_SUIT_FALLBACK = ("s", "h", "d", "c")

# Last successfully read blinds, reused when the header is not visible in a
# capture (the blinds do not change within a table session).
_blinds_cache = {}

_debug_dumps = 0


def _dump_board_debug(image, items, board_raw):
    """Save failing board reads for offline calibration (bounded)."""
    global _debug_dumps
    if _debug_dumps >= 20:
        return
    _debug_dumps += 1
    folder = Path(__file__).resolve().parents[1] / "runs" / "debug-board"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%H%M%S")
    try:
        image.save(folder / f"board-{stamp}-{_debug_dumps}.png")
        (folder / f"board-{stamp}-{_debug_dumps}.json").write_text(
            json.dumps({"items": items, "board_raw": board_raw}, ensure_ascii=False))
    except OSError:
        pass


class CalibrationRequired(NotImplementedError):
    """The PPPoker recognizer has not been calibrated for this table layout."""


def _scale_factor(big_blind):
    """Power of ten that turns the big blind into an integer."""
    text = f"{big_blind:g}"
    if "." not in text:
        return 1
    return 10 ** len(text.split(".")[1])


def _complete_cards(cards):
    """Return up to two distinct suited card codes, assuming suits when unknown."""
    out, used = [], set()
    for raw in cards or []:
        code = raw if isinstance(raw, str) else ""
        if len(code) == 2 and code[0] in RANKS and code[1] in "cdhs" and code not in used:
            out.append(code)
            used.add(code)
            continue
        rank = code[:1] if code and code[0] in RANKS else ""
        if not rank:
            continue
        for suit in _SUIT_FALLBACK:
            if rank + suit not in used:
                out.append(rank + suit)
                used.add(rank + suit)
                break
    return out


def _street(board):
    return {0: "preflop", 3: "flop", 4: "turn", 5: "river"}.get(len(board))


def _board_suited(board_raw):
    """Assign suits: the exact suit read by vision when present, else distinct
    by colour (red -> h then d, black -> s then c)."""
    counts = {"red": 0, "black": 0}
    suits = {"red": ("h", "d"), "black": ("s", "c")}
    codes = []
    for card in board_raw:
        suit = card.get("suit")
        if not suit:
            color = card.get("suit_color", "black")
            color = color if color in suits else "black"
            suit = suits[color][min(counts[color], 1)]
            counts[color] += 1
        codes.append(card["rank"] + suit)
    return _complete_cards(codes)


def _view_legal(actions_map, to_call, pot, stack, big, hero_street=0):
    """Convert OCR legal actions into the engine's action menu (integer chips).

    The raise options are the amounts the client's own size presets can
    produce, so a chosen ``raise_to_N`` is exactly what the executor clicks:
      * raising into a bet: 2x/2.5x/3x/4x of the current bet
        (``to_call + hero_street``);
      * opening/betting: 1/3, 1/2, 2/3 and full pot;
      * plus the all-in (ceiling).
    Every target is clamped to at least the minimum raise
    (``to_call + hero_street + big``).
    """
    out = []
    if "fold" in actions_map:
        out.append({"id": "fold", "label": "Retirarse", "amount": 0})
    if "check" in actions_map:
        out.append({"id": "check", "label": "Pasar", "amount": 0})
    if "call" in actions_map:
        out.append({"id": "call", "label": "Igualar", "amount": min(to_call, stack)})
    if set(actions_map) & {"bet", "raise", "allin"} and stack > to_call:
        floor = to_call + hero_street + big
        ceiling = stack
        if to_call:
            current_bet = to_call + hero_street
            targets = {round(2 * current_bet), round(2.5 * current_bet),
                       round(3 * current_bet), round(4 * current_bet)}
        else:
            targets = {round(pot / 3), round(pot / 2), round(2 * pot / 3), pot}
        targets = {max(floor, min(ceiling, t)) for t in targets}
        targets.add(ceiling)
        for target in sorted(t for t in targets if floor <= t <= ceiling):
            label = "All-in" if target >= ceiling else ("Apostar" if not to_call else "Subir")
            out.append({"id": f"raise_to_{target}", "label": label, "amount": target})
    return out


def _board_strip(image, cards):
    """Concatenate the card crops (zoomed 4x) into one image for vision reading."""
    from PIL import Image
    crops = []
    for card in cards:
        box = card.get("box")
        if not box:
            x, y = int(card["x"]), int(card["y"])
            box = (max(0, x - 24), max(0, y - 24),
                   min(image.width, x + 80), min(image.height, y + 110))
        crop = image.crop(box)
        crop = crop.resize((crop.width * 4, crop.height * 4), Image.Resampling.LANCZOS)
        crops.append(crop)
    if not crops:
        return None
    width = sum(c.width for c in crops) + 40 * (len(crops) - 1)
    strip = Image.new("RGB", (width, crops[0].height), "white")
    offset = 0
    for crop in crops:
        strip.paste(crop, (offset, 0))
        offset += crop.width + 40
    return strip


def _zoomed_number(scout, image, item, tail=90):
    """Re-OCR a number label (pot, call) zoomed around its full-frame anchor.

    The full-frame OCR finds the label ("Pot:") reliably but misreads its
    small digits; the zoomed re-read of that exact region is reliable.
    """
    from PIL import Image
    import tempfile
    from pathlib import Path
    x, y = item.get("x", 0), item.get("y", 0)
    w, h = item.get("w", 20), item.get("h", 16)
    box = (max(0, x - 8), max(0, y - 8),
           min(image.width, x + w + tail), min(image.height, y + h + 8))
    crop = image.crop(box)
    crop = crop.resize((crop.width * 6, crop.height * 6), Image.Resampling.LANCZOS)
    with tempfile.TemporaryDirectory(prefix="pppoker-num-") as tmp:
        path = Path(tmp) / "num.png"
        crop.save(path)
        items = scout.ocr(str(path))["items"]
    from .parse import _number
    for item in sorted(items, key=lambda i: i.get("x", 0)):
        value = _number(item.get("text"))
        if value is not None:
            return value
    return None


def read_pppoker(image, *, table=None, scout=None, items=None, width=None,
                 height=None, position=None, hero_cards=None, n_players=6,
                 read_board_fn=None, read_hero_fn=None, board_codes=None,
                 hero_committed=0):
    """Recognize a PPPoker table capture into a policy-ready view dict.

    ``image`` is a PIL Image of the table window; ``items`` are the OCR items
    of the same capture (the main read). ``scout`` is used for the zoomed hero
    card read when ``hero_cards`` is not provided. ``position`` is the hero's
    position label (BTN/SB/BB/UTG/HJ/CO) when known; it defaults to CO.
    ``read_board_fn`` is an optional callable ``(image) -> receipt`` whose
    ``board`` field carries the board ranks read by vision, used to complete
    the pixel-based community-card read.

    Raises CalibrationRequired when a valid view cannot be built.
    """
    if not items:
        raise CalibrationRequired("Faltan los items de OCR del scout.")
    parsed = parse_table(items)
    if scout is not None and image is not None:
        for item in items:
            low = (item.get("text") or "").strip().lower()
            if low.startswith("pot:"):
                zoomed = _zoomed_number(scout, image, item)
                if zoomed is not None:
                    parsed["pot"] = zoomed
                else:
                    parsed["pot_not_zoomed"] = True
            elif low.startswith("call") and "any" not in low and \
                    item.get("y", 0) >= 0.72 * (height or 949):
                zoomed = _zoomed_number(scout, image, item)
                if zoomed is not None:
                    parsed["to_call"] = zoomed
    blinds = parsed.get("blinds") or {}
    big = blinds.get("big")
    if not big and _blinds_cache:
        big = _blinds_cache["big"]
        blinds = {"small": _blinds_cache["small"], "big": big,
                  "ante": _blinds_cache["ante"]}
        assumed_blinds = True
    else:
        assumed_blinds = False
    if not big:
        raise CalibrationRequired("No se leyeron las ciegas de la mesa.")
    if not assumed_blinds:
        _blinds_cache.update(small=blinds.get("small") or big / 2,
                             big=big, ante=blinds.get("ante") or 0)
    small = blinds.get("small") or big / 2
    scale = _scale_factor(big)

    hero_positions = []
    if hero_cards is None and scout is not None and image is not None:
        cards, hero_positions = read_hero_cards(image, scout, with_positions=True)
    else:
        cards = list(hero_cards) if hero_cards is not None else []
    assumed = ["blinds"] if assumed_blinds else []
    if read_hero_fn is not None:
        # Jev is authoritative for the hero's stylised glyphs; the zoomed OCR
        # stays as the fallback when Jev cannot read the cards.
        receipt = read_hero_fn(image)
        jev_cards = receipt.get("cards") if isinstance(receipt, dict) else None
        if jev_cards and len(jev_cards) == 2:
            cards = list(jev_cards)
            assumed.append("hero_cards_jev")
    cards = _complete_cards(cards)
    if any(card not in cards for card in parsed.get("hero_cards") or []):
        assumed.append("hero_suits")

    if board_codes is not None:
        board = list(board_codes)
    else:
        board_raw = board_cards(image, items, exclude=hero_positions) if image is not None else []
        if board_raw and read_board_fn is not None:
            strip = _board_strip(image, board_raw)
            receipt = read_board_fn(strip) if strip is not None else None
            codes = receipt.get("board") if isinstance(receipt, dict) else None
            if codes and len(codes) == len(board_raw):
                # Jev is authoritative for the board glyphs: its rank + suit
                # replace the OCR's stylised-glyph guesses.
                for i, card in enumerate(board_raw):
                    code = codes[i]
                    if len(code) == 2 and code[0] in RANKS and code[1] in "shdc":
                        card["rank"] = code[0]
                        card["suit"] = code[1]
                assumed.append("board_cards_jev")
        if len(board_raw) not in (0, 3, 4, 5):
            # 1-2 = unread cards, 6+ = white UI caught by the detector: never
            # play a guessed street.
            _dump_board_debug(image, items, board_raw)
            raise CalibrationRequired("Número de cartas comunitarias no reconocido.")
        board = _board_suited(board_raw)
    if board:
        assumed.append("board_suits")
    street = _street(board)
    if street is None:
        _dump_board_debug(image, items, board_raw if board_codes is None else [])
        raise CalibrationRequired("Número de cartas comunitarias no reconocido.")

    stack = hero_stack(items, width=width, height=height)
    if not stack:
        stack = 100 * big
        assumed.append("hero_stack")
    pot = parsed.get("pot") or 0
    if parsed.get("pot_not_zoomed"):
        assumed.append("pot_raw")  # the zoomed re-read failed: raw OCR value
    pot = int(round((pot + (blinds.get("ante") or 0)) * scale))
    to_call = int(round((parsed.get("to_call") or 0) * scale))
    big_i = int(round(big * scale))
    small_i = int(round(small * scale))
    stack_i = int(round(stack * scale))

    legal_map = legal_actions(items, height=height)
    if set(legal_map) == {"fold"}:
        legal_map = {}  # fold-only is an OCR miss (call/all-in unread): never act blind
    elif set(legal_map) <= {"fold", "check", "fold_to_check"} and not is_hero_turn(items):
        # F/C + Check without a running timer = pre-selection, not a turn.
        legal_map = {}
    actor = 0 if legal_map else -1

    position = position if position in POSITIONS else "CO"

    from .ring import read_ring
    ring = read_ring(items, width or 1920, height or 1080)
    rival_stacks = {}
    opponent_reads = {}
    if ring:
        from .profiles import lookup
        names_by_seat = {seat: (info.get("name") or "").rstrip(".")
                         for seat, info in ring.get("seats", {}).items()}
        observed = lookup(sorted(set(names_by_seat.values())))
        for seat, info in ring.get("seats", {}).items():
            if info.get("stack") is not None:
                rival_stacks[seat] = int(round(info["stack"] * scale))
            read = observed.get((info.get("name") or "").rstrip("."))
            if read and read.get("style"):
                opponent_reads[str(seat)] = read
        if len(ring.get("seats", {})) >= 2:
            # The club is short-handed and the roster changes often: use the
            # real seat count (the engine supports 2-6 seats) instead of the
            # fixed six-max layout.
            n_players = min(6, len(ring["seats"]) + 1)
            assumed.append(f"n_players_{n_players}")
    if position not in POSITIONS and ring and ring.get("position"):
        position = ring["position"]
        assumed.append("position_ring")
    button = (n_players - POSITIONS.index(position)) % n_players
    sb_seat = (button + 1) % n_players
    bb_seat = (button + 2) % n_players
    hero_blind = small_i if 0 == sb_seat else big_i if 0 == bb_seat else 0
    fallback_stack = max(stack_i, 10 * big_i)
    seats = []
    rivals = []
    for seat_index in range(n_players):
        if seat_index == 0:
            # The reader is stateless per capture: the hero's own calls and
            # raises from earlier streets arrive via hero_committed (chips),
            # on top of their posted blind. Without it the pot layers would
            # attribute the hero's money to someone else and strong hands
            # would see no eligible payout.
            seats.append({"seat": 0, "stack": stack_i,
                          "bet": hero_blind if street == "preflop" else 0,
                          "committed": hero_blind + hero_committed, "status": "active",
                          "cards": cards, "start_stack": stack_i})
        else:
            seat_stack = rival_stacks.get(seat_index, fallback_stack)
            seats.append({"seat": seat_index, "stack": seat_stack, "bet": 0,
                          "committed": 0, "status": "active", "start_stack": seat_stack})
            if ring and seat_index in ring.get("seats", {}):
                rivals.append({"seat": seat_index, **ring["seats"][seat_index]})
    if ring and ring.get("button_seat") is not None:
        assumed.append("ring_read")
    if street == "preflop":
        for seat_index, amount in ((sb_seat, small_i), (bb_seat, big_i)):
            if seat_index != 0:
                seats[seat_index]["bet"] = amount
                seats[seat_index]["committed"] = amount
    if to_call:
        aggressor = (button + 4) % n_players
        if aggressor != 0:
            faced = to_call + seats[0]["bet"]  # bet faced = to_call + hero's street chips
            seats[aggressor]["bet"] = faced
            seats[aggressor]["committed"] = max(seats[aggressor]["committed"], faced)
        assumed.append("raiser" if to_call > big_i else "limper")
    leftover = pot - sum(s["committed"] for s in seats)
    if leftover > 0:
        filler = next(s for s in seats if s["seat"] != 0)
        filler["committed"] += leftover
        if street == "preflop":
            filler["bet"] = max(filler["bet"], leftover)
    if position == "CO" and "position" not in assumed:
        assumed.append("position")

    legal = _view_legal(legal_map, to_call, pot, stack_i, big_i,
                        hero_street=seats[0]["bet"])

    return {
        "hand": 0, "seq": 0, "done": False, "street": street, "actor": actor,
        "hero": 0, "button": button, "small_blind": sb_seat,
        "big_blind": bb_seat, "board": board, "buy_in": stack_i,
        "small_blind_amount": small_i, "big_blind_amount": big_i,
        "rake_bps": 0, "rake_cap": 0, "pot": pot, "to_call": to_call,
        "legal": legal, "seats": seats, "opponent_reads": opponent_reads,
        "rivals": rivals, "assumed": assumed, "scale": scale,
        "bomb_pot": bool(parsed.get("bomb_pot")),
    }


def pppoker_targets(view, *, table):
    """Map action ids to PPPoker window coordinates for the current table."""
    if not table or not table.get("targets"):
        raise CalibrationRequired(
            "Falta el perfil de calibración con las coordenadas de los botones.")
    return dict(table["targets"])
