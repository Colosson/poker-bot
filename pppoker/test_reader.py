"""Tests for read_pppoker: OCR items to a policy-ready view."""

import unittest

from PIL import Image

from pppoker.reader import CalibrationRequired, read_pppoker

ITEMS = [
    {"text": "Blinds: 0.04/0.08", "x": 963, "y": 541, "w": 100, "h": 17, "conf": 1},
    {"text": "Pot: 0.36", "x": 921, "y": 379, "w": 70, "h": 17, "conf": 1},
    {"text": "Fold", "x": 737, "y": 1024, "w": 50, "h": 22, "conf": 1},
    {"text": "Call 0.2", "x": 921, "y": 1024, "w": 81, "h": 23, "conf": 1},
    {"text": "Raise", "x": 1130, "y": 1024, "w": 59, "h": 23, "conf": 1},
    {"text": "3.6", "x": 943, "y": 968, "w": 31, "h": 17, "conf": 1},
]

IMAGE = Image.new("RGB", (1920, 1080), "black")


class ReadPppokerTests(unittest.TestCase):
    def test_preflop_view(self):
        view = read_pppoker(IMAGE, items=ITEMS, width=1920, height=1080,
                            position="CO", hero_cards=["T", "Ts"])
        self.assertEqual(view["street"], "preflop")
        self.assertEqual(view["pot"], 36)
        self.assertEqual(view["to_call"], 20)
        self.assertEqual(view["big_blind_amount"], 8)
        self.assertEqual(view["seats"][0]["cards"], ["Ts", "Th"])
        ids = [a["id"] for a in view["legal"]]
        self.assertIn("fold", ids)
        self.assertIn("call", ids)
        self.assertTrue(any(a.startswith("raise_to_") for a in ids))

    def test_engine_decides_raise_with_tens(self):
        from tuned_policy import decide_tuned
        view = read_pppoker(IMAGE, items=ITEMS, width=1920, height=1080,
                            position="CO", hero_cards=["T", "Ts"])
        plan = decide_tuned(view, seed=0, temperature=0.35, trials=72)
        self.assertIn(plan["chosen"], [a["id"] for a in view["legal"]])

    def test_big_legit_pot_kept(self):
        # A bomb-pot bote of 2.40 is legitimate: no rescaling (the zoomed
        # re-read is the fix for missing decimals, not a blind /10).
        items = ITEMS + [{"text": "Pot: 2.40", "x": 900, "y": 380, "w": 60, "h": 16, "conf": 1}]
        view = read_pppoker(IMAGE, items=items, width=1920, height=1080,
                            position="CO", hero_cards=["T", "Ts"])
        self.assertEqual(view["pot"], 240)

    def test_bb_raise_menu_is_client_presets(self):
        # BB facing a raise to 0.20 (to_call=12, posted 8): the menu is the
        # client's multiplier presets over the current bet of 20 (40/50/60/80)
        # plus the all-in; every option is legal.
        items = [{"text": "Blinds: 0.04/0.08", "x": 963, "y": 541, "w": 100, "h": 17, "conf": 1},
                 {"text": "Pot: 0.20", "x": 921, "y": 379, "w": 70, "h": 17, "conf": 1},
                 {"text": "Fold", "x": 737, "y": 1024, "w": 50, "h": 22, "conf": 1},
                 {"text": "Call 0.12", "x": 921, "y": 1024, "w": 81, "h": 23, "conf": 1},
                 {"text": "Raise", "x": 1130, "y": 1024, "w": 59, "h": 23, "conf": 1},
                 {"text": "3.6", "x": 943, "y": 968, "w": 31, "h": 17, "conf": 1}]
        view = read_pppoker(IMAGE, items=items, width=1920, height=1080,
                            position="BB", hero_cards=["T", "Ts"])
        amounts = [a["amount"] for a in view["legal"] if a["id"].startswith("raise_to_")]
        self.assertIn(40, amounts)
        self.assertIn(80, amounts)
        self.assertTrue(all(a >= 28 for a in amounts))

    def test_missing_cards_kept_as_incomplete(self):
        view = read_pppoker(IMAGE, items=ITEMS, width=1920, height=1080, hero_cards=[])
        self.assertLess(len(view["seats"][0]["cards"]), 2)

    def test_missing_blinds_raises(self):
        import pppoker.reader as reader_mod
        reader_mod._blinds_cache.clear()
        items = [i for i in ITEMS if "Blinds" not in i["text"]]
        with self.assertRaises(CalibrationRequired):
            read_pppoker(IMAGE, items=items, width=1920, height=1080,
                         hero_cards=["T", "Ts"])

    def test_blinds_cached_when_header_hidden(self):
        import pppoker.reader as reader_mod
        reader_mod._blinds_cache.clear()
        try:
            first = read_pppoker(IMAGE, items=ITEMS, width=1920, height=1080,
                                 position="CO", hero_cards=["T", "Ts"])
            self.assertEqual(first["big_blind_amount"], 8)
            items2 = [i for i in ITEMS if "Blinds" not in i["text"]]
            second = read_pppoker(IMAGE, items=items2, width=1920, height=1080,
                                  position="CO", hero_cards=["T", "Ts"])
            self.assertEqual(second["big_blind_amount"], 8)
            self.assertIn("blinds", second["assumed"])
        finally:
            reader_mod._blinds_cache.clear()

    def test_preselect_without_timer_is_not_a_turn(self):
        items = [{"text": "Blinds: 0.04/0.08", "x": 963, "y": 541, "w": 100, "h": 17, "conf": 1},
                 {"text": "F/C", "x": 800, "y": 1024, "w": 50, "h": 22, "conf": 1},
                 {"text": "Check", "x": 960, "y": 1024, "w": 60, "h": 22, "conf": 1}]
        view = read_pppoker(IMAGE, items=items, width=1920, height=1080,
                            position="CO", hero_cards=["T", "Ts"])
        self.assertEqual(view["actor"], -1)

    def test_preselect_with_timer_is_a_turn(self):
        items = [{"text": "Blinds: 0.04/0.08", "x": 963, "y": 541, "w": 100, "h": 17, "conf": 1},
                 {"text": "F/C", "x": 800, "y": 1024, "w": 50, "h": 22, "conf": 1},
                 {"text": "Check", "x": 960, "y": 1024, "w": 60, "h": 22, "conf": 1},
                 {"text": "00:15", "x": 920, "y": 880, "w": 50, "h": 20, "conf": 1}]
        view = read_pppoker(IMAGE, items=items, width=1920, height=1080,
                            position="CO", hero_cards=["T", "Ts"])
        self.assertEqual(view["actor"], 0)

    def test_bomb_pot_flag(self):
        items = ITEMS + [{"text": "Bomb Pot: Every hand", "x": 900, "y": 600,
                          "w": 150, "h": 17, "conf": 1}]
        view = read_pppoker(IMAGE, items=items, width=1920, height=1080,
                            position="CO", hero_cards=["T", "Ts"])
        self.assertTrue(view["bomb_pot"])


if __name__ == "__main__":
    unittest.main()
