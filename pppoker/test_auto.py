"""Unit tests for the consented auto-play loop (no real window needed)."""

import unittest
from pathlib import Path

from pppoker.auto import (
    ConsentError, SessionStopped, StopControl, validate_profile, same_turn,
    action_label, play_turn, run,
)

from PIL import Image


def make_view(**overrides):
    view = {
        "hand": 1, "seq": 3, "actor": 0, "hero": 0, "street": "flop",
        "done": False, "to_call": 100, "board": ["As", "Kd", "7c"],
        "legal": [{"id": "fold"}, {"id": "call", "amount": 100}, {"id": "raise_to_250"}],
        "seats": [{"seat": 0, "stack": 1000, "bet": 0, "committed": 0,
                   "status": "active", "cards": ["Qs", "Qd"]}],
        "window_id": 7,
    }
    view.update(overrides)
    return view


class FakeScout:
    def __init__(self):
        self.clicks = []

    def capture(self, path, window_id=None):
        Image.new("RGB", (4, 4), "white").save(path)
        return {"window_id": 7, "width": 1000, "height": 640}

    def ocr(self, path):
        return {"items": [], "width": 1000, "height": 640}

    def click(self, window_id, x, y):
        self.clicks.append((window_id, x, y))
        return {"click": [x, y]}

    def windows(self):
        return [{"window_id": 7, "width": 1000, "height": 640}]


class FakeReader:
    def __init__(self, views):
        self.views = list(views)
        self.calls = 0

    def __call__(self, image, *, table=None, **kwargs):
        view = self.views[min(self.calls, len(self.views) - 1)]
        self.calls += 1
        return view


class ProfileTests(unittest.TestCase):
    def test_requires_dict(self):
        with self.assertRaises(ConsentError):
            validate_profile(None)

    def test_requires_consent(self):
        with self.assertRaises(ConsentError):
            validate_profile({"club_id": "x", "targets": {"call": [1, 2]}})

    def test_requires_club_id(self):
        with self.assertRaises(ConsentError):
            validate_profile({"consented": True, "targets": {"call": [1, 2]}})

    def test_requires_targets(self):
        with self.assertRaises(ConsentError):
            validate_profile({"consented": True, "club_id": "x"})

    def test_normalizes_targets(self):
        profile = validate_profile({"consented": True, "club_id": "mi-club",
                                    "targets": {"call": [10, 20], "malo": [1, 2, 3]}})
        self.assertEqual(profile["targets"], {"call": (10, 20)})


class SameTurnTests(unittest.TestCase):
    def test_equal_views_match(self):
        self.assertTrue(same_turn(make_view(), make_view()))

    def test_seq_is_ignored(self):
        # hand/seq are RNG bookkeeping, not table state: they never block a click.
        self.assertTrue(same_turn(make_view(), make_view(seq=4)))

    def test_different_legal_differs(self):
        other = make_view()
        other["legal"] = [{"id": "fold"}, {"id": "check"}]
        self.assertFalse(same_turn(make_view(), other))


class LabelTests(unittest.TestCase):
    def test_raise_label(self):
        self.assertEqual(action_label("raise_to_250"), "Subir a 250")

    def test_passive_label(self):
        self.assertEqual(action_label("call"), "Igualar")


class PlayTurnTests(unittest.TestCase):
    def test_stub_target_never_clicked(self):
        scout = FakeScout()
        reader = FakeReader([make_view()])
        targets = {"fold": (0, 0)}
        result = play_turn(scout, {"targets": targets}, click=True, reader=reader,
                           decide=lambda view, **kw: ("fold", {}))
        self.assertEqual(result["reason"], "no_click_point")
        self.assertEqual(scout.clicks, [])

    def test_advisory_does_not_click(self):
        scout = FakeScout()
        reader = FakeReader([make_view()])
        targets = {"call": (10, 20), "fold": (30, 20), "raise_to_250": (50, 20)}
        decide = lambda view, **kw: ("call", {})
        result = play_turn(scout, {"targets": targets}, click=False, reader=reader,
                           decide=decide, targets_fn=lambda v, table=None: targets)
        self.assertFalse(result["acted"])
        self.assertEqual(result["reason"], "advisory")
        self.assertEqual(scout.clicks, [])

    def test_auto_clicks_after_reverify(self):
        scout = FakeScout()
        reader = FakeReader([make_view(), make_view()])
        targets = {"call": (10, 20), "fold": (30, 20), "raise_to_250": (50, 20)}
        decide = lambda view, **kw: ("call", {})
        result = play_turn(scout, {"targets": targets}, click=True, reader=reader,
                           decide=decide, targets_fn=lambda v, table=None: targets)
        self.assertTrue(result["acted"])
        self.assertEqual(scout.clicks, [(7, 10, 20)])

    def test_auto_refuses_when_table_changed(self):
        scout = FakeScout()
        reader = FakeReader([make_view(), make_view(to_call=250)])
        targets = {"call": (10, 20)}
        decide = lambda view, **kw: ("call", {})
        result = play_turn(scout, {"targets": targets}, click=True, reader=reader,
                           decide=decide, targets_fn=lambda v, table=None: targets)
        self.assertFalse(result["acted"])
        self.assertEqual(result["reason"], "table_changed")
        self.assertEqual(scout.clicks, [])

    def test_skips_when_not_hero_turn(self):
        scout = FakeScout()
        reader = FakeReader([make_view(actor=2)])
        result = play_turn(scout, {"targets": {"call": [1, 2]}}, click=True, reader=reader)
        self.assertFalse(result["acted"])
        self.assertEqual(result["reason"], "not_hero_turn")


