"""Compare both policies on the decisions actually reached by Jev, entirely offline."""

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from strategy.match import PROFILES, _play, strategy_fingerprint
from strategy.policy import _facts, _rule_choice
from strategy import policy


DEFAULT = Path(__file__).resolve().parents[1] / "runs" / "piloto-800-20261128"
FAMILIES = ("fold", "check", "call", "raise")
STREETS = ("preflop", "flop", "turn", "river")


def require(test, message):
    if not test:
        raise ValueError(message)


def load(folder, seats, fingerprint):
    path = (folder / f"mesa-{seats}.sqlite3").resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        config = json.loads(db.execute("SELECT config FROM settings").fetchone()[0])
        require(config["live_jev"] and config["strategy_sha256"] == fingerprint
                and config["table_settings"] == PROFILES[config["profile"]],
                f"Mismatch in policy or table settings on occupancy {seats}")
        blocks = db.execute("SELECT * FROM block WHERE n=? ORDER BY deal", (seats,)).fetchall()
        first = config["holdout_seed_start"]
        require([r["deal"] for r in blocks] == list(range(first, first + 20))
                and all(r["jev_net"] is not None for r in blocks),
                f"Expected 20 completed Jev deal blocks on occupancy {seats}")
        rows = db.execute("SELECT * FROM decision WHERE n=? AND status='ok' ORDER BY deal,hero,seq",
                          (seats,)).fetchall()
        decisions = {(r["deal"], r["hero"], r["seq"]): r for r in rows}
        require(len(rows) == len(decisions), "Duplicate successful decision")
    return config, blocks, decisions


def family(action):
    return "raise" if action.startswith("raise_to_") else action


def is_allin(view, choice):
    seat = view["seats"][view["actor"]]
    if choice["id"].startswith("raise_to_"):
        return choice["amount"] == seat["bet"] + seat["stack"]
    return choice["id"] == "call" and choice["amount"] == seat["stack"]


def counts():
    keys = ["turns", "agree", "family_agree", "different_raise_size"]
    for p in ("jev", "rules"):
        keys.extend(f"{p}_{a}s" for a in (*FAMILIES, "allin", "allin_raise", "allin_call"))
    return Counter(dict.fromkeys(keys, 0))


def compare(folder=DEFAULT):
    fingerprint = strategy_fingerprint()
    checkpoints = {n: load(folder, n, fingerprint) for n in range(2, 7)}
    configs = [c[0] for c in checkpoints.values()]
    require(all(c == configs[0] for c in configs), "Checkpoints have different configurations")
    settings = configs[0]
    rows, by_street, by_seats_street = [], {s: counts() for s in STREETS}, []
    examples = {}
    matrix = Counter()
    for n, (_, blocks, decisions) in checkpoints.items():
        occupancy = counts()
        streets = {s: counts() for s in STREETS}
        for block in blocks:
            deal = block["deal"]
            rule_calls = 0
            def baseline(view):
                nonlocal rule_calls
                rule_calls += 1
                return _rule_choice(_facts(view, settings["trials"]), view["legal"])

            def replay(view):
                key = (deal, view["actor"], view["seq"])
                require(key in decisions, f"Missing checkpoint decision for {key}")
                stored = decisions.pop(key)
                facts = _facts(view, settings["trials"])
                require((stored["street"], stored["pot"], stored["equity"], stored["pot_odds"]) ==
                        (view["street"], view["pot"], facts["equity_vs_random"], facts["call_pot_odds"]),
                        f"Visible features differ from checkpoint on {key}")
                jev = stored["chosen"]
                rules = _rule_choice(facts, view["legal"])
                options = {a["id"]: a for a in view["legal"]}
                require(jev in options and rules in options, f"Illegal action on {key}")
                jf, rf = family(jev), family(rules)
                j_allin, r_allin = is_allin(view, options[jev]), is_allin(view, options[rules])
                size_differs = jf == rf == "raise" and jev != rules
                add = Counter(turns=1, agree=int(jev == rules), family_agree=int(jf == rf),
                              different_raise_size=int(size_differs))
                for label, fam, shove in (("jev", jf, j_allin), ("rules", rf, r_allin)):
                    add[f"{label}_{fam}s"] += 1
                    if shove:
                        add[f"{label}_allins"] += 1
                        add[f"{label}_allin_{fam}s"] += 1
                occupancy.update(add)
                streets[view["street"]].update(add)
                by_street[view["street"]].update(add)
                matrix[jf, rf] += 1
                kind = None
                if j_allin and not r_allin:
                    kind = "jev_allin"
                elif jf == "check" and rf == "raise" and view["street"] == "river" and facts["eligible_equity"] >= .8:
                    kind = "jev_checks_rules_bets_river"
                elif jf == "call" and rf == "raise" and view["street"] in ("flop", "turn"):
                    kind = "jev_calls_rules_raises"
                elif jf == "raise" and rf == "check":
                    kind = "jev_bets_rules_checks"
                elif size_differs:
                    kind = "different_raise_size"
                elif jf == "call" and rf == "fold":
                    kind = "jev_calls_rules_folds"
                if kind and kind not in examples:
                    examples[kind] = dict(kind=kind, jugadores=n, seed=deal, hero=view["hero"],
                        seq=view["seq"], street=view["street"], hero_cards=facts["hero_cards"],
                        board=facts["board"], position=facts["position"], pot_chips=view["pot"],
                        bb_chips=facts["bb"], call_chips=facts["call_cost"],
                        call_pot_odds=facts["call_pot_odds"], equity_vs_random=facts["equity_vs_random"],
                        eligible_equity=facts["eligible_equity"], checkdown_ev_chips=facts["checkdown_ev_chips"],
                        jev=jev, rules=rules, legal=view["legal"])
                return jev

            for label, chooser in (("rules", baseline), ("jev", replay)):
                outcomes = [_play(n, deal, hero, chooser, settings["profile"]) for hero in range(n)]
                net, rake = map(sum, zip(*outcomes))
                require((net, rake) == (block[label + "_net"], block[label + "_rake"]),
                        f"Replayed {label} chip result or rake differs from {n}/{deal}")
            require(rule_calls == block["base_calls"], "Baseline decision count changed")
        require(not decisions, f"Unreplayed decisions remain for occupancy {n}")
        rows.append({"jugadores": n, **occupancy})
        by_seats_street.extend({"jugadores": n, "street": s, **streets[s]} for s in STREETS)
    total = counts()
    for row in rows:
        total.update({k: v for k, v in row.items() if k != "jugadores"})
    cases = [examples[k] for k in ("jev_checks_rules_bets_river", "jev_calls_rules_raises",
                                   "jev_calls_rules_folds", "jev_allin", "different_raise_size",
                                   "jev_bets_rules_checks") if k in examples][:3]
    return {"strategy_sha256": fingerprint, "profile": settings["profile"],
            "seeds_per_occupancy": 20, "replayed_jev_hands": 400, "replayed_rules_hands": 400,
            "rows": rows, "totals": dict(total), "by_street": [{"street": s, **v} for s,v in by_street.items()],
            "by_occupancy_and_street": by_seats_street, "examples": cases,
            "family_matrix": {jf: {rf: matrix[jf,rf] for rf in FAMILIES} for jf in FAMILIES},
            "description": ("Choices compared on the same hero-visible states actually reached by Jev. "
                            "All-in counts include bets, raises and calls committing all remaining chips. "
                            "Checkdown EV assumes no further bets against random hands with eligible net pots. "
                            "Descriptive action frequencies conditional on these trajectories.")}


