import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from display.board import read, render, targets
from practice import FrameHost, SessionControl, SessionStopped, action_at, collect_decision, execute_turn, play
from storage.journal import Journal
from table.engine import Game


class PracticeIntegration(unittest.TestCase):
    def test_pixel_session_round_trip_and_report(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Journal(Path(folder) / "test.db")
            args = SimpleNamespace(seed=8, seats=[6, 2, 4], hands=3, max_calls=0, delay=0,
                                   trials=4, policy="jev", surface="pixels", offline=True, timeout=1)
            with patch("strategy.policy._post", side_effect=AssertionError("Unexpected network")):
                turns, calls = play(args, FrameHost(), db, "test")
            events = db.events("test")
            self.assertEqual(calls, 0)
            self.assertGreater(turns, 0)
            ends = [e["payload"] for e in events if e["kind"] == "hand_end"]
            self.assertEqual([e["occupancy"] for e in ends], args.seats)
            self.assertEqual(len(ends), 3)
            for e in events:
                if e["kind"] == "decision":
                    self.assertEqual(e["payload"]["chosen"], e["payload"]["executed"])
            output = db.report("test", Path(folder) / "session.html").read_text()
            self.assertIn("Mano 3", output)
            self.assertIn("USD/1.000", output)

    def test_changed_hand_rejects_click(self):
        first, second = Game(2, 1).view(), Game(2, 2).view()
        host = FrameHost()
        host.show(second)
        with self.assertRaises(ValueError):
            execute_turn(host, first, "call")

    def test_completed_hand_is_persisted_if_showing_result_fails(self):
        class ClosingHost(FrameHost):
            def show(self, view):
                if view["done"]:
                    raise RuntimeError("Window closed during final display")
                super().show(view)

        with tempfile.TemporaryDirectory() as folder:
            journal = Journal(Path(folder) / "test.db")
            args = SimpleNamespace(seed=42, seats=[2], hands=1, max_calls=0, delay=0,
                                   trials=1, policy="rules", surface="pixels", offline=True, timeout=1)
            with self.assertRaisesRegex(RuntimeError, "Window closed"):
                play(args, ClosingHost(), journal, "interrupted")
            settled = [e["payload"] for e in journal.events("interrupted") if e["kind"] == "hand_end"]
            self.assertEqual(len(settled), 1)
            result = settled[0]["observed"]
            hero = result["seats"][0]
            self.assertTrue(result["done"])
            self.assertEqual(settled[0]["net_chips"], hero["stack"] - hero["start_stack"])
            self.assertEqual(sum(result["payouts"]), result["final_pot"])

    def test_missing_key_never_counts_as_a_jev_request(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = Journal(Path(folder) / "test.db")
            args = SimpleNamespace(seed=42, seats=[2], hands=1, max_calls=1, delay=0,
                                   trials=1, policy="jev", surface="pixels", offline=True, timeout=1)
            with patch.dict(os.environ, {"TYPESAFE_API_KEY": ""}), patch("strategy.policy._post") as post:
                turns, calls = play(args, FrameHost(), journal, "without-key")
            post.assert_not_called()
            self.assertGreater(turns, 0)
            self.assertEqual(calls, 0)
            attempted = [e["payload"] for e in journal.events("without-key") if e["kind"] == "decision"
                         and e["payload"].get("policy") == "jev"]
            self.assertTrue(attempted)
            for event in attempted:
                self.assertEqual(event["fallback"], "missing_key")
                self.assertFalse(event["request_attempted"])

    def test_wrong_button_never_debits(self):
        game = Game(2, 5)
        host = FrameHost()
        host.show(game.view())
        with patch.object(host, "click", return_value=(0, 0)):
            outcome = collect_decision(host, game, "rules", 0, 0, 0, 4, 1)
        self.assertIsNone(outcome["executed"])
        self.assertIsNotNone(outcome["read_error"])
        self.assertEqual(game.seq, 0)

    def test_stop_after_second_capture_does_not_click_or_debit(self):
        with tempfile.TemporaryDirectory() as folder:
            signal = Path(folder) / "stop"
            class StopOnRecheck(FrameHost):
                observations = 0

                def observe(self):
                    self.observations += 1
                    if self.observations == 2:
                        signal.touch()
                    return super().observe()

            game = Game(2, 5)
            host = StopOnRecheck()
            host.show(game.view())
            with patch.object(host, "click", side_effect=AssertionError("unexpected click")):
                record = collect_decision(host, game, "rules", 0, 0, 0, 4, 1,
                                          control=SessionControl(stop_file=signal))
            self.assertTrue(record["stopped_before_execution"])
            self.assertIsNone(record["executed"])
            self.assertEqual(game.seq, 0)

    def test_panel_stops_if_parent_changes(self):
        with patch("practice.os.getppid", return_value=1):
            with self.assertRaises(SessionStopped):
                SessionControl(parent_pid=123).check()

    def test_stop_during_session_saves_only_settled_hands_and_exits_cleanly(self):
        with tempfile.TemporaryDirectory() as folder:
            runs = Path(folder)
            session_id = str(uuid.uuid4())
            journal = Journal(runs / "poker.sqlite3")
            signal = runs / "stop"
            cmd = [sys.executable, str(Path(__file__).with_name("practice.py")),
                   "--surface", "pixels", "--offline", "--seats", "2", "--hands", "3",
                   "--seed", "5", "--trials", "4", "--delay", "10",
                   "--session-id", session_id, "--runs", str(runs), "--stop-file", str(signal),
                   "--panel-parent-pid", str(os.getpid())]
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as child:
                try:
                    deadline = time.monotonic() + 6
                    while not any(e["kind"] == "hand_start" for e in journal.events(session_id)):
                        if time.monotonic() > deadline or child.poll() is not None:
                            self.fail("The session did not start")
                        time.sleep(.03)
                    signal.touch()
                    _, err = child.communicate(timeout=4)
                    self.assertEqual(child.returncode, 0, err)
                finally:
                    if child.poll() is None:
                        child.kill()
            events = journal.events(session_id)
            self.assertEqual(events[-1]["payload"]["status"], "stopped")
            self.assertFalse(any(e["kind"] in ("decision", "hand_end") for e in events))
            self.assertTrue((runs / f"{session_id}.html").is_file())

    def test_default_study_keeps_visible_read_without_forcing_local_adjustment(self):
        game = Game(2, 410, small_blind=5000, big_blind=10000, buy_in_bb=10)
        host = FrameHost()
        host.show(game.view())
        read = {1: dict(style="calling_station", group="recreational_like", hands=80,
                        vpip=.64, pfr=.08, score=.96)}
        with patch("practice.decide_with_reads", side_effect=AssertionError("Unexpected automatic adjustment")):
            decision = collect_decision(host, game, "study", 0, 0, 0, 4, 1, opponent_reads=read)
        self.assertIsNone(decision["read_error"])
        self.assertIsNone(decision["read_adjustment"])
        self.assertEqual(decision["observed_rivals"], [dict(read[1], seat=1)])
        self.assertEqual(decision["executed"], decision["chosen"])


if __name__ == "__main__":
    unittest.main()
