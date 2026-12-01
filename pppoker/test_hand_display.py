"""Tests for the hand-strength display used by the status panel."""

import unittest

from pppoker.hand_display import draw_notes, hand_summary, made_hand


class MadeHandTests(unittest.TestCase):
    def test_two_pair(self):
        self.assertEqual(made_hand(["Js", "7c"], ["Ks", "7s", "8s", "8c"]),
                         "Dos pares: 8s y 7s")

    def test_trips(self):
        self.assertEqual(made_hand(["Ts", "Th"], ["Tc", "3c", "9s"]), "Trío de Ts")

    def test_pair(self):
        self.assertEqual(made_hand(["Ah", "8d"], ["Kc", "8h", "2s"]), "Pareja de 8s")

    def test_straight(self):
        self.assertEqual(made_hand(["4s", "5h"], ["6c", "7d", "8s"]), "Escalera al 8")

    def test_flush(self):
        self.assertEqual(made_hand(["Ah", "Kh"], ["Qh", "7h", "2h"]), "Color")

    def test_high_card(self):
        self.assertEqual(made_hand(["As", "Kd"], ["8c", "3h", "2s"]), "Carta alta A")


class DrawNotesTests(unittest.TestCase):
    def test_flush_draw(self):
        self.assertIn("proyecto de color ♥ (9 outs)",
                      draw_notes(["Ah", "Kh"], ["Qh", "7h", "2c"]))

    def test_open_ended(self):
        notes = draw_notes(["5s", "6h"], ["7c", "8d", "2s"])
        self.assertTrue(any(n.startswith("escalera abierta") for n in notes))

    def test_gutshot(self):
        notes = draw_notes(["5s", "6h"], ["7c", "9d", "2s"])
        self.assertTrue(any(n.startswith("escalera interna") for n in notes))

    def test_summary_joins(self):
        summary = hand_summary(["Ah", "Kh"], ["Qh", "7h", "2c"])
        self.assertIn("Carta alta A", summary)
        self.assertIn("proyecto de color", summary)


if __name__ == "__main__":
    unittest.main()
