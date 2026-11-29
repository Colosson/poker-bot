import random
import unittest

from table.engine import Game, effective_stack, pot_rake, rake_allocation, rank_hand


def menu(game):
    return [option["id"] for option in game.view()["legal"]]


def deal_board(game, board):
    """Supply the known, distinct river runout and burn cards for payout tests."""
    flop1, flop2, flop3, turn, river = board.split()
    game._deck = list(reversed(["3d", flop1, flop2, flop3, "4d", turn, "5d", river]))


class Ranks(unittest.TestCase):
    def test_order_of_categories_and_kickers(self):
        ordered = [
            "As Jd 9s 7h 3c", "As Ad 9s 7h 3c", "As Ad 9s 9h 3c",
            "As Ad Ah 7h 3c", "As 2d 3s 4h 5c", "3s 4s 5s 6s 8s",
            "Ks Kh Kc As Ad Ah 2c", "Ks Kh Kc Kd As Ad 2c", "As 2s 3s 4s 5s",
        ]
        actual = [rank_hand(cards.split()) for cards in ordered]
        self.assertEqual([rank[0] for rank in actual], list(range(9)))
        self.assertEqual(actual, sorted(actual))
        self.assertEqual(actual[6], (6, 14, 13))
        self.assertEqual(rank_hand("As Ad Kd Kh Qc Qh 2d".split()), (2, 14, 13, 12))
        self.assertGreater(rank_hand("Ks Kh Qc Qd 8s".split()), rank_hand("Kc Kd Qh Qs 6d".split()))
        self.assertGreater(rank_hand("2s 3c 4h 5d 6s".split()), actual[4])
        self.assertEqual(rank_hand("2s 3s 5s 8s 9s Js Qs".split()), (5, 12, 11, 9, 8, 5))


