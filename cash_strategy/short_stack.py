"""A position-aware no-ante cash policy for the local simulator."""
import math
import random

from strategy.cash_math import pots_on_call
from strategy.policy import _facts, _rule_choice
from strategy.preflop import class_name
from table.engine import RANKS

from .ranges import BLOCKERS, OPEN, PREMIUM, SMALL_BLIND_COMPLETE, TIGHT_VALUE, WIDE_VALUE, call_equities
from . import knobs as _knobs


def tempered(weights, temperature):
    if not math.isfinite(temperature) or not 0 <= temperature <= 1:
        raise ValueError("La temperatura debe estar entre 0 y 1")
    largest = max(weights, key=weights.get)
    if temperature == 0:
        return {largest: 1.}
    max_weight = weights[largest]
    adjusted = {k:(w/max_weight)**(.35/temperature) for k,w in weights.items() if w>0}
    total = sum(adjusted.values())
    return {k:w/total for k,w in adjusted.items() if w}


def sample(weights, view, seed):
    # The draw depends only on the documented session seed and the public turn identifier.
    rng = random.Random(f"short-cash/mix/{seed}/{view['hand']}/{view['hero']}/{view['seq']}")
    actions = sorted(weights)
    return rng.choices(actions, weights=[weights[a] for a in actions], k=1)[0]


def pair_mix(first, second, prob):
    if first == second or prob >= 1:
        return {first:1.}
    if prob <= 0:
        return {second:1.}
    return {first:prob, second:1-prob}


def nearest_raise(raises, target, ceiling):
    if not raises:
        return None
    return min(raises, key=lambda r:(abs(min(r["amount"],ceiling)-min(target,ceiling)),r["amount"]))["id"]


def opening_frequency(hand, position, depth, limpers=0):
    core, edge = OPEN[position]
    freq = 1. if hand in core else .45 if hand in edge else 0.
    hi, lo = (RANKS.index(c)+2 for c in hand[:2])
    low_pair = hi == lo and hi <= 5
    connector = hand.endswith("s") and hi <= 10 and hi-lo <= 2
    short = min(1., max(0., (20-depth)/10))
    if position == "BTN" and hand in ("A5o","A6o","A7o","A8o","K9o","Q9o","J9o","T9o"):
        freq *= min(1., .48 + .041*(depth-20)) if depth>=20 else .48-.22*short
    if (low_pair or connector) and position not in ("BTN/SB","SB"):
        freq *= 1-.55*short
    if depth > 20 and position in ("CO","BTN","BTN/SB") and (low_pair or connector):
        if hand in edge or (connector and hi>=6 and hi-lo==1):
            freq += .25 * min(1., (depth-20)/10)
    if position == "BTN/SB" and freq == 0 and hand in SMALL_BLIND_COMPLETE:
        freq = .30
    if limpers and hand not in WIDE_VALUE:
        freq *= .50 if limpers==1 else .22
    return min(freq, 1.)


def action_context(view, bb):
    """Use observed preflop actions if available. Older pixel snapshots expose street bets."""
    h = view.get("preflop_history")
    seats = view["seats"]
    if h is not None:
        raises = [row["seat"] for row in h if row["chosen"].startswith("raise_to_")]
        limpers = sum(row["chosen"]=="call" for row in h) if not raises else 0
        return raises, limpers
    order = sorted(seats, key=lambda s:(s["seat"]-view["big_blind"]-1)%len(seats))
    # Infer one aggressor per distinct visible raise level. Equal bets can be callers.
    levels = sorted({s["bet"] for s in order if s["bet"]>bb})
    raises = [next(s["seat"] for s in order if s["bet"]==level) for level in levels]
    limpers = sum(s["seat"]!=view["big_blind"] and s["bet"]==bb for s in order) if not raises else 0
    return raises, limpers


def position_of(view, seat):
    labels = {2:("BTN/SB","BB"),3:("BTN","SB","BB"),4:("BTN","SB","BB","CO"),
              5:("BTN","SB","BB","HJ","CO"),6:("BTN","SB","BB","UTG","HJ","CO")}
    n = len(view["seats"])
    return labels[n][(seat-view["button"])%n]


