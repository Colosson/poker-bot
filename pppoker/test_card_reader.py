"""Tests for the hero card reader (normalization + parsing)."""

import unittest

from PIL import Image

from pppoker.card_reader import _normalize, hand_summary, read_hero_cards


class NormalizeTests(unittest.TestCase):
    def test_ten_and_misreads(self):
        self.assertEqual(_normalize("10"), "T")
        self.assertEqual(_normalize("20s"), "Ts")   # "1" in "10" read as "2"
        self.assertEqual(_normalize("10d"), "Td")
        self.assertEqual(_normalize("20h"), "Th")
        self.assertEqual(_normalize("Os"), "Qs")    # Queen read as letter O

    def test_ten_with_letter_o_digit(self):
        self.assertEqual(_normalize("1Os"), "Ts")   # "10s" read as "1Os"
        self.assertEqual(_normalize("lOh"), "Th")   # "10h" read as "lOh"
        self.assertEqual(_normalize("Qs"), "Qs")    # a real queen stays a queen


class FakeScout:
    def __init__(self, items):
        self.items = items

    def ocr(self, path):
        return {"items": self.items}


class HandSummaryTests(unittest.TestCase):
    def test_poker_rank_order(self):
        self.assertEqual(hand_summary(["A", "K"]), "AK")
        self.assertEqual(hand_summary(["K", "Q"]), "KQ")
        self.assertEqual(hand_summary(["T", "A"]), "AT")
        self.assertEqual(hand_summary(["T", "Ts"]), "pocket Ts")


class ReadHeroCardsTests(unittest.TestCase):
    def test_reads_pocket_tens(self):
        scout = FakeScout([
            {"text": "10", "x": 0, "y": 0, "w": 0, "h": 0, "conf": 1},
            {"text": "20s", "x": 0, "y": 0, "w": 0, "h": 0, "conf": 1},
        ])
        image = Image.new("RGB", (1920, 1080), "black")
        self.assertEqual(read_hero_cards(image, scout), ["T", "Ts"])

    def test_empty_when_no_cards(self):
        scout = FakeScout([{"text": "juangonzo", "x": 0, "y": 0, "w": 0, "h": 0, "conf": 1}])
        image = Image.new("RGB", (1920, 1080), "black")
        self.assertEqual(read_hero_cards(image, scout), [])


if __name__ == "__main__":
    unittest.main()