def audit_menus(folder):
    """Exercise the real serializer/decoder with synthetic typed positive controls, without HTTP."""
    fingerprint = strategy_fingerprint()
    summary = Counter()
    sizes, positions = Counter(), Counter()
    for n in range(2, 7):
        cfg, blocks, decisions = load(folder, n, fingerprint)
        for block in blocks:
            def inspect(view):
                row = decisions.pop((block["deal"], view["actor"], view["seq"]))
                legal = view["legal"]
                facts = _facts(view, cfg["trials"])
                wire = policy._encode(policy._request_body(facts, legal, cfg["state_format"]))
                criteria = json.loads(wire)["questions"]["action"]["criteria"]
                require(list(criteria) == [a["id"] for a in legal],
                        "Serialized criteria differ from legal menu")
                raises = [a for a in legal if family(a["id"]) == "raise"]
                summary["turns"] += 1
                sizes[len(raises)] += 1
                if raises:
                    summary["menus_offering_raise"] += 1
                    positions[list(criteria).index(raises[0]["id"]) + 1] += 1
                for offer in raises:
                    action = offer["id"]
                    def stub(data, key, timeout):
                        require(data == wire, "Adapter sent a different payload")
                        return {"model": cfg["model"], "usage": {"input_tokens": 10, "output_tokens": 2},
                                "answers": {"action": {"type": "choice", "choice": action, "confidence": 1.0,
                                           "probabilities": {k: float(k == action) for k in criteria}}}}
                    # Replace both key lookup and HTTP. No credentials or network are touched.
                    with patch.object(policy.os, "getenv", return_value="offline-test"), patch.object(policy, "_post", stub):
                        result = policy.decide(view, "jev", trials=cfg["trials"],
                                               state_format=cfg["state_format"], min_confidence=cfg["min_confidence"])
                    require(result["chosen"] == action and not result["fallback"], "Lost a valid raise")
                    summary["serialized_raise_ids_accepted_by_decoder_in_mock"] += 1
                return row["chosen"]
            chips, fees = map(sum, zip(*[_play(n, block["deal"], hero, inspect, cfg["profile"])
                                         for hero in range(n)]))
            require((chips, fees) == (block["jev_net"], block["jev_rake"]), "Outcome changed during audit")
        require(not decisions, "Checkpoint had unexamined options")
    return {"strategy_sha256": fingerprint, **dict(summary),
            "turns_by_number_of_raise_sizes": dict(sorted(sizes.items())),
            "turns_by_position_of_first_raise_one_based": dict(sorted(positions.items())),
            "method": "Rebuilt the request from frozen source; provided a synthetic legitimate typed response "
                      "to the local decoder for each offered raise. The checkpoint retained chosen actions "
                      "and did not persist raw requests, confidences or probability distributions.",
            "provider_references": ["https://docs.typesafe.ai/primitives/choice",
                                    "https://docs.typesafe.ai/model-jaggedness"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=DEFAULT)
    parser.add_argument("--audit-menus", action="store_true")
    args = parser.parse_args()
    report = audit_menus(args.folder) if args.audit_menus else compare(args.folder)
    destination = args.folder / ("auditoria-opciones.json" if args.audit_menus else "discrepancias.json")
    temporary = destination.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(destination)
    print(f"Verified {report.get('totals', report)['turns']} Jev turns. {destination}")


if __name__ == "__main__":
    main()
