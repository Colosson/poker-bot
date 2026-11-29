"""Score the new short-stack plan on historic Jev turns; only logged actions advance play."""

import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from cash_strategy.short_stack import decide_study
from experiments.cash_spots import _read, family, require
from table.engine import Game


ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "runs" / "cash-cop-500-20261128"
OUT = ROOT / "runs" / "estudio-short-stack-20261128" / "replay-cop.json"
MIX_SEED = 748_293_011


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def record(plan, actual, options):
    weights = plan["action_weights"]
    picked = plan["chosen"]
    positive = {k: v for k, v in weights.items() if v > 0}
    require(picked in positive and set(positive) <= set(options) and math.isclose(sum(positive.values()), 1),
            "El plan o sus probabilidades no coinciden con las opciones legales")
    p_raise = sum(p for k, p in positive.items() if family(k) == "raise")
    # A pure raise family can include multiple sizes. This frozen policy mixes only across families.
    pure_raise = bool(positive) and all(family(k) == "raise" for k in positive)
    mixed_raise = p_raise > 0 and not pure_raise
    raises = family(picked) == "raise"
    eq, odds = plan["range_equity"], plan["pot_odds"]
    scoped = eq is not None and odds is not None
    flips_down = scoped and plan["eligible_equity"] >= odds > eq
    flips_up = scoped and eq >= odds > plan["eligible_equity"]
    return Counter(turns=1, raise_opportunities=int(any(family(k) == "raise" for k in options)),
                   historical_jev_raises=int(family(actual) == "raise"), sampled_plan_raises=int(raises),
                   pure_raise_turns=int(pure_raise), mixed_raise_turns=int(mixed_raise),
                   sampled_raises_from_mixes=int(raises and mixed_raise), expected_raises=p_raise,
                   pure_action_turns=int(len(positive) == 1), mixed_action_turns=int(len(positive) > 1),
                   sampled_exact_agreement=int(picked == actual), expected_exact_agreements=positive.get(actual, 0.0),
                   ranged_turns=int(scoped), ranged_equity_below_price=int(scoped and eq < odds),
                   above_price_random_to_below_price_ranged=int(flips_down),
                   below_price_random_to_above_price_ranged=int(flips_up))


def rounded(counts):
    return {k: round(v, 6) if isinstance(v, float) else v for k,v in counts.items()}


