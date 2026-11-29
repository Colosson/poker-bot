"""Paired, range-conditioned continuation EVs for archived laboratory spots. No provider calls."""

import argparse
from bisect import bisect
from concurrent.futures import ProcessPoolExecutor
from copy import copy
from hashlib import sha256
from itertools import combinations
import json
import math
import os
from pathlib import Path
import random
import statistics
import time

from cash_strategy.short_stack import decide_study
from experiments.cash_opponents import STYLES, choose_opponent
from experiments.studied_jev_bench import _spot
from strategy.preflop import class_name
from table.engine import DECK, Game


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "runs/estudio-short-stack-20261128/muestra-jev.json"
OUTPUT = ROOT / "runs/mejoras-jev-20261128/continuaciones.json"
COP_PER_BB = 10_000
HISTORY_TRIALS = 20
LAPSE = .04
RAISE_BANDWIDTH = .45
FUTURE_HERO_TRIALS = 72
RUN_SOURCES = ("table/engine.py", "experiments/cash_opponents.py", "strategy/preflop.py",
               "strategy/policy.py", "strategy/cash_math.py", "strategy/data/preflop_equity.csv",
               "cash_strategy/short_stack.py", "cash_strategy/ranges.py",
               "experiments/jev_counterfactual.py", "experiments/studied_jev_bench.py")


def source_hashes():
    return {name:sha256((ROOT/name).read_bytes()).hexdigest() for name in RUN_SOURCES}


def family(action):
    return "raise" if action.startswith("raise_to_") else action


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def stable_seed(*parts):
    return int.from_bytes(sha256(json.dumps(parts).encode()).digest()[:12], "big")


def _new_game(view):
    return Game(len(view["seats"]), 0, stacks=[s["start_stack"] for s in view["seats"]],
                small_blind=view["small_blind_amount"], big_blind=view["big_blind_amount"],
                buy_in_bb=view["buy_in"]//view["big_blind_amount"], rake_bps=view["rake_bps"],
                rake_cap_bb=view["rake_cap"]/view["big_blind_amount"])


def _dummy_deal(game, hero, hole, board):
    """Prepare a disposable state from visible cards. Dummy opponents are never measured."""
    remaining = [c for c in DECK if c not in (*hole, *board)]
    for i, seat in enumerate(game.seats):
        seat.cards = list(hole) if i == hero else [remaining.pop(), remaining.pop()]
    stack = []
    for prefix in (board[:3], board[3:4], board[4:5]):
        if prefix:
            stack.extend([remaining.pop(), *prefix])
    game._deck = remaining + list(reversed(stack))


def reconstruct(record):
    depth, scenario = record["depth_bb"], record["scenario"]
    start_seed, _ = _spot(depth, scenario, 0)
    attempt = record["deal_seed"] - start_seed
    if not 0 <= attempt < 256:
        raise ValueError("Unknown archived deal index")
    _, visible = _spot(depth, scenario, attempt)  # Returns only the observer's view.
    hero = visible["actor"]
    if (visible["seats"][hero]["cards"] != record["hero_cards"] or visible["board"] != record["board"]
            or visible["pot"] / visible["big_blind_amount"] != record["pot_bb"]
            or [a["id"] for a in visible["legal"]] != record["legal"]):
        raise ValueError("Archived public spot changed")
    game = _new_game(visible)
    _dummy_deal(game, hero, record["hero_cards"], record["board"])
    history, observations = [], []
    def advance(chosen):
        seat = game.actor
        historical = game.view(observer=seat)
        # Remove the observer's temporary placeholder. Each likelihood evaluation supplies its own two cards.
        historical["seats"][seat]["cards"] = []
        observations.append((seat, historical, chosen))
        history.append({"street": game.street, "seat": seat, "chosen": chosen})
        game.act(chosen)
    for step in visible["preflop_history"]:
        if game.actor != step["seat"] or game.street != "preflop":
            raise ValueError("Unexpected scripted preflop history")
        advance(step["chosen"])
    # The archive generator can include one postflop bet before the target in a postflop scenario.
    if len(history) < visible["seq"] and game.street == "flop":
        advance(next(a["id"] for a in game.view()["legal"] if family(a["id"])=="raise"))
    if game.view(observer=hero) != {k:v for k,v in visible.items() if k!="preflop_history"}:
        raise ValueError("Reconstructed state diverged from the entire public observation")
    return game, visible, history, observations