class Betting(unittest.TestCase):
    def test_heads_up_blinds_order_privacy_and_uncontested_pot(self):
        game = Game(2, 17)
        first = game.view()
        self.assertEqual((first["actor"], first["button"], first["pot"]), (0, 0, 3))
        self.assertEqual(first["seats"][1]["cards"], [])
        self.assertEqual(game.view(observer=1)["seats"][0]["cards"], [])
        game.act("call")
        self.assertEqual(game.actor, 1)
        game.act("check")
        self.assertEqual((game.actor, game.street), (1, "flop"))
        game.act("raise_to_20")
        end = game.act("fold")
        self.assertEqual((end["final_pot"], end["refunds"], end["payouts"]), (4, [0, 20], [0, 4]))
        self.assertEqual(end["seats"][1]["cards"], [])
        self.assertEqual((end["actor"], end["street"], end["pot"]), (None, "ended", 0))
        self.assertEqual(game.next_hand()["button"], 1)
        self.assertEqual(game.view()["seats"][1]["start_stack"], 202)

    def test_short_raise_does_not_reopen_to_prior_actor(self):
        game = Game(3, 24, [200, 14, 200])
        game.act("raise_to_10")
        game.act("raise_to_14")
        game.act("call")
        self.assertEqual((game.actor, game.view()["to_call"]), (0, 4))
        self.assertEqual(menu(game), ["fold", "call"])
        before = game.view()
        with self.assertRaises(ValueError):
            game.act("raise_to_22")
        self.assertEqual(before, game.view())

    def test_cumulative_short_raises_reopen_for_earlier_bettor(self):
        game = Game(5, 2, [14, 18, 200, 200, 200])
        for action in ("raise_to_10", "call", "raise_to_14", "raise_to_18", "call"):
            game.act(action)
        self.assertEqual(game.actor, 3)
        self.assertEqual(game.view()["min_raise_to"], 26)
        game.act("raise_to_27")  # An arbitrary legal raise outside the buttons.
        self.assertEqual(game.view()["min_raise_to"], 36)

    def test_short_blind_preserves_nominal_open_when_multiway(self):
        game = Game(3, 5, [10, 10, 1])
        view = game.view()
        self.assertEqual((view["actor"], view["to_call"], view["min_raise_to"]), (0, 2, 4))
        game.act("fold")
        self.assertTrue(game.done)  # The small blind already covered the short BB.
        self.assertEqual(game.final_pot, 2)
        self.assertEqual(sum(s.stack for s in game.seats), 21)

    def test_all_in_blinds_automatic_runout_and_rebuys(self):
        game = Game(2, 71, [1, 2])
        view = game.view()
        self.assertEqual((view["done"], view["final_pot"], len(view["board"])), (True, 2, 5))
        self.assertEqual(view["refunds"], [0, 1])
        prior = [s.stack for s in game.seats]
        nxt = game.next_hand(n=4)
        self.assertEqual([s["start_stack"] for s in nxt["seats"]], [s or 200 for s in prior] + [200, 200])
        with self.assertRaises(ValueError):
            game.next_hand(n=2)

    def test_side_pots_for_different_stack_sizes(self):
        game = Game(3, 31, [20, 50, 100])
        for seat, cards in zip(game.seats, ["As Ah", "Ks Kh", "Qs Qh"]):
            seat.cards = cards.split()
        deal_board(game, "2c 4h 6s 8d Jc")
        game.act("raise_to_20")
        game.act("raise_to_50")
        self.assertEqual(menu(game), ["fold", "call"])
        end = game.act("call")
        self.assertEqual(end["payouts"], [60, 60, 0])
        self.assertEqual([s["stack"] for s in end["seats"]], [60, 60, 50])
        self.assertEqual(end["final_pot"], 120)
        self.assertTrue(all(len(s["cards"]) == 2 for s in end["seats"]))

    def test_odd_chip_left_of_button_and_folded_cards_stay_hidden(self):
        game = Game(3, 4)
        for seat, cards in zip(game.seats, ["3h 4h", "5h 6h", "7h 8h"]):
            seat.cards = cards.split()
        deal_board(game, "As Ks Qs Js Ts")
        game.act("call")
        game.act("fold")
        while not game.done:
            game.act("check")
        self.assertEqual(game.payouts, [2, 0, 3])
        self.assertEqual(game.view()["seats"][1]["cards"], [])

    def test_invalid_actions_leave_state_unchanged(self):
        game = Game(3, 14)
        before = game.view()
        for invalid in ("raise_to_3", "raise_to_201", "raise_to_-7", "raise_to_03", "check", "invalid"):
            with self.assertRaises(ValueError):
                game.act(invalid)
            self.assertEqual(game.view(), before)

    def test_seeded_legal_play_conserves_every_chip_and_terminates(self):
        for seed in range(125):
            rng = random.Random(seed)
            n = rng.randint(2, 6)
            stacks = [rng.randint(1, 35) for _ in range(n)]
            game = Game(n, seed, stacks)
            replay = Game(n, seed, stacks)
            while not game.done:
                view = game.view()
                self.assertEqual(view, replay.view())
                self.assertEqual(sum(s["stack"] for s in view["seats"]) + view["pot"], sum(stacks))
                self.assertLess(view["seq"], 200)
                choice = rng.choice(menu(game))
                game.act(choice)
                replay.act(choice)
            self.assertEqual(game.view(), replay.view())
            self.assertEqual(sum(s.stack for s in game.seats), sum(stacks))
            self.assertEqual(sum(game.payouts), game.final_pot)


