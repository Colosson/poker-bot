import csv
import itertools
import unittest
from collections import Counter

from table.engine import DECK
from strategy.preflop import DATA, TRIALS, class_name, lookup


class PreflopTable(unittest.TestCase):
    def test_covers_every_starting_combination_and_number_of_opponents(self):
        counts = Counter(class_name(h) for h in itertools.combinations(DECK, 2))
        with DATA.open() as src:
            rows = list(csv.DictReader(src))
        self.assertEqual(len(rows), 169)
        self.assertEqual(counts, {r["hand"]: int(r["combinations"]) for r in rows})
        for n in range(1, 6):
            share = sum(counts[r["hand"]] * float(r[f"equity_{n}_opponents"]) for r in rows) / 1326
            self.assertAlmostEqual(share, 1 / (1 + n), delta=.003)
        for row in rows:
            self.assertEqual(int(row["runouts"]), TRIALS)
            shares = [float(row[f"equity_{n}_opponents"]) for n in range(1,6)]
            self.assertTrue(all(0 <= p <= 1 for p in shares))
            self.assertEqual(shares, sorted(shares, reverse=True))

    def test_suit_and_order_symmetry(self):
        self.assertEqual(lookup(("Ah", "Kh"), 5), lookup(("Kc", "Ac"), 5))
        self.assertGreater(lookup(("Ah", "Kh"), 2), lookup(("Ah", "Kd"), 2))
