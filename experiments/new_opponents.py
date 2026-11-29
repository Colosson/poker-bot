"""Heterogeneous synthetic cash opponents for independent, local practice cohorts."""
import hashlib
import json
import math
import random
from bisect import bisect_left
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations

from strategy.cash_math import position_depth, pots_on_call
from strategy.policy import _cached_shares
from strategy.preflop import lookup
from table.engine import DECK


FAMILIES = ("loose_passive", "calling_station", "tight_passive",
            "erratic_aggressive", "selective_aggressive")
RECREATIONAL = FAMILIES[:-1]
REGULAR = FAMILIES[-1]
# Family centers. Widths are fractions of hand combinations, opening aggression is conditional on entry.
# The remaining coordinates govern defence, pressure, value/bluff frequency, price margin and sizing.
CENTERS = {
    "loose_passive":        (.34, .14, .26, .33, .040, .43, .030,  .035, .47),
    "calling_station":      (.48, .10, .13, .57, .020, .30, .010, -.065, .40),
    "tight_passive":        (.13, .10, .38, .12, .034, .43, .022,  .135, .52),
    "erratic_aggressive":   (.31, .19, .78, .33, .160, .78, .190,  .045, .86),
    "selective_aggressive": (.15, .19, .92, .19, .084, .84, .063,  .080, .65),
}
SPREAD = (.044, .025, .080, .045, .014, .075, .012, .027, .100)
LATE = {"UTG":0., "HJ":.2, "CO":.65, "BTN":1., "BTN/SB":1., "SB":.50, "BB":.35}


@dataclass(frozen=True)
class Individual:
    family: str
    individual_id: str
    entry_width: float
    late_width: float
    initiative: float
    defend_width: float
    reraise_width: float
    value_frequency: float
    bluff_frequency: float
    postflop_margin: float
    pot_fraction: float


