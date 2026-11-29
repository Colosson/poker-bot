"""Draw a local Hold'em table and reconstruct its visible state from pixels.

The reader recognizes the same visible letters, numbers, suit symbols and
buttons a player sees. The image contains no metadata or machine-only markers.
Coordinates returned by targets() are logical pixels relative to the board.
"""

import re
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFont


SIZE = (1000, 640)
PAPER = "#f5eddd"
INK = "#22251d"
FELT = "#123f32"
PANEL = "#102f25"
WHITE = "#fff9e9"
MUTED = "#c3cdb3"
GOLD = "#d4ae68"
BUTTON = "#faf3e6"
STREETS = {"preflop": "Preflop", "flop": "Flop", "turn": "Turn", "river": "River",
           "showdown": "Showdown", "ended": "Fin"}
STATUS = {"active": "Activo", "all_in": "All-in", "folded": "Retirado", "out": "Fuera"}
SUITS = {"s": "♠", "c": "♣", "d": "♦", "h": "♥"}
RANKS = "23456789TJQKA"
CARDS = tuple(r + s for r in RANKS for s in SUITS)
SEAT_X = (40, 730)
SEAT_Y = (144, 269, 394)
BOARD_X = (347, 410, 473, 536, 599)
HERO_X = (440, 503)
BUTTON_X = tuple(19 + 162 * i for i in range(6))
CARD_SIZE = (54, 76)
ALPHABET = " 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-."


@lru_cache(None)
def _font(kind, size):
    names = {
        "serif": ("Georgia.ttf", "DejaVuSerif.ttf"),
        "bold": ("Georgia Bold.ttf", "DejaVuSerif-Bold.ttf", "Georgia.ttf"),
        "sans": ("Arial.ttf", "DejaVuSans.ttf"),
        "mono": ("Menlo.ttc", "DejaVuSansMono.ttf"),
    }
    for name in names[kind]:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _label(image, xy, value, size=13, color=INK, kind="sans", anchor="lt"):
    ImageDraw.Draw(image).text(xy, value, font=_font(kind, size), fill=color, anchor=anchor)


def _cell(size):
    return round(size * .68), size + 3


