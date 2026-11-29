"""Offline regression tests for paired continuations and read-only A/B receipt replay."""
import hashlib
import json
import math
import pickle
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cash_strategy import studied_jev as advisor
from experiments import postflop_action_values as values
from experiments import postflop_ab as ab
from experiments.new_opponents import FAMILIES, make_individual, stratified_roster
from strategy import policy
from table.engine import Game


def check_call(view):
    return "check" if any(a["id"]=="check" for a in view["legal"]) else "call"


def flop():
    game=Game(2,199,small_blind=50,big_blind=100,buy_in_bb=20,rake_bps=500,rake_cap_bb=3)
    game.act("call")
    game.act("check")
    hero=game.actor
    target=next(a["id"] for a in game.view()["legal"] if a["id"].startswith("raise_to_"))
    local={"check":.65,"raise":.35}
    receipt={"local_family_weights":local,"applied_family_weights":{"check":.55,"raise":.45},
             "local_raise_target":target}
    return dict(game=game,hero=hero,seq=game.seq,depth=20,block=4,focal=FAMILIES[0],
                roster={1-hero:make_individual(FAMILIES[0],90)},receipt=receipt)


def controlled(view, *, seed, reads):
    passive=check_call(view)
    target=next((a["id"] for a in view["legal"] if a["id"].startswith("raise_to_")),None)
    mixed=view["street"]!="preflop" and target is not None
    plan=dict(action_weights={passive:.8,target:.2} if mixed else {passive:1.},raise_target=target,
              chosen=passive,context="postflop" if mixed else "unopened",position="test",effective_bb=10)
    return {"plan":plan,"uniform_draw":.1,"local":passive,"mixed":mixed,"eligible":mixed}


class SyntheticReceipts:
    """Write fixture receipts using the producer's immutable request fingerprint; never invoke a provider."""
    def __init__(self, db):
        self.db=db
        db.execute("""CREATE TABLE ab_turn(depth INTEGER,block INTEGER,hero INTEGER,seq INTEGER,
                   digest TEXT NOT NULL, receipt TEXT, PRIMARY KEY(depth,block,hero,seq))""")
        self.keys=[]

    def decision(self,key,view,plan,seed,uniform):
        local=advisor.family_weights(plan)
        passive=next(f for f in local if f!="raise")
        receipt={"local_family_weights":local,"applied_family_weights":local,
                 "local_raise_target":plan["raise_target"],"chosen":passive}
        digest=hashlib.sha256(ab.common.encoded([view,plan,seed,uniform]).encode()).hexdigest()
        self.db.execute("INSERT INTO ab_turn VALUES(?,?,?,?,?,?)",(*key,digest,json.dumps(receipt)))
        self.keys.append(key)
        return receipt