def open_plan(hand, facts, view, depth, limpers, raises, fold_or_check):
    pos, bb = facts["position"], facts["bb"]
    freq = opening_frequency(hand,pos,depth,limpers)
    # At 10 BB some pairs/high aces gain from capturing dead money immediately.
    # Retain a small size with premium pairs. A shove can be declined by opponents.
    shove = depth<=8 or (depth<=11 and (limpers>0 or hand in ("66","77","88","99","TT","AQo","AKo")))
    normal_bb = (2. if depth<=15 else 2.3) + (.45 if pos=="SB" else 0.) + limpers
    target = nearest_raise(raises, (depth if shove else normal_bb)*bb, depth*bb)
    passive = fold_or_check
    if (pos in ("SB","BTN/SB") and "call" in {a["id"] for a in view["legal"]}
            and (hand in SMALL_BLIND_COMPLETE or (freq>0 and hand not in WIDE_VALUE))):
        # Deep stacks (paso 7): do not complete out of position without the
        # pot odds; the 10/20 BB calibrated behaviour is untouched.
        odds = facts["call_pot_odds"]
        if depth > _knobs.deep_patches()["sb_complete_min_depth_bb"] and odds is not None \
                and facts["equity_vs_random"] < odds:
            passive = fold_or_check
        else:
            passive = "call"
    if not target:
        # A blind posted all-in can leave only a call or fold without any raise in the history.
        odds = facts["call_pot_odds"]
        if (fold_or_check=="fold" and odds is not None and facts["eligible_equity"]>=odds):
            return {"call":1.},None
        return {fold_or_check:1.},None
    return pair_mix(target,passive,freq),target


def vs_raise_plan(hand, facts, view, depth, aggressors, raises, fold_or_check, trials):
    bb, cost = facts["bb"], facts["call_cost"]
    hero, actor = view["seats"][view["hero"]], aggressors[-1]
    villain = view["seats"][actor]
    vill_pos = position_of(view,actor)
    late = vill_pos in ("CO","BTN","SB","BTN/SB","BB")
    raised_to = max(s["bet"] for s in view["seats"])
    capped = cost >= hero["stack"] or villain["status"]=="all_in"
    fourbet = len(aggressors)>=3
    if fourbet:
        label = "four_bet"
    elif len(aggressors)>=2:
        label = "strong"
    elif capped or raised_to >= .65*depth*bb:
        label = "wide_jam" if late else "tight_jam"
    else:
        label = "late" if late and vill_pos!="CO" else "middle" if vill_pos in ("CO","HJ") else "early"
    # Use callers who have actually matched the opener. Account for the different
    # number of eligible rivals in each layer. Unacted seats can still enter later.
    invested = [s for s in view["seats"] if s["seat"]!=hero["seat"] and s["status"] in ("active","all_in")
                and (s["seat"]==actor or s["bet"]>=raised_to or s["status"]=="all_in")]
    n = max(1,len(invested))
    shares = call_equities(hand,label,n,max(192,trials))
    pots, _ = pots_on_call(view,hero,cost)
    net = sum(amount for _,amount,_ in pots)
    eq = sum(amount*shares[min(n,k)] for _,amount,k in pots)/net if net else 0.
    odds = facts["call_pot_odds"]
    if odds is None:
        return {fold_or_check:1.},None,eq,label
    ip = facts["postflop_position_share"] or 0.
    realization = 0 if cost==hero["stack"] or (capped and not raises and n==1) else .065 + .075*(1-ip)
    if hero["seat"] != view["big_blind"] and n==1 and not capped:
        realization += .025
    margin = eq-odds-realization
    can_call = "call" in {a["id"] for a in view["legal"]}
    passive = "call" if can_call and margin>=0 else fold_or_check
    if (can_call and len(hand) == 2 and hand[0] == hand[1]
            and depth >= _knobs.deep_patches()["set_mining_min_depth_bb"]
            and cost <= depth * bb / _knobs.deep_patches()["set_mining_cost_divisor"]
            and not fourbet):
        # Deep set-mining (paso 7): any pocket pair calls a small raise
        # (20-to-1 rule); the 10/20 BB calibrated behaviour is untouched.
        passive = "call"
    if (can_call and len(hand) == 3 and hand[2] == "s"
            and depth >= _knobs.deep_patches()["suited_connector_min_depth_bb"]
            and cost <= _knobs.deep_patches()["suited_connector_max_cost_bb"] * bb
            and not fourbet and not capped
            and 1 <= RANKS.index(hand[0]) - RANKS.index(hand[1]) <= 2):
        # Deep implied odds (paso 7): suited connectors call small raises.
        passive = "call"
    if capped and not raises:
        # Chip EV when the call closes action at all-in; only marginal MC estimates mix.
        if not can_call:
            return {fold_or_check:1.},None,eq,label
        p = 1. if margin>.025 else 0. if margin<-.025 else .5+margin/.05
        return pair_mix("call",fold_or_check,p),None,eq,label
    target_bb = (3.0 if ip>=.5 else 3.5)*raised_to/bb
    if target_bb>=.38*depth or depth<=15:
        target_bb=depth
    target=nearest_raise(raises,target_bb*bb,depth*bb)
    if target and ((hand in PREMIUM and not fourbet) or hand in ("AA","KK")):
        return {target:1.},target,eq,label
    value = WIDE_VALUE if late and len(aggressors)==1 else TIGHT_VALUE
    if target and hand in value and margin>.06 and not fourbet:
        return pair_mix(target,passive,.78),target,eq,label
    if (target and hand in BLOCKERS and late and not capped and depth>=22 and len(aggressors)==1
            and n==1 and raised_to<=3*bb and target_bb<depth):
        return pair_mix(target,passive,.22),target,eq,label
    if can_call and abs(margin)<.035:
        return pair_mix("call",fold_or_check,.5+margin/.07),target,eq,label
    return {passive:1.},target,eq,label