@lru_cache(None)
def _glyph(char, size):
    w, h = _cell(size)
    mask = Image.new("L", (w, h))
    ImageDraw.Draw(mask).text((w // 2, h - 3), char, fill=255,
                              font=_font("mono", size), anchor="ms")
    return mask


def _bits(image):
    return image.convert("1", dither=Image.Dither.NONE).tobytes()


def _match(sig, templates, limit):
    if sig in templates:
        return templates[sig]
    # A color-managed screenshot can move a few antialiased edge pixels past
    # the threshold. Accept only an isolated closest match.
    bits = int.from_bytes(sig, "big")
    nearest = sorted((bin(bits ^ int.from_bytes(k, "big")).count("1"), label)
                     for k, label in templates.items())
    if nearest[0][0] <= limit and nearest[1][0] - nearest[0][0] >= 3:
        return nearest[0][1]
    raise ValueError("Glifo ilegible o ambiguo en la mesa.")


@lru_cache(None)
def _alphabet(size, fg, bg):
    letters = {}
    for ch in ALPHABET:
        tile = Image.new("RGB", _cell(size), bg)
        tile.paste(fg, (0, 0, *tile.size), _glyph(ch, size))
        sig = _bits(tile.convert("L").point(_optical_lut(fg, bg)))
        letters[sig] = ch
    return letters


@lru_cache(None)
def _lum(color):
    return Image.new("RGB", (1, 1), color).convert("L").getpixel((0, 0))


@lru_cache(None)
def _optical_lut(fg, bg):
    a, b = _lum(fg), _lum(bg)
    return tuple(255 if abs(i - a) < abs(i - b) else 0 for i in range(256))


def _field(image, x, y, chars, size, fg, bg, value=None):
    """Fixed-pitch, visible typographic field. Reading never consults the game."""
    w, h = _cell(size)
    if value is not None:
        raw = str(value)
        if len(raw) > chars or any(c not in ALPHABET for c in raw):
            raise ValueError("A table value cannot be displayed at this size.")
        for i, ch in enumerate(raw):
            image.paste(fg, (x + i*w, y, x + (i+1)*w, y+h), _glyph(ch, size))
        return
    strip = image.crop((x, y, x + w*chars, y+h)).convert("L").point(_optical_lut(fg, bg))
    letters = _alphabet(size, fg, bg)
    return "".join(_match(_bits(strip.crop((i*w, 0, (i+1)*w, h))), letters, 2)
                   for i in range(chars)).rstrip()


@lru_cache(None)
def _suit(suit):
    # Shape the pips directly so all four remain distinct on hosts whose text
    # fonts omit the playing-card symbols.
    mask = Image.new("L", (80, 90))
    d = ImageDraw.Draw(mask)
    if suit in "hs":
        d.ellipse((4, 7, 43, 48), fill=255)
        d.ellipse((36, 7, 75, 48), fill=255)
        d.polygon([(6, 35), (73, 35), (39, 77)], fill=255)
        if suit == "s":
            mask = mask.rotate(180)
            ImageDraw.Draw(mask).polygon([(39, 54), (27, 88), (52, 88)], fill=255)
    elif suit == "d":
        d.polygon([(40, 2), (74, 44), (40, 87), (5, 44)], fill=255)
    else:
        d.ellipse((19, 3, 60, 45), fill=255)
        d.ellipse((1, 32, 44, 71), fill=255)
        d.ellipse((36, 32, 78, 71), fill=255)
        d.polygon([(40, 41), (26, 88), (54, 88)], fill=255)
    return mask.resize((24, 27), Image.Resampling.LANCZOS)


@lru_cache(None)
def _card(code):
    im = Image.new("RGB", CARD_SIZE, FELT)
    draw = ImageDraw.Draw(im)
    if not code:
        draw.rounded_rectangle((1, 1, 52, 74), radius=7, outline="#47705b", width=1)
        return im
    draw.rounded_rectangle((1, 3, 53, 75), radius=6, fill="#0a2b21")
    draw.rounded_rectangle((0, 0, 52, 72), radius=6, fill="#faf7ee", outline="#d7d0b4")
    rank, suit = code
    color = "#ae3029" if suit in "dh" else "#1f2622"
    _label(im, (6, 6), "10" if rank == "T" else rank, 23, color, "bold")
    im.paste(color, (22, 38, 46, 65), _suit(suit))
    return im


def _card_bits(image):
    return _bits(image.convert("L").point(lambda v: 255 if v > 160 else 0))


@lru_cache(None)
def _card_lookup():
    return {_card_bits(_card(c)): c for c in ("", *CARDS)}


def _read_card(image, x, y):
    sig = _card_bits(image.crop((x, y, x+CARD_SIZE[0], y+CARD_SIZE[1])))
    return _match(sig, _card_lookup(), 5)


def _seat_origin(seat):
    # Alternate sides as occupancy grows so heads-up seats face one another.
    return SEAT_X[seat % 2], SEAT_Y[seat // 2]


@lru_cache(None)
def _background(cash_settings):
    im = Image.new("RGB", SIZE, PAPER)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 80, 999, 547), fill=FELT)
    d.rounded_rectangle((14, 118, 985, 532), radius=185, outline=GOLD, width=2)
    d.rounded_rectangle((19, 123, 980, 527), radius=180, outline="#41634b", width=1)
    _label(im, (27, 13), "Mesa de práctica", 36, INK, "bold")
    _label(im, (972, 21), "HOLD’EM / CASH", 20, INK, "serif", "rt")
    _label(im, (30, 60), "FICHAS DE PRÁCTICA", 10, "#5e604e")
    if cash_settings:
        for x, caption in ((188, "CIEGAS"), (282, "/"), (375, "ENTRADA"),
                           (530, "COMISIÓN"), (661, "%"), (719, "TOPE"), (844, "FICHAS")):
            _label(im, (x, 60), caption, 10, "#5e604e")
    else:
        _label(im, (972, 55), "SIN LÍMITE  ·  CIEGAS 1 / 2", 10, "#5e604e", anchor="rt")
    for x, word in ((28, "MANO"), (181, "ACCIÓN"), (460, "CALLE"), (706, "BOTÓN"), (852, "TURNO")):
        _label(im, (x, 94), word, 10, MUTED)
    _label(im, (500, 152), "BOTE", 12, MUTED, anchor="mt")
    d.rounded_rectangle((412, 171, 588, 209), radius=8, fill=GOLD)
    _label(im, (500, 229), "CARTAS COMUNITARIAS", 11, MUTED, anchor="mt")
    _label(im, (500, 350), "TU MANO", 11, MUTED, anchor="mt")
    _label(im, (467, 464), "Asiento", 15, WHITE, "serif")
    _label(im, (27, 562), "Acciones", 19, INK, "bold")
    _label(im, (974, 567), "Subidas expresadas como total de la calle", 12, "#67644f", anchor="rt")
    return im