class CashTerms(unittest.TestCase):
    def test_configured_blinds_depth_rebuy_and_effective_stack(self):
        game = Game(3, 2, [400, 700, 1300], small_blind=25, big_blind=50, buy_in_bb=80)
        view = game.view()
        self.assertEqual((view["small_blind_amount"], view["big_blind_amount"], view["buy_in"]), (25, 50, 4000))
        self.assertEqual(([s["bet"] for s in view["seats"]], view["min_raise_to"]), ([0, 25, 50], 100))
        self.assertEqual(effective_stack(view, 0, 2), 400)
        game.act("call")
        game.act("call")
        game.act("check")
        self.assertEqual(game.view()["min_raise_to"], 50)
        self.assertEqual(effective_stack(game.view(), 0, 2), 350)
        while not game.done:
            game.act("check")
        self.assertEqual(effective_stack(game.view(), 0, 2), 0)
        self.assertEqual(game.next_hand(n=4)["seats"][3]["start_stack"], 4000)
        defaults = Game(2, 1, small_blind=50, big_blind=100, buy_in_bb=30)
        self.assertEqual(defaults.start_stacks, [3000, 3000])

    def test_cap_rounding_and_allocation(self):
        self.assertEqual([pot_rake(p, 500, 100) for p in (10, 20, 30, 50)], [0, 1, 2, 2])
        self.assertEqual(pot_rake(1000, 1000, 7), 7)
        self.assertEqual(rake_allocation({"main": 60, "side": 60}, 7), {"main": 4, "side": 3})
        self.assertEqual(rake_allocation({"main": 30, "side": 80}, 4), {"main": 1, "side": 3})
        with self.assertRaises(ValueError):
            rake_allocation({"main": 12}, 13)
        for terms in ({"small_blind": 0}, {"small_blind": 3, "big_blind": 2},
                      {"buy_in_bb": 0}, {"rake_bps": -1}, {"rake_bps": 10001},
                      {"rake_cap_bb": float("nan")}, {"rake_cap_bb": -1}):
            with self.assertRaises(ValueError):
                Game(2, 1, **terms)

    def test_no_flop_no_drop_despite_multiple_raises(self):
        game = Game(2, 32, small_blind=50, big_blind=100, rake_bps=500, rake_cap_bb=2)
        game.act("raise_to_500")
        game.act("raise_to_1500")
        end = game.act("fold")
        self.assertEqual((end["final_pot"], end["refunds"], end["rake"]), (1000, [0, 1000], 0))
        self.assertEqual(end["payouts"], [0, 1000])

    def test_postflop_fold_charges_only_matched_chips(self):
        game = Game(2, 16, small_blind=50, big_blind=100, rake_bps=500)
        for action in ("call", "check", "raise_to_800"):
            game.act(action)
        end = game.act("fold")
        self.assertEqual((end["refunds"], end["final_pot"], end["rake"]), ([0, 800], 200, 10))
        self.assertEqual(end["payouts"], [0, 190])
        self.assertEqual(sum(s["stack"] for s in end["seats"]) + end["rake"], 20000)

    def test_three_way_all_in_capped_once_across_main_and_side(self):
        game = Game(3, 31, [20, 50, 100], rake_bps=1000, rake_cap_bb=3.5)
        for seat, cards in zip(game.seats, ["As Ah", "Ks Kh", "Qs Qh"]):
            seat.cards = cards.split()
        deal_board(game, "2c 4h 6s 8d Jc")
        game.act("raise_to_20")
        game.act("raise_to_50")
        end = game.act("call")
        self.assertEqual((end["final_pot"], end["rake"], end["payouts"]), (120, 7, [56, 57, 0]))
        self.assertEqual([s["stack"] for s in end["seats"]], [56, 57, 50])
        self.assertEqual(sum(s["stack"]-s["start_stack"] for s in end["seats"]), -7)

    def test_dead_money_does_not_create_extra_odd_chips_for_a_tie(self):
        game = Game(5, 17)
        for seat, holes in zip(game.seats, ["2s 3s", "2c 3c", "6h 7h", "6s 7s", "8d 9d"]):
            seat.cards = holes.split()
        deal_board(game, "Ah Kh Qh Jh Th")
        for action in ("raise_to_5", "call", "call", "fold", "fold", "check", "check",
                       "raise_to_5", "call", "fold"):
            game.act(action)
        while not game.done:
            game.act("check")
        self.assertEqual(game.payouts, [14, 0, 0, 14, 0])

    def test_conservation_in_random_raked_hands(self):
        rng = random.Random(3412)
        for seed in range(300):
            n = rng.randrange(2, 7)
            stacks = [rng.randrange(1, 4000) for _ in range(n)]
            game = Game(n, seed, stacks, small_blind=25, big_blind=50, rake_bps=475, rake_cap_bb=2.5)
            while not game.done:
                game.act(rng.choice(menu(game)))
            self.assertEqual(sum(s.stack for s in game.seats) + game.rake, sum(stacks))
            self.assertEqual(sum(game.payouts) + game.rake, game.final_pot)
            self.assertLessEqual(game.rake, 125)
            if not game.board:
                self.assertEqual(game.rake, 0)


if __name__ == "__main__":
    unittest.main()
