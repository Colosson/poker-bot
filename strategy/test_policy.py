"""Offline checks for visibility, multiway equity, Jev's wire format and paired replay."""

import copy
import json
import os
import unittest
from unittest.mock import patch

from table.engine import Game
from . import benchmark, policy


def turn(n=3):
    game = Game(n, 42)
    return game.view(observer=game.view()["actor"])


class PolicyTests(unittest.TestCase):
    def test_legal_for_every_table_size(self):
        for n in range(2, 7):
            game = Game(n, 91)
            while not game.done:
                view = game.view(observer=game.actor)
                result = policy.decide(view, trials=8)
                self.assertIn(result["chosen"], {a["id"] for a in view["legal"]})
                self.assertEqual(result["cost_usd"], 0)
                game.act(result["chosen"])

    def test_split_between_all_live_players(self):
        board = ("Ts", "Js", "Qs", "Ks", "As")
        self.assertAlmostEqual(policy._sample_equity(("4c", "9d"), board, 4, 13), 1 / 5)
        self.assertAlmostEqual(policy._sample_equity(("4c", "9d"), board, 1, 13), 1 / 2)

    def test_short_call_eligible_pot(self):
        game = Game(3, 12, stacks=[4, 200, 200])
        game.act("call")
        game.act("raise_to_20")
        game.act("call")
        result = policy.decide(game.view(observer=game.actor), trials=8)
        self.assertAlmostEqual(result["pot_odds"], 2 / 12, places=5)

    def test_ignores_private_and_future_fields(self):
        view = turn()
        contaminated = copy.deepcopy(view)
        contaminated.update(deck=["As"], winner=4, future_board=["Ts"])
        for seat in contaminated["seats"]:
            if seat["seat"] != view["actor"]:
                seat["cards"] = ["Kh", "Kc"]
        for mode in ("compact", "expanded"):
            def body(v):
                return policy._request_body(policy._facts(v, 8), v["legal"], mode)
            self.assertEqual(body(view), body(contaminated))
        with self.assertRaises(ValueError):
            policy.decide(dict(view, hero=(view["actor"] + 1) % 3))

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-only"})
    def test_real_wire_shape_and_failure_metering(self):
        def respond(body, key, timeout):
            request = json.loads(body)
            self.assertEqual(request["model"], policy.MODEL)
            q = request["questions"]["action"]
            self.assertEqual(q["type"], "choice")
            self.assertIn("fold", q["criteria"])
            self.assertEqual(set(request["state"]["seat_columns"]),
                             {"seat", "stack", "bet", "status", "committed"})
            self.assertEqual(key, "test-only")
            return {
                "model": policy.MODEL, "usage": {"input_tokens": 500, "output_tokens": 15},
                "answers": {"action": {"type": "choice", "choice": "fold", "confidence": .6,
                                       "probabilities": {"fold": .7}}},
            }
        view = turn()
        with patch.object(policy, "_post", side_effect=respond):
            result = policy.decide(view, "jev", trials=8)
            self.assertEqual(result["chosen"], "fold")
            self.assertIsNone(result["fallback"])
            self.assertEqual(result["output_tokens"], 15)
            self.assertAlmostEqual(result["cost_usd"], .000021)
            low = policy.decide(view, "jev", trials=8, min_confidence=.7)
            self.assertEqual(low["fallback"], "low_confidence")
            self.assertEqual(low["input_tokens"], 500)
        bad = respond(policy._encode(policy._request_body(policy._facts(view, 8),
                      view["legal"], "compact")), "test-only", 4)
        bad["answers"]["action"]["choice"] = "illegal"
        with patch.object(policy, "_post", return_value=bad):
            result = policy.decide(view, "jev", trials=8)
            self.assertEqual(result["fallback"], "invalid_response")
            self.assertEqual(result["input_tokens"], 500)
            self.assertEqual(result["chosen"], policy.decide(view, trials=8)["chosen"])
        with patch.object(policy, "_post", side_effect=TimeoutError):
            result = policy.decide(view, "jev", trials=8)
            self.assertEqual(result["fallback"], "timeout")
            self.assertFalse(result["usage_known"])

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": ""})
    def test_missing_key_and_no_paid_bench_by_default(self):
        with patch.object(policy, "_post") as http:
            self.assertEqual(policy.decide(turn(), "jev", trials=8)["fallback"], "missing_key")
            first = benchmark.run(hands=3, seed=91, trials=8)
            second = benchmark.run(hands=3, seed=91, trials=8)
            http.assert_not_called()
        self.assertEqual(first["samples"], second["samples"])
        self.assertTrue(first["samples"])
        self.assertEqual(first["policies"]["compact"]["decisions"], 0)
        self.assertLess(first["request_bytes_by_format"]["compact"],
                        first["request_bytes_by_format"]["expanded"])
        with self.assertRaisesRegex(ValueError, "TYPESAFE_API_KEY"):
            benchmark.run(live_jev=True)

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-only"})
    def test_paired_formats_share_choices_and_count_usage(self):
        def respond(body, key, timeout):
            allowed = json.loads(body)["questions"]["action"]["criteria"]
            return {"model": policy.MODEL, "usage": {"input_tokens": 200, "output_tokens": 9},
                    "answers": {"action": {"type": "choice", "choice": next(iter(allowed)),
                                           "confidence": .8}}}
        with patch.object(policy, "_post", side_effect=respond) as http:
            report = benchmark.run(hands=3, seed=42, live_jev=True, trials=8)
            self.assertEqual(http.call_count, 2 * report["paired_spots"])
            with self.assertRaisesRegex(ValueError, "max-calls"):
                benchmark.run(hands=4, live_jev=True, max_calls=4)
        self.assertEqual(report["policies"]["compact"]["known_input_tokens"],
                         report["paired_spots"] * 200)
        for sample in report["samples"]:
            self.assertEqual(sample["chosen"]["compact"], sample["chosen"]["expanded"])


if __name__ == "__main__":
    unittest.main()
