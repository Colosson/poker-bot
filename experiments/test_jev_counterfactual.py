import random
import unittest
from unittest.mock import patch

from experiments import jev_counterfactual as cf
from experiments.studied_jev_bench import _spot
from table.engine import DECK


def spot_record(depth, scenario, attempt):
    seed, view = _spot(depth, scenario, attempt)
    hero = view["hero"]
    return {"depth_bb": depth, "scenario": scenario, "deal_seed": seed,
            "hero_cards": view["seats"][hero]["cards"], "board": view["board"],
            "pot_bb": view["pot"]/view["big_blind_amount"], "legal": [a["id"] for a in view["legal"]]}


class CounterfactualTests(unittest.TestCase):
    def test_reconstruction_rejects_modified_public_archive(self):
        rec = spot_record(20, "postflop", 26)
        game, view, history, observations = cf.reconstruct(rec)
        self.assertEqual(rec["board"], ["Ah","6d","Qc"])
        self.assertEqual(view["seq"],len(history))
        self.assertTrue(all(s["cards"]==[] for _,v,_ in observations for s in v["seats"]))
        self.assertEqual(game.view(observer=game.actor)["board"],rec["board"])
        rec["pot_bb"] += 1
        with self.assertRaisesRegex(ValueError,"public spot"):
            cf.reconstruct(rec)

    def test_hidden_sampling_ignores_original_cards_and_couples_branches(self):
        rec=spot_record(20,"postflop",26)
        template,v,history,_=cf.reconstruct(rec)
        pools=cf.likelihood_rows(v,[],cf.STYLES[0])
        def draw(seed):
            return cf.sample_world(v,pools,random.Random(seed))
        hands,deck=draw(421)
        self.assertEqual((hands,deck),draw(421))
        self.assertNotEqual((hands,deck),draw(422))
        visible=set(rec["board"])
        all_cards=[c for h in hands.values() for c in h]+list(visible)+deck
        self.assertEqual(len(all_cards),51)  # One unknown flop burn was marginalized.
        self.assertEqual(len(set(all_cards)),len(all_cards))
        self.assertEqual(list(hands[v["hero"]]),rec["hero_cards"])
        self.assertTrue(set(all_cards).issubset(DECK))
        g1=cf.branch_game(template,hands,deck)
        g2=cf.branch_game(template,hands,deck)
        g1.act("check")
        self.assertEqual(g2.seq,template.seq)
        self.assertEqual(g2._deck,deck)
        for p in (g2,template):
            self.assertEqual(p.view(observer=v["hero"])["legal"],v["legal"])

    def test_public_action_conditions_the_private_range(self):
        rec=spot_record(20,"facing_open",0)
        _,v,_,obs=cf.reconstruct(rec)
        actor=obs[0][0]
        def fake_policy(view, seed, style):
            hole=view["seats"][view["actor"]]["cards"]
            self.assertTrue(all(s["cards"]==[] for s in view["seats"] if s["seat"]!=view["actor"]))
            return "raise_to_250" if hole[0][0]==hole[1][0] else "fold"
        with patch.object(cf,"choose_opponent",fake_policy), patch.object(cf,"HISTORY_TRIALS",2):
            combos,cumulative=cf.likelihood_rows(v,obs,"synthetic")[actor]
        weights=[b-a for a,b in zip([0.]+cumulative,cumulative)]
        pair=next(w for w,c in zip(weights,combos) if c[0][0]==c[1][0])
        nonpair=next(w for w,c in zip(weights,combos) if c[0][0]!=c[1][0])
        self.assertGreater(pair,10*nonpair)
        self.assertGreater(nonpair,0.)

    def test_pointwise_paired_difference_and_reflected_mixture(self):
        actions=["check","raise_to_100"]
        d=cf.summary(actions,[[2.,0.,1.,1.],[3.,1.,2.,2.]],[[0.]*4]*2)
        interval=d["alternative_minus_reference"]
        self.assertEqual(interval["paired_ci95_bb"],[1.,1.])
        mix=cf.weighted_delta({"raise":.8},{"raise":.6},actions,interval)
        self.assertEqual(mix["paired_ci95_bb"],[-.2,-.2])
        self.assertEqual(mix["delta_cop"],-2000)
        d=cf.weighted_delta({"raise":1},{"raise":0},actions,cf.summarize_diff([0.,1.,1.,2.]))
        self.assertLessEqual(d["paired_ci95_bb"][0],d["paired_ci95_bb"][1])

    def test_fold_from_decision_zero_and_identical_seed_reproduces(self):
        rec=spot_record(10,"unopened",8)
        template,v,history,_=cf.reconstruct(rec)
        pools=cf.likelihood_rows(v,[],cf.STYLES[1])
        hands,deck=cf.sample_world(v,pools,random.Random(3476))
        fold=cf.finish(template,hands,deck,history,"fold",v["hero"],cf.STYLES[1],33079)
        self.assertEqual(fold[0],0.)
        args=(template,hands,deck,history,"raise_to_200",v["hero"],cf.STYLES[1],33079)
        self.assertEqual(cf.finish(*args),cf.finish(*args))

    def test_join_predicts_distribution_effect_using_same_world_differences(self):
        local = {"check":.2, "raise":.8}
        legacy = {"check":.4, "raise":.6}
        new = {"check":.35, "raise":.65}
        actions = ["check","raise_to_100"]
        metrics = cf.summary(actions, [[3,2,0],[5,4,2]], [[0]*3]*2)
        spot = {"depth_bb":20,"scenario":"postflop","deal_seed":20,"local_family_weights":local,
                "local_raise_target":actions[1],"local_action":actions[1],"actions":actions,"profiles":{},
                "equal_styles":metrics,"archived_variants":[{"raw_jev_family":"check","applied_family_weights":legacy}]}
        pair = {"reversed":False,"legacy_family_weights":legacy,"distribution_family_weights":new,
                "legacy_action":"check","distribution_action":actions[1]}
        archived = {"rows":[{**spot,"local_action_same_draw":actions[1],"variants":[pair]}]}
        result = cf.add_mix_comparisons({"spots":[spot]},archived)
        comparisons = result["selected_states_equal_weight"]
        self.assertEqual(comparisons["distribution_minus_legacy_primary"]["delta_bb"],.1)
        self.assertEqual(comparisons["executed_distribution_minus_local_same_draw_primary"]["paired_ci95_bb"],[0.,0.])


if __name__=="__main__":
    unittest.main()
