"""Offline tests for gated advice, public prompt features and independent paired comparisons."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cash_strategy import studied_jev as base
from experiments import postflop_ab as ab
import tuned_advice as tune
import tuned_advice_shadow as shadow
from strategy import policy


def spot():
    game=ab.common.table(20,9004)
    while game.street=="preflop":
        game.act("check" if not game.view()["to_call"] else "call")
    view=game.view(observer=game.actor)
    size=next(a["id"] for a in view["legal"] if a["id"].startswith("raise_to_"))
    plan=dict(chosen="check",action_weights={"check":.18,size:.82},raise_target=size,position="BB",
              context="postflop",hand_class="AKs",effective_bb=20,equity=.48,eligible_equity=.47,pot_odds=0,
              observed_rivals=[{"seat":4,"style":"unknown","hands":48,"assigned_type":"hidden"}])
    return view,plan


class TunedAdviceTests(unittest.TestCase):
    def test_group_fit_cross_cluster_and_minimum(self):
        rows=[]
        for block in range(25):
            for group,slope in zip(tune.GROUPS,(1.,-1.)):
                rows.append(dict(group=group,depth=10,focal="f",block=block,full_weight_gain_bb=slope))
        result=tune.fit(rows)
        self.assertEqual(result[tune.GROUPS[0]]["model_share"],.25)
        self.assertEqual(result[tune.GROUPS[1]]["model_share"],0)
        repeated=[{**row,"block":0} for row in rows]
        self.assertEqual(tune.fit(repeated)[tune.GROUPS[0]]["model_share"],0)
        self.assertEqual(tune.fold(rows[0]),tune.fold(rows[1]))
        self.assertTrue(tune.GROUPS[0]!=tune.group(.28))

    def test_zero_release_and_public_context(self):
        view,plan=spot()
        with patch.object(policy,"_post",side_effect=AssertionError("no provider")):
            result=tune.decide_calibrated(view,plan=plan,seed=17,uniform_draw=.19)
        self.assertEqual(result["chosen"],plan["raise_target"])
        self.assertFalse(result["request_attempted"])
        body=tune.prompt(view,plan,["raise","check"],"context")
        self.assertEqual(list(body["questions"]["family"]["criteria"]),["raise","check"])
        self.assertEqual(body["state"]["equal_share_reference"],round(1/6,4))
        tamper=copy.deepcopy(view)
        tamper["future_board"]=["Ac"]
        for s in tamper["seats"]:
            if s["seat"]!=view["hero"]:
                s["cards"]=["Ah","Ad"]
        self.assertEqual(body,tune.prompt(tamper,plan,["raise","check"],"context"))
        self.assertNotIn("assigned_type",json.dumps(body))
        self.assertNotIn("equal_share_reference",tune.prompt(view,plan,["raise","check"],"historical")["state"])
        self.assertEqual(tune.model_share_for({**view,"street":"preflop"},plan),0)

    def test_two_prompt_receipts_resume_without_duplicate_and_match_q(self):
        view,plan=spot()
        fingerprint={"fake":"no network"}
        focal=list(ab.FAMILIES)
        rows=[]
        for depth in (10,20):
            for family in focal:
                for i in range(4 if family==focal[-1] else 5):
                    rows.append(dict(spot=len(rows),depth=depth,focal=family,block=i,hero=view["hero"],seq=view["seq"],
                                     plan=plan,view=view,seed=len(rows)+10,uniform_draw=.3,
                                     local=plan["raise_target"],q={"bet_minus_check_bb":1.,"paired_mc_se_bb":.1}))
        def post(body,key,timeout):
            raw=json.loads(body)
            p=.8 if "equal_share_reference" in raw["state"] else .3
            return {"model":policy.MODEL,"usage":{"input_tokens":700,"output_tokens":31},"answers":{"family":{
                "type":"choice","choice":"raise" if p>.5 else "check","confidence":.3,
                "probabilities":{"raise":p,"check":1-p}}}}
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ",{"TYPESAFE_API_KEY":"fake"}), \
                patch.object(shadow,"stamp",return_value=fingerprint), patch.object(policy,"_post",side_effect=post) as api:
            path=Path(tmp)
            ab.common.save_json(path/shadow.BANK,{"sources":fingerprint,"expected_calls":96,"rows":rows})
            ab.common.save_json(path/"cotizacion-sombra.json",{"bank_sha256":shadow.sha((path/shadow.BANK).read_bytes())})
            def simulated(*a,**kw): return tune.send_shadow(*a,**kw)
            result=shadow.live(path,sender=simulated)
            self.assertEqual(result["usage"]["ok"],96)
            self.assertEqual(api.call_count,96)
            self.assertAlmostEqual(result["context_vs_historic"]["mean_bb"],.125)
            self.assertAlmostEqual(result["context_vs_local"]["mean_bb"],-.005)
            self.assertEqual(shadow.live(path,sender=simulated),result)
            self.assertEqual(api.call_count,96)
