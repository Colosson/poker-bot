"""Tests for the coach's leash (knob registry) and the validator's verdict rule."""

import unittest

from cash_strategy.knobs import KNOB_RANGES, clear_overrides, knobs, override, validate_proposal
from experiments.validate_knob import verdict


class KnobRegistryTests(unittest.TestCase):
    def test_valid_proposal(self):
        ok, error = validate_proposal(
            {"seccion": "deep_patches", "perilla": "reads_max_depth_bb", "valor": 100})
        self.assertTrue(ok, error)

    def test_unknown_knob_rejected(self):
        ok, error = validate_proposal(
            {"seccion": "deep_patches", "perilla": "no_existe", "valor": 5})
        self.assertFalse(ok)
        self.assertIn("desconocida", error)

    def test_out_of_range_rejected(self):
        ok, error = validate_proposal(
            {"seccion": "sampling", "perilla": "temperature", "valor": 9})
        self.assertFalse(ok)
        self.assertIn("fuera de rango", error)

    def test_override_changes_knob(self):
        clear_overrides()
        try:
            self.assertEqual(knobs()["deep_patches"]["reads_max_depth_bb"], 60)
            override("deep_patches", "reads_max_depth_bb", 123)
            self.assertEqual(knobs()["deep_patches"]["reads_max_depth_bb"], 123)
        finally:
            clear_overrides()
        self.assertEqual(knobs()["deep_patches"]["reads_max_depth_bb"], 60)

    def test_ranges_cover_all_defaults(self):
        current = knobs()
        for (section, name), (low, high) in KNOB_RANGES.items():
            value = current[section].get(name)
            self.assertIsNotNone(value, f"{section}.{name} sin valor")
            self.assertTrue(low <= value <= high,
                            f"{section}.{name}={value} fuera de {low}-{high}")


class ApplyKnobTests(unittest.TestCase):
    def test_apply_persists_and_logs_history(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from cash_strategy.knobs import apply, change_history
        with tempfile.TemporaryDirectory() as tmp:
            history_file = Path(tmp) / "history.json"
            with mock.patch("cash_strategy.knobs.HISTORY", history_file):
                before = knobs()["sampling"]["trials"]
                target = before + 10
                apply("sampling", "trials", target, source="test")
                try:
                    self.assertEqual(knobs()["sampling"]["trials"], target)
                    last = change_history()[-1]
                    self.assertEqual(last["name"], "trials")
                    self.assertEqual(last["from"], before)
                    self.assertEqual(last["to"], target)
                    self.assertEqual(last["source"], "test")
                finally:
                    apply("sampling", "trials", before, source="test-rollback")

    def test_apply_rejects_invalid(self):
        from cash_strategy.knobs import apply
        with self.assertRaises(ValueError):
            apply("sampling", "trials", 99999)


class VerdictTests(unittest.TestCase):
    def test_positive_evidence_approved(self):
        values = [0.5 + (i % 7) * 0.05 for i in range(200)]
        self.assertEqual(verdict(values)[0], "aprobada")

    def test_negative_evidence_rejected(self):
        values = [-0.5 - (i % 7) * 0.05 for i in range(200)]
        self.assertEqual(verdict(values)[0], "rechazada")

    def test_noise_is_inconclusive(self):
        values = [0.0] * 200
        self.assertEqual(verdict(values)[0], "inconclusa")


if __name__ == "__main__":
    unittest.main()
