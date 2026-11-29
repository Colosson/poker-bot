import unittest

from experiments.cash_opponents import STYLES, choose_opponent, measure_styles
from table.engine import Game


class PrivateSeat(dict):
    def __getitem__(self, key):
        if key == "cards":
            raise AssertionError("Opponent policy read another player's private cards")
        return super().__getitem__(key)

    def get(self, key, default=None):
        if key == "cards":
            raise AssertionError("Opponent policy read another player's private cards")
        return super().get(key, default)


class CashOpponents(unittest.TestCase):
    def test_no_rival_cards_are_read_on_any_street(self):
        game = Game(3, 19)
        streets = set()
        while not game.done:
            view = game.view(observer=game.actor)
            for i, seat in enumerate(view["seats"]):
                if i != game.actor:
                    view["seats"][i] = PrivateSeat(seat)
            streets.add(view["street"])
            ids = {a["id"] for a in view["legal"]}
            for style in STYLES:
                action = choose_opponent(view, 887, style)
                self.assertIn(action, ids)
                self.assertEqual(action, choose_opponent(view, 887, style))
            game.act("check" if "check" in ids else "call")
        self.assertEqual(streets, {"preflop", "flop", "turn", "river"})

    def test_button_range_is_wider_than_first_to_act(self):
        game = Game(6, 10, small_blind=50, big_blind=100)
        early = game.view(observer=game.actor)
        for _ in range(3):
            game.act("fold")
        button = game.view(observer=game.actor)
        self.assertEqual(button["actor"], button["button"])
        for view in (early, button):
            view["seats"][view["actor"]]["cards"] = ["9s", "8s"]
        early_entries = sum(choose_opponent(early, i, "tight_aggressive") != "fold" for i in range(20))
        late_entries = sum(choose_opponent(button, i, "tight_aggressive") != "fold" for i in range(20))
        self.assertGreater(late_entries, early_entries + 10)

    def test_short_stack_shove_and_forced_all_in_runout(self):
        game = Game(3, 99, stacks=[1200, 450, 5000], small_blind=50, big_blind=100)
        view = game.view(observer=game.actor)
        view["seats"][game.actor]["cards"] = ["Ah", "Ac"]
        for style in STYLES:
            self.assertEqual(choose_opponent(view, 228, style), "raise_to_1200")
        short = Game(2, 9, stacks=[100, 4500], small_blind=50, big_blind=100)
        view = short.view(observer=short.actor)
        view["seats"][short.actor]["cards"] = ["Ah", "Ac"]
        for style in STYLES:
            self.assertEqual(choose_opponent(view, 882, style), "call")
        short.act("call")
        self.assertTrue(short.done)
        with self.assertRaises(ValueError):
            choose_opponent(short.view(), 882, STYLES[0])

    def test_board_playing_river_never_bluffs_at_the_tie(self):
        game = Game(2, 32)
        while game.street != "river":
            legal = {a["id"] for a in game.view()["legal"]}
            game.act("check" if "check" in legal else "call")
        for expected in ("check", "call"):
            view = game.view(observer=game.actor)
            view["board"] = ["As", "Ks", "Qs", "Js", "Ts"]
            view["seats"][game.actor]["cards"] = ["5h", "3d"]
            for style in STYLES:
                self.assertEqual(choose_opponent(view, 801, style), expected)
            if expected == "check":
                game.act("raise_to_2")

    def test_synthetic_styles_have_separable_opening_and_postflop_tendencies(self):
        result = measure_styles(hands=150, seats=6, seed=731290)
        tight, passive, aggressive = (result[style] for style in STYLES)
        self.assertEqual([s["dealt"] for s in (tight, passive, aggressive)], [300, 300, 300])
        self.assertLess(tight["vpip_pct"], passive["vpip_pct"])
        self.assertLess(passive["pfr_pct"], aggressive["pfr_pct"])
        self.assertLess(passive["postflop_bet_raise_pct"], aggressive["postflop_bet_raise_pct"])

    def test_requires_actors_own_view_and_known_style(self):
        game = Game(6, 8)
        with self.assertRaises(ValueError):
            choose_opponent(game.view(), 3, STYLES[0])
        with self.assertRaises(ValueError):
            choose_opponent(game.view(observer=game.actor), 3, "unknown")


if __name__ == "__main__":
    unittest.main()
