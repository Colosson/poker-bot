"""Tests for the seat-ring reader (names, stacks, dealer button)."""

import unittest

from pppoker.ring import read_ring


def _items(names, width=3024, height=1964):
    items = []
    slots = {1: (0.30, 0.65), 2: (0.30, 0.36), 3: (0.50, 0.28),
             4: (0.70, 0.36), 5: (0.70, 0.65)}
    for seat, name in names.items():
        fx, fy = slots[seat]
        items.append({"text": name, "x": fx * width, "y": fy * height,
                      "w": 90, "h": 20, "conf": 1})
        items.append({"text": "9.99", "x": fx * width, "y": fy * height + 35,
                      "w": 40, "h": 18, "conf": 1})
    return items, width, height


class RingTests(unittest.TestCase):
    def test_maps_names_and_stacks(self):
        items, width, height = _items({1: "kimdf38", 2: "sccuall", 5: "lobixito"})
        ring = read_ring(items, width, height)
        self.assertEqual(ring["seats"][1]["name"], "kimdf38")
        self.assertEqual(ring["seats"][1]["stack"], 9.99)
        self.assertEqual(ring["seats"][2]["name"], "sccuall")
        self.assertEqual(ring["seats"][5]["name"], "lobixito")

    def test_button_derives_position(self):
        items, width, height = _items({1: "kimdf38", 2: "sccuall", 5: "lobixito"})
        # The D sits at the bottom-right slot (seat 5) -> the hero is the SB.
        items.append({"text": "D", "x": 0.70 * width, "y": 0.65 * height,
                      "w": 18, "h": 18, "conf": 1})
        ring = read_ring(items, width, height)
        self.assertEqual(ring["button_seat"], 5)
        self.assertEqual(ring["position"], "SB")

    def test_ignores_names_without_stacks(self):
        items, width, height = _items({1: "kimdf38", 2: "sccuall", 5: "lobixito"})
        # A panel text without a stack must not claim a seat.
        items.append({"text": "J7o", "x": 0.50 * width, "y": 0.28 * height,
                      "w": 40, "h": 18, "conf": 1})
        ring = read_ring(items, width, height)
        self.assertNotIn(3, ring["seats"])
        self.assertIn(1, ring["seats"])

    def test_none_when_too_few_names(self):
        items, width, height = _items({1: "kimdf38"})
        self.assertIsNone(read_ring(items, width, height))


if __name__ == "__main__":
    unittest.main()
