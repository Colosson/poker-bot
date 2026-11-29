"""Local postflop advice calibration and transparent prompts for the cash simulator."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError

from cash_strategy import studied_jev as base
from experiments import postflop_ab as ab
from experiments.new_opponents import FAMILIES
from strategy import policy
from table.engine import rank_hand


ROOT = Path(__file__).resolve().parent
OLD = ROOT / "runs/postflop-nuevos-20261128"
OUT = ROOT / "runs/ajuste-cash-20261128"
GROUPS = ("frequent_bet", "occasional_bet")
SHARES = (0., .125, .25)
MADE = ("high_card", "one_pair", "two_pair", "trips", "straight", "flush", "full_house", "quads", "straight_flush")
REGULARIZER = .25
MIN_BLOCKS = 12


def group(p):
    return GROUPS[0] if p >= .5 else GROUPS[1]


def fold(row):
    key = [row[k] for k in ("depth","focal","block")]
    return ab.common.seed_for("jev-weight-fold-v1", *key) % 5


def compact_state(view, plan):
    hero = view["seats"][view["hero"]]
    board, cards = view["board"], hero["cards"]
    rivals = [s for s in view["seats"] if s["seat"] != hero["seat"] and s["status"] in ("active","all_in")]
    n, pot, bb = len(rivals), view["pot"], view["big_blind_amount"]
    target = next((a["amount"] for a in view["legal"] if a["id"] == plan["raise_target"]), None)
    risk = target - hero["bet"] if target is not None else None
    stack = min(hero["stack"], max((max(0,s["stack"]+s["bet"]-hero["bet"]) for s in rivals), default=0))
    return dict(hero_cards=list(cards), board=list(board), position=plan["position"], street=view["street"],
                live_rivals=n, allin_rivals=sum(s["status"]=="all_in" for s in rivals),
                made_hand=MADE[rank_hand([*cards,*board])[0]],
                board_max_suit_count=max(Counter(c[1] for c in board).values()),
                board_paired=len({c[0] for c in board}) < len(board),
                equity_vs_random_field=plan["equity"], eligible_equity=plan["eligible_equity"],
                equal_share_reference=round(1/(1+n),4), pot_bb=round(pot/bb,4),
                eligible_equity_minus_equal_share=round(plan["eligible_equity"]-1/(1+n),4),
                effective_stack_to_pot=round(stack/pot,4) if pot else None,
                proposed_risk_pot_fraction=round(risk/pot,4) if risk is not None and pot else None,
                bet_additional_bb=round(risk/bb,4) if risk is not None else None)


def prompt(view, plan, order, mode):
    target = next((a for a in view["legal"] if a["id"] == plan["raise_target"]), None)
    body = base._body(view, plan, order, target)
    if mode == "historical":
        return body
    if mode != "context":
        raise ValueError("Unknown Jev prompt")
    facts = compact_state(view, plan)
    body["state"].update({k:facts[k] for k in ("made_hand","board_max_suit_count","board_paired","equal_share_reference",
                      "eligible_equity_minus_equal_share","allin_rivals","effective_stack_to_pot","proposed_risk_pot_fraction")})
    body["questions"]["family"]["instructions"] = (
        "Compare the stated bet to its passive alternative at this size. Select the family with greater expected net "
        "chips over the remaining hand. Showdown equity is a share against the entire random field. The equal-share "
        "benchmark is descriptive, not a betting threshold. Consider worse hands that can call, better hands that "
        "may fold, equity denied to draws and the risk relative to pot and remaining effective stack. Free checking "
        "keeps showdown equity and may permit future bets. A player already all-in cannot fold. "
        "Use only supplied public reads, distinguishing inferred styles with few observations from established behavior.")
    return body


def send_shadow(view, *, plan, seed, uniform_draw, prompt_mode, timeout=15, **unused):
    """One metered request. A hypothetical 25% mix is recorded. The caller continues locally."""
    prior = base.family_weights(plan)
    if view["street"] not in ab.STREETS or len(prior) != 2 or "raise" not in prior:
        raise ValueError("Expected a mixed postflop bet/passive decision")
    order = sorted(prior)
    base._rng("family-order", seed, view, None).shuffle(order)
    body = policy._encode(prompt(view, plan, order, prompt_mode))
    local = base.local_control(plan, uniform_draw=uniform_draw)["chosen"]
    result = dict(chosen=local, fallback=None, usage_known=False, provider_used=False, request_attempted=False,
                  input_tokens=0, output_tokens=0, cost_usd=0., request_bytes=len(body), prompt_mode=prompt_mode,
                  equity=plan["equity"], pot_odds=plan["pot_odds"], option_order=order, uniform_draw=uniform_draw,
                  local_family_weights=prior, local_action_same_draw=local, local_raise_target=plan["raise_target"])
    started = time.monotonic()
    key = os.getenv("TYPESAFE_API_KEY")
    if not key:
        raise ValueError("Missing TypeSafe key")
    try:
        result["request_attempted"] = True
        chosen, conf, probs = base._parse(policy._post(body, key, timeout), order, result)
        updated = base.apply_advice(prior, probs, chosen, raise_target=plan["raise_target"],
                                    uniform_draw=uniform_draw, model_share=.25)
        result.update(raw_jev_family=chosen, confidence=conf, jev_probabilities=probs, provider_used=True,
                      applied_family_weights=updated["weights"], chosen=updated["chosen"])
    except HTTPError as exc:
        result["fallback"] = f"http_{exc.code}"
    except (URLError, OSError, HTTPException) as exc:
        result["fallback"] = "timeout" if isinstance(getattr(exc,"reason",exc), TimeoutError) else "network_error"
    except (ValueError, KeyError, TypeError, AttributeError):
        result["fallback"] = "invalid_response"
    result["latency_ms"] = round((time.monotonic()-started)*1000,3)
    return result


def fit(rows):
    """Maximize conservative net benefit minus a quadratic penalty, under a 25% cap."""
    fitted = {}
    for label in GROUPS:
        subset = [r for r in rows if r["group"] == label]
        clusters = defaultdict(list)
        for r in subset:
            clusters[r["depth"],r["focal"],r["block"]].append(r["full_weight_gain_bb"])
        n, m = len(subset), len(clusters)
        mean = statistics.mean(r["full_weight_gain_bb"] for r in subset) if n else 0.
        # Clustered sandwich SE for a per-decision mean with variable decisions per independent deal.
        se = math.sqrt(m/(m-1)*sum((sum(s)-len(s)*mean)**2 for s in clusters.values()))/n if m>=2 else None
        lower = mean-1.96*se if se is not None else None
        selected = max(SHARES, key=lambda w: w*lower - REGULARIZER*w*w) if m>=MIN_BLOCKS else 0.
        fitted[label] = dict(n=n, independent_blocks=m, full_weight_gain_bb=mean, clustered_se_bb=se,
                             simultaneous_lower_bb=lower, model_share=selected)
    return fitted


def deploy_share(plan, calibration):
    """A zero share skips the provider; callers use the unchanged candidate and its own raise target."""
    prior = base.family_weights(plan)
    if set(prior) != {"check","raise"}:
        return 0.
    return calibration["fit"][group(prior["raise"])]["model_share"]


# The release coefficient is fitted by diagnose(), never inferred from a live response.
RELEASE_SHARES = {"frequent_bet": 0., "occasional_bet": 0.}


def model_share_for(view, plan, *, calibration=None):
    if view["street"] not in ab.STREETS or view["to_call"]:
        return 0.
    if calibration is None:
        calibration = {"fit":{g:{"model_share":w} for g,w in RELEASE_SHARES.items()}}
    return deploy_share(plan, calibration)


def decide_calibrated(view, *, plan, seed, temperature=.35, timeout=8, uniform_draw=None, calibration=None):
    """Historical-prompt coefficients only. The new prompt remains in the prospective shadow study."""
    return base.decide(view, plan=plan, seed=seed, temperature=temperature, timeout=timeout,
                       uniform_draw=uniform_draw, model_share=model_share_for(view,plan,calibration=calibration))


def historic_rows(folder):
    q = json.loads((folder/"valor-postflop.json").read_text())
    study = json.loads((folder/"ab.json").read_text())
    if study.get("status") != "complete" or study["usage"]["ok"] != len(q["turns"]):
        raise ValueError("Missing archived reports")
    values = {tuple(r[k] for k in ("depth","focal","block","hero","seq")):r for r in q["turns"]}
    dbpath = folder/"ab.sqlite3"
    with closing(sqlite3.connect(dbpath.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        keys = db.execute("SELECT DISTINCT depth,block,hero FROM ab_turn WHERE receipt IS NOT NULL ORDER BY 1,2,3").fetchall()
    rows = []
    def capture(*, view, plan, receipt, depth, focal, block, hero, seq, **kwargs):
        qrow = values.pop((depth,focal,block,hero,seq))
        p = receipt["local_family_weights"]["raise"]
        raw = receipt["jev_probabilities"]
        pj = raw["raise"]/sum(raw.values())
        gap = qrow["action_gap_bb"]
        if (not receipt["provider_used"] or receipt["fallback"] or
                not math.isclose(.25*(pj-p)*gap, qrow["mix_gain_bb"], abs_tol=1e-8)):
            raise ValueError("Archived Q and provider probabilities disagree")
        rows.append(dict(depth=depth,focal=focal,block=block,hero=hero,seq=seq,group=group(p),
                         public=compact_state(view,plan),local_raise=p,jev_raise=pj,q_raise_minus_passive_bb=gap,
                         q_conditional_mc_se_bb=(qrow["mc_standard_error_bb"]/abs(qrow["change_raise_probability"])
                                        if qrow["change_raise_probability"] else None),
                         full_weight_gain_bb=(pj-p)*gap, old_blend_gain_bb=qrow["mix_gain_bb"]))
    with ab.ReceiptReader(dbpath) as reader:
        for depth,key,hero in keys:
            block, idx = divmod(key,len(FAMILIES))
            ab.play(depth,FAMILIES[idx],block,hero,ab.HOLDOUT,meter=reader,on_advice=capture)
    if values or len(rows) != 246:
        raise ValueError("Expected all 246 distinct archived turns")
    return rows


def diagnose(folder=OLD, out=OUT):
    rows = historic_rows(folder)
    groups = {}
    examples = []
    for label in GROUPS:
        s = [r for r in rows if r["group"] == label]
        all_numeric = ("local_raise","jev_raise","q_raise_minus_passive_bb","old_blend_gain_bb")
        groups[label] = {k:statistics.mean(r[k] for r in s) for k in all_numeric}
        groups[label].update(turns=len(s), heads_up=sum(r["public"]["live_rivals"]==1 for r in s),
                             more_valuable_to_bet=sum(r["q_raise_minus_passive_bb"]>0 for r in s),
                             jev_lower_raise=sum(r["jev_raise"]<r["local_raise"] for r in s))
        groups[label]["public_state_means"] = {
            field:statistics.mean(r["public"][field] for r in s) for field in
            ("live_rivals","eligible_equity","equal_share_reference","effective_stack_to_pot","proposed_risk_pot_fraction")}
        # Pick an actual representative of each direction observed in this group, not the worst hand.
        evidence = [r for r in s if r["old_blend_gain_bb"]<0]
        if evidence:
            center = statistics.median(r["old_blend_gain_bb"] for r in evidence)
            examples.append(min(evidence,key=lambda r:abs(r["old_blend_gain_bb"]-center)))
    fit_all = fit(rows)
    results = []
    for k in range(5):
        train, test = [r for r in rows if fold(r)!=k], [r for r in rows if fold(r)==k]
        if {tuple(r[f] for f in ("depth","focal","block")) for r in train} & {tuple(r[f] for f in ("depth","focal","block")) for r in test}:
            raise ValueError("Training and held-out folds share a deal")
        weights = fit(train)
        gain = sum(weights[r["group"]]["model_share"]*r["full_weight_gain_bb"] for r in test)
        results.append(dict(fold=k, train=len(train),test=len(test), shares={g:w["model_share"] for g,w in weights.items()},
                            heldout_sum_bb=gain))
    result = dict(kind="local_context_weight_calibration",fit=fit_all,groups=groups,examples=examples,folds=results,
                  pooled_crossvalidated_gain_per_reached_decision_bb=sum(r["heldout_sum_bb"] for r in results)/len(rows),
                  total_archived_receipts=len(rows), historical_rollouts_per_action=24, api_calls=0, new_cost_usd=0,
                  sources={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in
                           (Path(__file__),folder/"ab.sqlite3",folder/"valor-postflop.json",folder/"ab.json")},
                  regularizer_bb=REGULARIZER, min_independent_blocks=MIN_BLOCKS, candidate_weights=list(SHARES),
                  method="Two pre-specified local bet-frequency groups at 0.5. Folds keep all positions and turns "
                         "from each independent deal and lineup together. Choose w from {0,.125,.25} maximizing "
                         "w*(mean full-weight incremental Q minus 1.96 clustered SE) minus .25*w^2. Minimum 12 blocks. "
                         "Lower bounds asymptotically control two one-sided groups; Q holds sampled hidden hands fixed. "
                         "Advice training changes the local mixing coefficient, not model weights at TypeSafe.",
                  rows=rows)
    ab.common.save_json(out/"calibracion-consejo.json",result)
    return result


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=OUT)
    args=parser.parse_args()
    result=diagnose(out=args.output)
    print(json.dumps({k:result[k] for k in ("fit","groups","pooled_crossvalidated_gain_per_reached_decision_bb")},indent=2))
