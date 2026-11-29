import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cash_strategy.studied_jev import family_weights, local_control
from experiments.train_value_sizing import fit_cell, run
import value_sizing as sizing


def public_view():
    return dict(street="flop", actor=0, hero=0, pot=40000, to_call=0, big_blind_amount=10000,
                button=0, board=["Ks","7d","2c"],
                seats=[dict(seat=i, stack=180000, start_stack=200000, committed=20000,
                            bet=0, status="active" if i<2 else "folded",
                            cards=["Kd","Ac"] if i==0 else []) for i in range(6)],
                legal=[dict(id="check",amount=0)]+[dict(id=f"raise_to_{n}",amount=n)
                                                  for n in (10000,20000,40000,180000)])


class ValueSizingTest(unittest.TestCase):
    def test_private_contribution(self):
        for hand,board,expected in (
                ("Ah Qs","Ad 7s 4h","top_pair_overpair"), ("Kh Kc","Qd 8h 2c","top_pair_overpair"),
                ("Jh Js","Ac 8h 2c",None), ("Kh Qs","Ks 9d 9h","top_pair_overpair"),
                ("Ks 9c","Kd 9h 3c","two_pair_plus"), ("8s 8c","Kd 8h 3c","two_pair_plus"),
                ("Ah Kd","6s 6c 4h 4c 2h",None), ("Ah Kd","6s 6c 6h 6d",None),
                ("4h 2h","As Kc Qs Jh Td",None), ("Qs 2h","As Ks 8s 5s 3s","two_pair_plus")):
            self.assertEqual(sizing.value_class(hand.split(),board.split()),expected,(hand,board))

    def test_only_changes_supported_size(self):
        view=public_view()
        plan=dict(chosen="raise_to_20000",raise_target="raise_to_20000",action_weights={"check":.18,"raise_to_20000":.82})
        original=copy.deepcopy(plan)
        key=sizing.features(view,plan)["key"]
        self.assertEqual(key,"20|IP|top_pair_overpair|HU")
        with patch.object(sizing,"_parameters",return_value={key:dict(selected="pot",spr_range=[0,10])}):
            out=sizing.apply_value_sizing(view,plan)
        self.assertEqual(out["chosen"],"raise_to_40000")
        self.assertEqual(out["raise_target"],"raise_to_40000")
        self.assertEqual(family_weights(out),family_weights(plan))
        self.assertEqual(local_control(out,uniform_draw=.2)["chosen"],"raise_to_40000")
        self.assertEqual(out["value_sizing"]["applied"],True)
        self.assertEqual(plan,original)
        # No new bet family on a check-only plan, and no first-bet evidence when facing pressure.
        checkonly=dict(plan,action_weights={"check":1},chosen="check")
        self.assertIs(sizing.apply_value_sizing(view,checkonly),checkonly)
        self.assertIs(sizing.apply_value_sizing(dict(view,to_call=10000),plan),plan)
        view["button"]=1
        self.assertIn("|OOP|",sizing.features(view,plan)["key"])

    def test_thresholds_use_deals_and_check_cannot_be_promoted(self):
        options=dict(check="check",minimum="small",half_pot="base",pot="pot",all_in="jam")
        ev=dict(check=(5,0,0),minimum=(1,0,0),half_pot=(0,0,0),pot=(-3,0,0),all_in=(-1,0,0))
        row=dict(spr=2,options=options,standard="base",results=ev,standard_ev_bb=0,street="flop")
        sparse,_=fit_cell([row]*8)
        self.assertIsNone(sparse["selected"])
        supported,atlas=fit_cell([row]*24)
        self.assertEqual(supported["selected"],"minimum")
        self.assertEqual(atlas["action_comparison"]["half_pot"]["changed_spots"],0)
        self.assertEqual(atlas["action_comparison"]["check"]["mean_bb"],5)

    def test_local_trainer_reproducible(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)
            first=run(blocks=24,draws=2,workers=1,output=directory,params=directory/"params.json")
            other=run(blocks=24,draws=2,workers=1,output=directory,params=directory/"params.json")
        self.assertEqual(first,other)
        self.assertGreater(first["distinct_deals_with_spot"],0)
        self.assertEqual(first["api_calls"],0)
        self.assertEqual(first["selected_cells"],0)

if __name__=="__main__":
    unittest.main()
