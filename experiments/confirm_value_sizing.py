"""Independent, prespecified test of the one deployed cell in the synthetic cash value-bet atlas."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import copy
from hashlib import sha256
import json
import math
from pathlib import Path
import random
import statistics

from experiments import train_value_sizing as atlas
from experiments.new_opponents import FAMILIES, choose_opponent, session_roster
from experiments.postflop_advice import assess
from experiments.short_stack_ab import BB, ROOT, save_json, seed_for, table
from value_sizing import PARAMETERS, apply_value_sizing, features

SEED = 78135921
BLOCKS = 24576
DRAWS = 8
BOOTSTRAPS = 8000
DEPTH = 20
CELL = "20|OOP|two_pair_plus|HU"
OUTPUT = ROOT/"runs/ajuste-cash-20261128/confirmacion-tamano.json"


def sample(block, spr, *, depth=DEPTH, cell=CELL, parameters_path=PARAMETERS):
    # Process-pool workers do not inherit the CLI overrides: the target cell
    # and its atlas travel explicitly with every task.
    import value_sizing
    value_sizing.PARAMETERS = Path(parameters_path)
    value_sizing._parameters.cache_clear()
    # Same trajectory generation and one-state reservoir as the atlas; the fresh seed is
    # distinct from the training and from the broader policy validation.
    rng = random.Random(seed_for("value-size-training-deal",SEED,depth,block))
    hero = rng.randrange(6)
    game = table(depth,rng.getrandbits(64))
    roster = session_roster(rng.getrandbits(64),hero)
    mix,noise=rng.getrandbits(64),rng.getrandbits(64)
    history,candidates=[],[]
    while not game.done and not game.seats[hero].folded:
        actor=game.actor
        view=game.view(observer=actor)
        if actor==hero:
            view["preflop_history"]=history
            assessed=assess(view,seed=mix,reads={})
            action=assessed["local"]
            plan=assessed["plan"]
            state=features(view,plan)
            if state:
                candidates.append((copy.deepcopy(game),view,state,plan))
        else:
            action=choose_opponent(view,noise,roster[actor])
        if game.street=="preflop":
            history.append({"seat":actor,"chosen":action})
        game.act(action)
    if not candidates:
        return "no_value_opportunity",None
    origin,view,state,plan=rng.choice(candidates)
    if state["key"]!=cell:
        return "different_cell",None
    if not spr[0]<=state["spr"]<=spr[1]:
        return "outside_frozen_spr",None
    opponents=[s for s in view["seats"] if s["seat"]!=hero and s["status"]=="active"]
    if len(opponents)!=1:
        raise ValueError("The target cell requires exactly one live opponent")
    rival=opponents[0]["seat"]
    standard=plan["raise_target"]
    candidate=apply_value_sizing(view,plan)
    selected=candidate["raise_target"]
    if candidate["value_sizing"]["cell"]!=cell:
        raise ValueError(f"The trained sizing rule disagrees with this confirmation: "
                         f"cell={candidate.get('value_sizing')!r}")
    if selected==standard:
        # The deployed policy already plays the trained size: nothing to
        # re-measure; record the consistency instead of failing.
        return "policy_matches_cell",dict(block=block,street=view["street"],spr=state["spr"],
                                          family=roster[rival].family,cards=view["seats"][hero]["cards"],
                                          board=view["board"],pot_cop=view["pot"],
                                          standard_id=standard,selected_id=selected,
                                          arms={},delta_bb=0.0)
    arms={"standard":[],"selected":[]}
    for _ in range(DRAWS):
        deck=sorted(origin._deck)
        rng.shuffle(deck)
        mix,noise=rng.getrandbits(64),rng.getrandbits(64)
        for label,action in (("standard",standard),("selected",selected)):
            arms[label].append(atlas.branch(origin,action,hero,roster,deck,mix,noise))
    if selected==standard and arms["selected"]!=arms["standard"]:
        raise ValueError("Identical actions do not produce paired-identical continuations")
    outcomes={label:dict(ev_bb=statistics.mean(v[0] for v in results),
                         contested_rate=statistics.mean(v[1] for v in results),
                         worse_continuation_rate=statistics.mean(v[2] for v in results))
              for label,results in arms.items()}
    return "qualified",dict(block=block,street=view["street"],spr=state["spr"],
                            family=roster[rival].family,cards=view["seats"][hero]["cards"],board=view["board"],
                            pot_cop=view["pot"],standard_id=standard,selected_id=selected,
                            arms=outcomes,delta_bb=outcomes["selected"]["ev_bb"]-outcomes["standard"]["ev_bb"])


def batch(args):
    first,count,spr,depth,cell,parameters_path=args
    tally=Counter()
    rows=[]
    for b in range(first,first+count):
        outcome,row=sample(b,spr,depth=depth,cell=cell,parameters_path=parameters_path)
        tally[outcome]+=1
        if row is not None:
            rows.append(row)
    return tally,rows


def percentile(sorted_sample,p):
    x=(len(sorted_sample)-1)*p
    lo=math.floor(x)
    weight=x-lo
    return sorted_sample[lo]*(1-weight)+sorted_sample[math.ceil(x)]*weight


def summary(rows,label):
    n=len(rows)
    if not n:
        return {"deals":0,"delta_bb":None,"paired_ci95_bb":None}
    diff=[r["delta_bb"] for r in rows]
    mean=statistics.mean(diff)
    if n>=2:
        rng=random.Random(seed_for("value-size-confirm-bootstrap",SEED,label))
        boot=sorted(statistics.mean(rng.choices(diff,k=n)) for _ in range(BOOTSTRAPS))
        interval=[percentile(boot,.025),percentile(boot,.975)]
        se=statistics.stdev(diff)/n**.5
    else:
        interval=se=None
    arms={}
    for a in ("standard","selected"):
        values=[row["arms"][a] for row in rows if row.get("arms",{}).get(a)]
        if values:
            arms[a]={key:statistics.mean(v[key] for v in values)
                     for key in ("ev_bb","contested_rate","worse_continuation_rate")}
    return dict(deals=n,changed_size_deals=sum(r["standard_id"]!=r["selected_id"] for r in rows),
                continuations_per_arm=n*DRAWS,delta_bb=mean,delta_cop=mean*BB,
                paired_ci95_bb=interval,paired_ci95_cop=[x*BB for x in interval] if interval else None,
                paired_cluster_se_bb=se,arms=arms,by_street=dict(Counter(r["street"] for r in rows)))


def run(workers=3,output=OUTPUT):
    parameters=json.loads(PARAMETERS.read_bytes())
    selected={key:cell["selected"] for key,cell in parameters["cells"].items() if cell["selected"]}
    if CELL not in selected or parameters["design"]["seed"]==SEED:
        raise ValueError("Unrecognized frozen selection or confirmation seed")
    hashes=parameters["design"]["source_sha256"]
    if any(sha256((ROOT/path).read_bytes()).hexdigest()!=value for path,value in hashes.items()):
        raise ValueError("The frozen atlas or simulation implementation differs")
    spr=parameters["cells"][CELL]["spr_range"]
    count=Counter()
    rows=[]
    parameters_path=str(PARAMETERS)
    tasks=[(i,min(128,BLOCKS-i),spr,DEPTH,CELL,parameters_path) for i in range(0,BLOCKS,128)]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for counts, records in pool.map(batch,tasks):
            count.update(counts)
            rows.extend(records)
    if sum(count.values())!=BLOCKS or len(set(r["block"] for r in rows))!=count["qualified"]+count["policy_matches_cell"]:
        raise ValueError("Eligibility or independent-deal reconciliation failed")
    result=dict(kind="independent_frozen_sizing_single_cell_confirmation",seed=SEED,training_seed=parameters["design"]["seed"],
                generated_hands=BLOCKS,blind_cop=BB,draws_per_action=DRAWS,bootstrap_draws=BOOTSTRAPS,
                cell=CELL,frozen_spr_range=spr,eligibility_counts=dict(count),overall=summary(rows,"overall"),
                descriptive_by_actual_rival_family={f:summary([r for r in rows if r["family"]==f],f) for f in FAMILIES},
                parameters_sha256=sha256(PARAMETERS.read_bytes()).hexdigest(),frozen_sources=hashes,
                confirmation_source_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),api_calls=0,cost_usd=0,
                protocol=[
                    "Only the one previously deployed size/cell is tested on a fixed, fresh sample. Use the original six-seat 20 BB setup, public decision model, independently generated lineup and one random qualified street per original deal. Select the target cell and pre-existing SPR range only after this draw. Include identical standard and pot-size actions (zero contrast). No refitting or table search.",
                    "Condition each simulated spot on that generated deal's latent hands and past burns. Opponents and hero make decisions only with their own cards and public state. Eight independent future decks and policy-noise seeds per spot, exactly paired across the two legal first bets. All later choices follow the same historical local continuation. Evaluate net remaining play including table rake, excluding prior sunk contributions. A pot target can be capped by remaining chips.",
                    "Primary two-sided 95% paired percentile bootstrap resamples independent deals uniformly, after averaging their eight paired continuations. Outcome is BB per qualifying first bet. Position is out of position against the sole active opponent. Continuation with worse counts a same-street call or raise by a player holding a currently lower made hand, per bet. Families of the actual remaining simulated opponent are recorded only after sampling, for exploratory descriptive slices. Family intervals are pointwise, without multiplicity adjustment."
                ],deals=rows)
    save_json(output,result)
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers",type=int,default=3)
    parser.add_argument("--output",type=Path,default=OUTPUT)
    parser.add_argument("--depth",type=int,default=DEPTH,help="Profundidad BB de la casilla")
    parser.add_argument("--cell",type=str,default=CELL,help="Casilla 'prof|pos|fuerza|mesa'")
    parser.add_argument("--parameters",type=Path,default=PARAMETERS,help="Atlas (p. ej. el del entrenamiento profundo)")
    args=parser.parse_args()
    DEPTH, CELL, PARAMETERS = args.depth, args.cell, args.parameters
    ans=run(args.workers,args.output)
    print(json.dumps(dict(eligibility=ans["eligibility_counts"],overall=ans["overall"]),indent=2))
