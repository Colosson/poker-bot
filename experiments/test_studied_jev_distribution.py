"""Regression coverage for the frozen study and the paired, offline reweighting."""

import json
from pathlib import Path
import unittest
from unittest.mock import patch

from .studied_jev_bench import DEFAULT, _fingerprint, run
from .studied_jev_distribution import compare
from .studied_jev_mix_audit import audit


class ArchivedDistributionTests(unittest.TestCase):
    @unittest.skipUnless((DEFAULT / "muestra-jev.json").is_file(), "Requires the original local study")
    def test_original_fingerprint_bank_and_uniform_replay(self):
        original = json.loads((DEFAULT / "muestra-jev.json").read_text())
        self.assertEqual(_fingerprint(), original["fingerprint"])
        dry = run(DEFAULT, live=False)
        self.assertEqual(dry["fingerprint"], original["fingerprint"])
        self.assertEqual(dry["cases"], [{k: v for k, v in case.items() if k != "results"}
                                        for case in original["cases"]])
        expected = json.loads((DEFAULT / "control-misma-extraccion.json").read_text())
        self.assertEqual(audit(DEFAULT), expected)

    @unittest.skipUnless((DEFAULT / "muestra-jev.json").is_file(), "Requires the original local study")
    def test_offline_reweighting_preserves_draws_and_handles_both_orders(self):
        with patch("strategy.policy._post", side_effect=AssertionError("unexpected network")):
            report = compare(DEFAULT)
        self.assertEqual(report["provider_calls_during_audit"], 0)
        self.assertEqual(report["historical_responses_evaluated"], 24)
        self.assertEqual(len(report["rows"]), 12)
        self.assertEqual(len({r["deal_seed"] for r in report["rows"]}), 12)
        for row in report["rows"]:
            self.assertEqual([v["reversed"] for v in row["variants"]], [False, True])
            for variant in row["variants"]:
                for family, p in row["local_family_weights"].items():
                    remote = variant["jev_probabilities"]
                    expected = .75 * p + .25 * remote[family] / sum(remote.values())
                    self.assertAlmostEqual(variant["distribution_family_weights"][family], expected)
                if variant["distribution_family"] == "raise":
                    self.assertEqual(variant["distribution_action"], row["local_raise_target"])
        for order in ("primary", "reversed"):
            self.assertEqual(report["summary"][order]["changed_vs_top_choice"], 1)
            self.assertEqual(report["summary"][order]["changed_vs_local"], 0)
