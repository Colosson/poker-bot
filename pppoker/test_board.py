"""Tests for the community-card reader (visual card detection)."""

import unittest

from PIL import Image

from pppoker.board import board_cards


def _image():
    return Image.new("RGB", (1512, 949), (0, 0, 0))


class BoardCardsTests(unittest.TestCase):
    def test_ignores_non_rank_text(self):
        items = [{"text": "Pot: 30,000", "x": 714, "y": 333, "w": 84, "h": 16, "conf": 1}]
        self.assertEqual(board_cards(_image(), items), [])

    def test_black_image_has_no_cards(self):
        items = [{"text": "A", "x": 791, "y": 419, "w": 20, "h": 22, "conf": 1},
                 {"text": "A", "x": 820, "y": 419, "w": 20, "h": 22, "conf": 1}]
        # The visual detector needs white cards; the rank items alone are not cards.
        self.assertEqual(board_cards(_image(), items), [])


if __name__ == "__main__":
    unittest.main()