def likelihood_rows(visible, observations, style):
    """Approximate independent prior action likelihoods under the synthetic style."""
    hero = visible["hero"]
    blocked = set(visible["seats"][hero]["cards"] + visible["board"])
    combos = list(combinations((c for c in DECK if c not in blocked), 2))
    pools = {}
    for seat in range(len(visible["seats"])):
        if seat == hero:
            continue
        weights = [1.] * len(combos)
        for actor, historical, observed in observations:
            if actor != seat:
                continue
            view = {**historical, "seats": [dict(s) for s in historical["seats"]]}
            memo = {}
            observed_family = family(observed)
            n_families = len({family(a["id"]) for a in view["legal"]})
            for index, cards in enumerate(combos):
                # The preflop opponent policy is suit-symmetric, even when several flop cards are known.
                key = tuple(cards) if view["board"] else class_name(cards)
                if key not in memo:
                    view["seats"][seat]["cards"] = list(cards)
                    likelihood = 0.
                    for trial in range(HISTORY_TRIALS):
                        guess = choose_opponent(view, 71159+trial, style)
                        if family(guess) == observed_family:
                            if observed_family == "raise":
                                # A scripted 2.5bb open can sit between the opponent's discrete menu sizes.
                                ratio = int(guess.rsplit("_",1)[1]) / int(observed.rsplit("_",1)[1])
                                likelihood += math.exp(-abs(math.log(ratio)) / RAISE_BANDWIDTH)
                            else:
                                likelihood += 1.
                    memo[key] = (1-LAPSE)*likelihood/HISTORY_TRIALS + LAPSE/n_families
                weights[index] *= memo[key]
        cumulative, total = [], 0.
        for weight in weights:
            total += weight
            cumulative.append(total)
        pools[seat] = (combos, cumulative)
    return pools


def sample_world(visible, pools, rng):
    hero = visible["hero"]
    hole = tuple(visible["seats"][hero]["cards"])
    board = tuple(visible["board"])
    while True:
        hands = {hero: hole}
        for seat, (pairs, cumulative) in pools.items():
            hands[seat] = pairs[bisect(cumulative, rng.random()*cumulative[-1])]
        used = {c for hand in hands.values() for c in hand}
        if len(used)==2*len(hands):
            break
    rest = [c for c in DECK if c not in used and c not in board]
    rng.shuffle(rest)
    # Prior burn cards are unobserved and are marginalized by discarding random cards after conditioning.
    for _ in range({0:0, 3:1, 4:2, 5:3}[len(board)]):
        rest.pop()
    return hands, rest


def branch_game(template, hands, future):
    game = copy(template)
    game.seats = [copy(s) for s in template.seats]
    for i, seat in enumerate(game.seats):
        seat.cards = list(hands[i])
    game.board = list(template.board)
    game._deck = list(future)
    game._pending = set(template._pending)
    game._acted_at = dict(template._acted_at)
    game.payouts = list(template.payouts)
    game.refunds = list(template.refunds)
    return game


def finish(template, hands, future, history, action, hero, style, policy_seed):
    game = branch_game(template, hands, future)
    chips_before = game.seats[hero].stack
    prefix = [dict(seat=s["seat"], chosen=s["chosen"]) for s in history if s["street"]=="preflop"]
    move = action
    while True:
        if game.street == "preflop":
            prefix.append({"seat":game.actor, "chosen":move})
        game.act(move)
        if game.done:
            break
        actor = game.actor
        view = game.view(observer=actor)
        if actor == hero:
            view["preflop_history"] = prefix
            move = decide_study(view, seed=policy_seed, temperature=.35, trials=FUTURE_HERO_TRIALS)["chosen"]
        else:
            move = choose_opponent(view, policy_seed, style)
    if sum(s.stack for s in game.seats) + game.rake != sum(game.start_stacks):
        raise RuntimeError("Unbalanced settlement")
    return (game.seats[hero].stack-chips_before)/game.big_blind_amount, game.rake/game.big_blind_amount


