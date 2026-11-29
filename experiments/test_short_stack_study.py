import unittest
from unittest.mock import patch

from experiments import short_stack_study as study
from strategy.policy import decide


class DuplicateStudyTests(unittest.TestCase):
    def test_identical_policy_pairs_exactly_and_gets_only_public_history(self):
        observed = set()

        def same_policy(view, *, seed, temperature, trials):
            self.assertEqual(view["actor"], view["hero"])
            self.assertEqual(set(view["seats"][view["hero"]]["cards"]) & set(view["board"]), set())
            self.assertTrue(all(not p["cards"] for p in view["seats"] if p["seat"] != view["hero"]))
            history = view["preflop_history"]
            self.assertTrue(all(set(a) == {"seat", "chosen"} for a in history))
            if view["street"] == "preflop":
                self.assertEqual(len(history), view["seq"])
            observed.add(view["street"])
            return decide(view, "rules", trials=trials)

        with patch("strategy.policy._post", side_effect=AssertionError("unexpected inference request")):
            result = study.run(blocks=3, seed=110, trials=8, chooser=same_policy)
        self.assertIn("preflop", observed)
        self.assertGreater(len(observed), 1)
        self.assertEqual(result["hands_across_policies"], 3*6*3*2)
        self.assertEqual(result["pooled_equal_depths"]["paired_95pct_ci_bb100"], [0, 0])
        for depth in result["depths"]:
            self.assertEqual(depth["control"], depth["candidate"])
            self.assertEqual(depth["delta_bb100"], 0)
            self.assertEqual(depth["paired_95pct_ci_bb100"], [0, 0])
            policy = depth["control"]
            self.assertEqual(sum(p["hands"] for p in policy["positions"].values()), 18)
            self.assertTrue(all(p["hands"] == 3 for p in policy["positions"].values()))
            self.assertEqual(sum(s["turns"] for s in policy["situations"].values()), policy["turns"])
            self.assertLessEqual(policy["pfr_hands"], policy["vpip_hands"])
            self.assertLessEqual(policy["raises"], policy["raise_opportunities"])
        for a, b in zip(result["depths"], result["depths"][1:]):
            self.assertEqual([r[0] for r in a["blocks"]], [r[0] for r in b["blocks"]])

    def test_preflop_pressure_and_postflop_labels(self):
        self.assertEqual(study._spot("preflop", 0, False, 100), "unopened")
        self.assertEqual(study._spot("preflop", 0, True, 0), "limped")
        self.assertEqual(study._spot("preflop", 1, True, 200), "facing_open")
        self.assertEqual(study._spot("preflop", 2, False, 900), "facing_reraise")
        self.assertEqual(study._spot("river", 2, False, 0), "postflop_free")
        self.assertEqual(study._spot("turn", 0, False, 200), "postflop_facing")

    def test_common_seed_replay_and_separated_streams(self):
        a = study._deal_stream(110, 5)
        self.assertEqual(a, study._deal_stream(110, 5))
        self.assertNotEqual(a, study._deal_stream(111, 5))
        self.assertTrue(all(deck != opponent != mixed and deck != mixed for deck, opponent, mixed in a))


if __name__ == "__main__":
    unittest.main()
