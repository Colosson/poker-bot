"""Tests for read_pppoker: OCR items to a policy-ready view."""

import unittest

from PIL import Image

from pppoker.reader import CalibrationRequired, _merge_board, read_pppoker

ITEMS = [
    {"text": "Blinds: 0.04/0.08", "x": 963, "y": 541, "w": 100, "h": 17, "conf": 1},
    {"text": "Pot: 0.36", "x": 921, "y": 379, "w": 70, "h": 17, "conf": 1},
    {"text": "Fold", "x": 737, "y": 1024, "w": 50, "h": 22, "conf": 1},
    {"text": "Call 0.2", "x": 921, "y": 1024, "w": 81, "h": 23, "conf": 1},
    {"text": "Raise", "x": 1130, "y": 1024, "w": 59, "h": 23, "conf": 1},
    {"text": "3.6", "x": 943, "y": 968, "w": 31, "h": 17, "conf": 1},
]

IMAGE = Image.new("RGB", (1920, 1080), "black")


class MergeBoardTests(unittest.TestCase):
    def test_union_completes_flop(self):
        first = [{"rank": "5", "x": 781, "y": 419}, {"rank": "8", "x": 929, "y": 419}]
        zoomed = [{"rank": "7", "x": 868, "y": 430}]
        merged = _merge_board(first, zoomed)
        self.assertEqual([c["rank"] for c in merged], ["5", "7", "8"])

    def test_no_duplicates(self):
        first = [{"rank": "5", "x": 781, "y": 419}]
        zoomed = [{"rank": "5", "x": 783, "y": 430}]
        self.assertEqual(len(_merge_board(first, zoomed)), 1)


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
        self.assertTrue(plan["chosen"].startswith("raise_to_"))

    def test_pot_rescaled_when_implausibly_big(self):
        # "Pot: 2.4" (OCR dropped the leading "0.") -> 0.24 -> 24 chips.
        items = ITEMS + [{"text": "Pot: 2.4", "x": 900, "y": 380, "w": 60, "h": 16, "conf": 1}]
        view = read_pppoker(IMAGE, items=items, width=1920, height=1080,
                            position="CO", hero_cards=["T", "Ts"])
        self.assertEqual(view["pot"], 24)
        self.assertIn("pot_rescaled", view["assumed"])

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


if __name__ == "__main__":
    unittest.main()
