"""Cash policy fitted in simulation; only public bets, board and the acting player's cards enter."""
import json
import random
from bisect import bisect_left, bisect_right
from functools import lru_cache
from itertools import accumulate, combinations
from pathlib import Path

from cash_strategy import studied_jev
from cash_strategy.short_stack import action_context, decide_study, open_plan, tempered, vs_raise_plan
from strategy.cash_math import pots_on_call
from strategy.policy import _facts
from table.engine import CARD_VALUES, DECK, rank_hand


@lru_cache(maxsize=1)
def frequencies():
    return json.loads(Path(__file__).with_name("tuned_frequencies.json").read_text())


def deep_preflop(view, plan, temperature, trials):
    facts = _facts(view, trials)
    actions = view["legal"]
    raises = [a for a in actions if a["id"].startswith("raise_to_")]
    passive = "check" if any(a["id"]=="check" for a in actions) else "fold"
    depth = plan["effective_bb"]
    aggressors, limpers = action_context(view, facts["bb"])
    if aggressors:
        weights, target, equity, label = vs_raise_plan(plan["hand_class"], facts, view, depth, aggressors,
                                                      raises, passive, trials)
        plan.update(context="deep_defense", range_equity=equity, opponent_range=label)
    else:
        weights, target = open_plan(plan["hand_class"], facts, view, depth, limpers, raises, passive)
        plan["context"] = "deep_isolation" if limpers else "deep_open"
    plan.update(action_weights=tempered(weights, temperature), raise_target=target, tuning_reason="deep_positional_ranges")


def drawing_combo(hole, board):
    if len(board) == 5:
        return False
    ranks = {CARD_VALUES[c] for c in (*hole, *board)}
    board_ranks = {CARD_VALUES[c] for c in board}
    if 14 in ranks:
        ranks.add(1)
    if 14 in board_ranks:
        board_ranks.add(1)
    straight_outs = set()
    for top in range(5, 15):
        window = set(range(top-4, top+1))
        missing = window - ranks
        if len(missing) == 1 and len(window - board_ranks) > 1:
            straight_outs.update(missing)
    suits = [c[1] for c in (*hole,*board)]
    return len(straight_outs) >= 2 or any(suits.count(c[1]) == 4 for c in hole)


@lru_cache(maxsize=2048)
def combo_features(hole, board):
    remaining = tuple(c for c in DECK if c not in hole and c not in board)
    pool = list(combinations(remaining, 2))
    rng = random.Random("cash-range-grid/" + "".join((*hole, *board)))
    # Exact on the river; a stratified-by-strength importance pool suffices with future streets.
    combos = pool if len(board) == 5 else rng.sample(pool, min(192, len(pool)))
    ranks = [rank_hand(pair+board) for pair in combos]
    ordered = sorted(ranks)
    percentiles = [(bisect_left(ordered,r) + bisect_right(ordered,r)) / (2*len(ordered)) for r in ranks]
    draws = [drawing_combo(pair,board) for pair in combos]
    return remaining, combos, percentiles, draws, ranks


def range_weights(quantiles, draws, width, bluff, draw_weight):
    # Smooth the top-width cut and leave nonzero weight on bluffs and lower-showdown-value draws.
    return [bluff + min(1., max(0., (q-(1-width))/.10+.5)) + draw_weight*draw
            for q, draw in zip(quantiles,draws)]


@lru_cache(maxsize=4096)
def pressure_equities(hole, board, responding_to_raise, rivals, matched, trials, prior_barrels=0):
    from cash_strategy.knobs import pressure_priors
    priors = pressure_priors()
    remaining, combos, ranks_pct, draws, ranks = combo_features(hole, board)
    width = (priors["width_raise"] if responding_to_raise else priors["width_bet"]) \
        * (priors["multiway_width_factor"] if rivals > 1 else 1.) \
        / (1 + priors["prior_barrel_decay"] * prior_barrels)
    # The bluff fractions are perillas del entrenador (postflop_pressure_priors).
    bet = range_weights(ranks_pct, draws, width,
                        priors["bluff_raise"] if responding_to_raise else priors["bluff_bet"], .42)
    stays = range_weights(ranks_pct, draws, width * .55, .015, .24)
    if len(board)==5 and rivals==1:
        ours = rank_hand(hole+board)
        payoff = [1. if ours>r else .5 if ours==r else 0. for r in ranks]
        return tuple(sum(w*y for w,y in zip(weights,payoff))/sum(weights) for weights in (bet, stays))
    callers = range_weights(ranks_pct,draws,.50,.12,.55)
    other_weights = [callers if i<matched-1 else None for i in range(rivals-1)]
    cdfs = [list(accumulate(w)) if w is not None else None for w in [bet, *other_weights]]
    rng = random.Random(repr(("cash-pressure-1",hole,board,responding_to_raise,rivals,matched,trials)))
    weighted_win = weighted_count = wins = 0.
    for _ in range(max(48, trials)):
        # Reject a whole tuple if any two ranges draw the same card.
        while True:
            picks = [bisect_left(cdf, rng.random()*cdf[-1]) if cdf else rng.randrange(len(combos)) for cdf in cdfs]
            pairs = [combos[idx] for idx in picks]
            occupied = set().union(*pairs)
            if len(occupied) == 2*rivals:
                break
        future = tuple(rng.sample([c for c in remaining if c not in occupied], 5-len(board)))
        runout = board+future
        ours = rank_hand(hole+runout)
        others = [rank_hand(pair+runout) for pair in pairs]
        outcome = 0. if max(others)>ours else 1/(1+others.count(ours))
        wins += outcome
        # The same worlds estimate the additional selection if the aggressor calls our raise.
        ratio = stays[picks[0]] / bet[picks[0]]
        weighted_win += ratio*outcome
        weighted_count += ratio
    return wins/max(48,trials), weighted_win/weighted_count


