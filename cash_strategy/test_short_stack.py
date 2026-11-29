import unittest
from unittest.mock import patch

from table.engine import Game
from .short_stack import action_context, decide_study, opening_frequency, position_of, tempered


def first_in(position, cards, depth=20):
    game = Game(6, 61, small_blind=5000, big_blind=10000, buy_in_bb=depth,
                rake_bps=500, rake_cap_bb=3)
    history = []
    while position_of(game.view(), game.actor) != position:
        history.append({"seat":game.actor, "chosen":"fold"})
        game.act("fold")
    view = game.view(observer=game.actor)
    view["preflop_history"] = history
    view["seats"][game.actor]["cards"] = cards
    return view


class ShortStackTests(unittest.TestCase):
    def test_position_depth_and_size(self):
        for depth,action in ((10,"raise_to_20000"),(20,"raise_to_22500")):
            early = decide_study(first_in("UTG", ["7s","6s"], depth),seed=15)
            late = decide_study(first_in("BTN", ["7s","6s"], depth),seed=15)
            self.assertEqual(early["action_weights"],{"fold":1.})
            self.assertEqual(late["raise_target"], action)
            self.assertAlmostEqual(late["action_weights"][action],.45 if depth==10 else 1.)
        self.assertTrue(all(opening_frequency("72o",p,10)==0 for p in ("UTG","HJ","CO","BTN","SB")))

    def test_randomization_only_on_boundary_and_replayable(self):
        view = first_in("UTG", ["Kc","9c"])
        outcomes = [decide_study(view, seed=i)["chosen"] for i in range(200)]
        self.assertEqual(len(set(outcomes)), 2)
        self.assertTrue(65 < outcomes.count("raise_to_22500") < 115)
        self.assertEqual(outcomes[12],decide_study(view, seed=12)["chosen"])
        self.assertEqual(decide_study(view,seed=3,temperature=0)["chosen"],"fold")
        for t in (0,.35,1):
            v=first_in("UTG", ["As","Ac"])
            self.assertEqual(decide_study(v,seed=5,temperature=t)["action_weights"],{"raise_to_22500":1.})
        self.assertEqual(tempered({"fold":.4,"call":.6},1e-100),{"call":1.0})

    def test_cash_rake_enters_the_cost_of_calling(self):
        game = Game(6,55,small_blind=5000,big_blind=10000,buy_in_bb=20,rake_bps=500,rake_cap_bb=3)
        history=[]
        for action in ("fold","fold","fold","raise_to_25000","fold"):
            history.append({"seat":game.actor,"chosen":action})
            game.act(action)
        v=game.view(observer=game.actor)
        v["preflop_history"]=history
        result=decide_study(v,seed=3)
        self.assertEqual(result["context"],"facing_open")
        self.assertEqual(result["opponent_range"],"late")
        self.assertAlmostEqual(result["pot_odds"],15000/(55000*.95),places=5)
        self.assertIsNotNone(result["range_equity"])

    def test_limp_and_reraise_need_distinct_context(self):
        g=Game(6,10,small_blind=50,big_blind=100,buy_in_bb=20)
        history=[]
        for move in ("call","raise_to_300","raise_to_800"):
            history.append({"seat":g.actor,"chosen":move})
            g.act(move)
            v=g.view(observer=g.actor)
            v["preflop_history"]=list(history)
            expected={"call":"isolation","raise_to_300":"facing_open","raise_to_800":"facing_reraise"}
            self.assertEqual(decide_study(v,seed=8)["context"],expected[move])
        self.assertEqual(action_context(v,100)[0],[4,5])

    def test_deeper_and_free_actions(self):
        deep=first_in("BTN",["4s","3d"],60)
        self.assertEqual(decide_study(deep,seed=1)["context"],"legacy_deep")
        for n in range(2,7):
            game=Game(n,620,small_blind=50,big_blind=100,buy_in_bb=10)
            while not game.done:
                view=game.view(observer=game.actor)
                plan=decide_study(view,seed=644)
                menu={a["id"] for a in view["legal"]}
                self.assertLessEqual(set(plan["action_weights"]),menu)
                self.assertAlmostEqual(sum(plan["action_weights"].values()),1)
                self.assertIn(plan["chosen"],menu)
                game.act(plan["chosen"])
