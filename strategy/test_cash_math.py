import itertools
import unittest
from unittest.mock import patch

from table.engine import DECK, Game, rank_hand
from strategy import cash_math, policy


class CashMathTests(unittest.TestCase):
    def test_flush_and_straight_overlap_clean_and_two_cards(self):
        draw = cash_math.draw_features(("9h", "8h"), ("7h", "6h", "2c"))
        self.assertEqual(draw["outs"], 15)  # 9 hearts + 8 straight cards - 2 overlapping.
        self.assertAlmostEqual(draw["p_next"], 15 / 47, places=5)
        self.assertAlmostEqual(draw["p_fixed_by_river"], 1 - 32/47 * 31/46, places=5)
        self.assertLess(draw["unbeatable_next"], draw["outs"])
        flop = cash_math.draw_features(("Ah", "Kh"), ("2h", "7h", "Qc"))
        self.assertEqual((flop["outs"], flop["unbeatable_next"]), (9, 8))
        self.assertAlmostEqual(flop["p_unbeatable_next"], 8/47, places=5)
        turn = cash_math.draw_features(("Ah", "Kh"), ("2h", "7h", "Qc", "9s"))
        self.assertAlmostEqual(turn["p_next"], 9/46, places=5)
        self.assertEqual(turn["p_next"], turn["p_fixed_by_river"])

    def test_board_only_hand_does_not_count_as_personal_draw(self):
        self.assertIsNone(cash_math.draw_features(("2c","3d"), ("Ah","Kd","Qc","Js")))
        self.assertIsNone(cash_math.draw_features(("Ah","Kh"), ()))

    def test_clean_card_classification_matches_all_legal_opponent_hands(self):
        for hole, board in [
            (("Ah","Kh"), ("2h","7h","Qc","Qh")),  # Paired board.
            (("Ah","Kh"), ("2h","7h","Qc","4h")),
            (("Ah","Kh"), ("2h","3h","7c","4h")),  # Rivals can make a straight flush.
            (("9d","8d"), ("7s","6c","5h","2s")),
            (("As","Ks"), ("Qs","Js","5h","Ts")),
            (("9h","8h"), ("7s","6c","5d","Kd","2s")),
        ]:
            made = rank_hand(hole + board)
            available = [card for card in DECK if card not in hole + board]
            exact = any(rank_hand(pair + board) > made for pair in itertools.combinations(available, 2))
            self.assertEqual(cash_math._can_beat_draw(hole, board, made), exact)

    def test_fee_apportioned_across_all_pots_excluding_refunds(self):
        # Hero matches 10 and contests the main pot with both live opponents;
        # the unmatched 40 is returned to the deep seat. Folded chips count.
        seats = [dict(seat=i, stack=st, committed=c, bet=c, status=status)
                 for i, (st,c,status) in enumerate([(10,0,"active"),(0,10,"all_in"),
                                                      (100,90,"active"),(0,50,"folded")])]
        view = {"seats":seats, "pot":150, "rake_bps":1000,"rake_cap":7}
        layers, fee = cash_math.pots_on_call(view,seats[0],10)
        # Four contributors at 10 (40 gross), two contribute 40 more (80).
        # Seven chips allocated as 2 on main, 5 on the side.
        self.assertEqual((layers, fee), ([(40,38,2)],7))

    def test_different_showdown_shares_by_pot_and_river_odds(self):
        game = Game(3, 8)
        view = game.view(observer=game.actor)
        hero = view["hero"]
        view.update(board=["Ts","Js","Qs","Ks","As"], street="river",
                    rake_bps=1000, rake_cap=8, pot=65,
                    legal=[dict(id="call",label="Igualar",amount=20)])
        # Old commitments 10, 10, 45. Hero moves to 30 against 10 and 45.
        for offset, (paid, balance, status) in enumerate(((10,20,"active"),(10,0,"all_in"),(45,20,"active"))):
            i=(hero + offset) % 3
            view["seats"][i].update(committed=paid,bet=paid,stack=balance,status=status,
                                     cards=["2d","3h"] if offset==0 else [])
        facts=policy._facts(view,7)
        # Main net 27 split 3 ways, net side 36 split 2 ways.
        self.assertEqual(facts["eligible_pot_on_call"],70)
        self.assertEqual(facts["projected_rake"],7)
        self.assertEqual(facts["eligible_net"],63)
        self.assertAlmostEqual(facts["equity_vs_random"],1/3,places=5)
        self.assertAlmostEqual(facts["eligible_equity"],27/63,places=5)
        self.assertAlmostEqual(facts["call_pot_odds"],20/63,places=5)
        self.assertEqual(facts["checkdown_ev_chips"],7)

    def test_position_and_depth_move_rules_without_hidden_information(self):
        game = Game(2, 51)
        view = game.view(observer=game.actor)
        facts=policy._facts(view,9)
        self.assertEqual(facts["position"],"BTN/SB")
        self.assertEqual(facts["postflop_position_share"],1)
        facts.update(eligible_equity=.35, call_pot_odds=.30,street="flop",rival_depths=[[1,100,15]])
        actions=[dict(id="call",amount=2),dict(id="fold",amount=0)]
        self.assertEqual(policy._rule_choice(facts, actions),"call")
        facts["postflop_position_share"]=0
        self.assertEqual(policy._rule_choice(facts, actions),"fold")
        facts["rival_depths"]=[[1,2,0]]
        self.assertEqual(policy._rule_choice(facts, actions),"call")

    def test_uncharged_preflop_fold_and_projected_checkdown_are_distinct(self):
        game = Game(2, 7, stacks=[1000,1000],small_blind=25,big_blind=50,
                    rake_bps=500,rake_cap_bb=.08)
        view = game.view(observer=game.actor)
        facts = policy._facts(view,1)
        self.assertEqual(view["rake"],0)
        self.assertEqual(facts["eligible_net"],96)
        self.assertEqual(facts["projected_rake"],4)
        self.assertEqual(facts["bb"],50)
        self.assertAlmostEqual(facts["call_pot_odds"],25/96,places=5)
        game.act("fold")
        self.assertEqual(game.view()["rake"],0)

    def test_zero_net_pot_even_with_unbeatable_hand(self):
        game = Game(2, 53, rake_bps=10000, rake_cap_bb=1000)
        view = game.view(observer=game.actor)
        view.update(street="river", board=["Ts", "Js", "Qs", "2d", "3c"], pot=22)
        hero, rival = view["seats"][view["hero"]], view["seats"][1 - view["hero"]]
        hero.update(cards=["As", "Ks"], stack=2, committed=10, bet=0)
        rival.update(stack=0, committed=12, bet=2, status="all_in")
        view["legal"] = [{"id": "fold", "label": "Retirarse", "amount": 0},
                         {"id": "call", "label": "Igualar", "amount": 2}]
        result = policy.decide(view, trials=8)
        self.assertEqual(result["equity"], 1)
        self.assertEqual(result["checkdown_ev_chips"], -2)
        self.assertIsNone(result["pot_odds"])
        self.assertEqual(result["chosen"], "fold")

        rival.update(stack=2, committed=10, bet=0, status="active")
        view.update(pot=20, legal=[{"id": "check", "label": "Pasar", "amount": 0},
                                   {"id": "raise_to_2", "label": "Apostar", "amount": 2}])
        free = policy.decide(view, trials=8)
        self.assertEqual(free["pot_odds"], 0)
        self.assertEqual(free["chosen"], "check")

    def test_projected_actor_without_money_in_pot_can_still_contest(self):
        game=Game(6,10)
        view=game.view(observer=game.actor)
        hero=view["seats"][view["hero"]]
        pots, fee=cash_math.pots_on_call(view, hero, view["to_call"])
        self.assertEqual(pots,[(5,5,5)])
        self.assertEqual(fee,0)
        with patch.object(policy,"lookup",side_effect=lambda cards,n:1/(n+1)) as lookup:
            facts=policy._facts(view,3,cache_equity=False)
        self.assertEqual(lookup.call_count,5)
        self.assertAlmostEqual(facts["eligible_equity"],1/6,places=5)


if __name__=="__main__":
    unittest.main()