def adjust_facing_bet(view, plan, trials):
    hero = view["seats"][view["hero"]]
    rivals = [s for s in view["seats"] if s["seat"]!=view["hero"] and s["status"] in ("active","all_in")]
    highest = max(s["bet"] for s in rivals)
    matched = sum(s["bet"]==highest for s in rivals)
    facing_raise = hero["bet"] > 0
    history = view.get("pressure_history", [])
    aggressor = next((r["seat"] for r in reversed(history)
                      if r["street"]==view["street"] and r["chosen"].startswith("raise_to_")), None)
    prior_streets = {r["street"] for r in history if r["seat"]==aggressor and r["street"] not in
                     ("preflop",view["street"]) and r["chosen"].startswith("raise_to_")}
    price = plan["pot_odds"]
    if price is None or (not facing_raise and price<.17 and matched==1):
        return
    cost = next((a["amount"] for a in view["legal"] if a["id"]=="call"),0)
    layers, _ = pots_on_call(view,hero,cost)
    # A strength model for one field cannot be applied to a different field in a side pot.
    if not layers or any(n != len(rivals) for _,_,n in layers):
        return
    equity, called_equity = pressure_equities(tuple(sorted(hero["cards"])),tuple(sorted(view["board"])),
                                               facing_raise,len(rivals),matched,trials,len(prior_streets))
    plan.update(betting_range_equity=equity, continuing_range_equity=called_equity)
    weights=plan["action_weights"]
    if "fold" in weights and len(weights)==1:
        return
    # Give borderline calls a sampling cushion. A nearly free all-in keeps its genuine pot odds.
    if equity+.035 < price:
        plan.update(action_weights={"fold":1.}, raise_target=None, tuning_reason="price_vs_betting_range")
    elif any(a.startswith("raise_to_") for a in weights) and called_equity < .54:
        plan.update(action_weights={"call":1.}, raise_target=None, tuning_reason="raise_lacks_worse_callers")


def decide_tuned(view, *, seed, reads=None, temperature=.35, trials=72):
    from cash_strategy.read_policy import decide_with_reads
    plan = decide_with_reads(view, seed=seed, temperature=temperature, trials=trials)
    live = [s["seat"] for s in view["seats"] if s["seat"]!=view["hero"] and s["status"] in ("active","all_in")]
    readings = reads if reads is not None else view.get("opponent_reads",{})
    public = ("hands","style","group","vpip","pfr","score")
    plan.update(model="cash-value-v2", policy="tuned", tuning_reason=None, read_adjustment=None,
                observed_rivals=[{"seat":s,**{k:readings[s][k] for k in public if k in readings[s]}}
                                 for s in sorted(live) if s in readings])
    if view["street"]=="preflop":
        if plan["context"]=="legacy_deep":
            deep_preflop(view,plan,temperature,trials)
    elif view["to_call"]>0:
        adjust_facing_bet(view,plan,trials)
    else:
        weights=plan["action_weights"]
        target=plan["raise_target"]
        if target in weights and "check" in weights:
            intent="value" if weights[target]>.5 else "draw"
            group=intent + ("_multi" if len(live)>1 else "_hu")
            fitted=frequencies().get(group)
            if fitted is not None:
                plan["action_weights"]=tempered({target:fitted, "check":1-fitted}, temperature)
                plan["tuning_reason"]="fitted_first_bet_"+group
        from value_sizing import apply_value_sizing
        plan=apply_value_sizing(view,plan)
    draw=studied_jev.family_action_draw(view, seed=seed)
    plan["chosen"]=studied_jev.local_control(plan, uniform_draw=draw)["chosen"]
    return plan
