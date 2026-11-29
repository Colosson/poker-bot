"""A local play-chip no-limit Hold'em cash table. All amounts are integer chips.

Game.view(observer=0) returns only information visible from that seat. Legal
actions belong to the current actor. A call's amount is the additional cost.
A raise_to_N is the actor's target *total street bet*, including chips already
posted this street. The menu offers representative sizes, while act() accepts
any legal integer target. seq starts at zero and counts actions within a hand.
next_hand() rebuys busted players and funds new seats at the configured buy-in.
Blind seat indices and blind amounts are distinct view fields. final_pot is
the gross contested pot after refunds. Payouts and stacks are net of rake.
"""

import random
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation


RANKS = "23456789TJQKA"
DECK = tuple(rank + suit for suit in "cdhs" for rank in RANKS)
CARD_VALUES = {card: RANKS.index(card[0]) + 2 for card in DECK}
BUY_IN = 200
BIG_BLIND = 2


def pot_rake(gross, rake_bps, rake_cap):
    """Whole-chip fee on a raked pot. Round half to even; cap applies per hand."""
    whole, rem = divmod(gross * rake_bps, 10000)
    rounded = whole + (rem > 5000 or (rem == 5000 and whole % 2 == 1))
    return min(rounded, rake_cap)


def rake_allocation(pots, total_fee):
    """Allocate a single fee proportionally by largest remainder, main pot first."""
    fees = dict.fromkeys(pots, 0)
    if not total_fee:
        return fees
    gross = sum(pots.values())
    if total_fee < 0 or total_fee > gross:
        raise ValueError("The fee must be between zero and the gross contested pot.")
    remainders = {}
    for eligible, size in pots.items():
        fees[eligible], remainders[eligible] = divmod(size * total_fee, gross)
    extra = total_fee - sum(fees.values())
    for eligible in sorted(pots, key=remainders.get, reverse=True)[:extra]:
        fees[eligible] += 1
    return fees


def effective_stack(view, seat, opponent):
    """Effective street wager ceiling for two live seats, including current bets."""
    players = view["seats"]
    if not (0 <= seat < len(players) and 0 <= opponent < len(players) and seat != opponent):
        raise ValueError("Two distinct occupied seats are required.")
    pair = (players[seat], players[opponent])
    if view["done"] or any(p["status"] in ("folded", "out") for p in pair):
        return 0
    return min(p["stack"] + p["bet"] for p in pair)


def _straight_high(ranks):
    available = set(ranks)
    if 14 in available:
        available.add(1)
    run = 0
    for rank in range(14, 0, -1):
        run = run + 1 if rank in available else 0
        if run == 5:
            return rank + 4
    return 0


def rank_hand(cards):
    """Return a comparable rank tuple for the best five of 5–7 distinct cards."""
    cards = tuple(cards)
    if not 5 <= len(cards) <= 7 or len(set(cards)) != len(cards):
        raise ValueError("Expected five to seven distinct cards.")
    try:
        values = [CARD_VALUES[card] for card in cards]
    except KeyError as error:
        raise ValueError("Unknown card.") from error
    suits = Counter(card[1] for card in cards)
    flush = []
    for suit, count in suits.items():
        if count >= 5:
            flush = sorted((CARD_VALUES[c] for c in cards if c[1] == suit), reverse=True)
            straight_flush = _straight_high(flush)
            if straight_flush:
                return (8, straight_flush)
            break
    counts = Counter(values)
    ranks = sorted(counts, reverse=True)
    quads = [v for v in ranks if counts[v] == 4]
    if quads:
        return (7, quads[0], next(v for v in ranks if v != quads[0]))
    trips = [v for v in ranks if counts[v] >= 3]
    pairs = [v for v in ranks if counts[v] >= 2]
    if trips and len(pairs) > 1:
        return (6, trips[0], next(v for v in pairs if v != trips[0]))
    if flush:
        return (5, *flush[:5])
    straight = _straight_high(ranks)
    if straight:
        return (4, straight)
    if trips:
        return (3, trips[0], *[v for v in ranks if v != trips[0]][:2])
    if len(pairs) >= 2:
        return (2, pairs[0], pairs[1], next(v for v in ranks if v not in pairs[:2]))
    if pairs:
        return (1, pairs[0], *[v for v in ranks if v != pairs[0]][:3])
    return (0, *ranks[:5])


@dataclass
class _Seat:
    stack: int
    cards: list = field(default_factory=list)
    committed: int = 0
    bet: int = 0
    folded: bool = False

    def put(self, chips):
        self.stack -= chips
        self.bet += chips
        self.committed += chips

    @property
    def status(self):
        if self.folded:
            return "folded"
        return "active" if self.stack else "all_in"


