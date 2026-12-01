"""Tests for the advisor overlay wrapper and its advice formatting."""

import shutil
import sys
import unittest

from pppoker.overlay import Overlay, make_advice_callback


class FakeOverlay:
    def __init__(self):
        self.shows = []
        self.hides = 0

    def show(self, text, subtitle=""):
        self.shows.append((text, subtitle))

    def hide(self):
        self.hides += 1


class AdviceCallbackTests(unittest.TestCase):
    def test_hides_when_not_hero_turn(self):
        fake = FakeOverlay()
        cb = make_advice_callback(fake)
        cb({"acted": False, "reason": "not_hero_turn"})
        self.assertEqual(fake.shows, [])
        self.assertEqual(fake.hides, 1)

    def test_formats_recommendation(self):
        fake = FakeOverlay()
        cb = make_advice_callback(fake)
        cb({"acted": False, "reason": "advisory", "label": "Subir a 250",
            "plan": {"equity": 0.61, "pot_odds": 0.23, "context": "postflop"}})
        self.assertEqual(fake.shows[0][0], "Subir a 250")
        self.assertIn("equity 0.61", fake.shows[0][1])

    def test_omits_missing_plan_fields(self):
        fake = FakeOverlay()
        cb = make_advice_callback(fake)
        cb({"acted": False, "reason": "advisory", "label": "Igualar", "plan": {}})
        self.assertEqual(fake.shows, [("Igualar", "")])


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("xcrun"),
                     "Requiere macOS con las herramientas de Xcode")
class OverlayProcessTests(unittest.TestCase):
    def test_spawns_and_closes(self):
        overlay = Overlay()
        overlay.show("Pasar")
        overlay.close()
        self.assertIsNotNone(overlay.process.poll())


if __name__ == "__main__":
    unittest.main()
