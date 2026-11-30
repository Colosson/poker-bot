"""Tests for the PPPoker OCR parser (synthetic fixture, no private data)."""

import unittest

from pppoker.parse import parse_table


def items(*texts, y=0):
    return [{"text": t, "x": 0, "y": y, "w": 0, "h": 0, "conf": 1} for t in texts]


class ParseTableTests(unittest.TestCase):
    def test_blinds_and_ante(self):
        result = parse_table(items("Blinds: 1,000/2,000 Ante: 1,000"))
        self.assertEqual(result["blinds"], {"small": 1000, "big": 2000, "ante": 1000})

    def test_pot(self):
        result = parse_table(items("Pot: 28,950"))
        self.assertEqual(result["pot"], 28950)

    def test_to_call_and_buttons(self):
        result = parse_table(items("F/C", "Call 19,950", "Call Any", y=900))
        self.assertEqual(result["to_call"], 19950)
        texts = {b["text"] for b in result["buttons"]}
        self.assertEqual(texts, {"F/C", "Call 19,950", "Call Any"})

    def test_seat_action_labels_are_not_buttons(self):
        # "Check"/"Fold" near the seats (y ~ 528) are opponent action labels.
        result = parse_table(items("Check", "Fold", y=528))
        self.assertEqual(result["buttons"], [])

    def test_hero_cards_with_ocr_noise(self):
        # Vision occasionally appends a stray letter to the second card.
        result = parse_table(items("5d 6hi"))
        self.assertEqual(result["hero_cards"], ["5d", "6h"])

    def test_hero_cards_ten(self):
        result = parse_table(items("Ah 10d"))
        self.assertEqual(result["hero_cards"], ["Ah", "10d"])

    def test_no_false_card_matches(self):
        result = parse_table(items("199,416", "4,000", "00:01", "pp130", "Lucky. Draw"))
        self.assertEqual(result["hero_cards"], [])


if __name__ == "__main__":
    unittest.main()