class Game:
    """Single-owner deterministic table. New tables begin with the button at 0."""

    def __init__(self, n, seed, stacks=None, *, small_blind=1, big_blind=BIG_BLIND,
                 buy_in_bb=100, rake_bps=0, rake_cap_bb=3):
        if any(type(v) is not int or v < 1 for v in (small_blind, big_blind, buy_in_bb)):
            raise ValueError("Blinds and buy-in depth must be positive integers.")
        if small_blind > big_blind or type(rake_bps) is not int or not 0 <= rake_bps <= 10000:
            raise ValueError("Invalid blinds or rake percentage.")
        try:
            cap_bb = Decimal(str(rake_cap_bb))
        except (InvalidOperation, ValueError) as error:
            raise ValueError("Invalid rake cap in BB.") from error
        if not cap_bb.is_finite() or cap_bb < 0:
            raise ValueError("Rake cap must be finite and nonnegative.")
        self.small_blind_amount = small_blind
        self.big_blind_amount = big_blind
        self.buy_in = big_blind * buy_in_bb
        self.rake_bps = rake_bps
        self.rake_cap = int(cap_bb * big_blind)
        self._rng = random.Random(seed)
        self.seats = []
        self.hand = 0
        self.button = -1
        self.done = True
        self.next_hand(n, stacks)

    def next_hand(self, n=None, stacks=None):
        if not self.done:
            raise ValueError("Finish the current hand first.")
        n = len(self.seats) if n is None else n
        if type(n) is not int or not 2 <= n <= 6:
            raise ValueError("A table must have two to six occupied seats.")
        if stacks is None:
            stacks = [seat.stack or self.buy_in for seat in self.seats[:n]]
            stacks += [self.buy_in] * (n - len(stacks))
        if len(stacks) != n or any(type(s) is not int or s < 1 for s in stacks):
            raise ValueError("Provide one positive integer stack per seat.")
        # When moving down to heads-up the button posts the small blind. Prefer
        # making the prior big blind the new button if that seat still exists.
        if n == 2 and len(self.seats) > 2 and self.big_blind < n:
            self.button = self.big_blind
        else:
            self.button = (self.button + 1) % n if self.button < n else 0
        self.seats = [_Seat(stack) for stack in stacks]
        self.start_stacks = list(stacks)
        self.hand += 1
        self.seq = 0
        self.done = False
        self.street = "preflop"
        self.board = []
        self._deck = list(DECK)
        self._rng.shuffle(self._deck)
        for _ in range(2):
            for idx in self._order_after(self.button):
                self.seats[idx].cards.append(self._deck.pop())
        self.small_blind = self.button if n == 2 else (self.button + 1) % n
        self.big_blind = (self.small_blind + 1) % n
        for idx, blind in ((self.small_blind, self.small_blind_amount),
                           (self.big_blind, self.big_blind_amount)):
            self.seats[idx].put(min(blind, self.seats[idx].stack))
        self.current_bet = self.big_blind_amount
        self._last_raise = self.big_blind_amount
        self._acted_at = {}
        self._pending = set(self._active())
        self.payouts = [0] * n
        self.refunds = [0] * n
        self.final_pot = 0
        self.rake = 0
        self._advance(self.big_blind)
        return self.view()

    def _order_after(self, seat):
        size = len(self.seats)
        return ((seat + distance) % size for distance in range(1, size + 1))

    def _live(self):
        return [i for i, seat in enumerate(self.seats) if not seat.folded]

    def _active(self):
        return [i for i, seat in enumerate(self.seats) if seat.status == "active"]

    def _deal_street(self):
        next_street = {"preflop": ("flop", 3), "flop": ("turn", 1), "turn": ("river", 1)}
        self.street, count = next_street[self.street]
        self._deck.pop()  # Burn one card.
        self.board.extend(self._deck.pop() for _ in range(count))
        self.current_bet = 0
        self._last_raise = self.big_blind_amount
        self._acted_at = {}
        for seat in self.seats:
            seat.bet = 0
        self._pending = set(self._active())

    def _advance(self, after):
        """Find the next decision, automatically dealing through idle streets."""
        live = self._live()
        if len(live) == 1:
            self._finish(live)
            return
        while True:
            active = self._active()
            self._pending.intersection_update(active)
            if len(active) == 1:
                # No side betting against an all-in opponent. An outstanding
                # wager from a live opponent must still be matched or folded.
                only = active[0]
                self.current_bet = max(self.seats[i].bet for i in live if i != only)
                self._pending = {only} if self.seats[only].bet < self.current_bet else set()
            if self._pending:
                self.actor = next(i for i in self._order_after(after) if i in self._pending)
                return
            if self.street == "river":
                self._finish(live)
                return
            self._deal_street()
            after = self.button

    def _raise_bounds(self):
        seat = self.seats[self.actor]
        ceiling = seat.bet + seat.stack
        if ceiling <= self.current_bet or len(self._active()) < 2:
            return None, None
        at = self._acted_at.get(self.actor)
        if at is not None and self.current_bet - at < self._last_raise:
            return None, None
        return min(ceiling, self.current_bet + self._last_raise), ceiling

    def _legal(self):
        if self.done:
            return [], 0, None, None
        seat = self.seats[self.actor]
        owed = min(seat.stack, max(0, self.current_bet - seat.bet))
        actions = []
        if owed:
            actions.extend([{"id": "fold", "label": "Retirarse", "amount": 0},
                            {"id": "call", "label": "Igualar", "amount": owed}])
        else:
            actions.append({"id": "check", "label": "Pasar", "amount": 0})
        floor, ceiling = self._raise_bounds()
        if floor is not None:
            pot_after_call = sum(p.committed for p in self.seats) + owed
            targets = {floor, ceiling}
            for extra in (pot_after_call // 2, pot_after_call):
                targets.add(min(ceiling, max(floor, self.current_bet + extra)))
            for target in sorted(targets):
                label = "All-in" if target == ceiling else "Subir" if self.current_bet else "Apostar"
                actions.append({"id": f"raise_to_{target}", "label": label, "amount": target})
        return actions, owed, floor, ceiling

    def view(self, observer=0):
        if type(observer) is not int or not 0 <= observer < len(self.seats):
            raise ValueError("Unknown observer seat.")
        actions, owed, floor, ceiling = self._legal()
        return {
            "hand": self.hand, "seq": self.seq, "street": self.street, "actor": self.actor,
            "hero": observer, "button": self.button, "small_blind": self.small_blind,
            "big_blind": self.big_blind, "board": list(self.board), "buy_in": self.buy_in,
            "small_blind_amount": self.small_blind_amount, "big_blind_amount": self.big_blind_amount,
            "rake_bps": self.rake_bps, "rake_cap": self.rake_cap, "rake": self.rake,
            "pot": 0 if self.done else sum(seat.committed for seat in self.seats),
            "final_pot": self.final_pot, "payouts": list(self.payouts), "refunds": list(self.refunds),
            "seats": [
                {"seat": i, "stack": seat.stack, "bet": seat.bet, "committed": seat.committed,
                 "start_stack": self.start_stacks[i], "status": seat.status,
                 "cards": list(seat.cards) if i == observer or
                 (self.street == "showdown" and not seat.folded) else []}
                for i, seat in enumerate(self.seats)
            ],
            "to_call": owed, "min_raise_to": floor, "max_raise_to": ceiling,
            "legal": actions, "done": self.done,
        }

    def act(self, action_id):
        if self.done or not isinstance(action_id, str):
            raise ValueError("No action available.")
        actor = self.actor
        seat = self.seats[actor]
        owed = min(seat.stack, max(0, self.current_bet - seat.bet))
        if action_id == "fold" and owed:
            seat.folded = True
        elif action_id == "check" and owed == 0:
            pass
        elif action_id == "call" and owed:
            seat.put(owed)
        elif action_id.startswith("raise_to_"):
            raw = action_id[len("raise_to_"):]
            if not raw.isascii() or not raw.isdigit() or raw.startswith("0"):
                raise ValueError("Invalid raise target.")
            target = int(raw)
            floor, ceiling = self._raise_bounds()
            if floor is None or not floor <= target <= ceiling:
                raise ValueError("Raise outside legal range.")
            increase = target - self.current_bet
            seat.put(target - seat.bet)
            if increase >= self._last_raise:
                self._last_raise = increase
            self.current_bet = target
            self._pending.update(i for i in self._active() if self.seats[i].bet < target)
        else:
            raise ValueError("Illegal action.")
        self._acted_at[actor] = self.current_bet
        self._pending.discard(actor)
        self.seq += 1
        self._advance(actor)
        return self.view()

    def _finish(self, live):
        self.done = True
        self.actor = None
        self.street = "ended" if len(live) == 1 else "showdown"
        # Return uncalled chips before assigning contested pots, including an
        # unmatched blind when everyone folds. A refund is never a pot win.
        by_commitment = sorted(range(len(self.seats)), key=lambda i: self.seats[i].committed)
        top = by_commitment[-1]
        excess = self.seats[top].committed - self.seats[by_commitment[-2]].committed
        self.refunds[top] = excess
        self.seats[top].committed -= excess
        self.seats[top].stack += excess
        self.final_pot = sum(s.committed for s in self.seats)
        if self.board:
            self.rake = pot_rake(self.final_pot, self.rake_bps, self.rake_cap)
        if len(live) == 1:
            self.payouts[live[0]] = self.final_pot - self.rake
        else:
            ranks = {i: rank_hand(self.seats[i].cards + self.board) for i in live}
            # Folded contributions can create extra contribution thresholds,
            # but a side pot starts only when the eligible seats change.
            pots = {}
            lower = 0
            for level in sorted({seat.committed for seat in self.seats if seat.committed}):
                contributors = [i for i, seat in enumerate(self.seats) if seat.committed >= level]
                size = (level - lower) * len(contributors)
                eligible = tuple(i for i in contributors if i in ranks)
                pots[eligible] = pots.get(eligible, 0) + size
                lower = level
            fees = rake_allocation(pots, self.rake)
            for eligible, size in pots.items():
                best = max(ranks[i] for i in eligible)
                winners = [i for i in self._order_after(self.button)
                           if i in eligible and ranks[i] == best]
                share, odd = divmod(size - fees[eligible], len(winners))
                for pos, idx in enumerate(winners):
                    self.payouts[idx] += share + (pos < odd)
        for i, seat in enumerate(self.seats):
            seat.stack += self.payouts[i]
            seat.bet = 0