class PostflopValues(unittest.TestCase):
    def test_future_cards_and_noise_are_paired_and_original_is_preserved(self):
        args=flop()
        game=args["game"]
        initial=pickle.dumps(game)
        calls=[]
        real=values.play_out
        def trace(origin, action, cards, hero, roster, mix_seed, opponent_seed):
            calls.append((action,tuple(cards),mix_seed,opponent_seed))
            self.assertEqual(sorted(cards),sorted(game._deck))
            return real(origin,action,cards,hero,roster,mix_seed,opponent_seed)
        with patch.object(policy,"_post",side_effect=AssertionError("network")), \
             patch.object(values,"DRAWS",4),patch.object(values,"play_out",side_effect=trace):
            one=values.evaluate_turn(**args)
        self.assertEqual(pickle.dumps(game),initial)
        self.assertEqual(len(calls),8)
        self.assertEqual(len({t[1] for t in calls}),4)
        for a,b in zip(calls[::2],calls[1::2]):
            self.assertEqual(a[1:],b[1:])
            self.assertEqual((a[0],b[0]),(args["receipt"]["local_raise_target"],"check"))
        self.assertEqual(one["rival"],FAMILIES[0])
        with patch.object(values,"DRAWS",4):
            self.assertEqual(values.evaluate_turn(**args),one)

    def test_zero_mixture_shift_is_zero_even_for_large_action_gap(self):
        args=flop()
        receipt=args["receipt"]
        receipt["applied_family_weights"]=dict(receipt["local_family_weights"])
        with patch.object(values,"DRAWS",3),patch.object(values,"play_out",side_effect=[10000,100,20000,100,30000,100]):
            r=values.evaluate_turn(**args)
        self.assertGreater(r["action_gap_bb"],0)
        self.assertEqual(r["mix_gain_bb"],0)
        self.assertEqual(r["mc_standard_error_bb"],0)

    def test_legality_private_state_and_receipt_mismatch(self):
        args=flop()
        receipt=args["receipt"]
        with patch.object(values,"play_out",side_effect=AssertionError("Must fail before branching")):
            with self.assertRaises(ValueError):
                values.evaluate_turn(**{**args,"seq":100})
            with self.assertRaisesRegex(ValueError,"plan"):
                values.evaluate_turn(**args,plan={"raise_target":receipt["local_raise_target"],
                                    "action_weights":{"check":.1,receipt["local_raise_target"]:.9}})
            for key, value in [("local_raise_target","raise_to_147"),("applied_family_weights",{"check":-.3,"raise":1.3}),
                               ("applied_family_weights",{"check":.9,"raise":.2})]:
                with self.subTest(key=key,value=value),self.assertRaises(ValueError):
                    values.evaluate_turn(**{**args,"receipt":{**receipt,key:value}})

    def test_cluster_interval_uses_whole_blocks_including_empty_ones(self):
        def row(block,gain):
            return dict(depth=10,focal=FAMILIES[0],block=block,mix_gain_bb=gain,mc_standard_error_bb=.1)
        rows=[row(0,1),row(0,1),row(0,1),row(1,-1)]
        result=values.summarize(rows,4)
        self.assertEqual(result["decisions"],4)
        self.assertEqual(result["blocks_with_decisions"],2)
        self.assertEqual(result["gain_per_decision_bb"],.5)
        # Cluster scores are +1.5, -1.5, 0, 0. Four blocks times sample variance = 6.
        se=math.sqrt(6)/4
        for ci,z in (("ci95_bb",1.96),("ci99_bb",2.576)):
            self.assertAlmostEqual(result[ci][0],.5-z*se)
            self.assertAlmostEqual(result[ci][1],.5+z*se)
        self.assertAlmostEqual(result["conditional_mc_se_bb"],.05)
        self.assertEqual(values.summarize(rows*2,4)["ci95_bb"],result["ci95_bb"])
        self.assertIsNone(values.summarize([rows[0]],1)["ci95_bb"])
        self.assertIsNone(values.summarize([rows[0],rows[0]],4)["ci99_bb"])
        self.assertIsNone(values.summarize([],4)["gain_per_decision_bb"])
        with self.assertRaises(ValueError):
            values.summarize([row(4,1)],4)

    def test_fake_archived_receipt_replays_through_real_callback_without_post(self):
        focal,block,hero=FAMILIES[3],1,4
        roster=stratified_roster(focal,3810)
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(ab,"lineup",return_value=(roster,{})), \
             patch.object(ab,"choose_opponent",side_effect=lambda v,seed,individual:check_call(v)), \
             patch.object(ab,"assess",side_effect=controlled),patch.object(values,"DRAWS",3), \
             patch.object(policy,"_post",side_effect=AssertionError("network")) as post, \
             patch.object(advisor,"decide",side_effect=AssertionError("paid selector")):
            directory=Path(folder)
            path=directory/"ab.sqlite3"
            with closing(sqlite3.connect(path)) as db:
                writer=SyntheticReceipts(db)
                ab.play(10,focal,block,hero,ab.HOLDOUT,meter=writer)
                db.commit()
            self.assertEqual(len(writer.keys),3)
            self.assertTrue(all(k[:3]==(10,len(FAMILIES)+3,hero) for k in writer.keys))
            study=dict(status="complete",settings=ab.settings(2),usage={"ok":3})
            (directory/"ab.json").write_text(json.dumps(study))
            db_before=path.read_bytes()
            report=values.run(directory)
            self.assertEqual(path.read_bytes(),db_before)
            self.assertEqual(report["api_calls"],0)
            self.assertEqual(report["simulations"],18)
            self.assertEqual(report["all_turns"]["blocks_with_decisions"],1)
            self.assertEqual(report["all_turns"]["gain_per_decision_bb"],0)
            self.assertEqual([r["street"] for r in report["turns"]],["flop","turn","river"])
            self.assertTrue(all(r["focal"]==focal and r["block"]==block and r["hero"]==hero for r in report["turns"]))
            self.assertEqual(json.loads((directory/"valor-postflop.json").read_text()),report)
            original = json.dumps(study)
            study["settings"]["engine_and_equity_sha256"]="mismatched"
            (directory/"ab.json").write_text(json.dumps(study))
            with self.assertRaisesRegex(ValueError,"fuentes"):
                values.run(directory)
            (directory/"ab.json").write_text(original)
            with closing(sqlite3.connect(path)) as db:
                db.execute("UPDATE ab_turn SET digest='corrupt'")
                db.commit()
            with self.assertRaisesRegex(ValueError,"mismatched"):
                values.run(directory)
            post.assert_not_called()


if __name__=="__main__":
    unittest.main()