def postflop_plan(facts, view, raises, depth):
    base = _rule_choice(facts,view["legal"])
    if not raises or not facts["eligible_net"]:
        return {base:1.}, None
    bb = facts["bb"]
    street_high = max(s["bet"] for s in view["seats"] if s["status"] in ("active","all_in"))
    eq = facts["eligible_equity"]
    active = sum(s["status"] in ("active","all_in") for s in view["seats"])-1
    target = nearest_raise(raises,street_high + max(bb,.55*facts["eligible_net"]),depth*bb)
    if base.startswith("raise_to_"):
        passive = "call" if facts["call_cost"] else "check"
        if eq>.70 or facts["street"]=="river" or facts["call_cost"]:
            return {base:1.},base
        return pair_mix(base,passive,.82),base
    draw = facts["draw"]
    if (base=="check" and active==1 and draw and draw["outs"]>=8 and facts["street"]!="river"
            and (facts["postflop_position_share"] or 0)>=.5):
        return pair_mix(target,"check",.28),target
    return {base:1.},target


def decide_study(view, *, seed, temperature=.35, trials=72):
    facts = _facts(view,trials)
    hero = view["seats"][view["hero"]]
    live_rivals = [s for s in view["seats"] if s["seat"]!=hero["seat"] and s["status"] in ("active","all_in")]
    bb = facts["bb"]
    start = lambda s: s.get("start_stack",s["stack"]+s.get("committed",s["bet"]))
    depth = min(start(hero),max(start(s) for s in live_rivals))/bb
    street_depth = max(row[1] for row in facts["rival_depths"])
    hand = class_name(facts["hero_cards"])
    raises = [a for a in view["legal"] if a["id"].startswith("raise_to_")]
    free = "check" if not facts["call_cost"] else "fold"
    eq, assumed_range = None, None
    if depth>30 or not facts["eligible_net"]:
        action = _rule_choice(facts,view["legal"])
        weights, target = {action:1.}, action if action.startswith("raise_to_") else None
        context = "legacy_deep" if depth>30 else "empty_net_pot"
    elif view["street"]=="preflop":
        history, limpers = action_context(view,bb)
        if not history:
            context = "isolation" if limpers else "unopened"
            weights,target = open_plan(hand,facts,view,depth,limpers,raises,free)
        else:
            context = "facing_open" if len(history)==1 else "facing_reraise"
            weights,target,eq,assumed_range = vs_raise_plan(hand,facts,view,depth,history,raises,free,trials)
    else:
        context = "postflop"
        weights,target = postflop_plan(facts,view,raises,street_depth)
    probs = tempered(weights,temperature)
    return dict(chosen=sample(probs,view,seed),action_weights=probs,raise_target=target,context=context,
                position=facts["position"],hand_class=hand,effective_bb=depth,temperature=temperature,
                equity=facts["equity_vs_random"],pot_odds=facts["call_pot_odds"],eligible_equity=facts["eligible_equity"],
                range_equity=eq,opponent_range=assumed_range,checkdown_ev_chips=facts["checkdown_ev_chips"],
                model="short-cash-v1",policy="study",fallback=None,usage_known=True,request_attempted=False,
                input_tokens=0,output_tokens=0,cost_usd=0.)