def action_ids(record):
    weights = record["local_family_weights"]
    labels = [a for a in ("fold", "check", "call", "raise") if weights.get(a, 0)>0]
    actions = [record["local_raise_target"] if a=="raise" else a for a in labels]
    if len(actions) != 2 or any(a not in record["legal"] for a in actions):
        raise ValueError("Expected two archived, legal actions with positive local weight")
    return actions


def summarize_diff(samples):
    n = len(samples)
    mean = statistics.mean(samples)
    # Large-n pointwise paired CLT interval, using the sample SD of per-completion differences.
    se = statistics.stdev(samples)/math.sqrt(n)
    low, high = mean - 1.96*se, mean + 1.96*se
    return {"delta_bb":round(mean, 6), "paired_ci95_bb":[round(low,6),round(high,6)],
            "delta_cop":round(mean*COP_PER_BB,2),
            "paired_ci95_cop":[round(low*COP_PER_BB,2),round(high*COP_PER_BB,2)],
            "standard_error_bb":round(se,6), "positive_draws":sum(d>0 for d in samples),
            "negative_draws":sum(d<0 for d in samples), "equal_draws":sum(d==0 for d in samples)}


def rollout_task(args):
    index, record, style, draws, seed = args
    template, visible, history, observations = reconstruct(record)
    pools = likelihood_rows(visible, observations, style)
    actions = action_ids(record)
    outcomes = [[] for _ in actions]
    fees = [[] for _ in actions]
    for i in range(draws):
        # Deck and policy randomness are domain-separated and shared across first actions.
        world_rng = random.Random(stable_seed("world",seed,index,i))
        hands, future = sample_world(visible,pools,world_rng)
        policy_seed = stable_seed("action",seed,index,i)
        for j, action in enumerate(actions):
            net, rake = finish(template,hands,future,history,action,visible["hero"],style,policy_seed)
            outcomes[j].append(net)
            fees[j].append(rake)
    return index, style, outcomes, fees


def weighted_delta(ref, candidate, actions, delta):
    ref_weight = ref.get(family(actions[1]), 0)
    new_weight = candidate.get(family(actions[1]), 0)
    factor = new_weight-ref_weight
    bounds = sorted(factor*x for x in delta["paired_ci95_bb"])
    return {"delta_bb":round(factor*delta["delta_bb"],6), "paired_ci95_bb":[round(x,6) for x in bounds],
            "standard_error_bb":round(abs(factor)*delta["standard_error_bb"],6),
            "delta_cop":round(factor*delta["delta_bb"]*COP_PER_BB,2),
            "paired_ci95_cop":[round(x*COP_PER_BB,2) for x in bounds]}


