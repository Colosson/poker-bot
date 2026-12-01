"""Tests for the rival profile classification used by the read policy."""

import unittest

from pppoker.profiles import classify


class ClassifyTests(unittest.TestCase):
    def test_calling_station(self):
        self.assertEqual(classify(0.7, 0.05), "calling_station")

    def test_loose_passive(self):
        self.assertEqual(classify(0.5, 0.18), "loose_passive")

    def test_erratic_aggressive(self):
        self.assertEqual(classify(0.6, 0.3), "erratic_aggressive")

    def test_tight_passive(self):
        self.assertEqual(classify(0.1, 0.02), "tight_passive")

    def test_selective_aggressive(self):
        self.assertEqual(classify(0.3, 0.35), "selective_aggressive")

    def test_unclassified(self):
        self.assertIsNone(classify(0.25, 0.1))
        self.assertIsNone(classify(None, None))


if __name__ == "__main__":
    unittest.main()
