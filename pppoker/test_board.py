"""Tests for the community-card reader (synthetic, plus the real flop PNG)."""

import unittest
from pathlib import Path

from PIL import Image

from pppoker.board import board_cards, board_region


def _image():
    return Image.new("RGB", (1512, 949), (0, 0, 0))


class BoardRegionTests(unittest.TestCase):
    def test_default_is_visual_detection(self):
        self.assertIsNone(board_region(None))

    def test_profile_region_overrides(self):
        self.assertEqual(board_region({"board_region": (1, 2, 3, 4)}), (1, 2, 3, 4))


class BoardCardsTests(unittest.TestCase):
    def test_reads_rank_and_black_suit_with_profile_region(self):
        items = [{"text": "A", "x": 791, "y": 419, "w": 20, "h": 22, "conf": 1},
                 {"text": "A", "x": 820, "y": 419, "w": 20, "h": 22, "conf": 1}]
        cards = board_cards(_image(), items, table={"board_region": (680, 350, 900, 500)})
        self.assertEqual([c["rank"] for c in cards], ["A", "A"])
        self.assertTrue(all(c["suit_color"] == "black" for c in cards))

    def test_ignores_non_rank_text(self):
        items = [{"text": "Pot: 30,000", "x": 714, "y": 333, "w": 84, "h": 16, "conf": 1}]
        self.assertEqual(board_cards(_image(), items), [])

    def test_real_flop_capture_if_present(self):
        png = Path("/Users/juansebastiangonzalez/Documents/deepseek-harness/default-workspace/calibracion/flop-163541.png")
        if not png.exists():
            self.skipTest("captura de flop no disponible")
        from pppoker.scout import PPPokerScout
        with PPPokerScout() as scout:
            items = scout.ocr(str(png))["items"]
        with Image.open(png) as im:
            # The 1512x949 client lays the board lower: use the profile region.
            cards = board_cards(im.convert("RGB"), items,
                                table={"board_region": (680, 710, 900, 810)})
        self.assertGreaterEqual(len(cards), 2)
        self.assertTrue(all(c["suit_color"] in ("red", "black") for c in cards))


if __name__ == "__main__":
    unittest.main()