def _cash_fields(im, values=None):
    positions = ((234, 5), (299, 6), (440, 8), (605, 6), (767, 8))
    if values is None:
        return [_field(im, x, 55, width, 13, INK, PAPER) for x, width in positions]
    for (x, width), val in zip(positions, values):
        _field(im, x, 55, width, 13, INK, PAPER, val)


def _metadata(image, value=None):
    args = ((66, 8), (231, 6), (505, 9), (755, 1), (899, 1))
    if value is None:
        return [_field(image, x, 88, width, 17, WHITE, FELT) for x, width in args]
    for (x, width), item in zip(args, value):
        _field(image, x, 88, width, 17, WHITE, FELT, item)


def _slot_info(im, x, y, vals=None):
    # Six digits are readable even in the two-column amount rows.
    spec = ((112, 8, 8, 13), (58, 31, 7, 17), (160, 31, 5, 13),
            (40, 55, 6, 13), (159, 55, 6, 13), (45, 76, 7, 13),
            (39, 95, 6, 12), (158, 95, 6, 12))
    if vals is None:
        return [_field(im, x+dx, y+dy, width, size, WHITE, PANEL)
                for dx, dy, width, size in spec]
    for (dx, dy, width, size), item in zip(spec, vals):
        _field(im, x+dx, y+dy, width, size, WHITE, PANEL, item)


def _draw_seat(im, idx, seat, view):
    x, y = _seat_origin(idx)
    d = ImageDraw.Draw(im)
    live = view["actor"] == idx
    d.rounded_rectangle((x, y, x+230, y+114), radius=11, fill=PANEL,
                        outline=GOLD if live else "#55735a", width=2 if live else 1)
    _label(im, (x+10, y+8), "ASIENTO " + str(idx+1), 12, GOLD)
    if seat is None:
        _slot_info(im, x, y, ["Libre", "", "", "", "", "", "", ""])
        return
    role = []
    if idx == view["button"]:
        role.append("D")
    if idx == view["small_blind"]:
        role.append("SB")
    if idx == view["big_blind"]:
        role.append("BB")
    if role:
        _label(im, (x+215, y+10), "/".join(role), 10, GOLD, anchor="rt")
    for dx, dy, txt in ((10,34,"Fichas"), (10,58,"Calle"), (124,58,"Mano"), (10,79,"Inicio")):
        _label(im, (x+dx, y+dy), txt, 11, MUTED)
    if view["done"]:
        _label(im, (x+10, y+98), "Gana", 10, MUTED)
        _label(im, (x+118, y+98), "Vuelve", 10, MUTED)
    short_cards = " ".join(seat["cards"]) if seat["cards"] and idx != view["hero"] else ""
    _slot_info(im, x, y, [STATUS[seat["status"]], seat["stack"], short_cards, seat["bet"],
                         seat["committed"], seat["start_stack"],
                         view["payouts"][idx] if view["done"] else "",
                         view["refunds"][idx] if view["done"] else ""])


def _button_fields(image, x, vals=None):
    args = ((x+12, 590, 11, 16), (x+13, 611, 9, 14))
    if vals is None:
        return [_field(image, *spec, INK, BUTTON) for spec in args]
    for spec, val in zip(args, vals):
        _field(image, *spec, INK, BUTTON, val)


def _actions(view):
    return [{"id": "next", "label": "Repartir", "amount": 0}] if view["done"] else view["legal"]


def targets(view):
    return {a["id"]: (BUTTON_X[i]+75, 608) for i, a in enumerate(_actions(view))}


