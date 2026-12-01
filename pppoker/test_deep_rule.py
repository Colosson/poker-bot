"""Tests for the deep postflop rule: made hands pay their price."""

import unittest

from strategy.policy import _rule_choice


def _spot(equity, odds, position=0.2, street="flop", seats=4):
    return {
        "eligible_net": 32, "eligible_equity": equity, "call_pot_odds": odds,
        "postflop_position_share": position, "street": street, "bb": 8,
        "seats": [{"status": "active", "bet": 16 if i == 1 else 0} for i in range(seats)],
        "rival_depths": [(i, 50, 4000) for i in range(1, seats)],
    }


ACTIONS = [{"id": "fold", "amount": 0}, {"id": "call", "amount": 16},
           {"id": "raise_to_48", "amount": 48}]


class DeepRuleTests(unittest.TestCase):
    def test_two_pair_calls_half_pot(self):
        # JTo two pair on A-J-T, 4-handed OOP, half-pot bet: call, never fold.
        self.assertEqual(_rule_choice(_spot(0.3958, 16 / 48), ACTIONS), "call")

    def test_weak_hand_still_folds(self):
        # Ten-high with no draw: the realization discount still applies.
        self.assertEqual(_rule_choice(_spot(0.12, 16 / 48), ACTIONS), "fold")

    def test_strong_hand_raises(self):
        # A set (very high equity) raises for value.
        self.assertIn("raise_to_", _rule_choice(_spot(0.85, 16 / 48), ACTIONS))


if __name__ == "__main__":
    unittest.main()
