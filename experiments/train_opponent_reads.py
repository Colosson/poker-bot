"""Fit observable play-style templates and measure abstention on independent short-stack tables."""
import argparse
import json
import random
from collections import Counter
from pathlib import Path

from cash_strategy.opponent_reads import FEATURES, GROUPS, MODEL_PATH, TableReads, classify
from cash_strategy.training_pool import OBSERVABLE_STYLE, ROSTER, choose_training_opponent
from table.engine import Game


def temporary_style_schedule(seed, roster, hands):
    """Each evaluated identity switches for exactly one fifth of its hands."""
    if hands % 5:
        raise ValueError("The duration must be divisible by five")
    rng = random.Random(seed)
    schedule = [list(roster) for _ in range(hands)]
    for seat in range(1, 6):
        alternatives = [style for style in ROSTER if style != roster[seat]]
        for turn in rng.sample(range(hands), hands//5):
            schedule[turn][seat] = rng.choice(alternatives)
    return schedule


def public_sessions(phase, sessions_per_depth, checkpoints, *, temporary_styles=False):
    for depth in (10,20):
        for table in range(sessions_per_depth):
            rng = random.Random(f"short-cash-public/{phase}/{depth}/{table}")
            roster = list(ROSTER)
            rng.shuffle(roster)
            roster.insert(0, rng.choice(ROSTER))  # Unlabelled sixth seat.
            schedule = (temporary_style_schedule(f"public-style-perturbation/{phase}/{depth}/{table}",
                                                 roster,max(checkpoints)) if temporary_styles else None)
            observer = TableReads(6, model={})
            for hand in range(1,max(checkpoints)+1):
                hand_styles = schedule[hand-1] if schedule is not None else roster
                g = Game(6, rng.getrandbits(64), small_blind=5000, big_blind=10000, buy_in_bb=depth,
                         rake_bps=500, rake_cap_bb=3)
                noise = rng.getrandbits(64)
                # Rotate roles relative to the button, keeping identity in the observing model.
                shift = (hand-1)%6
                observer.start_hand(hand)
                while not g.done:
                    v=g.view(observer=g.actor)
                    seat=(g.actor-shift)%6
                    chosen=choose_training_opponent(v,noise,hand_styles[seat])
                    observer.observe({"seq":v["seq"],"street":v["street"],"actor":seat,"done":False,
                                      "to_call":v["to_call"],"legal":v["legal"]},chosen)
                    g.act(chosen)
                observer.finish_hand()
                if hand in checkpoints:
                    yield depth, hand, [(OBSERVABLE_STYLE[roster[s]],observer.counts[s][:]) for s in range(1,6)]


def fit(sessions):
    totals={name:[0]*len(FEATURES) for name in OBSERVABLE_STYLE.values()}
    for _,_,rows in public_sessions("fit-v1",sessions,{90}):
        for style,counts in rows:
            totals[style]=[a+b for a,b in zip(totals[style],counts)]
    probabilities={}
    for style,counts in sorted(totals.items()):
        row=[0.]*len(counts)
        for group in GROUPS:
            denominator=sum(counts[i]+1 for i in group)
            for i in group:
                row[i]=(counts[i]+1)/denominator
        probabilities[style]=row
    return {"version":1,"fit_stream":"fit-v1","training_hands":2*sessions*90,
            "depths_bb":[10,20],"features":FEATURES,"probabilities":probabilities}


def evaluate(model,sessions, *, stress_tables_per_depth=0):
    stages=(15,30,50,80,100)
    totals={}
    for depth,hands,rows in public_sessions("external-check-v1",sessions,stages):
        for target,counts in rows:
            read=classify(counts,model["probabilities"])
            for level in ("pooled", str(depth)):
                stats=totals.setdefault((level,hands),{"group":Counter(),"style":Counter()})
                group="regular_like" if target=="selective_aggressive" else "recreational_like"
                stats["group"][(group,read["group"])]+=1
                stats["style"][(target,read["style"])]+=1

    def metrics(rec):
        g=rec["group"];s=rec["style"]
        total=sum(g.values())
        labeled=sum(n for (_,p),n in g.items() if p!="unknown")
        correct=sum(n for (t,p),n in g.items() if t==p)
        tp=g[("regular_like","regular_like")];fp=g[("recreational_like","regular_like")]
        def ratio(a,b):return round(a/b,4) if b else None
        return {"seats":total,"classified":labeled,"coverage":ratio(labeled,total),
                "group_precision_among_classified":ratio(correct,labeled),
                "regular_precision":ratio(tp,tp+fp),"regular_recall":ratio(tp,total//5),
                "novices_classified_regular":fp,"regular_missed_or_uncertain":total//5-tp,
                "group_matrix":{t:{p:g[t,p] for p in ("regular_like","recreational_like","unknown")}
                                for t in ("regular_like","recreational_like")},
                "style_matrix":{t:{p:s[t,p] for p in sorted(set(OBSERVABLE_STYLE.values())|{"unknown"})}
                                for t in sorted(OBSERVABLE_STYLE.values())}}
    result = {"protocol":"Disjoint fit and test seed streams. Five persistent synthetic opponents per table, one regular-like and four novice templates. Stacks reset and button position rotates. Thresholds fixed before test. Skill/profit is not an input or output.",
            "heldout_hands":sessions*2*100,"tables":2*sessions,"training_hands":model["training_hands"],
            "checkpoints":{level:{str(n):metrics(totals[level,n]) for n in stages} for level in ("pooled","10","20")}}
    if stress_tables_per_depth:
        result["robustness"] = evaluate_temporary_styles(model,stress_tables_per_depth)
    return result


def stress_metrics(counts):
    seats, groups_called, groups_correct, regulars, tp, fp, styles_called, styles_correct = counts
    def ratio(n, d):
        return round(n/d, 6) if d else None
    return {"seats":seats, "group_classified":groups_called, "regulars":regulars,
            "true_regular_predictions":tp, "false_regular_predictions":fp,
            "regular_missed_or_uncertain":regulars-tp, "style_classified":styles_called,
            "exact_styles_correct":styles_correct, "coverage":ratio(groups_called,seats),
            "group_precision_among_classified":ratio(groups_correct,groups_called),
            "regular_precision":ratio(tp,tp+fp), "regular_recall":ratio(tp,regulars),
            "false_regular_rate_among_recreational":ratio(fp,seats-regulars),
            "style_coverage":ratio(styles_called,seats), "style_precision_among_classified":ratio(styles_correct,styles_called),
            "exact_style_recovery_all_seats":ratio(styles_correct,seats)}


def stress_table(model, rows):
    totals = [0]*8
    group_matrix = Counter()
    style_matrix = Counter()
    for target, counts in rows:
        read = classify(counts, model["probabilities"])
        regular = target == "selective_aggressive"
        group = "regular_like" if regular else "recreational_like"
        got_regular = read["group"] == "regular_like"
        values = (1,read["group"]!="unknown",read["group"]==group,regular,regular and got_regular,
                  not regular and got_regular,read["style"]!="unknown",read["style"]==target)
        totals = [a+b for a,b in zip(totals,values)]
        group_matrix[(group, read["group"])] += 1
        style_matrix[(target, read["style"])] += 1
    return totals, group_matrix, style_matrix


def sum_tables(tables):
    return [sum(column) for column in zip(*tables)]


def stress_panel(strata, seed):
    pairs = [p for tables in strata for p in tables]
    out = {"tables":len(pairs)}
    for arm,label in enumerate(("stable","temporary_20pct")):
        results = [p[arm] for p in pairs]
        stats = stress_metrics(sum_tables(row[0] for row in results))
        for idx,field in ((1,"group_matrix"),(2,"style_matrix")):
            matrix = sum((row[idx] for row in results),Counter())
            originals = sorted({t for t,_ in matrix})
            predictions = sorted(set(originals)|{"unknown"})
            stats[field] = {t:{p:matrix[t,p] for p in predictions} for t in originals}
        out[label] = stats
    measures = ("coverage","group_precision_among_classified","regular_precision","regular_recall",
                "false_regular_rate_among_recreational","style_coverage","style_precision_among_classified",
                "exact_style_recovery_all_seats")
    rng = random.Random(seed)
    samples = {m:[] for m in measures}
    for _ in range(1000):
        # Keep all five observed identities and both versions of a table in the same resampling unit.
        draw = [p for tables in strata for p in rng.choices(tables,k=len(tables))]
        estimates = [stress_metrics(sum_tables(p[a][0] for p in draw)) for a in range(2)]
        for m in measures:
            a,b = estimates[0][m],estimates[1][m]
            if a is not None and b is not None:
                samples[m].append(100*(b-a))
    delta = {}
    for name, sample in samples.items():
        a,b = out["stable"][name],out["temporary_20pct"][name]
        sample.sort()
        n = len(sample)
        delta[name] = {"difference_pp":round(100*(b-a),3) if a is not None and b is not None else None,
                       "paired_ci95_pp":[round(sample[max(0,round(.025*n)-1)],3),
                                         round(sample[min(n-1,round(.975*n)-1)],3)] if n else None,
                       "defined_bootstrap_replicates":n}
    out["temporary_minus_stable"] = delta
    return out


def evaluate_temporary_styles(model,tables_per_depth):
    if type(tables_per_depth) is not int or tables_per_depth<1:
        raise ValueError("At least one table per depth is required")
    phase = "dominant-style-stress-v1"
    stable = public_sessions(phase,tables_per_depth,{80})
    variable = public_sessions(phase,tables_per_depth,{80},temporary_styles=True)
    groups = {10:[],20:[]}
    for (d1,n1,a),(d2,n2,b) in zip(stable,variable):
        if (d1,n1)!=(d2,n2) or [t for t,_ in a]!=[t for t,_ in b] or n1!=80:
            raise ValueError("Stable and switching tables have mismatched targets")
        if any(sum(counts[:3])!=80 for _,counts in (*a,*b)):
            raise ValueError("Incomplete observation for a tested seat")
        groups[d1].append((stress_table(model,a),stress_table(model,b)))
    if any(len(tables)!=tables_per_depth for tables in groups.values()):
        raise ValueError("Missing paired table")
    return {"stream":phase, "tables_per_depth":tables_per_depth, "paired_tables":tables_per_depth*2,
            "hands_per_table_per_arm":80, "heldout_hands_per_arm":tables_per_depth*160,
            "evaluated_seats_per_arm":tables_per_depth*10, "switching_hands_per_evaluated_seat":16,
            "switching_episodes":tables_per_depth*2*5*16, "model_refit":False, "inference_calls":0,
            "objective":"Recover each persistent synthetic seat's dominant 64/80-hand behavioral profile and broader group. These labels do not measure skill, human identity or winning potential.",
            "design":"New seed stream. Each table has four recreational templates, one selective regular and an unlabelled sixth player. Each pair shares the roster, decks, button rotations and opponent decision seeds. The sixth seat stays stable. Each scored seat independently draws exactly 16 distinct hand numbers from 80, then independently chooses one of the other four styles uniformly for each selected hand. The entire hand uses that temporary style. Training and decision thresholds are held fixed.",
            "interval":"Differences are switching minus stable, in percentage points. 1,000 paired percentile bootstrap replicates resample whole tables with five scored seats together, stratified by depth. Intervals are pointwise and conditional on this perturbation.",
            "pooled":stress_panel([groups[10],groups[20]],phase+"/pooled"),
            "by_depth":{str(d):stress_panel([g],phase+f"/{d}") for d,g in groups.items()}}


def write(path,data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp=path.with_suffix(".tmp")
    temp.write_text(json.dumps(data,indent=2)+"\n");temp.replace(path)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("fit","evaluate"))
    p.add_argument("--sessions-per-depth",type=int,default=48)
    p.add_argument("--stress-tables-per-depth",type=int,default=0,
                   help="Optional paired 80-hand stability test; 24 gives 48 pairs")
    p.add_argument("--model",type=Path,default=MODEL_PATH)
    p.add_argument("--output",type=Path,default=Path("runs/mejoras-jev-20261128/lecturas.json"))
    args=p.parse_args()
    if args.sessions_per_depth<1:p.error("Se requieren mesas positivas")
    if args.stress_tables_per_depth<0 or (args.mode=="fit" and args.stress_tables_per_depth):
        p.error("La prueba de variación se usa solo en evaluate con un número positivo de mesas.")
    if args.mode=="fit":
        data=fit(args.sessions_per_depth);write(args.model,data);print(data["training_hands"],"training hands")
    else:
        data=evaluate(json.loads(args.model.read_text()),args.sessions_per_depth,
                      stress_tables_per_depth=args.stress_tables_per_depth);write(args.output,data)
        for h,v in data["checkpoints"]["pooled"].items():
            print(h,v["coverage"],v["regular_precision"],v["regular_recall"])