def analyze(directory=DEFAULT, seed=MIX_SEED, temperature=.35, trials=72):
    directory = Path(directory)
    files = [directory/"sesion.sqlite3", directory/"resultado.json", directory/"decisiones-comparadas.json",
             ROOT/"cash_strategy"/"ranges.py", ROOT/"cash_strategy"/"short_stack.py"]
    before = {p.name: digest(p) for p in files}
    session, cfg, end, hands = _read(directory)
    require(end == json.loads((directory/"resultado.json").read_text()), "El cierre histórico en JSON y SQLite no coincide")
    hero, bb = cfg["hero"], cfg["big_blind"]
    game = Game(cfg["seats"], cfg["seed"], cfg["opening_stacks"], small_blind=cfg["small_blind"],
                big_blind=bb, buy_in_bb=cfg["max_buy_in"]//bb, rake_bps=cfg["rake_bps"], rake_cap_bb=cfg["rake_cap"]/bb)
    totals, by_depth, by_street, by_context, by_range = Counter(), defaultdict(Counter), defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    transitions = defaultdict(Counter)
    deep_hands = set()
    retained = defaultdict(list)
    previous = cfg["opening_stacks"]
    logged_turns = 0
    for hand in hands:
        h = hand["hand"]
        rebuys = [amount if h > 1 and balance == 0 else 0 for amount,balance in zip(cfg["rebuy_amounts"], previous)]
        opening = [x + r for x,r in zip(previous,rebuys)]
        require((opening,rebuys) == (hand["opening"],hand["rebuys"]), f"Recarga distinta en mano {h}")
        if h > 1:
            game.next_hand(stacks=opening)
        first = game.view(observer=hero)
        require((first["hand"], first["button"], first["seats"][hero]["cards"]) ==
                (h, hand["button"], hand["hero_cards"]), f"Reparto distinto en mano {h}")
        history = []
        for event in hand["actions"]:
            logged_turns += 1
            view = game.view(observer=hero)
            actor, actual = view["actor"], event["chosen"]
            opts = {a["id"]: a for a in view["legal"]}
            active = view["seats"][actor]
            expected = (view["seq"], actor, view["street"], view["pot"], active["stack"],
                        view["board"], view["to_call"], list(opts))
            require(expected == tuple(event[k] for k in ("seq","seat","street","pot","stack","board","to_call","legal"))
                    and actual in opts, f"Estado no reproducido en mano {h} paso {view['seq']}")
            paid = opts[actual]["amount"] - (active["bet"] if family(actual) == "raise" else 0)
            require((paid, paid > 0 and paid == active["stack"]) == (event["paid"],event["allin"]), "Aporte distinto")
            if actor == hero:
                require(all(not p["cards"] for p in view["seats"] if p["seat"] != hero), "Mano rival visible")
                view["preflop_history"] = list(history)
                plan = decide_study(view, seed=seed, temperature=temperature, trials=trials)
                require((plan["equity"],plan["pot_odds"]) == (event["equity"],event["pot_odds"]),
                        "Señales uniformes no coinciden con el registro original")
                add = record(plan, actual, opts)
                totals.update(add)
                group = "above_30bb" if plan["effective_bb"] > 30 else "at_or_below_30bb"
                by_depth[group].update(add)
                if group == "above_30bb":
                    deep_hands.add(h)
                    require(plan["context"] == "legacy_deep", "Contexto deep inesperado")
                by_street[view["street"]].update(add)
                by_context[plan["context"]].update(add)
                if plan["opponent_range"]:
                    by_range[plan["opponent_range"]].update(add)
                transitions[family(actual)][family(plan["chosen"])] += 1
                if plan["chosen"] != actual and group == "at_or_below_30bb":
                    sample = {
                        "hand":h, "seq":view["seq"], "street":view["street"], "position":plan["position"],
                        "hero_cards":hand["hero_cards"], "board":list(view["board"]), "effective_bb":plan["effective_bb"],
                        "pot_cop":view["pot"], "call_cop":view["to_call"], "legal":list(opts),
                        "historical_jev":actual, "sampled_plan":plan["chosen"], "action_weights":plan["action_weights"],
                        "context":plan["context"], "opponent_range":plan["opponent_range"],
                        "eligible_equity_vs_random":plan["eligible_equity"], "range_equity":plan["range_equity"],
                        "pot_odds":plan["pot_odds"],
                    }
                    labels = []
                    if add["pure_raise_turns"]:
                        labels.append("pure_raise")
                    if add["above_price_random_to_below_price_ranged"] and actual == "call" and plan["chosen"] == "fold":
                        labels.append("range_changes_price_assessment")
                    if add["mixed_action_turns"]:
                        labels.append("mixed_action")
                    for label in labels or ["other"]:
                        if len(retained[label]) < 3:
                            retained[label].append(sample)
            if view["street"] == "preflop":
                history.append({"seat":actor, "chosen":actual})
            game.act(actual)
        final = game.view(observer=hero)
        previous = [s["stack"] for s in final["seats"]]
        require(final["done"] and (previous, previous[hero]-opening[hero], final["rake"], final["final_pot"],
                final["payouts"][hero], final["board"]) ==
                (hand["closing"],hand["net"],hand["rake"],hand["gross_pot"],hand["hero_payout"],hand["board"]),
                f"Liquidación distinta en la mano {h}")
    require(totals["turns"] == end["usage"]["successes"] == end["result"]["decisions"], "Número de decisiones distinto")
    require(totals["raise_opportunities"] == end["result"]["opportunities"] and
            totals["historical_jev_raises"] == end["result"]["raises"], "Frecuencias históricas no coinciden")
    require({p.name:digest(p) for p in files} == before, "Los insumos cambiaron durante el replay")
    examples = []
    for kind in ("pure_raise","range_changes_price_assessment","mixed_action","other"):
        pick = next((s for s in retained[kind] if all(x["hand"] != s["hand"] for x in examples)), None)
        if pick:
            examples.append({"selection":kind, **pick})
        if len(examples) == 2:
            break
    return dict(
        historical_session=session, historical_hands=len(hands), historical_strategy_sha256=cfg["policy_sha256"],
        verified_logged_actions=logged_turns,
        seed_for_action_sampling=seed, temperature=temperature, trials=trials, inference_calls=0,
        source_sha256=before, totals=rounded(totals), by_effective_depth={k:rounded(v) for k,v in by_depth.items()},
        hands_with_at_least_one_deep_decision=len(deep_hands),
        by_street={k:rounded(v) for k,v in by_street.items()}, by_context={k:rounded(v) for k,v in by_context.items()},
        by_opponent_range={k:rounded(v) for k,v in by_range.items()},
        transitions_historical_to_sampled={k:dict(v) for k,v in transitions.items()}, examples=examples,
        method="The frozen simulator advances exclusively with historical actions. The study policy sees the hero's visible state and prior public preflop actions. Pure/mixed raise counts use action weights; sampled counts use a fixed independent seed; expected raises sum raise probabilities.",
        range_signal="The uniform and range-based estimates can use different numbers of possible challengers. Crossings compare two modelled price assessments; they do not reveal opponents' actual cards.",
        interpretation="Same-state action comparison. It does not estimate the net winnings of playing the new plan on those hands.",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",type=Path,default=DEFAULT)
    parser.add_argument("--output",type=Path,default=OUT)
    args = parser.parse_args()
    data = analyze(args.source)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    temp = args.output.with_suffix(".tmp")
    temp.write_text(json.dumps(data,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    temp.replace(args.output)
    print(data["historical_hands"], "hands,", data["totals"]["turns"], "Jev turns verified.")
