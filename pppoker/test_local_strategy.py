"""Tests for the local strategy bridge."""

import unittest

from pppoker.local_strategy import hand_class, local_preflop


class HandClassTests(unittest.TestCase):
    def test_pair(self):
        self.assertEqual(hand_class(["T", "Ts"]), "TT")

    def test_offsuit_rank_only(self):
        self.assertEqual(hand_class(["A", "9"]), "A9o")

    def test_suited(self):
        self.assertEqual(hand_class(["As", "9s"]), "A9s")

    def test_poker_rank_order(self):
        self.assertEqual(hand_class(["A", "K"]), "AKo")

    def test_low_pair(self):
        self.assertEqual(hand_class(["2", "2"]), "22")


class LocalPreflopTests(unittest.TestCase):
    def test_pocket_tens(self):
        out = local_preflop(["T", "Ts"], depth_bb=97)
        self.assertEqual(out["hand_class"], "TT")
        self.assertIn("equity_vs_1", out)
        self.assertIn("equity_vs_3", out)

    def test_none_without_cards(self):
        self.assertIsNone(local_preflop([], depth_bb=97))

    def test_position_adds_open_frequency(self):
        out = local_preflop(["T", "Ts"], position="CO", depth_bb=97)
        self.assertIn("open_frequency", out)
        self.assertEqual(out["open_frequency"], 1.0)

    def test_offsuit_equity(self):
        out = local_preflop(["7", "8"], depth_bb=97)
        self.assertEqual(out["hand_class"], "87o")
        self.assertAlmostEqual(out["equity_vs_1"], 0.448, places=2)
        self.assertAlmostEqual(out["equity_vs_3"], 0.232, places=2)


if __name__ == "__main__":
    unittest.main()