def add_mix_comparisons(result, distribution=None):
    new = {(x["depth_bb"],x["scenario"],x["deal_seed"]):x for x in distribution["rows"]} if distribution else {}
    if new and len(new)!=len(result["spots"]):
        raise ValueError("New sample does not cover every spot")
    for spot in result["spots"]:
        actions = spot["actions"]
        local = spot["local_family_weights"]
        key = spot["depth_bb"],spot["scenario"],spot["deal_seed"]
        variants = spot["archived_variants"]
        metrics = {"legacy_minus_local":(local, variants[0]["applied_family_weights"]),
                   "raw_jev_minus_archived_local_action":({family(spot["local_action"]):1.},
                                                          {variants[0]["raw_jev_family"]:1.})}
        if new:
            row = new[key]
            if row["local_family_weights"] != local or row["local_raise_target"]!=spot["local_raise_target"]:
                raise ValueError("New sample has a different local plan")
            spot["new_variants"] = row["variants"]
            for v in row["variants"]:
                suffix = "reversed" if v["reversed"] else "primary"
                metrics["distribution_minus_local_"+suffix] = (local,v["distribution_family_weights"])
                metrics["distribution_minus_legacy_"+suffix] = (v["legacy_family_weights"],v["distribution_family_weights"])
                metrics["executed_distribution_minus_legacy_"+suffix] = (
                    {family(v["legacy_action"]):1.},{family(v["distribution_action"]):1.})
                metrics["executed_distribution_minus_local_same_draw_"+suffix] = (
                    {family(row["local_action_same_draw"]):1.},{family(v["distribution_action"]):1.})
        for summary in [*spot["profiles"].values(), spot["equal_styles"]]:
            diff = summary["alternative_minus_reference"]
            summary["comparisons"] = {name:weighted_delta(a,b,actions,diff) for name,(a,b) in metrics.items()}
    result["distribution_joined"] = bool(new)
    # Independent worlds by spot; each per-spot standard error already clusters its three style scenarios.
    cases = [s["equal_styles"]["comparisons"] for s in result["spots"]]
    pooled = {}
    for metric in cases[0]:
        rows = [c[metric] for c in cases]
        mean = statistics.mean(r["delta_bb"] for r in rows)
        se = math.sqrt(sum(r["standard_error_bb"]**2 for r in rows))/len(rows)
        bounds = mean-1.96*se, mean+1.96*se
        pooled[metric] = {"delta_bb":round(mean,6), "paired_ci95_bb":[round(x,6) for x in bounds],
                          "delta_cop":round(mean*COP_PER_BB,2),
                          "paired_ci95_cop":[round(x*COP_PER_BB,2) for x in bounds]}
    result["selected_states_equal_weight"] = pooled
    return result


def summary(actions, nets, rakes):
    return {"actions":{action:{"mean_from_decision_bb":round(statistics.mean(profit),6),
                                "mean_from_decision_cop":round(statistics.mean(profit)*COP_PER_BB,2),
                                "mean_table_rake_bb":round(statistics.mean(rake),6)}
                       for action,profit,rake in zip(actions,nets,rakes)},
            "alternative_minus_reference":summarize_diff([b-a for a,b in zip(*nets)])}


