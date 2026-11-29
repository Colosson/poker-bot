import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cash_strategy import studied_jev as advisor
from cash_strategy.opponent_reads import TableReads
from experiments import short_stack_ab as ab
from strategy.match_checkpoint import MatchPaused, MAX_INPUT, usd


def noop(view, *, plan, uniform_draw, **kwargs):
    chosen = advisor.local_control(plan, uniform_draw=uniform_draw)["chosen"]
    return dict(chosen=chosen, provider_used=True, fallback=None, input_tokens=43, output_tokens=5,
                latency_ms=1, usage_known=True)


class TestDuplicateCash(unittest.TestCase):
    def test_observer_sees_only_public_information(self):
        view = ab.table(10,45).view(observer=3)
        self.assertTrue(view["seats"][3]["cards"])
        class Audit:
            def observe(self, view, chosen):
                assert all("cards" not in s for s in view["seats"])
                assert "opponent_reads" not in view
        ab.observe(Audit(), view, "fold")
        self.assertTrue(view["seats"][3]["cards"])

    def test_balanced_role_mapping(self):
        for hero in range(6):
            for seat in range(6):
                if seat != hero:
                    self.assertEqual({ab.opponents(hero,layout)[seat] for layout in range(5)},
                                     set(ab.opponents(hero,0).values()))
            self.assertNotIn(hero, ab.opponents(hero, 2))

    def test_budget_persistence_state_validation_and_no_retry(self):
        with tempfile.TemporaryDirectory() as out:
            path = Path(out)/"ab.sqlite3"
            calls = []
            def spy(view, *, plan, uniform_draw, **kwargs):
                with sqlite3.connect(path) as db:
                    self.assertEqual(db.execute("select status from decision order by attempt desc").fetchone()[0],
                                     "pending")
                calls.append(1)
                return noop(view, plan=plan, uniform_draw=uniform_draw)
            view = ab.table(10, 5).view(observer=3)
            plan = dict(chosen="fold", action_weights={"fold":.3, "call":.7}, raise_target=None)
            key = (10, 0, 3, 0)
            with ab.Meter(path, {}, 1, .0001, sender=spy) as m:
                with self.assertRaisesRegex(MatchPaused, "usd_budget"):
                    m.decision(key, view, plan, 123, .2)
                self.assertFalse(calls)
            with ab.Meter(path, {}, 1, .01, sender=spy) as m:
                first = m.decision(key, view, plan, 123, .2)
                self.assertEqual(len(calls), 1)
                with self.assertRaisesRegex(MatchPaused, "call_budget"):
                    m.decision((20,0,3,0), view, plan, 123, .2)
            with ab.Meter(path, {}, 1, .01, sender=spy) as m:
                self.assertEqual(first, m.decision(key, view, plan, 123, .2))
                self.assertEqual(len(calls), 1)
                with self.assertRaisesRegex(ValueError, "cambiaron"):
                    m.decision(key, view, plan, 124, .2)
                self.assertEqual(m.usage()["known_usd"], usd(43))
            def broken(*args, **kwargs):
                raise RuntimeError("interrupted")
            with ab.Meter(path, {}, 4, .01, sender=broken) as m:
                with self.assertRaisesRegex(RuntimeError,"interrupted"):
                    m.decision((20,0,3,0), view, plan, 123, .2)
            with ab.Meter(path, {}, 4, .01, sender=spy) as m:
                with self.assertRaisesRegex(MatchPaused, "provider_fallback"):
                    m.decision((20,0,3,0), view, plan, 123, .2)
                self.assertEqual(m.usage()["committed_upper_usd"], usd(43 + MAX_INPUT))
                self.assertEqual(len(calls),1)

    def test_noop_complete_hands_and_replay(self):
        with tempfile.TemporaryDirectory() as out, patch.object(ab, "warm_reads", return_value=TableReads(6)):
            first = ab.live(out, blocks=6, max_calls=100, max_usd=.01, sender=noop)
            self.assertEqual(first["status"], "complete")
            self.assertGreater(first["usage"]["attempts"], 0)
            self.assertEqual(first["delta_bb100"], 0)
            self.assertEqual(first["paired_ci95_bb100"], [0,0])
            def forbidden(*args, **kwargs):
                self.fail("Un reenvío consumió presupuesto")
            again = ab.live(out, blocks=6, max_calls=100, max_usd=.01, sender=forbidden)
            self.assertEqual(first["usage"], again["usage"])
            for summary in first["by_depth"].values():
                self.assertEqual(summary["control"]["net_chips"], summary["challenger"]["net_chips"])
                self.assertEqual(summary["challenger"]["changed"], 0)
                self.assertEqual(summary["pairs_with_different_net"], 0)
                self.assertEqual(summary["challenger"]["hands"], 36)
                self.assertEqual(summary["challenger"]["mixed"], summary["usage"]["ok"])


if __name__ == "__main__":
    unittest.main()
