"""Public-only paired deals, session buy-ins and durable receipt/budget coverage, without network."""
import copy
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cash_strategy import studied_jev as advisor
from experiments import postflop_cash500 as cash
from strategy import policy
from strategy.match_checkpoint import usd, MAX_INPUT


def controlled(view, *, seed, reads):
    assert all(not s["cards"] for s in view["seats"] if s["seat"] != view["actor"])
    assert all("individual_id" not in v and "family" not in v for v in reads.values())
    ids = [a["id"] for a in view["legal"]]
    passive = "check" if "check" in ids else "call"
    target = next((k for k in ids if k.startswith("raise_to_")), None)
    mixed = view["street"] != "preflop" and target is not None
    weights = {passive: .95, target: .05} if mixed else {passive: 1.}
    plan = dict(chosen=passive, action_weights=weights, raise_target=target, position="BB", context="test",
                hand_class="AA", effective_bb=10, equity=.5, eligible_equity=.5, pot_odds=.2)
    u = .5
    return dict(plan=plan, uniform_draw=u, local=advisor.local_control(plan, uniform_draw=u)["chosen"],
                mixed=mixed, eligible=mixed)


def check_call(view, seed, individual):
    return "check" if any(a["id"]=="check" for a in view["legal"]) else "call"


def post(body, key, timeout):
    body = json.loads(body)
    criteria = list(body["questions"]["family"]["criteria"])
    assert body["state"]["street"] != "preflop"
    passive = next(c for c in criteria if c != "raise")
    return {"model": policy.MODEL, "usage": {"input_tokens": 700, "output_tokens": 30}, "answers": {
        "family":{"type":"choice", "choice":passive, "confidence":.7,
                  "probabilities":{passive:.9, "raise":.1}}}}


class Cash500Tests(unittest.TestCase):
    def setUp(self):
        for ctx in (patch("experiments.postflop_advice.assess", side_effect=controlled),
                    patch("experiments.new_opponents.choose_opponent", side_effect=check_call),
                    patch.dict(os.environ, {"TYPESAFE_API_KEY":"test"})):
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_resume_idempotence_and_chips(self):
        with TemporaryDirectory() as root, patch.object(policy, "_post", side_effect=post) as api:
            folder = Path(root)
            args = dict(hands=16, sender=advisor.decide)
            partial = cash.run(folder, max_calls=1, **args)
            self.assertEqual(partial["status"], "call_budget_exhausted")
            self.assertEqual(api.call_count, 1)
            self.assertFalse((folder/"cash500.json").exists())
            result = cash.run(folder, **args)
            self.assertEqual(result["status"], "complete")
            calls = api.call_count
            self.assertEqual(result["usage"]["ok"], calls)
            self.assertEqual(result["usage"]["known_usd"], usd(calls*700))
            self.assertEqual(result["control"]["hero"], result["jev"]["hero"])
            self.assertEqual(result["delta_jev_minus_control_cop"], 0)
            self.assertIsNone(result["first_advice_change_hand"])
            self.assertEqual(result["jev"]["by_street"]["preflop"]["calls"], 0)
            self.assertTrue(result["jev"]["eligible"] > 0)
            self.assertEqual(result["jev"]["eligible"], result["jev"]["successful_calls"])
            self.assertEqual(result["total_hands"], 32)
            raw = (folder/"cash500-manos.jsonl").read_bytes()
            self.assertEqual(result["hand_log_sha256"], hashlib.sha256(raw).hexdigest())
            rows = [json.loads(s) for s in raw.splitlines()]
            self.assertEqual([p["hand"] for p in rows], list(range(1,17)))
            for i, row in enumerate(rows):
                for arm in cash.ARMS:
                    hand = row[arm]
                    self.assertEqual(sum(hand["opening"])-sum(hand["closing"]),hand["table_rake_cop"])
                    self.assertEqual(hand["button"], i%6)
                    if i:
                        prior = rows[i-1][arm]["closing"]
                        self.assertEqual(hand["rebuys"],[cash.ENTRY if s==0 else 0 for s in prior])
                self.assertEqual(row["control"]["hero_cards"],row["jev"]["hero_cards"])
                self.assertEqual(row["control"]["board"],row["jev"]["board"])
            second = cash.run(folder, **args)
            self.assertEqual(second, result)
            self.assertEqual(api.call_count, calls)
            self.assertEqual(raw, (folder/"cash500-manos.jsonl").read_bytes())

    def test_uncertain_retry_is_reserved_and_no_strategic_fallback(self):
        with TemporaryDirectory() as root, patch("experiments.postflop_cash500.time.sleep"), \
                patch.object(policy, "_post", side_effect=TimeoutError) as api:
            folder = Path(root)
            result = cash.run(folder, hands=1, max_usd=.006, sender=advisor.decide)
            self.assertEqual(result["status"], "usd_budget_exhausted")
            self.assertEqual(result["usage"]["unknown_usage"], 2)
            self.assertEqual(result["usage"]["committed_upper_usd"], usd(2*MAX_INPUT))
            self.assertEqual(api.call_count,2)
            self.assertFalse((folder/"cash500.json").exists())
            result = cash.run(folder, hands=1, sender=advisor.decide)
            self.assertEqual(result["status"], "provider_fallback")
            self.assertEqual(api.call_count,3)
            self.assertEqual(result["usage"]["ok"],0)
            cash.run(folder, hands=1, sender=advisor.decide)
            self.assertEqual(api.call_count,3)

    def test_caps_and_crossed_deals(self):
        with TemporaryDirectory() as folder:
            for limit in ({"max_calls":301},{"max_usd":.0301},{"max_calls":True}):
                with self.assertRaises(ValueError):
                    cash.run(folder, sender=advisor.decide, **limit)
        left = dict(hand=1, hero_cards=["As","Kh"], button=0, board=["Qs","Js","Ts"])
        right = copy.deepcopy(left)
        right["board"].append("2c")
        cash.paired([left],[right])
        right["hero_cards"].reverse()
        with self.assertRaises(ValueError):
            cash.paired([left],[right])

    def test_divergent_paths_keep_common_decks_and_independent_stacks_and_rebuys(self):
        def boundary(view, *, seed, reads):
            a = controlled(view, seed=seed, reads=reads)
            a["uniform_draw"] = .9
            a["local"] = advisor.local_control(a["plan"], uniform_draw=.9)["chosen"]
            return a
        def aggressive(body, key, timeout):
            response = post(body, key, timeout)
            answer = response["answers"]["family"]
            answer.update(choice="raise", probabilities={k:float(k == "raise") for k in answer["probabilities"]})
            return response
        with TemporaryDirectory() as tmp, patch("experiments.postflop_advice.assess", side_effect=boundary), \
                patch.object(policy, "_post", side_effect=aggressive):
            result = cash.run(tmp, hands=16, sender=advisor.decide)
            self.assertEqual(result["first_advice_change_hand"], 1)
            self.assertGreater(result["hands_with_different_hero_net"], 0)
            self.assertGreater(result["jev"]["changed"], 0)
            for arm in cash.ARMS:
                data = result[arm]
                self.assertEqual(result["paired_checks"], 16)
                self.assertEqual(sum(s["net_cop"] for s in data["seats"]), -data["table_rake_cop"])
                self.assertEqual(sum(s["total_invested_cop"]-s["ending_cop"] for s in data["seats"]),
                                 data["table_rake_cop"])
            self.assertTrue(any(s["rebuys"] for s in result["jev"]["seats"]))
