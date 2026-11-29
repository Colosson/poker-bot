import tempfile
import unittest
from pathlib import Path

from panel_metrics import ManualJournal, snapshot
from storage.journal import Journal


class PanelMetricsTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "panel.sqlite3"

    def test_manual_known_stack_classification_and_final_cash(self):
        journal = ManualJournal(self.path)
        self.assertIsNone(journal.latest())
        self.assertEqual(journal.start("one")["net_chips"], 0)
        self.assertEqual(journal.latest(), "one")
        self.assertIsNone(journal.hand("one", "unknown")["pfr_pct"])
        journal.hand("one", "raise")
        journal.hand("one", "fold")
        interim = journal.hand("one", "call")
        self.assertEqual((interim["hands"], interim["classified_hands"]), (4, 3))
        self.assertAlmostEqual(interim["pfr_pct"], 100/3)
        self.assertAlmostEqual(interim["vpip_pct"], 200/3)
        self.assertIsNone(interim["net_chips"])
        self.assertIsNone(journal.rebuy("one", 100000)["bb100"])
        interim = journal.balance("one", 210000)
        self.assertEqual((interim["invested"], interim["bb100"]), (200000, 25))
        self.assertEqual(journal.rebuy("one", 50000)["net_chips"], 10000)
        final = journal.stop("one", final_stack=260000)
        self.assertEqual((final["status"], final["rebuys"], final["net_chips"]), ("stopped", 2, 10000))
        self.assertEqual(ManualJournal(self.path).snapshot("one"), final)
        with self.assertRaises(ValueError):
            journal.hand("one", "call")
        journal.start("two")
        self.assertEqual(journal.latest(), "two")
        self.assertEqual(journal.snapshot("one"), final)

    def test_manual_validation_and_atomic_close(self):
        journal = ManualJournal(self.path)
        for cents in (None, 1.5, True, -5, "10000"):
            with self.assertRaises(ValueError):
                journal.start("s", entry=cents)
        journal.start("s")
        with self.assertRaises(ValueError):
            journal.start("another")
        with self.assertRaises(ValueError):
            journal.hand("s", "invented")
        with self.assertRaises(ValueError):
            journal.stop("s", final_stack=-1)
        self.assertEqual(journal.snapshot("s")["status"], "running")
        journal.hand("s", "unknown")
        self.assertIsNone(journal.stop("s")["net_chips"])

    def test_practice_partial_hand_and_stats_after_stop(self):
        db_path = self.path
        self.assertEqual(snapshot(db_path, "x")["status"], "starting")
        self.assertFalse(db_path.exists())
        journal = Journal(db_path)
        def log(hand, seq, kind, **body):
            journal.append("x", hand, seq, kind, body)
        def begin(hand, amount):
            log(hand, 0, "hand_start", observed={"seats":[{"start_stack":amount}]})
        def end(hand, seq, amount, net, big_blind):
            log(hand, seq, "hand_end", observed={"seats":[{"stack":amount}]}, net_chips=net,
                big_blind=big_blind, table_rake=100)
        log(1, 0, "session", started_utc="2026-11-30T01:00:00+00:00", target_hands=500)
        begin(1, 100000)
        log(1, 1, "decision", observed={"street":"preflop"}, executed="call", request_attempted=True,
            usage_known=True, cost_usd=0.00005)
        log(1, 2, "decision", observed={"street":"preflop"}, executed="raise_to_20000")
        end(1, 4, 0, -100000, 10000)
        begin(2, 100000)
        end(2, 2, 101000, 1000, 10000)
        begin(3, 101000)
        log(3, 1, "decision", observed={"street":"preflop"}, executed="raise_to_20200",
            request_attempted=True, usage_known=False)
        stats = snapshot(db_path, "x")
        self.assertEqual((stats["hands"], stats["partial_hand"], stats["net_chips"]), (2, 3, -99000))
        self.assertEqual((stats["invested"], stats["stack"], stats["rebuys"]), (200000, 101000, 1))
        self.assertEqual((stats["vpip_pct"], stats["pfr_pct"], stats["bb100"]), (50, 50, -495))
        self.assertEqual((stats["decisions"], stats["jev_calls"], stats["unknown_cost_calls"]), (3, 2, 1))
        self.assertIsNone(stats["cost_usd"])
        self.assertEqual(stats["status"], "running")
        log(3, 3, "session_end", status="stopped", ended_utc="2026-11-30T01:20:00+00:00")
        self.assertEqual(snapshot(db_path, "x")["status"], "stopped")
        self.assertEqual(snapshot(db_path, "x")["table_rake"], 200)
        self.assertEqual(snapshot(db_path, "absent")["hands"], 0)


if __name__ == "__main__":
    unittest.main()
