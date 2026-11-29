"""One optional Jev family judgment with local sizing and a seeded strategic mixture."""

import hashlib
import math
import os
import random
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError

from strategy import policy


MODEL_SHARE = .25
DESCRIPTIONS = {
    "fold": "Release the hand and invest no more chips.",
    "check": "Continue without wagering when the price to continue is zero.",
    "call": "Match the outstanding wager at the stated call cost.",
    "raise": "Make the proposed bet or raise for value, denial of equity or credible fold equity.",
}


def family(action):
    return "raise" if action.startswith("raise_to_") else action


def family_weights(plan):
    weights = {}
    for action, weight in plan["action_weights"].items():
        if type(weight) not in (float, int) or not math.isfinite(weight) or weight < 0:
            raise ValueError("Invalid local action weight")
        if weight > 0:
            label = family(action)
            if label not in DESCRIPTIONS:
                raise ValueError("Unknown local action family")
            weights[label] = weights.get(label, 0) + weight
    total = sum(weights.values())
    if not math.isclose(total, 1, abs_tol=.0001):
        raise ValueError("Local action weights must sum to one")
    return {label: weight / total for label, weight in sorted(weights.items())}


def needs_jev(plan, temperature=.35, model_share=MODEL_SHARE):
    """A budget guard can call this before reserving a paid attempt."""
    _check_probability(model_share)
    return model_share > 0 and temperature > 0 and len(family_weights(plan)) > 1


def _rng(domain, seed, view, hand_no):
    # No hidden cards, shuffled deck or future board enter either ordering or sampling.
    turn = [domain, seed, hand_no if hand_no is not None else view["hand"], view["seq"],
            view["actor"], view["street"], view["board"], view["seats"][view["actor"]]["cards"],
            [a["id"] for a in view["legal"]]]
    return random.Random(hashlib.sha256(policy._encode(turn)).digest())


def family_action_draw(view, *, seed, hand_no=None):
    """Shared variate for the local control and every blend on this visible turn."""
    return _rng("family-action", seed, view, hand_no).random()


