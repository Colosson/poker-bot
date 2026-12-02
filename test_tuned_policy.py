import unittest
from copy import deepcopy

from cash_strategy.studied_jev import family_action_draw, local_control
from cash_strategy.short_stack import decide_study
from table.engine import Game
from tuned_policy import decide_tuned, pressure_equities


def river_view(hole=("Ad","Qc")):
    # Public situation from hand 461: 180k on the river, 90k lead, raised to 270k.
    g=Game(2,91,small_blind=5000,big_blind=10000,buy_in_bb=160,rake_bps=500,rake_cap_bb=3)
    v=g.view(observer=0)
    v.update(street="river",board=["3s","4c","3h","9s","As"],actor=0,hero=0,seq=15,pot=540000,to_call=180000,
             legal=[dict(id="fold",amount=0),dict(id="call",amount=180000),dict(id="raise_to_630000",amount=630000)])
    for i,(bet,paid) in enumerate(((90000,180000),(270000,360000))):
        v["seats"][i].update(cards=list(hole) if i==0 else [], bet=bet,committed=paid,stack=1600000-paid,status="active")
    v["pressure_history"]=[dict(street="flop",seat=1,chosen="raise_to_22500"),
                           dict(street="turn",seat=1,chosen="raise_to_45000"),
                           dict(street="river",seat=0,chosen="raise_to_90000"),
                           dict(street="river",seat=1,chosen="raise_to_270000")]
    return v


class TunedPolicyTests(unittest.TestCase):
    def test_value_depends_on_calling_range(self):
        v=river_view()
        old=decide_study(v,seed=15)
        p=decide_tuned(v,seed=15)
        self.assertTrue(old["chosen"].startswith("raise_to_"))
        self.assertLess(p["continuing_range_equity"],old["eligible_equity"])
        # With the trainer's bluff prior at 12% the pressured range is wide
        # enough for two pair to pay the price (the old 3.5% prior folded).
        self.assertEqual(p["chosen"],"call")
        nuts=decide_tuned(river_view(("3c","3d")),seed=15)
        self.assertEqual(nuts["chosen"],"raise_to_630000")
        self.assertEqual(nuts["betting_range_equity"],1.)

    def test_public_only_and_consistent_sampling(self):
        v=river_view()
        original=deepcopy(v)
        a=decide_tuned(v,seed=457,trials=16)
        self.assertEqual(v,original)
        v["seats"][1]["cards"]=["5d","6d"]  # Synthetic checker places a sentinel outside the observation boundary.
        b=decide_tuned(v,seed=457,trials=16)
        self.assertEqual(a,b)
        self.assertEqual(a["chosen"],local_control(a,uniform_draw=family_action_draw(original,seed=457))["chosen"])

    def test_river_board_plays_and_ties_split(self):
        equities=pressure_equities(("2c","3h"),("As","Ks","Qs","Js","Ts"),True,1,1,48)
        for eq in equities:
            self.assertAlmostEqual(eq,.5)

    def test_deep_opening_remains_sized_in_real_chips(self):
        g=Game(6,99,small_blind=5000,big_blind=10000,buy_in_bb=100,rake_bps=500,rake_cap_bb=3)
        v=g.view(observer=g.actor)
        v["seats"][v["hero"]]["cards"]=["Ac","As"]
        plan=decide_tuned(v,seed=77)
        self.assertEqual(plan["context"],"deep_open")
        self.assertIn(plan["chosen"],{a["id"] for a in v["legal"]})
        self.assertLess(int(plan["chosen"][9:]),100000)
        v["seats"][v["hero"]]["cards"]=["7c","2d"]
        self.assertEqual(decide_tuned(v,seed=77)["chosen"],"fold")


if __name__=="__main__":
    unittest.main()
