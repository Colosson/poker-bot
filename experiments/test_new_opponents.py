from collections import Counter
from dataclasses import replace
import unittest

from experiments.new_opponents import (FAMILIES, RECREATIONAL, REGULAR, choose_opponent, make_individual,
                                       session_roster, stratified_roster)
from table.engine import Game


class HiddenSeat(dict):
    def __getitem__(self,key):
        if key=="cards":
            raise AssertionError("Private opponent cards were read")
        return super().__getitem__(key)

    def get(self,key,default=None):
        if key=="cards":
            raise AssertionError("Private opponent cards were read")
        return super().get(key,default)


class NewOpponentTests(unittest.TestCase):
    def test_identity_repeatability_and_heterogeneity(self):
        for family in FAMILIES:
            first=make_individual(family,("cohort",40))
            other=make_individual(family,("cohort",41))
            self.assertEqual(first,make_individual(family,["cohort",40]))
            self.assertNotEqual(first.individual_id,other.individual_id)
            self.assertNotEqual(first.entry_width,other.entry_width)
        with self.assertRaises(ValueError):
            make_individual("other",4)

    def test_roster_balance_and_rotational_parity(self):
        for hero in range(6):
            full=session_roster(876,hero)
            self.assertEqual(Counter(p.family for p in full.values()),Counter(FAMILIES))
            self.assertNotIn(hero,full)
            old=session_roster(876,0)
            for seat,person in old.items():
                self.assertEqual(full[(hero+seat)%6],person)
            for focal in FAMILIES:
                roster=stratified_roster(focal,8897,hero)
                counts=Counter(p.family for p in roster.values())
                self.assertEqual(len({p.individual_id for p in roster.values()}),5)
                self.assertNotIn(hero,roster)
                self.assertEqual(counts[REGULAR],2 if focal==REGULAR else 1)
                if focal==REGULAR:
                    self.assertEqual(len([f for f in RECREATIONAL if counts[f]==1]),3)
                else:
                    self.assertEqual(counts[focal],3)

    def test_no_private_cards_and_labels_on_all_streets(self):
        game=Game(6,576,small_blind=50,big_blind=100,buy_in_bb=20)
        observed=set()
        while not game.done:
            view=game.view(observer=game.actor)
            observed.add(view["street"])
            for seat in range(6):
                if seat!=game.actor:
                    view["seats"][seat]=HiddenSeat(view["seats"][seat])
            choices={x["id"] for x in view["legal"]}
            for family in FAMILIES:
                player=make_individual(family,224)
                move=choose_opponent(view,82,player)
                self.assertIn(move,choices)
                self.assertEqual(move,choose_opponent(view,82,replace(player,family="blinded")))
            game.act("check" if "check" in choices else "call")
        self.assertEqual(observed,{"preflop","flop","turn","river"})

    def test_unequal_stacks_multiple_seats(self):
        for n in range(2,7):
            for family in FAMILIES:
                game=Game(n,48,stacks=[11,21,37,45,83,107][:n],small_blind=5,big_blind=10)
                while not game.done:
                    view=game.view(observer=game.actor)
                    move=choose_opponent(view,771,make_individual(family,game.actor))
                    self.assertIn(move,{a["id"] for a in view["legal"]})
                    game.act(move)
                self.assertEqual(sum(s.stack for s in game.seats)+game.rake,sum(game.start_stacks))


if __name__=="__main__":
    unittest.main()
