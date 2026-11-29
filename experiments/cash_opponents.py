"""Synthetic, local cash opponents for sensitivity experiments.

The style names specify tendencies rather than measured human populations.
Run python3 -m experiments.cash_opponents to measure VPIP/PFR and postflop
betting on reproducible six-handed, 100 BB play-chip tables.
"""

import argparse
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
import json
import math
import random

from strategy.cash_math import position_depth, pots_on_call
from strategy.policy import _cached_shares
from strategy.preflop import lookup
from table.engine import BIG_BLIND, CARD_VALUES, DECK, Game, rank_hand


@dataclass(frozen=True)
class _Style:
    early_open: float
    late_extra: float
    raise_first: float
    defend: float
    reraise: float
    value_bet: float
    bluff: float
    call_margin: float
    bet_fraction: float


_PROFILES = {
    "tight_aggressive": _Style(.16, .24, .94, .14, .050, .82, .045, .075, .64),
    "loose_passive": _Style(.36, .20, .30, .34, .022, .36, .010, .010, .48),
    "loose_aggressive": _Style(.24, .29, .93, .23, .090, .92, .120, .055, .78),
}
STYLES = tuple(_PROFILES)
POSTFLOP_TRIALS = 24
_POSITION = {"UTG": 0, "HJ": .28, "CO": .68, "BTN": 1, "BTN/SB": 1, "SB": .62, "BB": .30}


@lru_cache(maxsize=5)
def _preflop_percentiles(opponents):
    # Rank the actual 1,326 starting combinations, not 169 equally likely labels.
    frequency = Counter(lookup(cards, opponents) for cards in combinations(DECK, 2))
    percentiles, earlier = {}, 0
    for equity, count in sorted(frequency.items()):
        percentiles[equity] = (earlier + count / 2) / 1326
        earlier += count
    return percentiles


def _sized_raise(raises, target, ceiling):
    # A covering all-in can exceed the effective ceiling; the table refunds
    # unmatched chips. Prefer the smaller actual wager for the same exposure.
    return min(raises, key=lambda a: (abs(min(a["amount"], ceiling) - target), a["amount"]))["id"]


def _draw_or_blocker(hole, board):
    suits = Counter(c[1] for c in hole + board)
    if len(board) == 5:
        return any(c[0] == "A" and sum(b[1] == c[1] for b in board) >= 3 for c in hole)
    if any(suits[c[1]] == 4 for c in hole):
        return True
    public = {CARD_VALUES[c] for c in board}
    ranks = public | {CARD_VALUES[c] for c in hole}
    if 14 in ranks:
        ranks.add(1)
    if 14 in public:
        public.add(1)
    for high in range(5, 15):
        window = set(range(high - 4, high + 1))
        if len(ranks & window) == 4 and len(public & window) < 4:
            return True
    return False


