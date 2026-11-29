"""Enumerate the frozen candidate's unopened preflop action weights, with all 1,326 combinations."""
import argparse
import json
import math
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

from cash_strategy.opponent_reads import TableReads
from experiments import tuned_validation as trial
from strategy.preflop import class_name
from table.engine import DECK, Game


ORDER=("UTG","HJ","CO","BTN","SB")
CHART_SEED=742133109  # Synthetic public situations, separate from every validation deal.


def labels(action):
    return "raise" if action.startswith("raise_to_") else action


def weights(counter,den):
    return {k:round(v/den,8) for k,v in sorted(counter.items()) if v>0}


def spot(depth,position,chooser):
    game=Game(6,CHART_SEED,small_blind=5000,big_blind=10000,buy_in_bb=depth,rake_bps=500,rake_cap_bb=3)
    past=[]
    for _ in range(ORDER.index(position)):
        past.append({"seat":game.actor,"chosen":"fold"})
        game.act("fold")
    view=game.view(observer=game.actor)
    view["preflop_history"]=past
    view["pressure_history"]=[dict(street="preflop",**a) for a in past]
    reads=TableReads(6).for_hero(view["hero"])
    legal={a["id"] for a in view["legal"]}
    classes=defaultdict(Counter)
    combo_count=Counter()
    distinct_weights=defaultdict(set)
    all_families,raise_sizes=Counter(),Counter()
    for left,right in combinations(DECK,2):
        name=class_name([left,right])
        view["seats"][view["hero"]]["cards"]=[left,right]
        plan=chooser(view,seed=CHART_SEED,reads=reads,temperature=trial.TEMP,trials=trial.TRIALS)
        if plan["position"]!=position or plan["hand_class"]!=name:
            raise ValueError("Unexpected position or hand class in chart")
        probabilities=plan["action_weights"]
        if (any(k not in legal or v<0 for k,v in probabilities.items() if v) or
                not math.isclose(sum(probabilities.values()),1.,abs_tol=1e-8)):
            raise ValueError("Invalid opening weights")
        distinct_weights[name].add(tuple(sorted((k,round(v,8)) for k,v in probabilities.items() if v)))
        combo_count[name]+=1
        classes[name].update(probabilities)
        for action,p in probabilities.items():
            all_families[labels(action)]+=p
            if labels(action)=="raise":
                raise_sizes[action.removeprefix("raise_to_")]+=p
    if len(classes)!=169 or sum(combo_count.values())!=1326:
        raise ValueError("Incomplete preflop enumeration")
    by_class={}
    for name,count in sorted(combo_count.items()):
        policy=weights(classes[name],count)
        by_class[name]=dict(combinations=count,actions=policy,
                            raise_probability=round(sum(prob for key,prob in policy.items() if labels(key)=="raise"),8),
                            suit_weight_variants=len(distinct_weights[name]))
    return dict(position=position,hero_seat=view["hero"],unopened=True,combinations=1326,
                legal=sorted(legal),weighted_action_probabilities=weights(all_families,1326),
                size_if_raising=[dict(raise_to_cop=int(size),raise_to_bb=int(size)/trial.BB,
                                      extra_chips=int(size)-view["seats"][view["hero"]]["bet"],
                                      conditional_probability=round(mass/sum(raise_sizes.values()),8))
                                 for size,mass in sorted(raise_sizes.items(),key=lambda t:int(t[0])) if mass],
                by_class=by_class)


def export(path):
    from tuned_policy import decide_tuned
    report=dict(policy="tuned_policy.decide_tuned",fingerprint=trial.fingerprint(True),seats=6,
                small_blind=5000,big_blind=10000,ante=0,rake_bps=500,rake_cap_bb=3,temperature=trial.TEMP,
                method="En mesa nueva, todos los jugadores anteriores al héroe se retiran. Se evalúan los pesos "
                       "de la política para cada una de las 1.326 combinaciones, con rivales desconocidos y stacks "
                       "iniciales iguales. Los totales ponderan parejas por 6, manos del mismo palo por 4 y de "
                       "palos distintos por 12. Son frecuencias de la política simulada, sin validación de equilibrio.",
                bb="La BB cobra las ciegas si todos los demás foldean. No dispone de turno RFI.",
                size_definition="La subida se expresa como apuesta total de la calle. En SB ya se aportaron 5.000 fichas.",
                by_depth={str(depth):{p:spot(depth,p,decide_tuned) for p in ORDER} for depth in trial.DEPTHS})
    trial.save_json(Path(path),report)
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=trial.OUT/"preflop.json")
    report=export(parser.parse_args().output)
    for depth,data in report["by_depth"].items():
        print(depth,json.dumps({p:d["weighted_action_probabilities"] for p,d in data.items()}))
