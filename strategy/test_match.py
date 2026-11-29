"""No paid calls. Exercise the whole match with both policies on duplicate deals."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from . import match, policy


class MatchTests(unittest.TestCase):
    def test_offline_all_occupancies(self):
        with patch.object(policy, "_post") as http:
            result = match.run_match(seeds=2, seed=8, trials=4)
            http.assert_not_called()
        self.assertEqual(result["holdout_seed_start"], 1_000_008)
        self.assertEqual(set(result["occupancies"]), set(range(2, 7)))
        for seats, record in result["occupancies"].items():
            self.assertEqual(record["completed_hands_per_policy"], seats * 2)
            self.assertEqual(record["status"], "baseline_only")
            self.assertIsNone(record["paired_delta_bb100"])
            self.assertIsNone(record["recommendation"])

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-only"})
    def test_equivalent_policies_get_zero_paired_delta(self):
        def equivalent(view, requested="rules", **kwargs):
            result = policy.decide(view, "rules", **kwargs)
            if requested == "jev":
                result.update(input_tokens=123, output_tokens=4, cost_usd=123*.042/1e6)
            return result
        with patch.object(match, "decide", side_effect=equivalent):
            report = match.run_match(seeds=8, seats=3, live_jev=True, max_calls=1000, trials=4)
        record = report["occupancies"][3]
        self.assertEqual(record["status"], "complete")
        self.assertEqual(record["rules_bb100"], record["jev_bb100"])
        self.assertEqual(record["paired_95pct_ci_bb100"], [0, 0])
        self.assertEqual(record["completed_hands_per_policy"], 24)
        self.assertEqual(record["inputs"], 123 * report["calls_attempted"])
        self.assertIsNone(record["recommendation"])

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-only"})
    def test_budget_and_timeout_reject_partial_scores(self):
        with patch.object(match, "decide", side_effect=lambda view, *args, **kwargs:
                          policy.decide(view, **kwargs)):
            capped = match.run_match(seeds=2, seats=2, live_jev=True, max_calls=1, trials=4)
        self.assertEqual(capped["calls_attempted"], 1)
        self.assertEqual(capped["occupancies"][2]["status"], "call_budget_exhausted")
        self.assertIsNone(capped["occupancies"][2]["paired_delta_bb100"])
        self.assertIsNone(capped["occupancies"][2]["rules_bb100"])
        with patch.object(policy, "_post", side_effect=TimeoutError):
            failed = match.run_match(seeds=3, live_jev=True, trials=4, max_calls=1000)
        self.assertEqual(failed["calls_attempted"], 1)
        self.assertEqual(failed["occupancies"][2]["fallbacks"], {"timeout": 1})
        self.assertEqual(failed["occupancies"][2]["unknown_usage"], 1)
        self.assertIsNone(failed["occupancies"][2]["recommendation"])
        self.assertEqual(failed["occupancies"][3]["jev_calls"], 0)

    def test_aggregation_treats_deals_as_blocks(self):
        self.assertIsNone(match.bootstrap95([12.5]))
        self.assertEqual(match.bootstrap95([-3.25] * 10), [-3.25, -3.25])

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-only"})
    def test_checkpoint_resume_and_spend_reservation(self):
        from .match_checkpoint import MAX_INPUT, usd
        calls = []
        def equivalent(view, requested="rules", **kwargs):
            result = policy.decide(view, **kwargs)
            if requested == "jev":
                calls.append((view["hero"], view["seq"]))
                result.update(input_tokens=300, output_tokens=8, cost_usd=usd(300))
            return result
        with tempfile.TemporaryDirectory() as tmp, patch.object(match, "decide", side_effect=equivalent):
            kwargs = dict(seeds=1, seats=2, live_jev=True, max_calls=100,
                          profile="study", trials=4, checkpoint=Path(tmp)/"resume.db")
            limited = match.run_match(**kwargs, max_usd=usd(MAX_INPUT+1))
            self.assertEqual(limited["occupancies"][2]["status"], "usd_budget_exhausted")
            self.assertEqual(limited["calls_attempted"], 1)
            result = match.run_match(**kwargs, max_usd=.1)
            self.assertEqual(result["occupancies"][2]["status"], "complete")
            self.assertEqual(result["calls_attempted"], len(calls))
            self.assertEqual(len(calls), len(set(calls)))
            self.assertAlmostEqual(result["committed_upper_usd"], usd(300 * len(calls)))
            self.assertEqual(result, match.run_match(**kwargs, max_usd=.1))
            self.assertGreaterEqual(result["occupancies"][2]["rules_table_rake_bb100"], 0)
            self.assertEqual(result["occupancies"][2]["deal_results"][0]["delta_bb100"], 0)
            with self.assertRaisesRegex(ValueError, "configuration changed"):
                match.run_match(**dict(kwargs, trials=5))

    @patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-only"})
    def test_unknown_billing_retains_reservation_even_if_resume_succeeds(self):
        from .match_checkpoint import MAX_INPUT, usd
        with tempfile.TemporaryDirectory() as tmp:
            kwargs = dict(seeds=1, seats=2, live_jev=True, max_calls=100, max_usd=.05,
                          trials=4, checkpoint=Path(tmp)/"issue.db")
            with patch.object(policy, "_post", side_effect=TimeoutError):
                paused = match.run_match(**kwargs)
                self.assertEqual(paused["calls_attempted"], 1)
                self.assertEqual(paused["committed_upper_usd"], usd(MAX_INPUT))
                self.assertEqual(paused, match.run_match(**kwargs))
            with patch.object(match, "decide", side_effect=lambda view, *args, **kw: policy.decide(view, **kw)):
                resumed = match.run_match(**kwargs, retry_transient=True)
            self.assertEqual(resumed["occupancies"][2]["status"], "complete")
            self.assertEqual(resumed["occupancies"][2]["unknown_usage"], 1)
            self.assertEqual(resumed["committed_upper_usd"], usd(MAX_INPUT))

    def test_estimate_uses_disjoint_deals_and_no_remote_calls(self):
        from .estimate_match import estimate
        with patch.object(policy, "_post") as remote:
            estimate_report = estimate(calibration_seeds=2, trials=4, seats=3)
            remote.assert_not_called()
        self.assertLess(estimate_report["calibration_start"] + 2, match.HOLDOUT_START)
        self.assertEqual(estimate_report["combined"][20]["hands_per_policy"], 60)
        self.assertGreater(estimate_report["combined"][1000]["estimated_usd"], 0)


if __name__ == "__main__":
    unittest.main()
