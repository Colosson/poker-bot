"""Exercise the cash session's monetary guard without credentials or network."""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from experiments.cash_jev import CashJev, MatchPaused, estimate_cash_jev
from strategy import policy
from strategy.match_checkpoint import MAX_INPUT, usd
from table.engine import Game


def hero_view():
    game = Game(6, 46, stacks=[100000] * 6, small_blind=5000, big_blind=10000)
    while game.actor != 0:
        game.act("call" if "call" in [a["id"] for a in game.view()["legal"]] else "check")
    return game.view()


def simulated_reply(body, key, timeout):
    request = json.loads(body)
    choices = request["questions"]["action"]["criteria"]
    assert request["model"] == policy.MODEL
    assert request["state"]["bb"] == 10000
    assert "seat_columns" in request["state"]
    return {"model": policy.MODEL, "usage": {"input_tokens": 876, "output_tokens": 23},
            "answers": {"action": {"type": "choice", "choice": "call", "confidence": .81,
                                   "probabilities": {k: float(k == "call") for k in choices}}}}


class CashJevTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "session.db"
        self.config = {"seed": 46, "format": "cash-short", "stack": 100000}
        self.view = hero_view()

    def open(self, **limits):
        return CashJev(self.path, self.config, **{"max_usd": .10, **limits})

    def test_receipt_survives_restart_and_key_removal(self):
        with patch.dict(os.environ, {"TYPESAFE_API_KEY": "offline-test"}):
            with patch.object(policy, "_post", side_effect=simulated_reply) as network:
                with self.open() as provider:
                    first = provider.decide(self.view, hand_no=1)
                    self.assertFalse(first.pop("cached"))
                    self.assertEqual(first["confidence"], .81)
                    self.assertEqual(first["input_tokens"], 876)
                    self.assertEqual(provider.summary()["known_cost_usd"], usd(876))
                self.assertEqual(network.call_count, 1)
        with patch.dict(os.environ, {"TYPESAFE_API_KEY": ""}), patch.object(policy, "_post") as network:
            with self.open() as provider:
                cached = provider.decide(self.view, hand_no=1)
                self.assertTrue(cached.pop("cached"))
                self.assertEqual(cached, first)
                self.assertEqual(provider.summary()["calls_attempted"], 1)
                with self.assertRaisesRegex(MatchPaused, "missing_key"):
                    provider.decide(self.view, 2)
            network.assert_not_called()

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": "offline-test"})
    def test_usd_and_calls_caps_precede_request(self):
        with patch.object(policy, "_post", side_effect=simulated_reply) as network:
            with self.open(max_usd=usd(MAX_INPUT-1)) as provider:
                with self.assertRaisesRegex(MatchPaused, "usd_budget"):
                    provider.decide(self.view, 1)
                self.assertEqual(provider.summary()["calls_attempted"], 0)
            network.assert_not_called()
            with self.open(max_usd=usd(MAX_INPUT+2)) as provider:
                provider.decide(self.view, 1)
                with self.assertRaisesRegex(MatchPaused, "usd_budget"):
                    provider.decide(self.view, 2)
            with self.open(max_calls=1) as provider:
                with self.assertRaisesRegex(MatchPaused, "call_budget"):
                    provider.decide(self.view, 2)
                self.assertTrue(provider.decide(self.view, 1)["cached"])
            self.assertEqual(network.call_count, 1)

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": "offline-test"})
    def test_unknown_cost_carries_forward_and_no_strategy_fallback(self):
        with patch.object(policy, "_post", side_effect=TimeoutError):
            with self.open() as provider:
                with self.assertRaisesRegex(MatchPaused, "provider_fallback"):
                    provider.decide(self.view, 17)
                self.assertEqual(provider.summary()["committed_upper_usd"], usd(MAX_INPUT))
        with patch.object(policy, "_post", side_effect=simulated_reply) as network:
            with self.open() as provider:
                with self.assertRaises(MatchPaused):
                    provider.decide(self.view, 17)
                self.assertEqual(provider.summary()["calls_attempted"], 1)
            network.assert_not_called()
            with self.open(retry_transient=True) as provider:
                provider.decide(self.view, 17)
                summary = provider.summary()
                self.assertEqual(summary["unknown_usage"], 1)
                self.assertEqual(summary["failed_attempts"], {"timeout": 1})
                self.assertEqual(summary["known_cost_usd"], usd(876))
                self.assertEqual(summary["committed_upper_usd"], usd(876 + MAX_INPUT))
                self.assertEqual(summary["successful_decisions"], 1)
                self.assertEqual(summary["calls_attempted"], 2)

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": "offline-test"})
    def test_reject_changed_configuration_and_detect_replay_divergence(self):
        with patch.object(policy, "_post", side_effect=simulated_reply) as network, self.open() as provider:
            provider.decide(self.view, 1)
            changed = copy.deepcopy(self.view)
            changed["pot"] += 100
            with self.assertRaisesRegex(ValueError, "different visible information"):
                provider.decide(changed, 1)
            with self.assertRaises(ValueError):
                provider.decide(self.view, 0)
            with self.assertRaises(ValueError):
                provider.decide(self.view, 501)
            self.assertEqual(network.call_count, 1)
        with self.assertRaisesRegex(ValueError, "configuration changed"):
            CashJev(self.path, {"seed": 47}, max_usd=.1)

    def test_estimate_matches_measured_six_seat_pilot(self):
        measurement = estimate_cash_jev(120)
        self.assertEqual(measurement["estimated_calls"], 282)
        self.assertEqual(measurement["estimated_input_tokens"], 267176)
        forecast = estimate_cash_jev()
        self.assertEqual(forecast["estimated_calls"], 1175)
        self.assertAlmostEqual(forecast["estimated_usd"], .046756, places=6)
