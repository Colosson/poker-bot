"""Reweight archived short-stack family responses on their original paired uniform draws."""

import argparse
import json
import math
from pathlib import Path
from statistics import mean

from cash_strategy.studied_jev import apply_advice, local_control
from .studied_jev_bench import DEFAULT
from .studied_jev_mix_audit import audit


DEFAULT_OUTPUT = DEFAULT.parent / "mejoras-jev-20261128" / "distribucion.json"


def distance(a, b):
    return .5 * sum(abs(a[k] - b[k]) for k in a)


def compare(folder=DEFAULT):
    stored = json.loads((folder / "muestra-jev.json").read_text())
    earlier = json.loads((folder / "control-misma-extraccion.json").read_text())
    if (stored.get("status") != "complete" or stored.get("complete_pairs") != 12
            or earlier != audit(folder) or earlier["matched_responses"] != 24):
        raise ValueError("Requires the complete archived sample and reproducible shared draws")
    indexed = {(c["depth_bb"], c["scenario"], c["deal_seed"]): c for c in stored["cases"] if c["needs_jev"]}
    if len(indexed) != 12 or len(earlier["rows"]) != 12:
        raise ValueError("Expected the original 12 paired decision spots")
    rows = []
    for row in earlier["rows"]:
        key = (row["depth_bb"], row["scenario"], row["deal_seed"])
        case = indexed.pop(key)
        prior = row["local_family_weights"]
        size = case["local_raise_target"]
        u = row["uniform_draw"]
        weights_by_action = {size if k == "raise" else k: p for k, p in prior.items()}
        control = local_control({"raise_target": size, "action_weights": weights_by_action}, uniform_draw=u)
        if control["family"] != row["local_family_on_shared_draw"]:
            raise ValueError("Local control disagrees on its original draw")
        variants = []
        archived = sorted(case["results"], key=lambda r: r["reversed"])
        for result, original in zip(archived, row["variants"]):
            params = dict(uniform_draw=u, raise_target=size, model_share=stored["model_share"])
            probs, choice = result["jev_probabilities"], result["raw_jev_family"]
            old = apply_advice(prior, probs, choice, mix_mode="top_choice", **params)
            new = apply_advice(prior, probs, choice, mix_mode="distribution", **params)
            if (original["reversed"] != result["reversed"] or result["fallback"] or not result["provider_used"]
                    or old["chosen"] != result["chosen"] or old["weights"] != original["applied_family_weights"]
                    or new["chosen"] not in case["legal"]):
                raise ValueError("Could not reproduce an accepted archived decision")
            variants.append({"reversed": result["reversed"], "raw_jev_family": choice,
                             "jev_probabilities": probs, "legacy_family_weights": old["weights"],
                             "distribution_family_weights": new["weights"], "legacy_action": old["chosen"],
                             "distribution_action": new["chosen"], "legacy_family": old["family"],
                             "distribution_family": new["family"], "distance_vs_local": distance(prior, new["weights"]),
                             "distance_vs_top_choice": distance(old["weights"], new["weights"])})
        rows.append({k: row[k] for k in ("depth_bb", "scenario", "deal_seed", "position", "hand_class",
                                         "uniform_draw", "local_family_weights")} |
                    {"local_raise_target": size, "local_action_same_draw": control["chosen"], "variants": variants})
    summary = {}
    for index, label in enumerate(("primary", "reversed")):
        responses = [row["variants"][index] for row in rows]
        summary[label] = {
            "changed_vs_local": sum(r["distribution_action"] != row["local_action_same_draw"]
                                    for r, row in zip(responses, rows)),
            "changed_vs_top_choice": sum(r["distribution_action"] != r["legacy_action"] for r in responses),
            "top_choice_changed_vs_local": sum(r["legacy_action"] != row["local_action_same_draw"]
                                               for r, row in zip(responses, rows)),
            "mean_distance_vs_local": mean(r["distance_vs_local"] for r in responses),
            "mean_distance_vs_top_choice": mean(r["distance_vs_top_choice"] for r in responses),
            "weights_changed_vs_top_choice": sum(not math.isclose(r["distance_vs_top_choice"], 0, abs_tol=1e-12)
                                                 for r in responses),
        }
    summary["order_changed_actions_distribution"] = sum(
        row["variants"][0]["distribution_action"] != row["variants"][1]["distribution_action"] for row in rows)
    return {"source_fingerprint": stored["fingerprint"], "archived_model": stored["model"],
            "temperature": .35, "model_share": stored["model_share"],
            "policy_mode": "distribution", "historical_responses_evaluated": 24, "matched_spots": 12,
            "provider_calls_during_audit": 0, "additional_cost_usd": 0,
            "distance_definition": "Total variation distance, half the sum of absolute family probability differences.",
            "estimand": "Action or distribution change on selected archived spots. No profit or calibration outcomes.",
            "summary": summary, "rows": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = compare(args.input)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temp = args.output.with_suffix(".json.tmp")
    temp.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    temp.replace(args.output)
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
