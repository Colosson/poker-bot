import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cash_strategy import studied_jev as advisor
from cash_strategy.short_stack import decide_study
from experiments import postflop_ab as x


def echo_local(view,*,plan,seed,uniform_draw,temperature,model_share,mix_mode,**unused):
    assert view["street"] in x.STREETS
    assert set(plan["observed_rivals"][0]) <= {"hands","group","style","vpip","pfr","score","seat"}
    prior=advisor.family_weights(plan)
    pick=advisor.local_control(plan,uniform_draw=uniform_draw)["chosen"]
    raw=max(prior,key=prior.get)
    exact=advisor.apply_advice(prior,prior,raw,uniform_draw=uniform_draw,raise_target=plan["raise_target"])
    return dict(chosen=pick,local_family_weights=prior,local_raise_target=plan["raise_target"],
                applied_family_weights=exact["weights"],local_action_same_draw=pick,raw_jev_family=raw,
                jev_probabilities=prior,usage_known=True,input_tokens=89,output_tokens=12,
                fallback=None,provider_used=True,context=plan["context"],uniform_draw=uniform_draw,
                model_share=model_share,mix_mode=mix_mode,temperature=temperature,latency_ms=0)


class PostflopExperiment(unittest.TestCase):
    def test_pure_local_weights_and_prompt_whitelist(self):
        game=x.common.table(20,2)
        view=game.view(observer=game.actor)
        original=decide_study(view,seed=73,temperature=.35,trials=72)
        read={s["seat"]:dict(hands=40,style="unknown",score=.5,private="NO") for s in view["seats"]}
        assessed=x.assess(view,seed=73,reads=read)
        self.assertEqual(original["action_weights"],assessed["plan"]["action_weights"])
        self.assertFalse(assessed["eligible"])
        for r in assessed["plan"]["observed_rivals"]:
            self.assertNotIn("private",r)
            self.assertNotEqual(r["seat"],view["hero"])

    def test_noop_full_hands_and_read_only_advice(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(x,"WARM",4), patch.object(x,"B",50):
            x.lineup.cache_clear()
            try:
                results=x.live(temp,blocks=4,sender=echo_local)
                self.assertEqual(results["status"],"complete")
                self.assertEqual(results["overall"]["control"]["hands"],240)
                self.assertEqual(results["overall"]["challenger"]["changed"],0)
                self.assertGreater(results["usage"]["ok"],0)
                self.assertEqual(results["overall"]["paired_ci99_bb100"],[0,0])
                self.assertEqual(sum(results["initial_flop_group_counts"].values()),240)
                calls=[]
                def inspect(**ctx):
                    self.assertIn(ctx["game"].street,x.STREETS)
                    self.assertEqual(ctx["game"].seq,ctx["seq"])
                    self.assertEqual(ctx["game"].actor,ctx["hero"])
                    self.assertEqual(ctx["view"]["preflop_history"],list(ctx["history"]))
                    self.assertNotIn("opponent_reads",ctx["view"])
                    calls.append(ctx["seq"])
                with x.ReceiptReader(Path(temp)/"ab.sqlite3") as reader:
                    for d,f in x.STRATA:
                        for i in range(4):
                            for h in range(6):
                                x.play(d,f,i,h,x.HOLDOUT,meter=reader,on_advice=inspect)
                self.assertEqual(len(calls),results["usage"]["ok"])
                with self.assertRaisesRegex(ValueError,"Missing or mismatched"):
                    with x.ReceiptReader(Path(temp)/"ab.sqlite3") as reader:
                        reader.decision((10,12345,0,1),{}, {},1,.1)
            finally:
                x.lineup.cache_clear()


if __name__=="__main__":
    unittest.main()