def _check_probability(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError("Expected a finite probability in [0,1]")


def _pick(weights, uniform_draw, target):
    _check_probability(uniform_draw)
    if uniform_draw >= 1:
        raise ValueError("The shared draw must be less than one")
    point = uniform_draw
    for label, weight in sorted(weights.items()):
        if weight <= 0:
            continue
        last_positive = label
        point -= weight
        if point < 0:
            break
    return {"weights": weights, "family": last_positive,
            "chosen": target if last_positive == "raise" else last_positive}


def local_control(plan, *, uniform_draw):
    return _pick(family_weights(plan), uniform_draw, plan["raise_target"])


def apply_advice(prior, model_probabilities, model_choice, *, uniform_draw, raise_target,
                 model_share=MODEL_SHARE, mix_mode="distribution"):
    """Apply a stored or live response. Both modes use the same canonical family ordering."""
    _check_probability(model_share)
    if (mix_mode not in ("distribution", "top_choice") or not prior or not isinstance(model_probabilities, dict)
            or set(prior) != set(model_probabilities) or model_choice not in prior
            or not set(prior) <= DESCRIPTIONS.keys()):
        raise ValueError("Invalid mixing mode or family support")
    if "raise" in prior and (not isinstance(raise_target, str) or family(raise_target) != "raise"):
        raise ValueError("A supported raise needs a local size")
    for p in (*prior.values(), *model_probabilities.values()):
        _check_probability(p)
    total = sum(model_probabilities.values())
    if not math.isclose(sum(prior.values()), 1, abs_tol=1e-8) or not math.isclose(total, 1, abs_tol=.02):
        raise ValueError("Invalid family distribution")
    weights = {}
    for label, local_p in prior.items():
        model_p = model_probabilities[label] / total if mix_mode == "distribution" else float(label == model_choice)
        weights[label] = (1 - model_share) * local_p + model_share * model_p
    return _pick(weights, uniform_draw, raise_target)


def _body(view, plan, order, target):
    bb = view["big_blind_amount"]
    hero = view["seats"][view["hero"]]
    state = {
        "street": view["street"], "position": plan["position"], "spot": plan["context"],
        "hero_cards": hero["cards"], "board": view["board"], "hand_class": plan["hand_class"],
        "effective_bb": plan["effective_bb"], "pot_bb": round(view["pot"] / bb, 3),
        "call_cost_bb": round(view["to_call"] / bb, 3),
        "hero_stack_bb": round(hero["stack"] / bb, 3),
        "live_rivals": sum(s["seat"] != view["hero"] and s["status"] in ("active", "all_in")
                           for s in view["seats"]),
        "showdown_equity_vs_random": plan["equity"], "eligible_equity": plan["eligible_equity"],
        "net_call_pot_odds": plan["pot_odds"],
        "rake_bps": view.get("rake_bps", 0), "rake_cap_bb": view.get("rake_cap", 0) / bb,
    }
    if "raise" in order:
        state["proposed_total_street_bet_bb"] = round(target["amount"] / bb, 3)
        state["proposed_additional_risk_bb"] = round((target["amount"] - hero["bet"]) / bb, 3)
    if plan.get("range_equity") is not None:
        state["estimated_equity_vs_assumed_raising_range"] = plan["range_equity"]
        state["assumed_raising_range"] = plan.get("opponent_range")
    if plan.get("observed_rivals"):
        fields = ("seat", "style", "group", "hands", "vpip", "pfr", "score")
        state["observed_rivals"] = [{key: rival[key] for key in fields if key in rival}
                                    for rival in plan["observed_rivals"]]
    return {"model": policy.MODEL, "state": state, "questions": {
        "family": {"type": "choice", "instructions": (
            "Choose the legal action family with the strongest case for chip EV in this simulated "
            "cash hold'em spot. The raise option includes an opening bet and uses the proposed size. "
            "Equity is versus random live hands, not a read on a betting range. Account for position, "
            "pressure, stack depth and the prospect of being called with worse hands."
        ), "criteria": {name: DESCRIPTIONS[name] for name in order}},
    }}


def _parse(response, order, receipt):
    usage = response["usage"]
    inp, out = usage["input_tokens"], usage["output_tokens"]
    if any(type(x) is not int or x < 0 for x in (inp, out)):
        raise ValueError("Invalid usage")
    receipt.update(usage_known=True, input_tokens=inp, output_tokens=out,
                   cost_usd=inp * policy.USD_PER_MILLION_INPUT / 1e6)
    answer = response["answers"]["family"]
    choice, confidence, probabilities = answer["choice"], answer["confidence"], answer["probabilities"]
    if (response["model"] != policy.MODEL or answer["type"] != "choice" or choice not in order
            or not isinstance(probabilities, dict) or set(probabilities) != set(order)):
        raise ValueError("Unexpected Jev family answer")
    if any(type(x) not in (float, int) or not math.isfinite(x) or not 0 <= x <= 1
           for x in (confidence, *probabilities.values())):
        raise ValueError("Invalid confidence or probabilities")
    if not math.isclose(sum(probabilities.values()), 1, abs_tol=.02):
        raise ValueError("Invalid probability distribution")
    return choice, confidence, probabilities


def decide(view, *, seed, temperature=.35, trials=72, timeout=8, hand_no=None, plan=None,
           reverse_order=False, mix_mode="distribution", model_share=MODEL_SHARE, uniform_draw=None):
    """Set reverse_order only in a paired order-sensitivity experiment; it does not change the draw."""
    if not math.isfinite(temperature) or temperature < 0 or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Invalid temperature or timeout")
    if view["done"] or view["hero"] != view["actor"] or not view["legal"]:
        raise ValueError("Requires the current actor's visible decision")
    _check_probability(model_share)
    if mix_mode not in ("distribution", "top_choice"):
        raise ValueError("Unknown Jev mixing mode")
    started = time.monotonic()
    if plan is None:
        if "opponent_reads" in view:
            from .read_policy import decide_with_reads as planner
        else:
            from .short_stack import decide_study as planner
        plan = planner(view, seed=seed, temperature=temperature, trials=trials)
    legal = {a["id"]: a for a in view["legal"]}
    prior = family_weights(plan)
    local = plan["chosen"]
    target_id = plan["raise_target"]
    if (local not in legal or not plan["action_weights"].get(local, 0)
            or any(a not in legal for a, p in plan["action_weights"].items() if p > 0)):
        raise ValueError("Local strategy returned an unsupported action")
    if "raise" in prior and (target_id not in legal or family(target_id) != "raise"):
        raise ValueError("Local strategy must supply a legal raise size")
    if uniform_draw is None:
        uniform_draw = family_action_draw(view, seed=seed, hand_no=hand_no)
    control = local_control(plan, uniform_draw=uniform_draw)
    base_action = local if temperature == 0 or mix_mode == "top_choice" else control["chosen"]
    result = {
        "policy": "studied_jev", "model": policy.MODEL, "chosen": base_action,
        "mix_mode": mix_mode, "uniform_draw": uniform_draw, "local_action_same_draw": control["chosen"],
        "local_action": local, "chosen_family": family(base_action), "local_raise_target": target_id,
        "local_family_weights": prior, "applied_family_weights": dict(prior), "model_share": 0.0,
        "raw_jev_family": None, "jev_probabilities": None, "confidence": None,
        "option_order": [], "provider_used": False, "request_attempted": False, "request_bytes": 0,
        "input_tokens": 0, "output_tokens": 0, "usage_known": True, "cost_usd": 0.0, "fallback": None,
        "temperature": temperature, "equity": plan["equity"], "eligible_equity": plan["eligible_equity"],
        "pot_odds": plan["pot_odds"], "context": plan["context"], "position": plan["position"],
        "effective_bb": plan["effective_bb"],
    }
    if not needs_jev(plan, temperature, model_share):
        if temperature == 0:
            result["source"] = "local_deterministic"
        else:
            result["source"] = "local_single_family" if len(prior) == 1 else "local_zero_model_share"
    else:
        order = sorted(prior)
        _rng("family-order", seed, view, hand_no).shuffle(order)
        if reverse_order:
            order.reverse()
        raw = policy._encode(_body(view, plan, order, legal.get(target_id)))
        result.update(option_order=order, request_bytes=len(raw), source="local_fallback")
        key = os.getenv("TYPESAFE_API_KEY")
        if not key:
            result["fallback"] = "missing_key"
        else:
            result.update(request_attempted=True, usage_known=False)
            try:
                response = policy._post(raw, key, timeout)
                chosen, confidence, probabilities = _parse(response, order, result)
                advice = apply_advice(prior, probabilities, chosen, uniform_draw=uniform_draw,
                                      raise_target=target_id, model_share=model_share, mix_mode=mix_mode)
                result.update(chosen=advice["chosen"], chosen_family=advice["family"],
                              applied_family_weights=advice["weights"], model_share=model_share,
                              raw_jev_family=chosen, jev_probabilities=probabilities,
                              confidence=confidence, provider_used=True, source="hybrid")
            except HTTPError as exc:
                result["fallback"] = f"http_{exc.code}"
            except (URLError, OSError, HTTPException) as exc:
                result["fallback"] = "timeout" if isinstance(getattr(exc, "reason", exc), TimeoutError) else "network_error"
            except (KeyError, TypeError, ValueError, AttributeError):
                result["fallback"] = "invalid_response"
    result["latency_ms"] = round((time.monotonic() - started) * 1000, 3)
    return result
