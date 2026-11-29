import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from experiments import tuned_validation as study
from experiments.postflop_advice import assess


class Validation(unittest.TestCase):
    def test_thresholds_and_unsupported_draw(self):
        self.assertEqual([study.bucket(x) for x in (10,10.1,20,30,31,100,100.1)],
                         ["up_to_10","10_to_20","10_to_20","20_to_30","30_to_100","30_to_100","over_100"])
        with self.assertRaises(ValueError):
            study.draw_from_plan(dict(action_weights={"fold":.6,"raise_to_12":.4},raise_target="raise_to_12"),{"fold"},.5)
        with self.assertRaises(ValueError):
            study.draw_from_plan(dict(action_weights={"fold":.2},raise_target=None),{"fold"},.5)

    def test_candidate_contract_with_local_standin(self):
        def identical(view,*,seed,reads,temperature,trials):
            self.assertEqual(len(view["pressure_history"]),view["seq"])
            self.assertTrue(all(set(a)=={"chosen","seat","street"} for a in view["pressure_history"]))
            base=assess(view,seed=seed,reads=reads,temperature=temperature,trials=trials)
            return {**base["plan"],"chosen":base["local"]}
        fake=types.SimpleNamespace(decide_tuned=identical)
        # Explicit test-only seeds; the evaluation streams are never opened.
        with patch.dict(sys.modules,{"tuned_policy":fake}):
            a=study.fixed_arm(10,2,"control",73411,False)
            b=study.fixed_arm(10,2,"candidate",73411,False)
        self.assertEqual(study.plain(a),study.plain(b))
        def invalid(*args,**kwargs):
            result=identical(*args,**kwargs)
            return {**result,"chosen":"not_a_legal_action"}
        with patch.dict(sys.modules,{"tuned_policy":types.SimpleNamespace(decide_tuned=invalid)}):
            with self.assertRaisesRegex(ValueError,"draw or position"):
                study.fixed_arm(10,2,"candidate",73411,False)

    def test_placebo_idempotency_and_cash_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=study.run(tmp,placebo=True,workers=1)
            with patch.object(study,"pair",side_effect=AssertionError("Unexpected rerun")):
                b=study.run(tmp,placebo=True,workers=1)
            self.assertEqual(a["cash"],b["cash"])
            c=b["cash"]["control"]["overall"]
            self.assertEqual(c["ending_stack"]-2*study.ENTRY-c["extra_deposits"],c["net_chips"])
            self.assertEqual(c["hands"],60)
            self.assertEqual(b["fixed"]["ci95_bb100"],[0,0])
            for unit in (a["fixed"],a["cash"]):
                self.assertEqual(unit["units_candidate_ahead"]+unit["units_candidate_behind"],0)
                self.assertEqual(unit["control"],unit["candidate"])


if __name__=="__main__":
    unittest.main()
