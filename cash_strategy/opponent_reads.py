"""Infer styles of simulated seats using completed hands and public betting actions."""
import json
import math
from functools import lru_cache
from pathlib import Path


MODEL_PATH = Path(__file__).with_name("data") / "short_cash_styles.json"
FEATURES = ("no_entry", "limp_or_flat", "pre_raise", "free_check", "free_bet",
            "priced_fold", "priced_call", "priced_raise")
GROUPS = ((0, 1, 2), (3, 4), (5, 6, 7))
REGULAR = "selective_aggressive"
MIN_HANDS = 30


@lru_cache(maxsize=1)
def fitted_styles():
    return json.loads(MODEL_PATH.read_text(encoding="utf-8"))["probabilities"]


def classify(counts, model):
    hands = sum(counts[:3])
    read = {"style":"unknown", "group":"unknown", "hands":hands, "score":None,
            "vpip":round((counts[1]+counts[2])/hands, 3) if hands else None,
            "pfr":round(counts[2]/hands, 3) if hands else None}
    if hands < MIN_HANDS:
        return read
    # A tempered likelihood prevents several correlated street actions from conveying
    # as much information as independent hands. Equal style priors allow abstention.
    scores = {name: .55*sum(n*math.log(p) for n,p in zip(counts,probs))
              for name,probs in model.items()}
    top = max(scores, key=scores.get)
    likelihood = {k:math.exp(v-scores[top]) for k,v in scores.items()}
    z = sum(likelihood.values())
    probs = {k:v/z for k,v in likelihood.items()}
    if probs[top] >= .72:
        read["style"] = top
    # Balance the two broader classes. Four recreational templates must not win solely by number.
    regular_like = likelihood[REGULAR]
    recreational_like = (z-regular_like)/(len(scores)-1)
    regular_share = regular_like / (regular_like+recreational_like)
    score = max(regular_share,1-regular_share)
    if score >= .85:
        read["group"] = "regular_like" if regular_share>.5 else "recreational_like"
    read["score"] = round(score,3)
    return read


class TableReads:
    """One table of persistent simulated identities; reset any seat when it changes occupant."""
    def __init__(self, seats, model=None):
        self.seats = seats
        self.model = fitted_styles() if model is None else model
        self.counts = [[0]*len(FEATURES) for _ in range(seats)]
        self.hand = None
        self.pending = None
        self.last_seq = -1
        self._cache = {}

    def reset_seat(self, seat):
        if self.pending is not None:
            raise ValueError("Cambiar ocupantes entre manos")
        self.counts[seat] = [0]*len(FEATURES)
        self._cache.pop(seat, None)

    def start_hand(self, hand_key):
        if self.pending is not None and self.hand == hand_key:
            return
        self.finish_hand()
        self.hand = hand_key
        self.pending = [[0]*len(FEATURES) for _ in range(self.seats)]
        self.last_seq = -1

    def observe(self, view, chosen):
        if self.pending is None or view["done"] or view["seq"]<=self.last_seq:
            raise ValueError("Turno repetido, finalizado o fuera de secuencia")
        self.last_seq = view["seq"]
        seat = view["actor"]
        row = self.pending[seat]
        raise_bet = chosen.startswith("raise_to_")
        if view["street"] == "preflop":
            if raise_bet:
                row[2],row[1] = 1,0
            elif chosen == "call" and not row[2]:
                row[1] = 1
        elif view["to_call"] > 0:
            row[7 if raise_bet else 6 if chosen=="call" else 5] += 1
        elif any(a["id"].startswith("raise_to_") for a in view["legal"]):
            row[4 if raise_bet else 3] += 1

    def finish_hand(self):
        if self.pending is None:
            return
        for seat,row in enumerate(self.pending):
            row[0] = int(not row[1] and not row[2])
            for i,n in enumerate(row):
                self.counts[seat][i] += n
        self.pending = None
        self._cache.clear()

    def for_hero(self, hero):
        for seat in range(self.seats):
            if seat != hero and seat not in self._cache:
                self._cache[seat] = classify(self.counts[seat], self.model)
        return {seat:dict(self._cache[seat]) for seat in range(self.seats) if seat!=hero}
