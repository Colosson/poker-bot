"""Stratified, duplicate full-hand experiment with paid advice restricted to mixed postflop turns."""
import argparse
import hashlib
import json
import math
import os
import random
import sqlite3
import time
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from cash_strategy import studied_jev as advisor
from cash_strategy.opponent_reads import TableReads
from experiments import short_stack_ab as common
from experiments.new_opponents import FAMILIES, choose_opponent, make_individual, stratified_roster
from experiments.postflop_advice import assess
from experiments.short_stack_study import _observe_turn
from strategy.match import strategy_fingerprint
from strategy.match_checkpoint import MatchPaused, MAX_INPUT, RETRYABLE, usd


OUT = common.ROOT / "runs/postflop-nuevos-20261128"
HOLDOUT, CALIBRATION, TRAINING = 281130931, 281130932, 281130933
BLOCKS, WARM, CALL_LIMIT, USD_LIMIT = 160, 48, 1800, .12
DEPTHS = (10,20)
SEATS, BB = common.SEATS, common.BB
STRATA = tuple((d,f) for d in DEPTHS for f in FAMILIES)
ARMS = ("control","challenger")
STREETS = ("flop","turn","river")
B = 4000


def settings(blocks=BLOCKS):
    paths = [Path(__file__), common.ROOT/"experiments/postflop_advice.py",
             common.ROOT/"experiments/new_opponents.py", common.ROOT/"experiments/short_stack_ab.py",
             common.ROOT/"experiments/short_stack_study.py", common.ROOT/"experiments/cash_opponents.py",
             common.ROOT/"strategy/match_checkpoint.py"]
    paths += [common.ROOT/"cash_strategy"/f for f in ("short_stack.py","ranges.py","studied_jev.py",
                                                      "opponent_reads.py","data/short_cash_styles.json")]
    return dict(blocks_per_cell=blocks, positions_per_block=SEATS, depths_bb=DEPTHS, families=FAMILIES,
                small_blind=BB//2,big_blind=BB,ante=0,rake_bps=500,rake_cap_bb=3,
                holdout_seed=HOLDOUT,calibration_seed=CALIBRATION,training_seed=TRAINING,
                model=common.MODEL,model_share=common.SHARE,temperature=common.TEMP,trials=common.TRIALS,
                warmup_hands_per_lineup=WARM, strategy="decide_study", scope="mixed_postflop_only",
                reads="prior_completed_public_hands_for_prompt_only", ci_bootstrap_draws=B,
                sources={str(p.relative_to(common.ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
                engine_and_equity_sha256=strategy_fingerprint(), max_calls=CALL_LIMIT,max_usd=USD_LIMIT)


class RecoveringMeter(common.Meter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ledger.retry_transient = True

    def decision(self, key, view, plan, seed, uniform):
        if view["street"] not in STREETS or not advisor.needs_jev(plan, common.TEMP):
            raise ValueError("Attempted a prohibited preflop or single-family consultation")
        while True:
            try:
                return super().decision(key, view, plan, seed, uniform)
            except MatchPaused as error:
                row = self.db.execute("SELECT status,attempt FROM decision WHERE n=? AND deal=? AND hero=? AND seq=? "
                                      "ORDER BY attempt DESC LIMIT 1", key).fetchone()
                if (str(error) != "provider_fallback" or not row or row["attempt"] >= 3 or
                        not (row["status"] in RETRYABLE or row["status"].startswith("http_5"))):
                    raise
                time.sleep(2 ** row["attempt"])


def seat_map(roster, hero):
    # A rotation moves the same individuals and observed histories together.
    return {(seat + hero) % SEATS: individual for seat,individual in roster.items()}


@lru_cache(maxsize=32)
def lineup(depth, focal, block, phase):
    seed = common.seed_for("postflop-lineup", phase, depth, focal, block)
    canonical = stratified_roster(focal,seed,hero=0)
    if set(canonical) != set(range(1,SEATS)) or len({p.individual_id for p in canonical.values()}) != SEATS-1:
        raise ValueError("Every opposing seat requires a distinct fixed individual")
    # The sixth player is a sparring partner on the warm-up table. Its observations are discarded.
    warm_styles = {**canonical, 0:make_individual("selective_aggressive",common.seed_for("spar",TRAINING,seed))}
    observer = TableReads(SEATS)
    g = common.table(depth, common.seed_for("warm-deck",TRAINING,seed))
    for hand in range(WARM):
        if hand:
            g.next_hand(stacks=[depth*BB]*SEATS)
        observer.start_hand(hand)
        noise = common.seed_for("warm-opponents",TRAINING,seed,hand)
        while not g.done:
            v = g.view(observer=g.actor)
            chosen = choose_opponent(v,noise,warm_styles[g.actor])
            # No card, stack, assigned family, or simulation parameter reaches this classifier.
            observer.observe({k:v[k] for k in ("seq","street","actor","done","to_call","legal")},chosen)
            g.act(chosen)
        observer.finish_hand()
    reads = observer.for_hero(0)
    if any(r["hands"] != WARM for r in reads.values()):
        raise ValueError("Warm-up observation count disagrees with schedule")
    return canonical,reads


def first_flop(view,hero,roster):
    live = [s["seat"] for s in view["seats"] if s["status"] in ("active","all_in")]
    if hero not in live:
        return "hero_folded"
    if len(live) != 2:
        return "multiway"
    return roster[next(s for s in live if s != hero)].family


def play(depth, focal, block, hero, phase, *, meter=None, on_advice=None):
    canonical,prior = lineup(depth,focal,block,phase)
    roster,reads = seat_map(canonical,hero),seat_map(prior,hero)
    deck = common.seed_for("postflop-holdout-deck",phase,depth,focal,block)
    noise = common.seed_for("postflop-holdout-opponents",phase,depth,focal,block,hero)
    mix = common.seed_for("postflop-holdout-mix",phase,depth,focal,block,hero)
    game = common.table(depth,deck)
    counts, history = Counter(hands=1), []
    flop_group = None
    exposed = False
    while not game.done:
        actor = game.actor
        v = game.view(observer=actor)
        if flop_group is None and v["street"]=="flop":
            flop_group = first_flop(v,hero,roster)
        if actor == hero:
            v["preflop_history"] = list(history)
            assessment = assess(v, seed=mix, reads=reads)
            chosen = local = assessment["local"]
            if v["street"]=="preflop":
                counts["preflop_mixed"] += int(assessment["mixed"])
            if assessment["eligible"]:
                exposed = True
                counts["mixed"] += 1
                counts["mixed_"+v["street"]] += 1
                if meter:
                    cell_block = block*len(FAMILIES)+FAMILIES.index(focal)
                    r = meter.decision((depth,cell_block,hero,v["seq"]),v,assessment["plan"],mix,assessment["uniform_draw"])
                    if on_advice is not None:
                        on_advice(game=game,roster=roster,history=tuple(history),receipt=r,view=v,plan=assessment["plan"],
                                  seed=mix,opponent_seed=noise,depth=depth,focal=focal,block=block,hero=hero,seq=v["seq"])
                    chosen = r["chosen"]
                    counts["changed"] += int(chosen!=local)
                    counts["changed_"+v["street"]] += int(chosen!=local)
            counts.update(_observe_turn(v,chosen))
        else:
            chosen = choose_opponent(v,noise,roster[actor])
        if v["street"]=="preflop":
            history.append(dict(seat=actor,chosen=chosen))
        game.act(chosen)
    end = game.view(observer=hero)
    delta = [s["stack"]-s["start_stack"] for s in end["seats"]]
    if sum(delta) != -end["rake"]:
        raise ValueError("Net chips and table rake disagree")
    voluntary = [x["chosen"] for x in history if x["seat"]==hero]
    counts.update(net_chips=delta[hero],table_rake_chips=end["rake"],hands_exposed=int(exposed),
                  vpip=int(any(x=="call" or x.startswith("raise_to_") for x in voluntary)),
                  pfr=int(any(x.startswith("raise_to_") for x in voluntary)))
    return dict(counts=counts,flop=flop_group or "no_flop_turn",preflop=history)


def play_block(depth,focal,block,meter):
    record = {"block":block,"control":[],"challenger":[],"flop":[]}
    members,_ = lineup(depth,focal,block,HOLDOUT)
    record["composition"] = dict(Counter(p.family for p in members.values()))
    for hero in range(SEATS):
        a = play(depth,focal,block,hero,HOLDOUT)
        b = play(depth,focal,block,hero,HOLDOUT,meter=meter)
        if a["preflop"] != b["preflop"] or a["flop"] != b["flop"]:
            raise ValueError("Preflop or the initial flop subgroup changed between arms")
        record["control"].append(a["counts"])
        record["challenger"].append(b["counts"])
        record["flop"].append(a["flop"])
    return record


def group_summary(strata, *, hu=None):
    """For every resample, draw whole six-rotation blocks independently within each selected stratum."""
    group_counts = {arm:Counter() for arm in ARMS}
    different_net = 0
    by_stratum = []
    for records in strata:
        contributions = []
        for block in records:
            hands,net = 0,0
            for i,group in enumerate(block["flop"]):
                if hu is not None and hu!=group:
                    continue
                a,b = block["control"][i],block["challenger"][i]
                hands += 1
                different_net += int(a["net_chips"]!=b["net_chips"])
                net += b["net_chips"]-a["net_chips"]
                for arm in ARMS:
                    group_counts[arm].update(block[arm][i])
            contributions.append((net,hands))
        if contributions:
            by_stratum.append(contributions)
    arms = {}
    for arm,count in group_counts.items():
        hands,turns = count["hands"],count["turns"]
        arms[arm] = {**count,"hands":hands,"changed":count["changed"],"mixed":count["mixed"],
                     "bb100":100*count["net_chips"]/(BB*hands) if hands else None,
                     "vpip_pct":100*count["vpip"]/hands if hands else None,
                     "pfr_pct":100*count["pfr"]/hands if hands else None,
                     "mixed_pct":100*count["mixed"]/turns if turns else None}
    delta = arms["challenger"]["net_chips"]-arms["control"]["net_chips"] if arms["control"]["hands"] else 0
    count = arms["control"]["hands"]
    limits = interval(by_stratum) if count else (None,None)
    return {**arms, "pairs_with_different_net":different_net, "delta_bb100":100*delta/(BB*count) if count else None,
            "block_count":sum(len(v) for v in by_stratum),
            "blocks_with_nonzero_delta":sum(net!=0 for cell in by_stratum for net,_ in cell),
            "paired_ci95_bb100":limits[0],"paired_ci99_bb100":limits[1]}


def interval(strata):
    if any(len(cell)<2 for cell in strata):
        return None,None
    rng = random.Random(531763)
    values = []
    for _ in range(B):
        numerator, denominator = 0,0
        for cell in strata:
            for delta,hands in rng.choices(cell,k=len(cell)):
                numerator += delta
                denominator += hands
        if denominator:
            values.append(100*numerator/(BB*denominator))
    if not values:
        return None,None
    values.sort()
    last = len(values)-1
    return tuple([values[math.floor(last*tail)], values[math.ceil(last*(1-tail))]] for tail in (.025,.005))


def calibration(blocks=24):
    if blocks < 1:
        raise ValueError("Positive calibration size required")
    historical = json.loads((common.OUT/"ab.json").read_text())
    reference = historical["advice_by_context"]["postflop"]
    mean_tokens = reference["input_tokens"]/reference["valid_calls"]
    mean_seconds = historical["usage"]["remote_seconds"]/historical["usage"]["attempts"]
    start = time.monotonic()
    cells = {}
    for depth,focal in STRATA:
        counts = Counter()
        for block in range(blocks):
            for hero in range(SEATS):
                counts.update(play(depth,focal,block,hero,CALIBRATION)["counts"])
        cells[f"{depth}/{focal}"] = {"hands":counts["hands"],"turns":counts["turns"],"mixed":counts["mixed"]}
    expected = sum(cell["mixed"] for cell in cells.values())*BLOCKS/blocks
    return dict(settings=settings(),phase="offline",calibration_blocks_per_cell=blocks,cells=cells,
                expected_calls=math.ceil(expected),expected_input_tokens=round(expected*mean_tokens),
                expected_usd=usd(round(expected*mean_tokens)),expected_remote_seconds=expected*mean_seconds,
                estimated_simulation_seconds_for_live=(time.monotonic()-start)*BLOCKS/blocks,
                historical_postflop_input_tokens_per_call=mean_tokens,source_receipts=reference["valid_calls"],
                warmup_hands_per_lineup=WARM,elapsed_seconds=time.monotonic()-start,
                note="La calibración usa semillas separadas. Las decisiones del tratamiento pueden cambiar "
                     "cuántos nodos mixtos se alcanzan. El consumo histórico incluye lecturas públicas.")


class ReceiptReader:
    """Read an already billed node. No provider imports, key lookup, reservations or writes."""
    def __init__(self,path):
        self.db = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)
        self.db.row_factory = sqlite3.Row

    def __enter__(self):
        return self

    def __exit__(self,*exc):
        self.db.close()

    def decision(self,key,view,plan,seed,uniform):
        row = self.db.execute("SELECT digest,receipt FROM ab_turn WHERE depth=? AND block=? AND hero=? AND seq=?",
                              key).fetchone()
        digest = hashlib.sha256(common.encoded([view,plan,seed,uniform]).encode()).hexdigest()
        if not row or row["digest"]!=digest or not row["receipt"]:
            raise ValueError(f"Missing or mismatched recorded decision {key}")
        return json.loads(row["receipt"])


def verified_usage(meter,complete):
    valid_by_street = defaultdict(Counter)
    rows = meter.db.execute("""
        SELECT t.depth,t.block,t.hero,t.seq,t.receipt,d.street,d.inputs,d.outputs,d.chosen
        FROM ab_turn t JOIN decision d ON (t.depth,t.block,t.hero,t.seq)=(d.n,d.deal,d.hero,d.seq)
        WHERE d.status='ok'
    """)
    for row in rows:
        receipt = json.loads(row["receipt"])
        street = row["street"]
        if street not in STREETS or receipt["context"]!="postflop":
            raise ValueError("Jev was consulted outside postflop")
        local = advisor.local_control(dict(action_weights=receipt["local_family_weights"],
                                          raise_target=receipt["local_raise_target"]),
                                     uniform_draw=receipt["uniform_draw"])["chosen"]
        alt = advisor.apply_advice(receipt["local_family_weights"],receipt["jev_probabilities"],receipt["raw_jev_family"],
                                   uniform_draw=receipt["uniform_draw"],raise_target=receipt["local_raise_target"],
                                   model_share=common.SHARE)
        if (receipt["chosen"]!=row["chosen"] or alt["chosen"]!=row["chosen"] or local!=receipt["local_action_same_draw"]
                or receipt["mix_mode"]!="distribution" or receipt["model_share"]!=common.SHARE
                or receipt["temperature"]!=common.TEMP or receipt["input_tokens"]!=row["inputs"]
                or receipt["output_tokens"]!=row["outputs"] or alt["weights"]!=receipt["applied_family_weights"]):
            raise ValueError("Paid advice does not replay with the preserved draw and size")
        valid_by_street[street].update(calls=1,changed_same_draw=int(row["chosen"]!=local),inputs=row["inputs"],
                                       outputs=row["outputs"])
    slips = meter.db.execute("SELECT count(*) FROM (SELECT 1 FROM decision WHERE status='ok' "
                              "GROUP BY n,deal,hero,seq HAVING count(*)>1)").fetchone()[0]
    if slips or (complete and meter.db.execute("SELECT count(*) FROM ab_turn WHERE receipt IS NULL").fetchone()[0]):
        raise ValueError("Duplicate valid attempts or missing receipts")
    return {k:dict(v,known_usd=usd(v["inputs"])) for k,v in valid_by_street.items()}


def make_report(cache,meter,stamp,status,elapsed):
    def subset(depth=None,focal=None):
        return [cache[d,f] for d,f in STRATA if (depth is None or depth==d) and (focal is None or focal==f)]
    grouped = group_summary(subset())
    complete = status=="complete"
    usage = meter.usage()
    by_street = verified_usage(meter,complete)
    if complete and (sum(s["calls"] for s in by_street.values())!=grouped["challenger"]["mixed"]
                     or sum(s["changed_same_draw"] for s in by_street.values())!=grouped["challenger"]["changed"]):
        raise ValueError("Paid turn counters and completed games disagree")
    hands,turns = grouped["challenger"]["hands"],grouped["challenger"].get("turns",0)
    def costs(key):
        return {"known":1000*usage["known_usd"]/key,"upper":1000*usage["committed_upper_usd"]/key} if complete and key else None
    mixes = {}
    for focal in FAMILIES:
        patterns,opposing = Counter(),Counter()
        for records in subset(focal=focal):
            for record in records:
                opposing.update(record["composition"])
                name = ", ".join(f"{p}×{v}" for p,v in sorted(record["composition"].items()))
                patterns[name] += 1
        mixes[focal] = dict(blocks_by_composition=patterns,opposing_seats_across_blocks=opposing)
    groups = {f:group_summary(subset(focal=f)) for f in FAMILIES}
    cells = {str(d):{f:group_summary(subset(d,f)) for f in FAMILIES} for d in DEPTHS}
    return dict(status=status,settings=stamp,overall=grouped,by_depth={str(d):group_summary(subset(depth=d)) for d in DEPTHS},
                by_focal=groups,by_depth_focal=cells,compositions=mixes,
                by_initial_heads_up_rival={f:group_summary(subset(),hu=f) for f in FAMILIES},
                initial_flop_group_counts=dict(Counter(k for cell in subset() for block in cell for k in block["flop"])),
                advice_by_street=by_street,usage=usage,usd_per_1000_turns=costs(turns),usd_per_1000_hands=costs(hands),
                elapsed_seconds=elapsed, max_calls=CALL_LIMIT,max_usd=USD_LIMIT,ci_note=
                "Desafiante menos control. Remuestreo de repartos independientes dentro de cada estrato, "
                "manteniendo juntas sus seis rotaciones. Los IC 99 % son marginales y sirven para una corrección "
                "de Bonferroni nominal entre los cinco perfiles de una familia. Un intervalo degenerado con "
                "escasas discordancias no demuestra equivalencia.",subgroup_note=
                "Composición de mesa prefijada antes del reparto. El diagnóstico HU condiciona al rival único "
                "en el primer flop con acción del héroe o de su rival, cuando siguen dos jugadores. El resultado "
                "es el neto de la mano completa. Las demás manos sólo figuran en la comparación de mesas.")


def live(folder, *, blocks=BLOCKS, sender=None):
    folder = Path(folder)
    stamp = settings(blocks)
    if sender is None:
        quote = json.loads((folder/"cotizacion.json").read_text())
        if common.encoded(quote["settings"])!=common.encoded(stamp):
            raise ValueError("La cotización y los parámetros congelados difieren")
        from credentials import enable_jev
        enable_jev()
        if not os.getenv("TYPESAFE_API_KEY"):
            raise MatchPaused("missing_key")
    cache = {(d,f):[] for d,f in STRATA}
    start = time.monotonic()
    status = "complete"
    with RecoveringMeter(folder/"ab.sqlite3",stamp,CALL_LIMIT,USD_LIMIT,sender=sender) as meter:
        meter.db.execute("CREATE TABLE IF NOT EXISTS runtime (id INTEGER PRIMARY KEY, seconds REAL)")
        with meter.db:
            cursor = meter.db.execute("INSERT INTO runtime(seconds) VALUES(0)")
        for block in range(blocks):
            for depth,focal in STRATA:
                key = block*len(FAMILIES)+FAMILIES.index(focal)
                record = meter.completed(depth,key)
                if record is None and status=="complete":
                    try:
                        record = play_block(depth,focal,block,meter)
                    except MatchPaused as exc:
                        status = str(exc)
                    if record is not None:
                        meter.complete(depth,key,record)
                    with meter.db:
                        meter.db.execute("UPDATE runtime SET seconds=? WHERE id=?",(time.monotonic()-start,cursor.lastrowid))
                if record is not None:
                    cache[depth,focal].append(record)
        elapsed = meter.db.execute("SELECT sum(seconds) FROM runtime").fetchone()[0]
        result = make_report(cache,meter,stamp,status,elapsed)
    common.save_json(folder/"ab.json",result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=OUT)
    sub = parser.add_subparsers(dest="mode",required=True)
    dry = sub.add_parser("quote")
    dry.add_argument("--calibration-blocks",type=int,default=24)
    sub.add_parser("live")
    args = parser.parse_args()
    if args.mode=="quote":
        result = calibration(args.calibration_blocks)
        common.save_json(args.output/"cotizacion.json",result)
        print(json.dumps({k:result[k] for k in ("expected_calls","expected_input_tokens","expected_usd")}))
    else:
        result = live(args.output)
        print(json.dumps({k:result[k] for k in ("status","usage","elapsed_seconds")}))
        if result["status"]!="complete":
            raise SystemExit(2)


if __name__=="__main__":
    main()
