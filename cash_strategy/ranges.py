"""Authored ranges for a local no-ante cash simulation; weights are research hypotheses."""
import random
from functools import lru_cache
from itertools import combinations

from strategy.preflop import class_name
from table.engine import DECK, RANKS, rank_hand


def expand(spec):
    """Expand 77+, ATs+ and individual classes using standard poker notation."""
    result = set()
    for token in spec.split():
        hand = token.rstrip("+")
        if not token.endswith("+"):
            result.add(hand)
        elif hand[0] == hand[1]:
            result.update(r + r for r in RANKS[RANKS.index(hand[0]):])
        else:
            result.update(hand[0] + r + hand[2] for r in RANKS[RANKS.index(hand[1]):RANKS.index(hand[0])])
    return frozenset(result)


# At 20 BB these are the core and boundary hands when first to enter.
# An unlisted hand can still check its free option in the big blind.
OPEN = {position: (expand(core), expand(boundary)) for position, core, boundary in (
    ("UTG", "55+ A8s+ A5s A4s KTs+ QTs+ JTs T9s ATo+ KJo+ QJo", "44 A7s A6s A3s K9s Q9s J9s 98s A9o"),
    ("HJ",  "44+ A6s+ A5s A4s K9s+ Q9s+ J9s+ T9s ATo+ KJo+ QJo", "33 A3s A2s K8s J8s 98s 87s KTo A9o QTo"),
    ("CO",  "33+ A2s+ K7s+ Q8s+ J8s+ T8s+ 98s 87s A9o+ KTo+ QTo+ JTo", "22 K5s K6s Q7s 97s 76s 65s A7o A8o K9o"),
    ("BTN", "22+ A2s+ K4s+ Q7s+ J7s+ T7s+ 97s+ 86s+ 76s 65s A5o+ K9o+ Q9o+ J9o+ T9o",
            "K2s K3s Q5s Q6s J6s 96s 85s 75s 54s A2o A3o A4o K8o Q8o J8o T8o"),
    ("SB",  "22+ A2s+ K2s+ Q6s+ J7s+ T7s+ 97s+ 86s+ 76s 65s A2o+ K8o+ Q9o+ J9o+ T9o",
            "Q2s Q3s Q4s Q5s J5s J6s T6s 96s 85s 75s 64s 54s K5o K6o K7o Q7o Q8o J8o T8o 98o"),
)}
OPEN["BTN/SB"] = OPEN["SB"]
OPEN["BB"] = OPEN["CO"]  # Isolation after limps, never an unopened raise-first-in spot.

PREMIUM = expand("QQ+ AKs AKo")
WIDE_VALUE = expand("88+ ATs+ KQs AJo+")
TIGHT_VALUE = expand("TT+ AQs+ AKo")
SMALL_BLIND_COMPLETE = expand("Q2s+ J3s+ T4s+ 95s+ 85s+ 74s+ 64s+ 54s K2o+ Q6o+ J7o+ T7o+ 97o+ 87o")
BLOCKERS = expand("A5s A4s")
# Ranges for estimating the equity of a call after visible aggression.
VILLAIN = {
    "early": OPEN["UTG"][0] | OPEN["UTG"][1],
    "middle": OPEN["CO"][0],
    "late": OPEN["BTN"][0] | OPEN["BTN"][1],
    "strong": expand("99+ AJs+ KQs AQo+ A5s"),
    "tight_jam": expand("88+ AJs+ KQs AQo+"),
    "wide_jam": expand("55+ A8s+ A5s KTs+ QJs ATo+ KQo"),
    "four_bet": expand("QQ+ AKs AKo"),
    "caller": expand("44+ A8s+ A5s KTs+ QTs+ JTs T9s AJo+ KQo"),
}


@lru_cache(maxsize=None)
def opponent_combos(name):
    return tuple(pair for pair in combinations(DECK, 2) if class_name(pair) in VILLAIN[name])


@lru_cache(maxsize=4096)
def call_equities(hand, villain, players, trials):
    """Joint showdown shares vs one specified raising range and zero or more flat callers."""
    hero = (hand[0]+"s", hand[1]+("s" if hand.endswith("s") else "h"))
    pools = [[pair for pair in opponent_combos(label) if not set(hero).intersection(pair)]
             for label in (villain, *(["caller"] * (players-1)))]
    rng = random.Random(f"cash-range-v1/{hand}/{villain}/{players}/{trials}")
    won = [0.] * (players + 1)
    for _ in range(trials):
        # Reject the whole tuple on card collision to keep joint combinations equiprobable.
        while True:
            sampled = [rng.choice(pool) for pool in pools]
            used = set(hero).union(*sampled)
            if len(used) == 2*(players+1):
                break
        board = rng.sample([c for c in DECK if c not in used], 5)
        hero_rank = rank_hand([*hero,*board])
        ties = 1
        for i,pair in enumerate(sampled,1):
            other_rank = rank_hand([*pair,*board])
            if other_rank > hero_rank:
                break
            ties += other_rank == hero_rank
            won[i] += 1/ties
    return (1., *(value/trials for value in won[1:]))