class StopControlTests(unittest.TestCase):
    def test_stop_file_aborts(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            stop = Path(tmp) / "stop"
            control = StopControl(stop_file=stop)
            stop.touch()
            with self.assertRaises(SessionStopped):
                control.check()

    def test_no_stop_when_absent(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            control = StopControl(stop_file=Path(tmp) / "stop")
            control.check()  # must not raise


class JournalingTests(unittest.TestCase):
    def test_run_records_session_decision_and_end(self):
        import tempfile
        from storage.journal import Journal

        scout = FakeScout()
        reader = FakeReader([make_view()])
        targets = {"call": (10, 20)}
        decide = lambda view, **kw: ("call", {})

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
            run(scout, {"consented": True, "club_id": "c", "targets": targets},
                click=False, reader=reader, decide=decide,
                targets_fn=lambda view, table=None: targets,
                journal=journal, session_id="s1", control=OnceControl(),
                interval=0, on_advice=lambda turn: None)
            kinds = {e["kind"] for e in journal.events("s1")}
            self.assertIn("session", kinds)
            self.assertIn("decision", kinds)
            self.assertIn("session_end", kinds)


if __name__ == "__main__":
    unittest.main()


def _votes(answer):
    return {"position": answer, "votes": {answer: 3}, "unanimous": True}


class PositionReaderTests(unittest.TestCase):
    def test_rotation_guards_against_vision_noise(self):
        from unittest import mock
        from pppoker.auto import PositionReader
        reader = PositionReader()
        answers = iter([_votes("SB"), _votes("BB"), _votes("UTG")])
        with mock.patch("pppoker.jev_vision.read_position_majority",
                        side_effect=lambda image, samples, timeout: next(answers)):
            self.assertEqual(reader.update(None, ("As", "Kd")), "SB")   # cold start
            self.assertEqual(reader.update(None, ("As", "Kd")), "SB")   # same hand: cached
            # New hand; Jev says "BB" (= the +1 rotation): accepted.
            self.assertEqual(reader.update(None, ("Qs", "Qd")), "BB")
            # New hand; Jev says "UTG" (+1 from BB): accepted.
            self.assertEqual(reader.update(None, ("7s", "2c")), "UTG")

    def test_rotation_overrides_backward_flip(self):
        from unittest import mock
        from pppoker.auto import PositionReader
        reader = PositionReader()
        answers = iter([_votes("SB"), _votes("SB")])
        with mock.patch("pppoker.jev_vision.read_position_majority",
                        side_effect=lambda image, samples, timeout: next(answers)):
            self.assertEqual(reader.update(None, ("As", "Kd")), "SB")
            # New hand but Jev repeats SB: the button advances anyway -> BB.
            self.assertEqual(reader.update(None, ("Qs", "Qd")), "BB")

    def test_skipped_hand_advances_two_seats_only_unanimous(self):
        from unittest import mock
        from pppoker.auto import PositionReader
        reader = PositionReader()
        answers = iter([_votes("SB"), {"position": "UTG", "votes": {"UTG": 2, "BB": 1},
                                       "unanimous": False}])
        with mock.patch("pppoker.jev_vision.read_position_majority",
                        side_effect=lambda image, samples, timeout: next(answers)):
            self.assertEqual(reader.update(None, ("As", "Kd")), "SB")
            # A non-unanimous +2 jump is noise: the rotation (+1) wins.
            self.assertEqual(reader.update(None, ("Qs", "Qd")), "BB")

    def test_roster_change_resyncs_with_vision(self):
        from unittest import mock
        from pppoker.auto import PositionReader
        reader = PositionReader()
        answers = iter([_votes("SB"), _votes("BB")])
        with mock.patch("pppoker.jev_vision.read_position_majority",
                        side_effect=lambda image, samples, timeout: next(answers)):
            self.assertEqual(reader.update(None, ("As", "Kd"), ("a", "b")), "SB")
            # SB's +1 is BB: accepted (coincidentally also Jev's answer).
            self.assertEqual(reader.update(None, ("Qs", "Qd"), ("a",)), "BB")

    def test_backward_flip_never_accepted(self):
        from unittest import mock
        from pppoker.auto import PositionReader
        reader = PositionReader()
        answers = iter([_votes("BB"), _votes("SB")])  # BB, then a backward flip
        with mock.patch("pppoker.jev_vision.read_position_majority",
                        side_effect=lambda image, samples, timeout: next(answers)):
            self.assertEqual(reader.update(None, ("As", "Kd")), "BB")
            # The button never moves backward: the rotation (+1) wins.
            self.assertEqual(reader.update(None, ("Qs", "Qd")), "UTG")
