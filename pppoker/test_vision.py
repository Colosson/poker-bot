"""Tests for the vision turn and loop (fakes; no API call)."""

import os
import unittest
from pathlib import Path

from PIL import Image

from pppoker.vision import (
    vision_turn, run_vision, execute_raise, preset_amount, preset_for_target,
)
from pppoker.auto import SessionStopped

CHECK = {"text": "Check", "x": 700, "y": 898, "w": 60, "h": 20, "conf": 1}
FOLD = {"text": "Fold", "x": 550, "y": 899, "w": 42, "h": 20, "conf": 1}
CALL = {"text": "Call 0.5", "x": 850, "y": 899, "w": 60, "h": 20, "conf": 1}
F_C = {"text": "F/C", "x": 756, "y": 899, "w": 39, "h": 22, "conf": 1}
TIMER = {"text": "00:15", "x": 700, "y": 758, "w": 30, "h": 13, "conf": 1}


class FakeScout:
    def __init__(self, items, after=None):
        self.items = items
        self.after = after if after is not None else items
        self.ocr_calls = 0
        self.clicks = []

    def capture(self, path, window_id=None):
        Image.new("RGB", (50, 50), "black").save(path)

    def ocr(self, path):
        items = self.items if self.ocr_calls == 0 else self.after
        self.ocr_calls += 1
        return {"items": items}

    def click(self, window_id, x, y):
        self.clicks.append((window_id, int(x), int(y)))
        return {"click": [x, y]}


def fake_decide(image, legal, **kw):
    return {"chosen": "check", "confidence": 0.9, "input_tokens": 10,
            "output_tokens": 2, "cost_usd": 0.0, "latency_ms": 5}


def fake_review(context, legal, chosen, **kw):
    return {"request_attempted": False, "verdict": "ok", "override": None,
            "fallback": None, "latency_ms": 0}


class PresetForTargetTests(unittest.TestCase):
    def test_pick_closest_fraction(self):
        presets = {"1/3": (1, 1), "1/2": (2, 2), "2/3": (3, 3), "pot": (4, 4)}
        self.assertEqual(preset_for_target(presets, 70, pot=100, to_call=0, stack=1000), "2/3")

    def test_pick_closest_multiplier(self):
        presets = {"2x": (1, 1), "2.5x": (2, 2), "3x": (3, 3), "4x": (4, 4)}
        self.assertEqual(preset_for_target(presets, 48, pot=50, to_call=20, stack=1000), "2.5x")

    def test_allin_for_big_target(self):
        presets = {"allin": (1, 1), "pot": (2, 2)}
        self.assertEqual(preset_for_target(presets, 95, pot=50, to_call=0, stack=100), "allin")

    def test_implied_amounts(self):
        self.assertEqual(preset_amount("2.5x", pot=50, to_call=20), 50.0)
        self.assertEqual(preset_amount("1/2", pot=100, to_call=0), 50.0)
        self.assertEqual(preset_amount("pot", pot=80, to_call=0), 80.0)
        self.assertIsNone(preset_amount("allin", pot=80, to_call=0))


class VisionTurnTests(unittest.TestCase):
    def test_not_hero_turn_when_no_buttons(self):
        scout = FakeScout([])
        result = vision_turn(scout, click=True, decide=fake_decide, review=fake_review)
        self.assertEqual(result["reason"], "not_hero_turn")
        self.assertEqual(scout.clicks, [])

    def test_pre_select_skips_when_only_generic_buttons(self):
        # F/C + Check with no specific action = PPPoker pre-select state.
        scout = FakeScout([F_C, CHECK])
        result = vision_turn(scout, click=True, decide=fake_decide, review=fake_review)
        self.assertEqual(result["reason"], "pre_select")
        self.assertEqual(scout.clicks, [])

    def test_advisory_does_not_click(self):
        scout = FakeScout([FOLD, CHECK, TIMER])
        result = vision_turn(scout, click=False, decide=fake_decide, review=fake_review)
        self.assertEqual(result["chosen"], "check")
        self.assertEqual(result["reason"], "advisory")
        self.assertEqual(scout.clicks, [])

    def test_auto_clicks_chosen_button(self):
        scout = FakeScout([FOLD, CHECK, TIMER])
        result = vision_turn(scout, click=True, window_id=7, decide=fake_decide, review=fake_review)
        self.assertTrue(result["acted"])
        self.assertEqual(scout.clicks, [(7, 730, 908)])

    def test_refuses_when_table_changed(self):
        scout = FakeScout([FOLD, CHECK, TIMER], after=[FOLD])
        result = vision_turn(scout, click=True, decide=fake_decide, review=fake_review)
        self.assertEqual(result["reason"], "table_changed")
        self.assertEqual(scout.clicks, [])

    def test_review_override_changes_chosen(self):
        # With a bet to call, fold is legal, so the override can use it.
        scout = FakeScout([FOLD, CHECK, CALL, TIMER])

        def override_review(context, legal, chosen, **kw):
            return {"verdict": "override", "override": "fold", "fallback": None,
                    "latency_ms": 0}

        os.environ["PPOKER_REVIEW"] = "1"
        try:
            result = vision_turn(scout, click=True, window_id=7, decide=fake_decide,
                                 review=override_review)
        finally:
            os.environ.pop("PPOKER_REVIEW", None)
        self.assertEqual(result["chosen"], "fold")
        self.assertEqual(result["review_overrode"], "check")
        self.assertEqual(scout.clicks, [(7, 571, 909)])

    def test_no_fold_offered_when_check_is_free(self):
        # Fold is dominated when checking costs nothing: the models never see it.
        scout = FakeScout([FOLD, CHECK, TIMER])
        seen_legal = {}

        def capture_legal(image, legal, **kw):
            seen_legal.update(legal)
            return {"chosen": "check", "confidence": 0.9, "input_tokens": 10,
                    "output_tokens": 2, "cost_usd": 0.0, "latency_ms": 5}

        vision_turn(scout, click=True, decide=capture_legal, review=fake_review)
        self.assertNotIn("fold", seen_legal)
        self.assertIn("check", seen_legal)


