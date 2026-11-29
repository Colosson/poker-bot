import unittest
from unittest.mock import patch

from cash_strategy.opponent_reads import TableReads
from cash_strategy.read_policy import decide_with_reads
from table.engine import Game


def turn(seq, street="preflop", owed=1, raises=True):
    menu = [{"id": "raise_to_4"}] if raises else []
    return dict(done=False, seq=seq, actor=1, street=street, to_call=owed, legal=menu)


class OpponentReadsTests(unittest.TestCase):
    def test_counts_are_per_hand_and_only_completed_hands_are_visible(self):
        reads = TableReads(2)
        reads.start_hand(1)
        reads.observe(turn(0), "call")
        with self.assertRaises(ValueError):
            reads.observe(turn(0), "call")
        reads.observe(turn(1), "raise_to_4")
        reads.observe(turn(2, "flop", owed=0), "check")
        reads.observe(turn(3, "turn"), "call")
        reads.observe(turn(4, "river"), "fold")
        self.assertEqual(reads.for_hero(0)[1]["hands"], 0)
        reads.finish_hand()
        self.assertEqual(reads.counts[1], [0, 0, 1, 1, 0, 1, 1, 0])
        reads.start_hand(2)
        reads.observe(turn(0, owed=0), "check")  # BB saw an unraised pot.
        reads.observe(turn(1, "flop", owed=0, raises=False), "check")
        reads.finish_hand()
        self.assertEqual(reads.counts[1], [1, 0, 1, 1, 0, 1, 1, 0])
        self.assertEqual(reads.for_hero(0)[1]["vpip"], .5)
        reads.reset_seat(1)
        self.assertEqual(reads.for_hero(0)[1]["hands"], 0)
        self.assertEqual(reads.for_hero(1)[0]["hands"], 2)

    def test_hidden_strength_payouts_and_identities_do_not_change_a_read(self):
        trackers = [TableReads(2), TableReads(2)]
        for hand in range(45):
            for label, tracker in zip(("recreational", "regular"), trackers):
                tracker.start_hand(hand)
                tracker.observe(dict(turn(0), private_style=label, seats=[{"cards": [label]}],
                                     payouts=[hand, -hand]), "call")
                tracker.observe(turn(1, "flop"), "call")
                tracker.finish_hand()
            if hand == 28:
                self.assertEqual(trackers[0].for_hero(0)[1]["style"], "unknown")
        a, b = (t.for_hero(0)[1] for t in trackers)
        self.assertEqual(a, b)
        self.assertEqual((a["style"], a["group"]), ("calling_station", "recreational_like"))

    def test_only_observed_live_aggressor_adjusts_a_mixed_preflop_plan(self):
        view = Game(6, 9, buy_in_bb=10).view()
        hero = view["actor"]
        view["hero"] = hero
        raiser = (hero + 1) % 6
        other = (hero + 2) % 6
        view["preflop_history"] = [{"chosen": "raise_to_4", "seat": raiser}]
        view["opponent_reads"] = {other: {"style": "calling_station"}}

        def base_plan(*_args, **_kwargs):
            return dict(action_weights={"fold": .5, "call": .5}, effective_bb=10, context="facing_open")

        with patch("cash_strategy.read_policy.decide_study", side_effect=base_plan):
            baseline = decide_with_reads(view, seed=64)
            self.assertIsNone(baseline["read_adjustment"])
            view["opponent_reads"][raiser] = {"style": "unknown"}
            self.assertEqual(decide_with_reads(view, seed=64)["action_weights"], baseline["action_weights"])
            view["opponent_reads"][raiser]["style"] = "tight_passive"
            adjusted = decide_with_reads(view, seed=64)
            self.assertEqual(adjusted["read_adjustment"], "passive_player_raised")
            self.assertGreater(adjusted["action_weights"]["fold"], .5)
            self.assertEqual(set(adjusted["action_weights"]), {"call", "fold"})
            self.assertAlmostEqual(sum(adjusted["action_weights"].values()), 1)
