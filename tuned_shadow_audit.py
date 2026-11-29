"""Reconcile paid shadow responses and summarize the two local betting contexts, offline."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import statistics

from cash_strategy import studied_jev as advisor
from experiments import postflop_ab as ab
from strategy.match_checkpoint import usd
from tuned_advice import OUT, group
from tuned_advice_shadow import BANK, MODES, REPORT, SHARE, SPOTS, sha


def audit(folder=OUT):
    bank_path=folder/BANK
    held=json.loads(bank_path.read_bytes())
    report=json.loads((folder/REPORT).read_bytes())
    if (report["status"]!="complete" or report["bank_sha256"]!=sha(bank_path.read_bytes())
            or len(report["rows"])!=SPOTS or len(held["rows"])!=SPOTS):
        raise ValueError("La sombra no ha cerrado con el banco prespecificado")
    grouped=defaultdict(list)
    counters=defaultdict(Counter)
    with ab.ReceiptReader(folder/"sombra.sqlite3") as ledger:
        for paired,origin in zip(report["rows"],held["rows"]):
            if paired["spot"]!=origin["spot"]:
                raise ValueError("Spot equivocado")
            prior=advisor.family_weights(origin["plan"])
            label=group(prior["raise"])
            r={"local_raise":prior["raise"],"q_bet_minus_check":origin["q"]["bet_minus_check_bb"],
               "historic_gain":paired["historic_gain"],"context_gain":paired["context_gain"],
               "context_minus_historic":paired["context_minus_historic"]}
            for idx,mode in enumerate(MODES):
                key=(idx,origin["spot"],origin["hero"],origin["seq"])
                receipt=ledger.decision(key,origin["view"],origin["plan"],origin["seed"],origin["uniform_draw"])
                applied=advisor.apply_advice(prior,receipt["jev_probabilities"],receipt["raw_jev_family"],
                        uniform_draw=origin["uniform_draw"],raise_target=origin["plan"]["raise_target"],model_share=SHARE)
                if (not receipt["usage_known"] or not receipt["provider_used"] or receipt["prompt_mode"]!=mode
                        or applied["weights"]!=receipt["applied_family_weights"]
                        or applied["chosen"]!=paired[mode]["hypothesis_action"]):
                    raise ValueError("No se pudo reproducir el recibo o el sorteo")
                counters[mode].update(valid=1,input_tokens=receipt["input_tokens"],output_tokens=receipt["output_tokens"],
                                      changed=int(receipt["chosen"]!=origin["local"]))
                r[mode+"_raise"]=paired[mode]["jev_bet"]
            grouped[label].append(r)
    details={name:{"spots":len(rows),**{k:statistics.mean(r[k] for r in rows) for k in rows[0]}}
             for name,rows in grouped.items()}
    tokens=sum(x["input_tokens"] for x in counters.values())
    if tokens>report["usage"]["input_tokens"] or sum(x["valid"] for x in counters.values())!=report["usage"]["ok"]:
        raise ValueError("La suma de los recibos difiere de la facturación")
    result=dict(validated_receipts=SPOTS*2, incremental_cost_usd=0,
                by_prompt={k:{**v,"successful_usd":usd(v["input_tokens"])} for k,v in counters.items()},
                by_context=details, scope="Subgrupos descriptivos en estados mixtos de apuesta inicial.")
    ab.common.save_json(folder/"sombra-desglose.json",result)
    return result


if __name__=="__main__":
    print(json.dumps(audit(),indent=2))
