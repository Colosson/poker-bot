"""Offline same-state action comparison for a completed, continuous simulated cash session."""

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from strategy.match import strategy_fingerprint
from strategy.policy import _facts, _rule_choice
from table.engine import Game


DEFAULT = Path(__file__).resolve().parents[1] / "runs" / "cash-cop-500-20261128"
FAMILIES = ("fold", "check", "call", "raise")
STREETS = ("preflop", "flop", "turn", "river")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _read(directory):
    session = "cash/" + directory.name + "/jev"
    uri = (directory / "sesion.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("BEGIN")
        rows = db.execute("SELECT hand,kind,payload FROM events WHERE session_id=? ORDER BY hand,seq,id",
                          (session,)).fetchall()
    configs = [json.loads(p) for _, k, p in rows if k == "cash_config"]
    ends = [json.loads(p) for _, k, p in rows if k == "cash_result"]
    require(len(configs) == 1 and len(ends) == 1, "La sesión todavía no tiene un cierre verificable.")
    cfg, end = configs[0], ends[0]
    records = [(number, json.loads(p)) for number, k, p in rows if k == "cash_hand"]
    require([number for number, _ in records] == list(range(1, cfg["hands"] + 1)) and
            cfg == end["config"] and end["result"]["hands"] == cfg["hands"],
            "La secuencia de manos o el cierre están incompletos.")
    require(cfg["policy_sha256"] == strategy_fingerprint(), "La política del replay no coincide con la sesión.")
    return session, cfg, end, [r for _, r in records]


def family(action):
    return "raise" if action.startswith("raise_to_") else action


def _counts():
    keys = ["turns", "agree", "family_agree", "different_raise_size", "raise_opportunities",
            "limp_opportunities", "priced_decisions", "equity_above_or_equal_odds",
            "equity_below_odds"]
    for label in ("jev", "rules"):
        keys.extend(label + "_" + word for word in (
            "folds", "checks", "calls", "raises", "allins", "allin_calls", "allin_raises",
            "limps", "open_limps", "calls_below_direct_odds", "folds_at_or_above_direct_odds"))
    return Counter(dict.fromkeys(keys, 0))


def _sample(hand, view, facts, action, rules, flags):
    return {
        "hand": hand, "seq": view["seq"], "street": view["street"], "hero": view["hero"],
        "hero_cards": facts["hero_cards"], "board": facts["board"], "position": facts["position"],
        "stack_cop": view["seats"][view["hero"]]["stack"], "pot_cop": facts["pot"],
        "call_cop": facts["call_cost"], "call_pot_odds": facts["call_pot_odds"],
        "equity_vs_random": facts["equity_vs_random"], "eligible_equity": facts["eligible_equity"],
        "eligible_pot_net_cop": facts["eligible_net"], "checkdown_ev_cop": facts["checkdown_ev_chips"],
        "jev": action, "rules": rules, "flags": flags, "legal": view["legal"],
    }


def _choices(view, facts, jev, rules, limp_opportunity, first_limp):
    options = {a["id"]: a for a in view["legal"]}
    actor = view["seats"][view["hero"]]
    paid = {}
    add = Counter(turns=1, agree=int(jev == rules), family_agree=int(family(jev) == family(rules)),
                  different_raise_size=int(family(jev) == family(rules) == "raise" and jev != rules),
                  raise_opportunities=int(any(family(a) == "raise" for a in options)),
                  limp_opportunities=int(limp_opportunity))
    ahead = facts["eligible_equity"] >= facts["call_pot_odds"]
    if facts["call_cost"]:
        add["priced_decisions"] += 1
        add["equity_above_or_equal_odds" if ahead else "equity_below_odds"] += 1
    for label, action in (("jev", jev), ("rules", rules)):
        fam = family(action)
        amount = options[action]["amount"] - (actor["bet"] if fam == "raise" else 0)
        paid[label] = amount
        add[label + "_" + fam + "s"] += 1
        if amount > 0 and amount == actor["stack"]:
            add[label + "_allins"] += 1
            add[label + "_allin_" + fam + "s"] += 1
        if limp_opportunity and fam == "call":
            add[label + "_limps"] += 1
            add[label + "_open_limps"] += first_limp
        if fam == "call" and not ahead:
            add[label + "_calls_below_direct_odds"] += 1
        if facts["call_cost"] and fam == "fold" and ahead:
            add[label + "_folds_at_or_above_direct_odds"] += 1
    return add, paid


def analyze(directory):
    session, cfg, end, hands = _read(directory)
    hero, n, bb = cfg["hero"], cfg["seats"], cfg["big_blind"]
    game = Game(n, cfg["seed"], cfg["opening_stacks"], small_blind=cfg["small_blind"],
                big_blind=bb, buy_in_bb=cfg["max_buy_in"] // bb, rake_bps=cfg["rake_bps"],
                rake_cap_bb=cfg["rake_cap"] / bb)
    totals = _counts()
    streets = {street: _counts() for street in STREETS}
    flags = ("rival_already_allin", "facing_allin_at_current_price", "facing_price_setting_shove")
    groups, group_hands = {f: _counts() for f in flags}, {f: set() for f in flags}
    matrix = Counter()
    examples = {}
    closing = list(cfg["opening_stacks"])
    for hand_no, hand in enumerate(hands, 1):
        rebuys = [cfg["rebuy_amounts"][i] if stack == 0 else 0 for i, stack in enumerate(closing)]
        opening = [a+b for a, b in zip(closing, rebuys)]
        require((hand["hand"], hand["opening"], hand["rebuys"]) == (hand_no, opening, rebuys),
                f"Saldos iniciales divergentes en mano {hand_no}")
        if hand_no > 1:
            game.next_hand(stacks=opening)
        view = game.view(observer=hero)
        require(view["seats"][hero]["cards"] == hand["hero_cards"] and view["button"] == hand["button"],
                f"Reparto divergente en mano {hand_no}")
        street, aggressor, prior_voluntary_call = None, None, False
        for event in hand["actions"]:
            # Observe from the hero's seat even during a rival's decision.
            view = game.view(observer=hero)
            actor, action = view["actor"], event["chosen"]
            options = {a["id"]: a for a in view["legal"]}
            seat = view["seats"][actor]
            require(action in options and event["legal"] == list(options)
                    and (view["seq"], actor, view["street"], view["pot"], seat["stack"], view["board"])
                    == (event["seq"], event["seat"], event["street"], event["pot"], event["stack"], event["board"]),
                    f"Turno divergente en mano {hand_no}, paso {event['seq']}")
            if street != view["street"]:
                street, aggressor = view["street"], None
            paid = options[action]["amount"] - (seat["bet"] if family(action) == "raise" else 0)
            is_allin = paid > 0 and paid == seat["stack"]
            require((paid, is_allin, view["to_call"]) == (event["paid"], event["allin"], event["to_call"]),
                    "El importe o el all-in no concuerda")
            if actor == hero:
                require(all(not s["cards"] for s in view["seats"] if s["seat"] != hero),
                        "El estado incluye cartas rivales no visibles")
                facts = _facts(view, 72)
                require((facts["equity_vs_random"], facts["call_pot_odds"]) == (event["equity"], event["pot_odds"]),
                        "La equity/pot odds discrepan de la respuesta aplicada")
                alternative = _rule_choice(facts, view["legal"])
                priced = view["to_call"] > 0
                high = max(s["bet"] for s in view["seats"] if s["status"] != "folded")
                allin_seats = [s for s in view["seats"] if s["seat"] != hero and s["status"] == "all_in"]
                at_price = priced and any(s["bet"] == high and s["bet"] >= seat["bet"] + view["to_call"]
                                          for s in allin_seats)
                shove = at_price and aggressor is not None and aggressor[1] and aggressor[0] != hero
                context = dict(zip(flags, (bool(allin_seats), at_price, shove)))
                limp = street == "preflop" and aggressor is None and high == bb and priced
                delta, paid_candidates = _choices(view, facts, action, alternative, limp, not prior_voluntary_call)
                totals.update(delta)
                streets[street].update(delta)
                for flag, active in context.items():
                    if active:
                        groups[flag].update(delta)
                        group_hands[flag].add(hand_no)
                matrix[family(action), family(alternative)] += 1
                labels = []
                if shove and action == "call":
                    labels.append("call_facing_shove")
                if shove and action == "fold":
                    labels.append("fold_facing_shove")
                if is_allin and action == "call":
                    labels.append("allin_call")
                if family(action) != "raise" and family(alternative) == "raise":
                    labels.append("rules_would_raise")
                if limp and action == "call" and alternative == "fold":
                    labels.append("limp_vs_fold")
                if labels:
                    sample = _sample(hand_no, view, facts, action, alternative, context)
                    sample.update(jev_paid_cop=paid_candidates["jev"], rules_paid_cop=paid_candidates["rules"])
                    sample.update(last_aggressor=(None if aggressor is None else {
                        "seat": aggressor[0], "style": cfg["styles"][aggressor[0]],
                        "allin": aggressor[1], "street_total_cop": view["seats"][aggressor[0]]["bet"]}))
                    for label in labels:
                        # Keep a handful in chronological order to select distinct example hands.
                        if len(examples.setdefault(label, [])) < 6:
                            examples[label].append(sample)
            if family(action) == "raise":
                aggressor = (actor, is_allin)
            if street == "preflop" and action == "call":
                prior_voluntary_call = True
            game.act(action)
        final = game.view(observer=hero)
        closing = [s["stack"] for s in final["seats"]]
        require(final["done"] and (closing, closing[hero]-opening[hero], final["rake"], final["final_pot"],
                                   final["payouts"][hero], final["board"]) ==
                (hand["closing"], hand["net"], hand["rake"], hand["gross_pot"], hand["hero_payout"], hand["board"]),
                f"Liquidación divergente en mano {hand_no}")
    require(totals["turns"] == end["usage"]["successes"] == end["result"]["decisions"]
            and sum(hand["net"] for hand in hands) == end["result"]["net_cop"],
            "El número de decisiones o el neto no coincide con el cierre")
    candidates, used = [], set()
    for label in ("call_facing_shove", "rules_would_raise", "fold_facing_shove", "limp_vs_fold", "allin_call"):
        sample = next((s for s in examples.get(label, []) if s["hand"] not in used), None)
        if sample is not None:
            candidates.append({"kind": label, **sample})
            used.add(sample["hand"])
        if len(candidates) == 3:
            break
    return {
        "session": session, "hands": len(hands), "hero": hero, "strategy_sha256": cfg["policy_sha256"],
        "totals": dict(totals), "by_street": {s: dict(v) for s,v in streets.items()},
        "action_matrix": {j: {r: matrix[j,r] for r in FAMILIES} for j in FAMILIES},
        "facing_allin": {f: {"distinct_hands": len(group_hands[f]), **groups[f]} for f in flags},
        "examples": candidates,
        "definitions": {
            "rival_already_allin": "Rival en all-in, incluso en calles posteriores con bote secundario.",
            "facing_allin_at_current_price": "Hay importe para igualar y un rival all-in con la apuesta máxima de la calle.",
            "facing_price_setting_shove": "Hay importe para igualar y el último jugador que apostó o subió en esta calle lo hizo all-in.",
            "limps": "Pagar la ciega grande antes del flop sin una subida previa; incluye completar desde la pequeña y overlimp.",
            "allin_calls": "Igualar utilizando todo el stack del héroe; el rival puede conservar fichas.",
            "equity_threshold": "Equity frente a rivales aleatorios ponderada por botes elegibles, comparada con las pot odds netas. EV de checkdown supone llegar al showdown sin nuevas apuestas.",
            "interpretation": "Comparación descriptiva en los mismos estados que alcanzó el héroe. Los ejemplos sólo incluyen información visible al decidir.",
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=DEFAULT)
    args = parser.parse_args()
    try:
        report = analyze(args.directory)
    except (ValueError, sqlite3.Error) as error:
        parser.exit(1, str(error) + "\n")
    out = args.directory / "decisiones-comparadas.json"
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(out)
    print(f"{report['hands']} manos y {report['totals']['turns']} turnos verificados. {out}")


if __name__ == "__main__":
    main()