def render(view):
    cash_settings = "big_blind_amount" in view
    im = _background(cash_settings).copy()
    if cash_settings:
        bps = view["rake_bps"]
        _cash_fields(im, (view["small_blind_amount"], view["big_blind_amount"],
                          view["buy_in"], f"{bps // 100}.{bps % 100:02d}", view["rake_cap"]))
        if view["done"]:
            _label(im, (215, 566), "Comisión cobrada", 12, INK)
            _field(im, 324, 560, 8, 15, INK, PAPER, view["rake"])
    _metadata(im, (view["hand"], view["seq"], STREETS[view["street"]], view["button"]+1,
                   "-" if view["actor"] is None else view["actor"]+1))
    pot = str(view["final_pot"] if view["done"] else view["pot"])
    _field(im, 429, 174, 9, 22, INK, GOLD, pot.center(9))
    for idx, x in enumerate(BOARD_X):
        im.paste(_card(view["board"][idx] if idx < len(view["board"]) else ""), (x, 249))
    hero_seat = view["seats"][view["hero"]]
    for x, card in zip(HERO_X, hero_seat["cards"]):
        im.paste(_card(card), (x, 374))
    _field(im, 527, 459, 1, 18, WHITE, FELT, view["hero"]+1)
    for i in range(6):
        _draw_seat(im, i, view["seats"][i] if i < len(view["seats"]) else None, view)
    for i, opt in enumerate(_actions(view)):
        x = BUTTON_X[i]
        ImageDraw.Draw(im).rounded_rectangle((x, 586, x+150, 633), radius=7, outline="#a88a51", fill=BUTTON)
        amount = str(opt["amount"]) if opt["amount"] else ""
        _button_fields(im, x, (opt["label"], amount))
    return im


def _integer(value):
    if not re.fullmatch(r"0|[1-9][0-9]*", value):
        raise ValueError("Numero ilegible en la mesa.")
    return int(value)