def run(archive=ARCHIVE, *, draws=2048, seed=20261128171, workers=4, distribution=None):
    if draws < 2 or workers < 1:
        raise ValueError("At least two draws and one worker are required")
    started = time.monotonic()
    sources = source_hashes()
    archived = read_json(archive)
    if not archived.get("live") or archived.get("status") != "complete":
        raise ValueError("Requires the complete, previously paid archive")
    records = [r for r in archived["cases"] if r["needs_jev"]]
    spots = []
    for record in records:
        _, v, history, _ = reconstruct(record)
        receipts = sorted(record["results"],key=lambda r:r["reversed"])
        if len(receipts)!=2 or not all(r["provider_used"] for r in receipts):
            raise ValueError("Missing archived decisions")
        variants = [{k:r[k] for k in ("reversed","raw_jev_family","chosen","applied_family_weights")} for r in receipts]
        spots.append({**{k:record[k] for k in ("depth_bb","scenario","deal_seed","position","hand_class",
                      "local_family_weights","local_action","local_raise_target")}, "archived_variants":variants,
                      "public_view":{k:val for k,val in v.items() if k!="preflop_history"},
                      "public_history":history, "actions":action_ids(record), "profiles":{}})
    args=[(i,r,style,draws,seed) for i,r in enumerate(records) for style in STYLES]
    if workers==1:
        results=list(map(rollout_task,args))
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            results=list(pool.map(rollout_task,args))
    for i,spot in enumerate(spots):
        group=[(style,net,fee) for idx,style,net,fee in results if idx==i]
        for style,net,fee in group:
            spot["profiles"][style]=summary(spot["actions"],net,fee)
        # Coupled random streams across styles. Keep each three-profile cluster intact for its interval.
        average=lambda axis:[[statistics.mean(v) for v in zip(*(g[axis][j] for g in group))] for j in range(2)]
        spot["equal_styles"]=summary(spot["actions"],average(1),average(2))
    if source_hashes() != sources:
        raise ValueError("A study source changed during rollouts. Restart with a fixed snapshot")
    rd = {"version":1, "seed":seed,"draws_per_spot_and_style":draws,"profile_count":len(STYLES),
          "spots_count":len(spots),"rollout_hands":len(args)*draws*2,"inference_calls":0,"cost_usd":0,
          "archive_sha256":sha256(Path(archive).read_bytes()).hexdigest(), "source_sha256":sources,
          "elapsed_seconds":round(time.monotonic()-started,3), "cop_reference_per_bb":COP_PER_BB,
          "conditional_likelihood_trials":HISTORY_TRIALS, "history_uniform_lapse":LAPSE, "raise_log_kernel_bandwidth":RAISE_BANDWIDTH,
          "hero_continuation_trials":FUTURE_HERO_TRIALS, "method":[
              "Public archive reconstruction is verified against cards, board, pot and advertised actions. The historical deal seed identifies the observation only.",
              "A fresh latent world draws all opponent starting hands, folded seats included, without replacement. Per-seat weights are products of estimated action likelihoods given the visible history and a synthetic style. Whole tuples with collisions are rejected. Unseen runouts and burns are uniform.",
              "Approximate observation model: 20 seeded opponent choices per preflop hand class and historical decision, 4% uniform action-family lapse. For raises apply exp(-abs(log(predicted/observed size))/0.45). Actual archived bet sizes, including off-menu legal raises, are replayed exactly. The archived scripted histories were selected, not observed from humans.",
              "All opponents at a table use the same named style. Both first actions share hidden cards, future deck and policy seed. All later hero decisions use the studied local policy T=.35 with 72 trials. Each actor sees only its own information. No model or network calls.",
              "BB figures are sampled end stack minus the stack visible immediately before acting. Earlier investments are sunk. Net stack includes actual table fees, refunds and side pots. COP values scale at 10000 per BB; table arithmetic uses 100 chips per BB.",
              "Action order is baseline then alternative. Pointwise approximate 95% intervals use paired mean ± 1.96 SD/sqrt(N). Equal-profile rows average the three correlated style results per draw before inference. The intervals reflect finite rollouts, not uncertainty in styles, ranges or model calibration; no multiplicity adjustment.",
              "A fixed mixture's change in one-decision EV equals the change in alternative probability times its paired EV difference. The equal-weight aggregate treats the 12 spots as fixed and combines independent Monte Carlo errors across spots. This does not estimate a long-run win rate. Archived mixed spots are deliberately selected and unrepresentative."],
          "spots":spots}
    return add_mix_comparisons(rd,distribution)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive",type=Path,default=ARCHIVE)
    parser.add_argument("--output",type=Path,default=OUTPUT)
    parser.add_argument("--distribution",type=Path,default=OUTPUT.parent/"distribucion.json")
    parser.add_argument("--draws",type=int,default=2048)
    parser.add_argument("--seed",type=int,default=20261128171)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--refresh-mixes",action="store_true")
    args=parser.parse_args()
    if args.refresh_mixes:
        result=add_mix_comparisons(read_json(args.output),read_json(args.distribution))
    else:
        result=run(args.archive,draws=args.draws,seed=args.seed,workers=args.workers)
        if args.distribution.exists():
            result=add_mix_comparisons(result,read_json(args.distribution))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    temp=args.output.with_suffix(f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    temp.replace(args.output)
    print(f'{result["spots_count"]} spots, {result["rollout_hands"]} continuations, {args.output}')


if __name__=="__main__":
    main()