class RunVisionTests(unittest.TestCase):
    def test_journals_session_decision_end(self):
        import tempfile
        from storage.journal import Journal

        class OnceControl:
            def __init__(self):
                self.checks = 0

            def check(self):
                self.checks += 1
                if self.checks >= 2:
                    raise SessionStopped()

            def wait(self, seconds):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            journal = Journal(Path(tmp) / "j.sqlite3")
            run_vision(FakeScout([FOLD, CHECK, TIMER]), click=False, control=OnceControl(),
                       decide=fake_decide, review=fake_review, journal=journal, session_id="s1",
                       interval=0, on_advice=lambda turn: None)
            kinds = {e["kind"] for e in journal.events("s1")}
            self.assertIn("session", kinds)
            self.assertIn("decision", kinds)
            self.assertIn("session_end", kinds)

    def test_two_decisions_do_not_conflict(self):
        import tempfile
        from storage.journal import Journal

        class TwoControl:
            def __init__(self):
                self.checks = 0

            def check(self):
                self.checks += 1
                if self.checks >= 3:
                    raise SessionStopped()

            def wait(self, seconds):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            journal = Journal(Path(tmp) / "j.sqlite3")
            run_vision(FakeScout([FOLD, CHECK, TIMER]), click=False, control=TwoControl(),
                       decide=fake_decide, review=fake_review, journal=journal, session_id="s1",
                       interval=0, on_advice=lambda turn: None)
            decisions = [e for e in journal.events("s1") if e["kind"] == "decision"]
            self.assertEqual(len(decisions), 2)


class RaiseScout:
    def __init__(self):
        self.clicks = []
        self.ocr_calls = 0

    def capture(self, path, window_id=None):
        Image.new("RGB", (10, 10), "black").save(path)

    def ocr(self, path):
        self.ocr_calls += 1
        if self.ocr_calls == 1:
            return {"items": [
                {"text": "2x", "x": 532, "y": 901, "w": 24, "h": 18, "conf": 1},
                {"text": "3x", "x": 723, "y": 901, "w": 24, "h": 18, "conf": 1},
                {"text": "Raise", "x": 921, "y": 898, "w": 53, "h": 20, "conf": 1},
            ]}
        return {"items": [
            {"text": "Raise", "x": 921, "y": 898, "w": 53, "h": 20, "conf": 1},
        ]}

    def click(self, window_id, x, y):
        self.clicks.append((window_id, int(x), int(y)))
        return {"click": [x, y]}


class ExecuteRaiseTests(unittest.TestCase):
    def test_clicks_raise_preset_confirm(self):
        scout = RaiseScout()
        result = execute_raise(scout, 7, raise_point=(905, 908), size="3x", wait=0)
        self.assertEqual(result["raise"], "preset")
        self.assertEqual(result["size"], "3x")
        self.assertEqual(scout.clicks,
                         [(7, 905, 908), (7, 735, 910), (7, 947, 908)])

    def test_uses_default_order_when_size_unknown(self):
        scout = RaiseScout()
        result = execute_raise(scout, 7, raise_point=(905, 908), size="5", wait=0)
        self.assertEqual(result["size"], "3x")  # first available in default order


class BetPanelScout:
    def __init__(self):
        self.clicks = []
        self.ocr_calls = 0

    def capture(self, path, window_id=None):
        Image.new("RGB", (10, 10), "black").save(path)

    def ocr(self, path):
        self.ocr_calls += 1
        if self.ocr_calls == 1:
            return {"items": [
                {"text": "1/3", "x": 700, "y": 1024, "w": 39, "h": 22, "conf": 1},
                {"text": "1/2", "x": 806, "y": 1024, "w": 42, "h": 22, "conf": 1},
                {"text": "Pot", "x": 1027, "y": 1024, "w": 39, "h": 22, "conf": 1},
                {"text": "Bet", "x": 1158, "y": 1024, "w": 42, "h": 20, "conf": 1},
            ]}
        return {"items": [
            {"text": "Bet", "x": 1158, "y": 1024, "w": 42, "h": 20, "conf": 1},
        ]}

    def click(self, window_id, x, y):
        self.clicks.append((window_id, int(x), int(y)))
        return {"click": [x, y]}


class BetPanelTests(unittest.TestCase):
    def test_bet_panel_uses_pot_fraction_and_bet_confirm(self):
        scout = BetPanelScout()
        result = execute_raise(scout, 7, raise_point=(1100, 1024), size=None, wait=0)
        self.assertEqual(result["size"], "1/2")  # default order prefers 2/3, then 1/2
        self.assertEqual(len(scout.clicks), 3)
        self.assertEqual(scout.clicks[0], (7, 1100, 1024))  # opened the Bet panel


if __name__ == "__main__":
    unittest.main()
