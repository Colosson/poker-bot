"""End-to-end smoke tests for the PPPoker scout wrapper (macOS + Xcode only)."""

import shutil
import sys
import unittest

from pppoker.scout import PPPokerScout, detect, ScoutError


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("xcrun"),
                     "Requiere macOS con las herramientas de Xcode")
class ScoutTests(unittest.TestCase):
    def test_apps_returns_list(self):
        with PPPokerScout() as scout:
            self.assertIsInstance(scout.apps(), list)

    def test_windows_returns_list(self):
        with PPPokerScout() as scout:
            self.assertIsInstance(scout.windows(), list)

    def test_frontmost_has_flag(self):
        with PPPokerScout() as scout:
            info = scout.frontmost()
            self.assertIn("frontmost", info)
            self.assertIsInstance(info["frontmost"], bool)

    def test_permissions_has_flags(self):
        with PPPokerScout() as scout:
            info = scout.permissions()
            for key in ("screen_recording", "accessibility"):
                self.assertIn(key, info)
                self.assertIsInstance(info[key], bool)

    def test_detect_combines_all(self):
        info = detect()
        for key in ("apps", "windows", "frontmost"):
            self.assertIn(key, info)

    def test_unknown_op_is_rejected(self):
        with PPPokerScout() as scout:
            with self.assertRaises(ScoutError):
                scout.request("no-existe")


if __name__ == "__main__":
    unittest.main()
