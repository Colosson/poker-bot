"""Offline tests for one-call family advice and reproducible local mixing."""

import copy
import json
import os
import unittest
from unittest.mock import patch

from strategy import policy
from table.engine import Game
from . import studied_jev as advisor


def fixture():
    game = Game(6, 329, small_blind=50, big_blind=100, buy_in_bb=20)
    view = game.view(observer=game.actor)
    target = next(a["id"] for a in view["legal"] if a["id"].startswith("raise_to_"))
    return view, {
        "chosen": "fold", "action_weights": {"fold": .5, target: .5, "call": 0},
        "raise_target": target, "position": "UTG", "context": "unopened", "hand_class": "KTs",
        "effective_bb": 20, "equity": .45, "eligible_equity": .45, "pot_odds": .31,
    }


def answer(body, key, timeout):
    decoded = json.loads(body)
    options = decoded["questions"]["family"]["criteria"]
    assert set(options) == {"fold", "raise"}
    return {"model": policy.MODEL, "usage": {"input_tokens": 500, "output_tokens": 22},
            "answers": {"family": {"type": "choice", "choice": "raise", "confidence": .7,
                                   "probabilities": {"fold": .16, "raise": .84}}}}


class AdvisorTests(unittest.TestCase):
    def test_deterministic_or_single_family_cost_nothing(self):
        view, plan = fixture()
        with patch.object(policy, "_post") as remote:
            result = advisor.decide(view, seed=3, temperature=0, plan=plan)
            self.assertEqual(result["source"], "local_deterministic")
            self.assertFalse(result["request_attempted"])
            plan.update(chosen=plan["raise_target"], action_weights={plan["raise_target"]: 1})
            result = advisor.decide(view, seed=3, plan=plan)
            self.assertEqual(result["source"], "local_single_family")
            self.assertEqual(result["chosen"], plan["raise_target"])
            self.assertEqual(result["cost_usd"], 0)
            self.assertFalse(advisor.needs_jev(plan))
            remote.assert_not_called()

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": "offline-test"})
    def test_provider_only_selects_families_and_local_size_is_used(self):
        view, plan = fixture()
        with patch.object(policy, "_post", side_effect=answer) as api:
            normal = advisor.decide(view, seed=88, plan=plan)
            swapped = advisor.decide(view, seed=88, plan=plan, reverse_order=True)
        self.assertEqual(normal["applied_family_weights"], {"fold": .415, "raise": .585})
        self.assertEqual(normal["jev_probabilities"]["raise"], .84)
        self.assertTrue(normal["provider_used"])
        self.assertEqual(normal["raw_jev_family"], "raise")
        self.assertEqual(normal["chosen"], swapped["chosen"])
        self.assertEqual(normal["option_order"], list(reversed(swapped["option_order"])))
        self.assertAlmostEqual(normal["cost_usd"], 500*.042/1e6)
        payload = json.loads(api.call_args_list[0].args[0])
        self.assertEqual(set(payload["questions"]), {"family"})
        self.assertNotIn("temperature", payload)
        self.assertEqual(payload["state"]["proposed_total_street_bet_bb"], 2)
        with patch.object(policy, "_post", side_effect=answer):
            picks = [advisor.decide(view, seed=i, plan=plan)["chosen"] for i in range(500)]
        self.assertEqual(set(picks), {"fold", plan["raise_target"]})
        self.assertGreater(picks.count(plan["raise_target"]), 265)
        self.assertLess(picks.count(plan["raise_target"]), 360)

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": "offline-test"})
    def test_public_only_and_invalid_response_fallback_is_metered(self):
        view, plan = fixture()
        damaged = copy.deepcopy(view)
        damaged.update(future_board=["Ac"], dealer_deck=["Ks"])
        for seat in damaged["seats"]:
            if seat["seat"] != damaged["actor"]:
                seat["cards"] = ["Ah", "Ad"]
        def bad(body, key, timeout):
            response = answer(body, key, timeout)
            response["answers"]["family"]["probabilities"]["other"] = 0.0
            return response
        with patch.object(policy, "_post", side_effect=bad) as api:
            res = advisor.decide(view, plan=plan, seed=7)
            alt = advisor.decide(damaged, plan=plan, seed=7)
        self.assertEqual(api.call_args_list[0].args[0], api.call_args_list[1].args[0])
        self.assertEqual(res["fallback"], "invalid_response")
        self.assertEqual(res["input_tokens"], 500)
        self.assertEqual(res["chosen"], alt["chosen"])
        self.assertEqual(res["chosen"], advisor.local_control(plan, uniform_draw=res["uniform_draw"])["chosen"])
        with patch.object(policy, "_post", side_effect=TimeoutError):
            failed = advisor.decide(view, plan=plan, seed=7)
            self.assertEqual(failed["fallback"], "timeout")
            self.assertFalse(failed["usage_known"])

    def test_reject_malformed_support_without_posting(self):
        view, plan = fixture()
        plan["action_weights"] = {"fold": .5, "raise_to_9999999": .5}
        with patch.object(policy, "_post") as remote, self.assertRaises(ValueError):
            advisor.decide(view, seed=3, plan=plan)
        remote.assert_not_called()

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": "offline-test"})
    def test_full_distribution_and_legacy_vote_use_same_uniform_and_size(self):
        view, plan = fixture()
        with patch.object(policy, "_post", side_effect=answer) as api:
            new = advisor.decide(view, seed=1, plan=plan, uniform_draw=.4)
            old = advisor.decide(view, seed=1, plan=plan, uniform_draw=.4, mix_mode="top_choice")
            self.assertEqual(api.call_count, 2)
            self.assertEqual(api.call_args_list[0].args, api.call_args_list[1].args)
        self.assertEqual(new["mix_mode"], "distribution")
        self.assertEqual(new["chosen"], "fold")
        self.assertEqual(old["chosen"], plan["raise_target"])
        self.assertEqual(old["applied_family_weights"], {"fold": .375, "raise": .625})
        self.assertEqual(new["local_action_same_draw"], old["local_action_same_draw"])
        self.assertEqual(new["local_action_same_draw"], advisor.local_control(plan, uniform_draw=.4)["chosen"])

    def test_extreme_weights_rounding_and_impossible_probabilities(self):
        prior = {"call": .2, "fold": .8}
        probs = {"call": .30, "fold": .69}
        def combine(**kwargs):
            return advisor.apply_advice(prior, probs, "fold", uniform_draw=.296, raise_target=None, **kwargs)
        self.assertEqual(combine(model_share=0)["family"], "fold")
        full = combine(model_share=1)
        self.assertAlmostEqual(full["weights"]["call"], .30/.99)
        self.assertEqual(full["family"], "call")
        for weight in (True, -1, 1.01, float("nan")):
            with self.subTest(weight=weight), self.assertRaises(ValueError):
                combine(model_share=weight)
        for incorrect in ({"call": 1}, {"call": .4, "fold": .4}, {"call": float("nan"), "fold": 0}):
            with self.subTest(incorrect=incorrect), self.assertRaises(ValueError):
                advisor.apply_advice(prior, incorrect, "fold", uniform_draw=.1, raise_target=None)
        for draw in (-.1, True, 1, float("inf")):
            with self.subTest(draw=draw), self.assertRaises(ValueError):
                advisor.apply_advice(prior, probs, "fold", uniform_draw=draw, raise_target=None)

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": "offline-test"})
    def test_zero_cost_control_and_only_public_observations(self):
        view, plan = fixture()
        view["opponent_reads"] = {1: {"style": "unknown"}}
        rival = {"seat": 1, "style": "unknown", "hands": 8, "group": "unknown", "vpip": .5}
        plan["observed_rivals"] = [{**rival, "generator_identity": "not-public", "cards": ["Ac", "Ad"]}]
        with patch("cash_strategy.read_policy.decide_with_reads", return_value=plan) as planner, \
                patch.object(policy, "_post", side_effect=answer) as api:
            result = advisor.decide(view, seed=1, uniform_draw=.7, model_share=0)
            self.assertFalse(advisor.needs_jev(plan, model_share=0))
            self.assertEqual(result["chosen"], plan["raise_target"])
            self.assertEqual(result["cost_usd"], 0)
            api.assert_not_called()
            advisor.decide(view, seed=1)
        self.assertEqual(planner.call_count, 2)
        self.assertEqual(json.loads(api.call_args.args[0])["state"]["observed_rivals"], [rival])
        self.assertNotIn(b"not-public", api.call_args.args[0])
