"""Rule and Jev policies. Both consume only the acting seat's information."""

import hashlib
import json
import math
import os
import random
import time
from functools import lru_cache
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from cash_strategy import knobs as _knobs
from table.engine import BIG_BLIND, DECK, rank_hand
from .cash_math import draw_features, position_depth, pots_on_call
from .preflop import lookup


MODEL = "jev-1.14.0"
ENDPOINT = "https://api.typesafe.ai/v1/systemone"
USD_PER_MILLION_INPUT = 0.042


def _showdown_shares(hole, board, opponents, trials):
    """One runout and one set of sampled hands per trial, shared by all pot layers."""
    if not board:
        return (1.0, *(lookup(hole, count) for count in range(1, opponents + 1)))
    available = [card for card in DECK if card not in hole + board]
    seed = hashlib.sha256(repr((hole, board, opponents, trials)).encode()).digest()
    rng = random.Random(seed)
    shares = [0.0] * (opponents + 1)
    missing = 5 - len(board)
    for _ in range(trials):
        draw = rng.sample(available, missing + 2 * opponents)
        runout = (*board, *draw[:missing])
        hero_rank = rank_hand((*hole, *runout))
        tied = 1
        for count in range(1, opponents + 1):
            start = missing + 2 * (count - 1)
            rival = rank_hand((*draw[start:start + 2], *runout))
            if rival > hero_rank:
                break
            tied += int(rival == hero_rank)
            shares[count] += 1 / tied
    return (1.0, *(share / trials for share in shares[1:]))


def _sample_equity(hole, board, opponents, trials):
    """Expected showdown share including ties against uniformly distributed opponents."""
    return _showdown_shares(hole, board, opponents, trials)[opponents]


_cached_shares = lru_cache(maxsize=4096)(_showdown_shares)


def _facts(view, trials, cache_equity=True):
    if view["done"] or view["hero"] != view["actor"] or not view["legal"]:
        raise ValueError("A decision needs the current actor's active view")
    if not isinstance(trials, int) or trials < 1:
        raise ValueError("trials must be a positive integer")
    hero = next(s for s in view["seats"] if s["seat"] == view["hero"])
    cards, board = tuple(hero["cards"]), tuple(view["board"])
    seen = cards + board
    if (len(cards) != 2 or len(board) not in (0, 3, 4, 5) or
            len(set(seen)) != len(seen) or not set(seen).issubset(DECK)):
        raise ValueError("Invalid actor cards or board")
    rivals = sum(s["seat"] != hero["seat"] and s["status"] in ("active", "all_in")
                 for s in view["seats"])
    sorted_hole, sorted_board = tuple(sorted(cards)), tuple(sorted(board))
    estimate = _cached_shares if cache_equity else _showdown_shares
    shares = estimate(sorted_hole, sorted_board, rivals, trials)
    to_call = next((a["amount"] for a in view["legal"] if a["id"] == "call"), 0)
    layers, rake = pots_on_call(view, hero, to_call)
    gross = sum(layer[0] for layer in layers)
    net = sum(layer[1] for layer in layers)
    expected = sum(amount * shares[opponents] for _, amount, opponents in layers)
    # A positive call with no eligible payout has no break-even equity.
    odds = round(to_call / net, 5) if net else (None if to_call else 0.0)
    position, position_share, depths = position_depth(view, hero, gross, to_call)
    return {
        "hero_cards": list(cards), "board": list(board), "street": view["street"],
        "hero": view["hero"], "button": view["button"], "pot": view["pot"],
        "call_cost": to_call, "eligible_pot_on_call": gross, "eligible_net": net,
        "equity_vs_random": round(shares[rivals], 5),
        "eligible_equity": round(expected / net, 5) if net else 0.0,
        "call_pot_odds": odds, "checkdown_ev_chips": round(expected - to_call, 3),
        "bb": view.get("big_blind_amount", BIG_BLIND), "position": position,
        "postflop_position_share": position_share, "rival_depths": depths,
        "rake_bps": view.get("rake_bps", 0), "cap_chips": view.get("rake_cap", 0),
        "projected_rake": rake,
        "draw": draw_features(sorted_hole, sorted_board),
        "seats": [
            {k: s[k] for k in ("seat", "stack", "bet", "status", "committed") if k in s}
            for s in view["seats"]
        ],
    }


def _rule_choice(facts, actions):
    ids = {a["id"] for a in actions}
    if facts["eligible_net"] == 0:
        # No eligible payout at all AND no modelled checkdown value is a
        # reader artifact (the hero's own money not tracked): never fold a
        # made monster on it. A legitimately raked-away net keeps its fold.
        if facts["checkdown_ev_chips"] == 0 and facts["equity_vs_random"] >= 0.5:
            return "check" if "check" in ids else ("call" if "call" in ids else "fold")
        return "check" if "check" in ids else "fold"
    opponents = sum(s["status"] in ("active", "all_in") for s in facts["seats"]) - 1
    equity, odds = facts["eligible_equity"], facts["call_pot_odds"]
    position = facts["postflop_position_share"]
    position = 0.5 if position is None else position
    spr = max((row[2] or 0 for row in facts["rival_depths"]), default=0)
    bb = facts["bb"]
    depth = max((row[1] for row in facts["rival_depths"]), default=0)
    # Realization discount is an explicit heuristic, greatest out of position,
    # multiway and deep. A checkdown or an all-in cannot face another street bet.
    future = 0 if facts["street"] == "river" else min(spr / 6, 1)
    field = (opponents - 1) / 4
    discount = future * (.025 + .055 * (1 - position) + .035 * field)
    # Made hands realize their equity far better than marginal ones: the
    # discount shrinks with the hand's strength (two pair+ pays its price).
    discount *= max(0.15, 1.5 - 2 * equity)
    discount = min(discount, _knobs.deep_patches().get("postflop_realization_cap", 0.12))
    fair_share = 1 / (opponents + 1)
    value = max(fair_share + _knobs.deep_patches().get("postflop_value_margin", 0.05)
                + .04 * (1 - position) + .04 * field,
                odds + .11 + discount)
    current_bet = max(s["bet"] for s in facts["seats"] if s["status"] in ("active", "all_in"))
    raises = [a for a in actions if a["id"].startswith("raise_to_") and a["amount"] <= depth * bb + 0.5]
    if raises and equity >= value:
        if facts["street"] == "preflop" and current_bet <= bb:
            target = bb * (2.5 + .5 * (1 - position))
        elif spr <= 1.2 and equity > value + .12:
            target = depth * bb
        else:
            fraction = .45 if equity < value + .10 else .75
            target = current_bet + fraction * facts["eligible_net"]
        return min(raises, key=lambda a: (abs(a["amount"] - target), a["amount"]))["id"]
    if "check" in ids:
        return "check"
    if "call" in ids and equity >= odds + discount:
        return "call"
    if "fold" in ids:
        return "fold"
    return actions[0]["id"]


