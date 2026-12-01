"""Tests for the PPPoker OCR parser (synthetic fixture, no private data)."""

import unittest

from pppoker.parse import parse_table, legal_actions, raise_presets, size_presets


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
        result = parse_table(items("5d 6hi", y=822))
        self.assertEqual(result["hero_cards"], ["5d", "6h"])

    def test_hero_cards_ten(self):
        result = parse_table(items("Ah 10d", y=822))
        self.assertEqual(result["hero_cards"], ["Ah", "10d"])

    def test_hero_cards_sorted_left_to_right(self):
        left = {"text": "10s", "x": 587, "y": 822, "w": 0, "h": 0, "conf": 1}
        right = {"text": "5d", "x": 620, "y": 822, "w": 0, "h": 0, "conf": 1}
        result = parse_table([left, right])
        self.assertEqual(result["hero_cards"], ["10s", "5d"])

    def test_bonus_timer_card_is_ignored(self):
        # The top-right "5d 6h" is a bonus timer, not a hole card.
        result = parse_table(items("5d 6h", y=110))
        self.assertEqual(result["hero_cards"], [])

    def test_no_false_card_matches(self):
        result = parse_table(items("199,416", "4,000", "00:01", "pp130", "Lucky. Draw", y=822))
        self.assertEqual(result["hero_cards"], [])


class LegalActionsTests(unittest.TestCase):
    def test_flop_buttons(self):
        legal = legal_actions(items("Fold", "Check", "Bet", y=899))
        self.assertEqual(set(legal), {"fold", "check", "bet"})

    def test_call_with_amount(self):
        legal = legal_actions(items("Fold", "Call 19,950", y=899))
        self.assertIn("call", legal)
        self.assertIn("19,950", legal["call"])

    def test_ignores_seat_labels(self):
        legal = legal_actions(items("Check", "Fold", y=528))
        self.assertEqual(legal, {})

    def test_f_c_is_single_family(self):
        legal = legal_actions(items("F/C", y=899))
        self.assertEqual(set(legal), {"fold_to_check"})

    def test_call_any_is_not_a_button(self):
        # "Call Any" is a pre-selector, not a clickable action.
        self.assertEqual(legal_actions(items("Call Any", y=1021)), {})

    def test_bottom_strip_excludes_avatar_fold_at_fullscreen(self):
        # At height 1080 a "Fold" text near the avatar (y=869) is not a button;
        # real buttons live in the bottom ~12% (y >= 950).
        result = legal_actions([{"text": "Fold", "x": 928, "y": 869, "w": 40, "h": 20, "conf": 1}],
                               height=1080)
        self.assertEqual(result, {})

    def test_raise_presets(self):
        presets = raise_presets([
            {"text": "2x", "x": 532, "y": 901, "w": 24, "h": 18, "conf": 1},
            {"text": "2.5x", "x": 620, "y": 899, "w": 42, "h": 20, "conf": 1},
            {"text": "3x", "x": 723, "y": 901, "w": 24, "h": 18, "conf": 1},
            {"text": "4x", "x": 818, "y": 901, "w": 26, "h": 15, "conf": 1},
        ])
        self.assertEqual(set(presets), {"2", "2.5", "3", "4"})

    def test_size_presets_pot_fractions(self):
        presets = size_presets([
            {"text": "1/3", "x": 1401, "y": 2048, "w": 78, "h": 45, "conf": 1},
            {"text": "1/2", "x": 1613, "y": 2048, "w": 84, "h": 45, "conf": 1},
            {"text": "2/3", "x": 1836, "y": 2048, "w": 78, "h": 45, "conf": 1},
            {"text": "Pot", "x": 2054, "y": 2048, "w": 78, "h": 45, "conf": 1},
        ])
        self.assertEqual(set(presets), {"1/3", "1/2", "2/3", "pot"})


if __name__ == "__main__":
    unittest.main()