def choose_opponent(view, seed, style):
    """Choose one advertised legal action from the acting seat's observation."""
    profile = _PROFILES.get(style)
    if profile is None:
        raise ValueError(f"Estilo desconocido: {style}")
    actor = view["actor"]
    if view["done"] or actor is None or view["hero"] != actor or not view["legal"]:
        raise ValueError("El rival requiere la vista del asiento que debe actuar.")
    hero = view["seats"][actor]
    hole, board = tuple(sorted(hero["cards"])), tuple(sorted(view["board"]))
    if len(hole) != 2 or len(board) not in (0, 3, 4, 5) or len(set(hole+board)) != len(hole+board):
        raise ValueError("Cartas visibles inválidas.")
    # This stream determines mixed actions. Equity uses only the visible cards,
    # independently of the seed driving the actual table/deck.
    rng = random.Random(f"cash-styles-1/{seed}/{view['hand']}/{view['seq']}/{actor}")
    noise, mix, bluff_roll = rng.uniform(-.035, .035), rng.random(), rng.random()
    ids = {a["id"] for a in view["legal"]}
    raises = [a for a in view["legal"] if a["id"].startswith("raise_to_")]
    free = "check" in ids
    live = [s for s in view["seats"] if s["status"] in ("active", "all_in")]
    opponents = len(live) - 1
    bb = view.get("big_blind_amount", BIG_BLIND)
    top = max(s["bet"] for s in live)
    call = view["to_call"]
    layers, _ = pots_on_call(view, hero, call)
    net = sum(layer[1] for layer in layers)
    price = call / net if net else (1 if call else 0)
    position, post_position, depths = position_depth(view, hero, sum(layer[0] for layer in layers), call)
    post_position = .5 if post_position is None else post_position
    ceiling = max((effective_bb * bb for _, effective_bb, _ in depths), default=0)
    spr = max((d[2] or 0 for d in depths), default=0)

    if not board:
        equity = lookup(hole, opponents)
        percentile = _preflop_percentiles(opponents)[equity] + noise
        pos = _POSITION[position]
        short_table = (6 - len(view["seats"])) * .035
        if top <= bb:
            open_range = profile.early_open + profile.late_extra * pos + short_table
            if len(view["seats"]) == 2:
                open_range += .13
            enters = percentile >= 1 - open_range
            value = percentile >= .955
            wants_raise = enters and (mix < profile.raise_first or value)
            limps = sum(s["bet"] == bb and s["seat"] not in (actor, view["big_blind"]) for s in live)
            target = (2.5 + .65 * limps + .4 * (1 - pos)) * bb
        else:
            pressure = max(0, math.log2(top / (2.5 * bb)))
            defend = profile.defend + .075 * pos + short_table + (.07 if position == "BB" else 0)
            defend -= min(.30, .065 * pressure)
            # Price allows a short all-in or discounted blind defence even with
            # a non-premium hand. Deep pressure warrants a stronger range.
            bargain = call <= bb and equity >= price + profile.call_margin
            aces = hole[0][0] == hole[1][0] == "A"
            enters = (aces or percentile >= 1 - max(.035, defend) or bargain) and equity >= price
            reraise_range = max(.015, profile.reraise + .025 * pos - .020 * pressure)
            wants_raise = enters and percentile >= 1 - reraise_range
            if (enters and position in ("CO", "BTN", "BTN/SB") and
                    hole[0][1] == hole[1][1] and bluff_roll < profile.bluff / 2):
                wants_raise = True
            target = top * (3.0 + .6 * (1 - post_position))
        if raises and wants_raise:
            if ceiling <= 13 * bb and (top > bb or percentile >= .87):
                target = ceiling
            return _sized_raise(raises, min(target, ceiling), ceiling)
        return "check" if free else "call" if enters else "fold"

    shares = _cached_shares(hole, board, opponents, POSTFLOP_TRIALS)
    equity = sum(amount * shares[others] for _, amount, others in layers) / net if net else 0
    if len(board) == 5:
        public = rank_hand(board)
        locked = public == (8, 14) or (public[0] == 7 and public[2] == (13 if public[1] == 14 else 14))
        if locked:
            return "check" if free else "call" if net and equity >= price else "fold"
    # Re-use the same runouts across styles for this public view. Keep most
    # bluffs in position, against fewer opponents and on boards with equity.
    value_line = .41 + .27 / opponents + (.075 if call else 0) + .08 * (1 - profile.value_bet)
    value = equity + noise >= value_line and mix <= profile.value_bet
    draw = _draw_or_blocker(hole, board)
    bluff_rate = profile.bluff * (.5 + post_position) * (1.7 if draw else .55) / opponents
    bluff = bluff_roll < bluff_rate * (.36 if call else 1) and (draw or equity < value_line - .10)
    if raises and (value or bluff):
        portion = profile.bet_fraction + (.18 if value and equity > .85 else 0)
        target = top + max(bb, net * portion)
        if value and spr <= 1.3:
            target = ceiling
        return _sized_raise(raises, min(target, ceiling), ceiling)
    if free:
        return "check"
    future = 0 if len(board) == 5 else min(1, spr / 5)
    margin = profile.call_margin + future * (.025 + .045 * (1 - post_position))
    return "call" if net and equity + noise >= price + margin else "fold"


def measure_styles(hands=600, seats=6, seed=731290):
    """Play independently funded 100-BB hands and rotate all three profiles."""
    if type(hands) is not int or hands <= 0 or not 2 <= seats <= 6:
        raise ValueError("Se requieren manos positivas y entre dos y seis asientos.")
    stats = {s: Counter() for s in STYLES}
    for index in range(hands):
        game = Game(seats, seed + index, small_blind=50, big_blind=100, buy_in_bb=100,
                    rake_bps=500, rake_cap_bb=3)
        styles = [STYLES[(actor+index) % len(STYLES)] for actor in range(seats)]
        voluntary, raised = set(), set()
        for style in styles:
            stats[style]["dealt"] += 1
        while not game.done:
            actor = game.actor
            view = game.view(observer=actor)
            choice = choose_opponent(view, seed+index, styles[actor])
            is_raise = choice.startswith("raise_to_")
            if view["street"] == "preflop":
                if choice == "call" or is_raise:
                    voluntary.add(actor)
                if is_raise:
                    raised.add(actor)
            else:
                stats[styles[actor]]["postflop_actions"] += 1
                stats[styles[actor]]["postflop_raises"] += is_raise
            game.act(choice)
        for actor in voluntary:
            stats[styles[actor]]["vpip"] += 1
        for actor in raised:
            stats[styles[actor]]["pfr"] += 1
    return {style: {"dealt": s["dealt"], "vpip_pct": round(100*s["vpip"]/s["dealt"], 2) if s["dealt"] else None,
                    "pfr_pct": round(100*s["pfr"]/s["dealt"], 2) if s["dealt"] else None,
                    "postflop_actions": s["postflop_actions"],
                    "postflop_bet_raise_pct": round(100*s["postflop_raises"]/s["postflop_actions"], 2)
                    if s["postflop_actions"] else None}
            for style, s in stats.items()}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--hands", type=int, default=600)
    cli.add_argument("--seats", type=int, default=6)
    cli.add_argument("--seed", type=int, default=731290)
    args = cli.parse_args()
    print(json.dumps(measure_styles(args.hands, args.seats, args.seed), indent=2))
