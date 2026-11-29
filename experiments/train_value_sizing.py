"""Train an offline position- and hand-specific first-bet sizing atlas against five synthetic rivals."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import copy
from hashlib import sha256
import itertools
import math
from pathlib import Path
import random
import statistics

from cash_strategy.short_stack import position_of
from experiments import short_stack_ab as common
from experiments.new_opponents import choose_opponent, session_roster
from experiments.postflop_advice import assess
from table.engine import rank_hand
from value_sizing import PARAMETERS, TAGS, features

SEED = 451129366
DEPTHS = (10, 20)
BLOCKS = 16384
DRAWS = 6
MIN_SPOTS = 16
MIN_CHANGED = 10
MARGIN_BB = .08
# One-sided Bonferroni bound for at most 4 sizes x 16 deployment cells at familywise .05.
Z = 3.163
FOLDER = common.ROOT / "runs/ajuste-cash-20261128"
PROBES = ("check", *TAGS)
BATCH = 128


def branch(origin, first, hero, roster, deck, mix, noise):
    game = copy.copy(origin)
    game.seats = [copy.copy(s) for s in origin.seats]
    game._pending = set(origin._pending)
    game._acted_at = dict(origin._acted_at)
    game._deck = list(deck)
    game.board = list(origin.board)
    game.refunds = list(origin.refunds)
    game.payouts = list(origin.payouts)
    board = origin.board
    street = origin.street
    start = game.seats[hero].stack
    game.act(first)
    contested, worse = False, False
    while not game.done:
        actor = game.actor
        view = game.view(observer=actor)
        if actor == hero:
            action = assess(view, seed=mix, reads={})["local"]
        else:
            action = choose_opponent(view, noise, roster[actor])
            if first != "check" and game.street == street and view["to_call"] > 0 and action != "fold":
                contested = True
                # An omniscient response diagnostic only. It is never supplied to an acting policy.
                worse |= rank_hand((*game.seats[actor].cards,*board)) < rank_hand((*game.seats[hero].cards,*board))
        game.act(action)
    return (game.seats[hero].stack-start)/common.BB, int(contested), int(worse)


def training_deal(depth, block, draws):
    seed = common.seed_for("value-size-training-deal", SEED, depth, block)
    rng = random.Random(seed)
    hero = rng.randrange(6)
    game = common.table(depth, rng.getrandbits(64))
    roster = session_roster(rng.getrandbits(64), hero)
    mix, noise = rng.getrandbits(64), rng.getrandbits(64)
    history, candidates = [], []
    while not game.done and not game.seats[hero].folded:
        actor = game.actor
        view = game.view(observer=actor)
        if actor == hero:
            view["preflop_history"] = history
            assessment = assess(view, seed=mix, reads={})
            action = assessment["local"]
            plan = assessment["plan"]
            state = features(view, plan)
            if state:
                candidates.append((copy.deepcopy(game),view,state,plan["raise_target"]))
        else:
            action = choose_opponent(view, noise, roster[actor])
        if game.street == "preflop":
            history.append({"seat":actor,"chosen":action})
        game.act(action)
    if not candidates:
        return None
    # One independent decision per deal. Choose uniformly among its qualifying reached streets.
    origin,view,state,base = rng.choice(candidates)
    options = state["options"]
    unique = sorted(set(options.values()) | {base})
    samples = {action:[] for action in unique}
    for _ in range(draws):
        deck = sorted(origin._deck)
        rng.shuffle(deck)
        mix, noise = rng.getrandbits(64),rng.getrandbits(64)
        for action in unique:
            samples[action].append(branch(origin, action, hero, roster, deck, mix, noise))
    def means(action):
        return tuple(round(statistics.mean(values),6) for values in zip(*samples[action]))
    return dict(block=block, depth_bb=depth, cell=state["key"], street=view["street"], position=position_of(view,hero),
                hole=view["seats"][hero]["cards"], board=view["board"], pot_cop=view["pot"], spr=state["spr"],
                standard=base, options=options, results={k:means(a) for k,a in options.items()},
                standard_ev_bb=means(base)[0], unique_arms=len(unique))


def batch(args):
    depth, first, count, draws = args
    return [row for i in range(first,first+count) if (row:=training_deal(depth,i,draws))]


def describe(values):
    n = len(values)
    avg = statistics.mean(values) if values else None
    se = statistics.stdev(values)/math.sqrt(n) if n>=2 else None
    return dict(mean_bb=avg, ci95_bb=[avg-1.96*se,avg+1.96*se] if se is not None else None,
                simultaneous_lower_bb=avg-Z*se if se is not None else None)


def fit_cell(rows):
    n=len(rows)
    atlas = {}
    params = dict(selected=None,spr_range=[min((r["spr"] for r in rows),default=0),
                                          max((r["spr"] for r in rows),default=0)])
    for tag in PROBES:
        changes = sum(r["options"][tag]!=r["standard"] for r in rows)
        increments = [r["results"][tag][0]-r["standard_ev_bb"] for r in rows]
        atlas[tag] = dict(**describe(increments), changed_spots=changes,
                          from_decision_ev_bb=statistics.mean(r["results"][tag][0] for r in rows) if n else None,
                          contested_rate=statistics.mean(r["results"][tag][1] for r in rows) if n and tag!="check" else None,
                          worse_continuation_rate=statistics.mean(r["results"][tag][2] for r in rows) if n and tag!="check" else None)
    eligible = [tag for tag in TAGS if n>=MIN_SPOTS and atlas[tag]["changed_spots"]>=MIN_CHANGED
                and atlas[tag]["simultaneous_lower_bb"] is not None and atlas[tag]["simultaneous_lower_bb"]>MARGIN_BB]
    if eligible:
        params["selected"] = max(eligible,key=lambda t:atlas[t]["simultaneous_lower_bb"])
    return params,dict(spots=n,by_street=dict(Counter(r["street"] for r in rows)), **params,
                       standard_ev_bb=statistics.mean(r["standard_ev_bb"] for r in rows) if n else None,
                       action_comparison=atlas,examples=rows[:2])


def run(*, blocks=BLOCKS, draws=DRAWS, workers=3, output=FOLDER, params=PARAMETERS):
    if min(blocks,draws,workers)<=0:
        raise ValueError("Positive design parameters required")
    schedule = [(d,i,min(BATCH,blocks-i),draws) for d in DEPTHS for i in range(0,blocks,BATCH)]
    if workers>1:
        with ProcessPoolExecutor(workers) as pool:
            rows = list(itertools.chain.from_iterable(pool.map(batch,schedule)))
    else:
        rows = list(itertools.chain.from_iterable(map(batch,schedule)))
    cells = defaultdict(list)
    for row in rows:
        cells[row["cell"]].append(row)
    keys = ("|".join(map(str,k)) for k in itertools.product(DEPTHS,("IP","OOP"),
            ("top_pair_overpair","two_pair_plus"),("HU","multiway")))
    deployed,detail={},{}
    for key in keys:
        deployed[key],detail[key]=fit_cell(cells[key])
    source_paths=[Path(__file__),common.ROOT/"value_sizing.py", common.ROOT/"experiments/postflop_advice.py",
                  common.ROOT/"experiments/new_opponents.py",common.ROOT/"cash_strategy/short_stack.py",
                  common.ROOT/"strategy/policy.py",common.ROOT/"table/engine.py"]
    design=dict(seed=SEED,blocks_per_depth=blocks,draws_per_spot=draws,depths_bb=DEPTHS,
                minimum_independent_spots=MIN_SPOTS,minimum_changed_spots=MIN_CHANGED,
                lower_bound_threshold_bb=MARGIN_BB,z_one_sided_simultaneous=Z,
                source_sha256={str(p.relative_to(common.ROOT)):sha256(p.read_bytes()).hexdigest() for p in source_paths})
    report=dict(design=design,generated_hands=blocks*len(DEPTHS),distinct_deals_with_spot=len(rows),
                simulated_action_branches=draws*sum(r["unique_arms"] for r in rows),cells=detail,
                selected_cells=sum(v["selected"] is not None for v in deployed.values()),api_calls=0,cost_usd=0,
                protocol=[
                    "Independently seeded six-player 10/20 BB deals at 5,000/10,000 synthetic COP, no ante, 5% rake capped at 3 BB, no flop no drop. One fresh heterogeneous four-recreational plus one regular roster, uniformly random hero seat and independent shuffled deck per block. Preflop and later hero decisions use the original local policy; each rival uses its own visible cards and the public board.",
                    "Uniformly select at most one reached postflop street per deal from qualifying checked-to hero value hands with betting already in local support. IP is last to act of all live rivals. A shared pair plus one individually made top pair is classified separately from genuine two pair or better. Shared board hands and active all-in rivals are excluded. Streets are pooled within each position/strength/depth/field cell.",
                    "The trainer fixes each independently generated deal's latent holes and prior burns conditional on the trajectory that reached the decision, then reshuffles undealt cards. Identical future board and policy noise across every distinct legal first action. Mean net chips over future play includes rake and excludes sunk contributions. No opponent sees nonpublic information. The alternative check is reported as a control; only bet size may change in deployment.",
                    "Differences vs standard use one averaged, paired observation per independent deal. The 95% t-asymptotic normal intervals describe each action. Deployment requires >=16 independent spots, >=10 spots with a changed size, and lower one-sided Bonferroni-normal bound (64 potential comparisons) >0.08 BB/decision after the explicit practical margin. Estimate remains specific to the pool and size menu. Conservatively abstain outside the observed cell SPR bounds or the trained depths.",
                    "A contested bet means one or more opponents called or raised on the same street. Currently worse continuation compares five-to-seven-card made ranks when the original bet was placed. Rates are unconditional per bet and are not hand equities or a promise of subsequent profit."
                ])
    common.save_json(output/"atlas-tamanos.json",report)
    common.save_json(params,dict(version=1,design=design,cells=deployed))
    return report


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--blocks",type=int,default=BLOCKS)
    cli.add_argument("--draws",type=int,default=DRAWS)
    cli.add_argument("--workers",type=int,default=3)
    cli.add_argument("--output",type=Path,default=FOLDER)
    cli.add_argument("--params",type=Path,default=PARAMETERS)
    args=cli.parse_args()
    ans=run(blocks=args.blocks,draws=args.draws,workers=args.workers,output=args.output,params=args.params)
    print(ans["generated_hands"],ans["distinct_deals_with_spot"],ans["simulated_action_branches"],ans["selected_cells"], flush=True)