def _request_body(facts, actions, state_format):
    # Label the compact rows once. Both formats contain exactly the same facts.
    state = dict(facts)
    if state_format == "compact":
        columns = list(facts["seats"][0])
        state["seat_columns"] = columns
        state["seats"] = [[s.get(k) for k in columns] for s in facts["seats"]]
    elif state_format != "expanded":
        raise ValueError("state_format must be compact or expanded")
    criteria = {a["id"]: f"{a['label']} ({a['amount']} chips)" for a in actions}
    return {
        "model": MODEL, "state": state,
        "questions": {
            "action": {
                "type": "choice",
                "instructions": (
                    "Choose a legal action for the hero in simulated no-limit hold'em "
                    "for chip EV. Raises are street totals. Uniform showdown equity includes ties; "
                    "eligible_equity and call odds use net side pots, with no new money. "
                    "rival_depths rows: seat, effective street stack in BB, SPR after call. "
                    "Position share: fraction of betting rivals before hero postflop. "
                    "Draw outs make a straight/flush; unbeatable_next allows ties, "
                    "and p_fixed_by_river assumes the same outs."
                ),
                "criteria": criteria,
            },
        },
    }


def _encode(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()


def _post(body, key, timeout):
    req = Request(ENDPOINT, data=body, headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {key}",
    })
    with urlopen(req, timeout=timeout) as response:
        return json.load(response)


def decide(view, policy="rules", *, state_format="compact", trials=72, timeout=4.0,
           min_confidence=0.0, cache_equity=True):
    """Return a legal action plus audit metrics. Selecting 'jev' opts into one API call."""
    if policy not in ("rules", "jev") or state_format not in ("compact", "expanded"):
        raise ValueError("Unsupported policy or state format")
    if not math.isfinite(timeout) or timeout <= 0 or not 0 <= min_confidence <= 1:
        raise ValueError("Invalid timeout or confidence threshold")
    started = time.monotonic()
    facts = _facts(view, trials, cache_equity)
    actions = view["legal"]
    result = {
        "policy": policy, "model": "local-rules-v2" if policy == "rules" else MODEL,
        "chosen": _rule_choice(facts, actions), "input_tokens": 0, "output_tokens": 0,
        "cost_usd": 0.0, "fallback": None, "confidence": None,
        "usage_known": True, "request_attempted": False, "state_format": state_format, "request_bytes": 0,
        "equity": facts["equity_vs_random"], "pot_odds": facts["call_pot_odds"],
        "eligible_equity": facts["eligible_equity"], "checkdown_ev_chips": facts["checkdown_ev_chips"],
    }
    if policy == "jev":
        data = _encode(_request_body(facts, actions, state_format))
        result["request_bytes"] = len(data)
        key = os.getenv("TYPESAFE_API_KEY")
        if key:
            result["usage_known"] = False
            result["request_attempted"] = True
            try:
                response = _post(data, key, timeout)
                usage = response["usage"]
                tokens_in, tokens_out = usage["input_tokens"], usage["output_tokens"]
                if any(type(n) is not int or n < 0 for n in (tokens_in, tokens_out)):
                    raise ValueError("Invalid usage")
                result.update(input_tokens=tokens_in, output_tokens=tokens_out,
                              usage_known=True, cost_usd=tokens_in * USD_PER_MILLION_INPUT / 1e6)
                if response["model"] != MODEL:
                    raise ValueError("Unrecognized model")
                answer = response["answers"]["action"]
                choice = answer["choice"]
                confidence = answer["confidence"]
                if (answer["type"] != "choice" or choice not in {a["id"] for a in actions}
                        or type(confidence) not in (int, float) or not 0 <= confidence <= 1):
                    raise ValueError("Invalid choice")
                result["confidence"] = confidence
                if confidence >= min_confidence:
                    result["chosen"] = choice
                else:
                    result["fallback"] = "low_confidence"
            except HTTPError as exc:
                result["fallback"] = f"http_{exc.code}"
            except (URLError, OSError, HTTPException) as exc:
                reason = getattr(exc, "reason", exc)
                result["fallback"] = "timeout" if isinstance(reason, TimeoutError) else "network_error"
            except (KeyError, TypeError, ValueError, AttributeError):
                result["fallback"] = "invalid_response"
        else:
            result["fallback"] = "missing_key"
    result["latency_ms"] = round((time.monotonic() - started) * 1000, 3)
    return result