def read(image):
    """Read a board crop at its native size or an integer display scale."""
    if image.mode not in ("RGB", "RGBA"):
        raise ValueError("Se requiere una captura RGB o RGBA.")
    width, height = image.size
    if width < SIZE[0] or width % SIZE[0] or height != SIZE[1] * (width // SIZE[0]):
        raise ValueError("La captura no tiene las dimensiones de la mesa.")
    # A transparent occlusion is also invalid even when its RGB channels match.
    if image.mode == "RGBA" and image.getchannel("A").getextrema()[0] != 255:
        raise ValueError("La captura contiene zonas transparentes.")
    im = image.convert("RGB")
    if im.size != SIZE:
        im = im.resize(SIZE, Image.Resampling.NEAREST)
    hand, seq, street_label, button, actor = _metadata(im)
    streets = {v: k for k, v in STREETS.items()}
    statuses = {v: k for k, v in STATUS.items()}
    if street_label not in streets:
        raise ValueError("Calle ilegible.")
    street = streets[street_label]
    done = street in ("showdown", "ended")
    hero = _integer(_field(im, 527, 459, 1, 18, WHITE, FELT)) - 1
    button = _integer(button) - 1
    actor = None if actor == "-" else _integer(actor) - 1
    pot = _integer(_field(im, 429, 174, 9, 22, INK, GOLD).strip())
    board = [_read_card(im, x, 249) for x in BOARD_X]
    while board and not board[-1]:
        board.pop()
    hero_cards = [_read_card(im, x, 374) for x in HERO_X]
    seats, payouts, refunds = [], [], []
    for idx in range(6):
        label, stack, cards, bet, committed, start, payout, refund = _slot_info(im, *_seat_origin(idx))
        if label == "Libre":
            continue
        if idx != len(seats) or label not in statuses:
            raise ValueError("Asiento ilegible.")
        hand_cards = hero_cards if idx == hero else cards.split()
        seats.append({"seat": idx, "stack": _integer(stack), "bet": _integer(bet),
                      "committed": _integer(committed), "start_stack": _integer(start),
                      "cards": hand_cards, "status": statuses[label]})
        payouts.append(_integer(payout) if done else 0)
        refunds.append(_integer(refund) if done else 0)
    n = len(seats)
    if (not 2 <= n <= 6 or not 0 <= hero < n or not 0 <= button < n or
            done != (actor is None) or (actor is not None and not 0 <= actor < n)):
        raise ValueError("Turno o posiciones inconsistentes.")
    all_seen = board + [c for seat in seats for c in seat["cards"]]
    counts = {"preflop": (0,), "flop": (3,), "turn": (4,), "river": (5,),
              "showdown": (5,), "ended": (0, 3, 4, 5)}
    if (len(board) not in counts[street] or len(all_seen) != len(set(all_seen)) or
            any(c not in CARDS for c in all_seen)):
        raise ValueError("Cartas inconsistentes.")
    legal = []
    next_seen = False
    roots = {"Retirarse": "fold", "Pasar": "check", "Igualar": "call"}
    for i, x in enumerate(BUTTON_X):
        label, raw = _button_fields(im, x)
        if not label:
            if raw:
                raise ValueError("Falta el texto de una accion.")
            continue
        if label == "Repartir" and done and i == 0:
            next_seen = True
            continue
        if done or i != len(legal):
            raise ValueError("Panel de acciones ilegible.")
        amount = _integer(raw) if raw else 0
        if label in roots:
            action_id = roots[label]
        elif label in ("Subir", "All-in", "Apostar") and amount:
            action_id = "raise_to_" + str(amount)
        else:
            raise ValueError("Accion desconocida.")
        legal.append({"label": label, "amount": amount, "id": action_id})
    if done != next_seen or (not done and not legal):
        raise ValueError("Faltan acciones de la mesa.")
    # Old captures have no visible buy-in in this slot and retain their
    # original 1/2, no-rake view schema for replay and comparison.
    settings = {}
    buy_in = 200
    rake = 0
    if _field(im, 440, 55, 8, 13, INK, PAPER):
        small, big, buy, percent, cap = _cash_fields(im)
        if not re.fullmatch(r"(0|[1-9][0-9]{0,2})\.[0-9]{2}", percent):
            raise ValueError("Porcentaje de comisión ilegible.")
        small, big, buy_in, cap = map(_integer, (small, big, buy, cap))
        bps = int(percent.replace(".", ""))
        rake = _integer(_field(im, 324, 560, 8, 15, INK, PAPER)) if done else 0
        if (not 1 <= small <= big or buy_in < big or buy_in % big or bps > 10000
                or rake > cap or (not board and rake)):
            raise ValueError("Ciegas, entrada o comisión inconsistentes.")
        settings = {"small_blind_amount": small, "big_blind_amount": big,
                    "rake_bps": bps, "rake_cap": cap, "rake": rake}
    if pot != sum(s["committed"] for s in seats) or done and pot != sum(payouts) + rake:
        raise ValueError("El bote y los aportes no coinciden.")
    raises = [a["amount"] for a in legal if a["id"].startswith("raise_to_")]
    if not done:
        allowed_ids = [a["id"] for a in legal]
        if not (allowed_ids[:2] == ["fold", "call"] or allowed_ids[0] == "check"):
            raise ValueError("Las acciones obligatorias no se ven.")
        first_raise = 1 if allowed_ids[0] == "check" else 2
        if (any(not a.startswith("raise_to_") for a in allowed_ids[first_raise:]) or
                raises != sorted(set(raises)) or
                raises and raises[-1] != seats[actor]["stack"] + seats[actor]["bet"]):
            raise ValueError("Los importes de subida no se ven completos.")
    sb = button if n == 2 else (button+1) % n
    view = {"hand": _integer(hand), "seq": _integer(seq), "street": street, "actor": actor,
            "hero": hero, "button": button, "small_blind": sb, "big_blind": (sb+1) % n,
            "board": board, "buy_in": buy_in, "pot": 0 if done else pot, "final_pot": pot if done else 0,
            "payouts": payouts, "refunds": refunds, "seats": seats,
            "to_call": next((a["amount"] for a in legal if a["id"] == "call"), 0),
            "min_raise_to": min(raises, default=None), "max_raise_to": max(raises, default=None),
            "legal": legal, "done": done, **settings}
    # An overlay can hide a whole button or rank and leave superficially valid
    # blank space. Check the full visible artwork as well as the parsed fields.
    difference = ImageChops.difference(im, render(view))
    if max(channel[1] for channel in difference.getextrema()) > 24:
        raise ValueError("La captura esta cubierta o alterada.")
    return view