def entropy(*parts):
    payload = json.dumps(parts,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()
    return hashlib.blake2b(payload,digest_size=16,person=b"cash-cohort-v1").digest()


def make_individual(family, seed):
    """Sample this synthetic player's persistent parameters, separately from game or deck noise."""
    if family not in CENTERS:
        raise ValueError("Unknown behavioral family")
    identity = entropy("individual",family,seed)
    rng = random.Random(identity)
    values = []
    for i,(mean,width) in enumerate(zip(CENTERS[family],SPREAD)):
        value = mean + rng.uniform(-width,width)
        values.append(value if i==7 else max(.001,min(.999,value)))
    return Individual(family,identity.hex(),*values)


def _seated(families, seed, hero):
    if type(hero) is not int or not 0 <= hero < 6:
        raise ValueError("Hero must be a seat from 0 to 5")
    rng = random.Random(entropy("layout",seed))
    families = list(families)
    rng.shuffle(families)
    return {(hero+k+1)%6:make_individual(f,[seed,"relative-seat",k]) for k,f in enumerate(families)}


def session_roster(seed, hero=0):
    """One distinct individual from each of four recreational families and one selective regular."""
    return _seated(FAMILIES,seed,hero)


def stratified_roster(focal_family, seed, hero=0):
    """Three focal recreational opponents plus another and one regular, or two reference regulars."""
    rng = random.Random(entropy("composition",focal_family,seed))
    if focal_family == REGULAR:
        families = [REGULAR,REGULAR,*rng.sample(RECREATIONAL,3)]
    elif focal_family in RECREATIONAL:
        other = rng.choice([f for f in RECREATIONAL if f!=focal_family])
        families = [focal_family]*3 + [other, REGULAR]
    else:
        raise ValueError("Unknown focal family")
    return _seated(families,[seed,"stratum",focal_family],hero)


@lru_cache(maxsize=1)
def _hu_ranks():
    return tuple(sorted(lookup(pair,1) for pair in combinations(DECK,2)))


def _best_size(raises, target):
    return min(raises,key=lambda m:(abs(m["amount"]-target),m["amount"]))["id"]


def _draw(hole, board):
    if len(board)==5:
        return False
    if any(sum(c[1]==s for c in (*hole,*board))==4 for s in {c[1] for c in hole}):
        return True
    ranks = "23456789TJQKA"
    public = {ranks.index(c[0])+2 for c in board}
    all_ranks = public | {ranks.index(c[0])+2 for c in hole}
    if 14 in public:
        public.add(1)
    if 14 in all_ranks:
        all_ranks.add(1)
    return any(len(set(range(n,n+5))&all_ranks)==4 and len(set(range(n,n+5))&public)<4 for n in range(1,11))


def choose_opponent(view, seed, individual):
    """Return an advertised move, using only the actor's cards and public observations."""
    actor = view["actor"]
    if actor is None or view["done"] or view["hero"]!=actor:
        raise ValueError("A live decision for its acting observer is required")
    me = view["seats"][actor]
    hole = tuple(sorted(me["cards"]))
    board = tuple(sorted(view["board"]))
    if len(hole)!=2 or len(board) not in (0,3,4,5) or len(set((*hole,*board)))!=len(hole)+len(board):
        raise ValueError("Invalid visible cards")
    p = individual
    # All downstream behavior uses persistent traits. The ground-truth label is never read by the policy.
    rng = random.Random(entropy("decision",seed,p.individual_id,view["hand"],view["seq"],actor))
    legal = {a["id"] for a in view["legal"]}
    raises = [a for a in view["legal"] if a["id"].startswith("raise_to_")]
    cost = view["to_call"]
    bb = view["big_blind_amount"]
    live = [s for s in view["seats"] if s["status"] in ("active","all_in")]
    high = max(s["bet"] for s in live)
    layers,_ = pots_on_call(view,me,cost)
    gross,net = sum(pot[0] for pot in layers),sum(pot[1] for pot in layers)
    price = cost/net if net else 1.
    pos,ip,depths = position_depth(view,me,gross,cost)
    ip = .5 if ip is None else ip
    eff = max(d[1]*bb for d in depths)
    spr = max((d[2] or 0) for d in depths)
    rivals = len(live)-1
    if not board:
        q = bisect_left(_hu_ranks(),lookup(hole,1))/1326.
        late = LATE[pos]
        strength = q+rng.uniform(-.048,.048)
        if high <= bb:
            enters = strength >= 1-p.entry_width-p.late_width*late
            attack = enters and (rng.random() < p.initiative or q>.982)
            limpers = sum(s["bet"]==bb and s["seat"] not in (actor,view["big_blind"]) for s in live)
            size = (1.75 + p.pot_fraction + rng.random()*.38 + .70*limpers)*bb
        else:
            pressure = max(0.,math.log2(high/(2*bb)))
            width = p.defend_width + .075*late + .045*(pos=="BB") - .075*pressure
            enters = strength >= 1-max(.028,width) or q>=.994
            attack = enters and (strength>=1-max(.012,p.reraise_width-.02*pressure) or
                                 (q>.40 and rng.random()<p.bluff_frequency*.25))
            size = high*(2.5 + p.pot_fraction + .4*(1-ip))
            if size > .42*eff:
                size = eff
        if attack and raises:
            return _best_size(raises,min(eff,size))
        if "check" in legal:
            return "check"
        return "call" if enters else "fold"
    shares = _cached_shares(hole,board,rivals,24)
    equity = sum(pot[1]*shares[pot[2]] for pot in layers)/net if net else 0.
    estimate = equity+rng.uniform(-.05,.05)
    fair = 1/(rivals+1)
    value = estimate > fair + .14 + .06*(1-ip) + .07*(cost>0)
    is_draw = _draw(hole,board)
    bluff = p.bluff_frequency*(.8+.45*ip)*(1.45 if is_draw else .62)/max(1,rivals)
    attack = (value and rng.random()<p.value_frequency) or rng.random()<bluff*(.45 if cost else 1.)
    if attack and raises:
        size = high + max(bb,net*p.pot_fraction*(.85+.30*rng.random()))
        if spr<1.30 and value:
            size = eff
        return _best_size(raises,min(eff,size))
    if "check" in legal:
        return "check"
    margin = p.postflop_margin + .032*(1-ip) + .035*(len(board)<5 and spr>2)
    return "call" if net and estimate >= max(.015,price+margin) else "fold"
