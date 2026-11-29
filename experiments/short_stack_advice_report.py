"""Validate the closed A/B receipts and add context-level advice and token usage offline."""
import argparse
import hashlib
import json
import math
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from cash_strategy import studied_jev as advisor
from experiments import short_stack_ab as ab
from strategy.match_checkpoint import usd


def summaries(groups):
    return {name: {**counts, "known_usd":usd(counts["input_tokens"]),
                   "changed_pct":100*counts["changed_same_draw"]/counts["valid_calls"]}
            for name, counts in sorted(groups.items())}


def append_report(folder):
    folder = Path(folder).resolve()
    path = folder/"ab.json"
    result = json.loads(path.read_text())
    if result.get("status") != "complete":
        raise ValueError("La evaluación aún no ha terminado")
    db = sqlite3.connect(f"file:{folder}/ab.sqlite3?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    by_context, by_depth = defaultdict(Counter), defaultdict(lambda: defaultdict(Counter))
    try:
        rows = db.execute("""
            SELECT t.depth,t.receipt,d.chosen,d.inputs,d.outputs FROM ab_turn t
            JOIN decision d ON (t.depth,t.block,t.hero,t.seq)=(d.n,d.deal,d.hero,d.seq)
            WHERE d.status='ok' ORDER BY t.depth,t.block,t.hero,t.seq
        """)
        for row in rows:
            r = json.loads(row["receipt"])
            expected = advisor.apply_advice(r["local_family_weights"], r["jev_probabilities"],
                                            r["raw_jev_family"], uniform_draw=r["uniform_draw"],
                                            raise_target=r["local_raise_target"], model_share=ab.SHARE)
            local = advisor.local_control(dict(action_weights=r["local_family_weights"],
                                               raise_target=r["local_raise_target"]),
                                          uniform_draw=r["uniform_draw"])["chosen"]
            if (not r["provider_used"] or not r["usage_known"] or not r["request_attempted"] or r["fallback"]
                    or r["mix_mode"] != "distribution" or r["model_share"] != ab.SHARE or r["temperature"] != ab.TEMP
                    or r["chosen"] != expected["chosen"] or r["chosen"] != row["chosen"]
                    or r["local_action_same_draw"] != local
                    or r["input_tokens"] != row["inputs"] or r["output_tokens"] != row["outputs"]
                    or set(r["applied_family_weights"]) != set(expected["weights"])
                    or any(not math.isclose(expected["weights"][k], v) for k,v in r["applied_family_weights"].items())):
                raise ValueError("Existe un recibo que no reproduce la mezcla, la apuesta o la facturación")
            count = dict(valid_calls=1, input_tokens=row["inputs"], output_tokens=row["outputs"],
                         changed_same_draw=int(r["chosen"] != local))
            by_context[r["context"]].update(count)
            by_depth[str(row["depth"])][r["context"]].update(count)
        for depth, group in result["by_depth"].items():
            total = Counter()
            for count in by_depth[depth].values():
                total.update(count)
            if (total["valid_calls"] != group["usage"]["ok"] or total["valid_calls"] != group["challenger"]["mixed"]
                    or total["input_tokens"] != group["usage"]["input_tokens"]
                    or total["output_tokens"] != group["usage"]["output_tokens"]
                    or total["changed_same_draw"] != group["challenger"]["changed"]):
                raise ValueError("Los totales por profundidad no concuerdan con el cierre")
    finally:
        db.close()
    result["advice_by_context"] = summaries(by_context)
    result["advice_by_depth_context"] = {depth:summaries(groups) for depth,groups in by_depth.items()}
    result["receipt_validation"] = dict(validated=result["usage"]["ok"],
                                        postprocessor_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    ab.save_json(path, result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ab.OUT)
    args = parser.parse_args()
    print(json.dumps(append_report(args.output)["advice_by_context"], indent=2))
