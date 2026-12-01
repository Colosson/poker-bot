"""Tests for the advisor overlay wrapper and its advice formatting."""

import shutil
import sys
import unittest

from pppoker.overlay import Overlay, make_advice_callback, make_status_callback


class FakeOverlay:
    def __init__(self):
        self.shows = []
        self.hides = 0
        self.text = ""
        self.subtitle = ""
        self.body = ""
        self.hidden = False

    def show(self, text, subtitle="", body=""):
        self.shows.append((text, subtitle))
        self.text, self.subtitle, self.body = text, subtitle, body
        self.hidden = False

    def hide(self):
        self.hides += 1
        self.hidden = True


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


class StatusCallbackTests(unittest.TestCase):
    def test_formats_live_state_and_history(self):
        overlay = FakeOverlay()
        show = make_status_callback(overlay, hands=3)
        show({
            "chosen": "raise_to_28", "label": "Subir a 28",
            "plan": {"hand_class": "TT", "position": "SB", "effective_bb": 200,
                     "equity": 0.30, "pot_odds": 0.33, "raise_target": "raise_to_28"},
            "context": {"hero_cards": ["T", "Ts"], "board": [], "pot": 16,
                        "to_call": 8, "scale": 100, "street": "preflop"},
        })
        self.assertEqual(overlay.text, "Subir a 0.28")
        self.assertIn("TT · SB", overlay.subtitle)
        self.assertIn("mano  T Ts", overlay.body)
        self.assertIn("TT", overlay.body)
        show({"chosen": None, "reason": "not_hero_turn"})
        self.assertEqual(overlay.text, "Subir a 0.28")  # keeps last state

    def test_hides_on_idle_with_advice_callback(self):
        overlay = FakeOverlay()
        show = make_advice_callback(overlay)
        show({"acted": False, "reason": "not_hero_turn"})
        self.assertTrue(overlay.hidden)


if __name__ == "__main__":
    unittest.main()
