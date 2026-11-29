import tempfile
import unittest
from pathlib import Path

from experiments.cash_session import OPENING, aggregate, config_for, play
from storage.journal import Journal


class ContinuousSessionTests(unittest.TestCase):
    def test_rebuy_on_bust_preserves_earned_chips_and_can_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = Journal(Path(folder) / "sessions.sqlite3")
            cfg = config_for(90, 166)
            def shove(view, hand_no):
                legal = [a["id"] for a in view["legal"]]
                return {"chosen":legal[-1]}
            hands = play(cfg, journal, "demo", shove)
            self.assertEqual(hands[0]["opening"], list(OPENING))
            for prev, curr in zip(hands, hands[1:]):
                for seat, chips in enumerate(prev["closing"]):
                    self.assertEqual(curr["opening"][seat], chips or OPENING[seat])
                    self.assertEqual(curr["rebuys"][seat], 0 if chips else OPENING[seat])
            self.assertGreater(aggregate(hands)["rebuys"], 0)
            self.assertTrue(any(max(h["closing"])>cfg["max_buy_in"] for h in hands))
            def fail_if_called(*args, **kw):
                self.fail("A completed session should not request a new decision")
            self.assertEqual(play(cfg, journal, "demo", fail_if_called), hands)
