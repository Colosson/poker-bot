"""A/B duplicado y cotización sin red para cash simulado de 10 y 20 BB."""
import argparse
import copy
import hashlib
import json
import math
import os
import random
import statistics
import time
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from cash_strategy import studied_jev as advisor
from experiments.short_stack_study import POSITIONS, _observe_turn
from strategy.match import bootstrap95, strategy_fingerprint
from strategy.match_checkpoint import Ledger, MAX_INPUT, MatchPaused, usd
from strategy.policy import MODEL
from table.engine import Game


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runs" / "mejoras-jev-20261128"
DEPTHS = (10, 20)
SEATS, BB, WARMUP, TRIALS = 6, 10000, 80, 72
TEMP, SHARE = .35, .25
HOLDOUT, CALIBRATION, TRAINING = 261129701, 261129702, 261129703


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def seed_for(domain, *identity):
    return int.from_bytes(hashlib.sha256(encoded([domain, *identity]).encode()).digest()[:8], "big")


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    tmp.replace(path)


def frozen_sources():
    paths = [Path(__file__), ROOT / "experiments/short_stack_study.py", ROOT / "experiments/cash_opponents.py",
             ROOT / "strategy/match_checkpoint.py"]
    paths.extend(p for p in sorted((ROOT / "cash_strategy").rglob("*"))
                 if p.suffix in (".py", ".json", ".csv") and not p.name.startswith("test_"))
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def config(blocks):
    from cash_strategy.training_pool import ROSTER
    return dict(blocks_per_depth=blocks, depths_bb=DEPTHS, seats=SEATS, ante=0, small_blind=BB//2,
                big_blind=BB, rake_bps=500, rake_cap_bb=3, temperature=TEMP, model_share=SHARE,
                warmup_hands=WARMUP, trials=TRIALS, holdout_seed=HOLDOUT, calibration_seed=CALIBRATION,
                training_seed=TRAINING, model=MODEL, mode="distribution", roster=ROSTER,
                sources=frozen_sources(), engine_and_equity_sha256=strategy_fingerprint())


def opponents(hero, layout):
    from cash_strategy.training_pool import ROSTER
    return {seat: ROSTER[((seat-hero-1) % SEATS + layout) % len(ROSTER)]
            for seat in range(SEATS) if seat != hero}


def table(depth, deck):
    return Game(SEATS, deck, small_blind=BB//2, big_blind=BB, buy_in_bb=depth, rake_bps=500, rake_cap_bb=3)


def observe(reads, view, chosen):
    # The engine gives the acting policy its own cards. The observer receives no hole cards.
    public = {k: v for k, v in view.items() if k not in ("opponent_reads", "preflop_history")}
    public["seats"] = [{k: value for k, value in s.items() if k != "cards"} for s in view["seats"]]
    reads.observe(public, chosen)


@lru_cache(maxsize=60)
def warm_reads(depth, hero, layout):
    from cash_strategy.opponent_reads import TableReads
    from cash_strategy.training_pool import choose_training_opponent
    reads = TableReads(SEATS)
    styles = opponents(hero, layout)
    styles[hero] = "regular_selective"  # fixed sparring player during independent training
    game = table(depth, seed_for("warm-deck", TRAINING, depth, hero, layout))
    for hand in range(WARMUP):
        if hand:
            game.next_hand(stacks=[BB*depth] * SEATS)
        reads.start_hand(("warm", hand))
        noise = seed_for("warm-opponents", TRAINING, depth, hero, layout, hand)
        while not game.done:
            view = game.view(observer=game.actor)
            action = choose_training_opponent(view, noise, styles[game.actor])
            observe(reads, view, action)
            game.act(action)
    return reads


class Meter:
    def __init__(self, path, settings, max_calls, max_usd, *, sender=None):
        if type(max_calls) is not int or max_calls <= 0:
            raise ValueError("El límite de llamadas debe ser entero y positivo")
        self.sender = sender or advisor.decide
        self.ledger = Ledger(path, settings, max_calls, max_usd, False)
        self.db = self.ledger.db
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS ab_turn (
              depth INTEGER, block INTEGER, hero INTEGER, seq INTEGER,
              digest TEXT NOT NULL, receipt TEXT, PRIMARY KEY(depth, block, hero, seq));
            CREATE TABLE IF NOT EXISTS ab_block (
              depth INTEGER, block INTEGER, summary TEXT NOT NULL, PRIMARY KEY(depth, block));
        """)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.ledger.__exit__(*exc)

    def decision(self, key, view, plan, seed, uniform):
        digest = hashlib.sha256(encoded([view, plan, seed, uniform]).encode()).hexdigest()
        clause = " WHERE depth=? AND block=? AND hero=? AND seq=?"
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO ab_turn VALUES(?,?,?,?,?,NULL)", (*key, digest))
        recorded = self.db.execute("SELECT digest FROM ab_turn" + clause, key).fetchone()[0]
        if recorded != digest:
            raise ValueError("El estado público, el plan o el sorteo cambiaron al reanudar")

        def send():
            result = self.sender(view, plan=plan, seed=seed, temperature=TEMP, trials=TRIALS,
                                 uniform_draw=uniform, mix_mode="distribution", model_share=SHARE, timeout=15)
            if not result["fallback"] and result["provider_used"]:
                if result["chosen"] not in {m["id"] for m in view["legal"]}:
                    raise ValueError("Acción ilegal del asesor")
                # Same transaction as Ledger's status/billing. A crash retains the prior reservation.
                self.db.execute("UPDATE ab_turn SET receipt=?" + clause, (encoded(result), *key))
            elif not result["fallback"]:
                raise ValueError("El nodo mixto no recibió distribución del proveedor")
            return result

        chosen = self.ledger.decide(key, view, send)
        row = self.db.execute("SELECT receipt FROM ab_turn" + clause, key).fetchone()[0]
        if not row or json.loads(row)["chosen"] != chosen:
            raise ValueError("El recibo guardado no corresponde a la acción registrada")
        return json.loads(row)

    def completed(self, depth, block):
        row = self.db.execute("SELECT summary FROM ab_block WHERE depth=? AND block=?", (depth, block)).fetchone()
        return json.loads(row[0]) if row else None

    def complete(self, depth, block, value):
        with self.db:
            self.db.execute("INSERT INTO ab_block VALUES(?,?,?)", (depth, block, encoded(value)))

    def usage(self, depth=None):
        where, args = (" WHERE n=?", (depth,)) if depth is not None else ("", ())
        attempts = self.db.execute("SELECT inputs, outputs, status, latency FROM decision" + where, args).fetchall()
        tokens = sum(row["inputs"] or 0 for row in attempts)
        unknown = sum(row["inputs"] is None for row in attempts)
        return dict(attempts=len(attempts), ok=sum(row["status"] == "ok" for row in attempts),
                    input_tokens=tokens, output_tokens=sum(row["outputs"] or 0 for row in attempts),
                    unknown_usage=unknown, known_usd=usd(tokens), committed_upper_usd=usd(tokens+unknown*MAX_INPUT),
                    remote_seconds=sum((row["latency"] or 0)/1000 for row in attempts),
                    failures=dict(Counter(row["status"] for row in attempts if row["status"] != "ok")))


def play(depth, block, hero, master, *, meter=None, challenger=False):
    from cash_strategy.read_policy import decide_with_reads
    from cash_strategy.training_pool import choose_training_opponent
    deck = seed_for("test-deck", master, depth, block)
    noise = seed_for("test-opponents", master, depth, block, hero)
    mix = seed_for("test-mix", master, depth, block, hero)
    layout = block % 5
    roles = opponents(hero, layout)
    game = table(depth, deck)
    reads = copy.deepcopy(warm_reads(depth, hero, layout))
    reads.start_hand(("test", master, depth, block, hero))
    counts, history = Counter(hands=1), []
    entered, raised = False, False
    while not game.done:
        actor = game.actor
        view = game.view(observer=actor)
        if actor == hero:
            view["opponent_reads"] = reads.for_hero(hero)
            view["preflop_history"] = list(history)
            plan = decide_with_reads(view, seed=mix, temperature=TEMP, trials=TRIALS)
            uniform = advisor.family_action_draw(view, seed=mix)
            local = advisor.local_control(plan, uniform_draw=uniform)["chosen"]
            chosen = local
            mixed = advisor.needs_jev(plan, TEMP)
            if mixed and challenger:
                response = meter.decision((depth, block, hero, view["seq"]), view, plan, mix, uniform)
                chosen = response["chosen"]
                counts["changed"] += int(chosen != local)
                if chosen != local:
                    counts["switch_" + advisor.family(local) + "_to_" + advisor.family(chosen)] += 1
            counts["mixed"] += int(mixed)
            counts.update(_observe_turn(view, chosen))
            if view["street"] == "preflop":
                entered |= chosen == "call" or chosen.startswith("raise_to_")
                raised |= chosen.startswith("raise_to_")
        else:
            chosen = choose_training_opponent(view, noise, roles[actor])
        observe(reads, view, chosen)
        if game.street == "preflop":
            history.append(dict(seat=actor, chosen=chosen))
        game.act(chosen)
    end = game.view(observer=hero)
    deltas = [s["stack"]-s["start_stack"] for s in end["seats"]]
    if sum(deltas) != -end["rake"]:
        raise ValueError("Liquidación incoherente con la comisión")
    counts.update(net_chips=deltas[hero], table_rake_chips=end["rake"], vpip=int(entered), pfr=int(raised))
    return dict(counts)


def arm_summary(records):
    counts = Counter()
    for record in records:
        counts.update(record)
    if not counts["hands"]:
        return {}
    return {**counts, "bb100": counts["net_chips"]*100/(BB*counts["hands"]),
            "vpip_pct": 100*counts["vpip"]/counts["hands"], "pfr_pct": 100*counts["pfr"]/counts["hands"],
            "mixed_pct": 100*counts["mixed"]/max(1,counts["turns"])}


def aggregate(pairs):
    control = arm_summary(row for pair in pairs for row in pair["control"])
    challenger = arm_summary(row for pair in pairs for row in pair["challenger"])
    vals = [100*sum(b["net_chips"]-a["net_chips"] for a,b in zip(p["control"], p["challenger"]))/(BB*SEATS)
            for p in pairs]
    return dict(completed_blocks=len(pairs), control=control, challenger=challenger,
                delta_bb100=statistics.mean(vals) if vals else None, paired_ci95_bb100=bootstrap95(vals),
                blocks_with_nonzero_delta=sum(v != 0 for v in vals),
                pairs_with_different_net=sum(a["net_chips"] != b["net_chips"] for p in pairs
                                             for a,b in zip(p["control"], p["challenger"])),
                by_position={pos: {arm:arm_summary(p[arm][i] for p in pairs) for arm in ("control","challenger")}
                             for i,pos in enumerate(POSITIONS)})


def quote(calibration_blocks=16, targets=(128,256)):
    if calibration_blocks < 1 or any(n < 1 for n in targets):
        raise ValueError("Se necesitan bloques positivos")
    reference = json.loads((ROOT / "runs/estudio-short-stack-20261128/muestra-jev.json").read_text())
    archived = [r for c in reference["cases"] for r in c["results"] if r.get("provider_used")]
    mean_tokens = statistics.mean(r["input_tokens"] for r in archived)
    mean_seconds = statistics.mean(r["latency_ms"]/1000 for r in archived)
    started = time.monotonic()
    rates = {}
    for depth in DEPTHS:
        samples = [arm_summary(play(depth, block, hero, CALIBRATION) for hero in range(SEATS))
                   for block in range(calibration_blocks)]
        rates[depth] = dict(hands=SEATS*calibration_blocks, hero_turns=sum(s["turns"] for s in samples),
                            mixed_calls=sum(s["mixed"] for s in samples),
                            mixed_calls_per_block=statistics.mean(s["mixed"] for s in samples),
                            ci95_mixed_calls_per_block=bootstrap95([s["mixed"] for s in samples]))
    estimates = []
    for n in targets:
        calls = sum(r["mixed_calls_per_block"]*n for r in rates.values())
        sent = math.ceil(calls)
        estimates.append(dict(blocks_per_depth=n, hands_per_arm=n*SEATS*len(DEPTHS), expected_calls=sent,
                              expected_input_tokens=round(calls*mean_tokens), expected_usd=usd(round(calls*mean_tokens)),
                              estimated_remote_seconds=calls*mean_seconds, recommended_call_limit=math.ceil(1.6*sent),
                              recommended_usd_limit=round(usd(math.ceil(1.6*sent*mean_tokens)+MAX_INPUT), 4)+.0001))
    return dict(kind="offline_quote", settings=config(calibration_blocks), calibration_by_depth=rates,
                targets=estimates, historical_receipts=len(archived), historical_mean_input_tokens=mean_tokens,
                historical_mean_latency_s=mean_seconds, reserved_usd_per_unknown_call=usd(MAX_INPUT),
                elapsed_seconds=time.monotonic()-started,
                limitations="Las trayectorias con consejo pueden divergir. Los tokens y la latencia por consulta "
                            "proceden del banco anterior; los resúmenes de rivales pueden alargar el mensaje.")


def live(folder, *, blocks, max_calls, max_usd, sender=None):
    if blocks < 1:
        raise ValueError("Se necesitan bloques positivos")
    clock = time.monotonic()
    settings = config(blocks)
    if sender is None:
        from credentials import enable_jev
        enable_jev()
        if not os.environ.get("TYPESAFE_API_KEY"):
            raise MatchPaused("missing_key")
    folder = Path(folder)
    folder.mkdir(exist_ok=True, parents=True)
    stop = None
    with Meter(folder/"ab.sqlite3", settings, max_calls, max_usd, sender=sender) as meter:
        all_pairs = defaultdict(list)
        for block in range(blocks):
            for depth in DEPTHS:
                result = meter.completed(depth, block)
                if result is None and stop is None:
                    result = {"block":block, "control":[], "challenger":[]}
                    try:
                        for hero in range(SEATS):
                            result["control"].append(play(depth, block, hero, HOLDOUT))
                            result["challenger"].append(play(depth, block, hero, HOLDOUT, meter=meter, challenger=True))
                    except MatchPaused as error:
                        stop, result = str(error), None
                    if result is not None:
                        meter.complete(depth, block, result)
                if result is not None:
                    all_pairs[depth].append(result)
        by_depth = {}
        for depth in DEPTHS:
            group = aggregate(all_pairs[depth])
            usage = meter.usage(depth)
            complete = len(all_pairs[depth]) == blocks
            ch = group["challenger"]
            group.update(usage=usage, usd_per_1000_hero_turns=(1000*usage["known_usd"]/ch["turns"]
                         if complete and ch.get("turns") else None),
                         usd_per_1000_hands=1000*usage["known_usd"]/ch["hands"] if complete else None)
            by_depth[depth] = group
        common = min(len(pairs) for pairs in all_pairs.values())
        paired = [[sum(b["net_chips"]-a["net_chips"] for a,b in zip(p["control"], p["challenger"]))
                  for p in all_pairs[d][:common]] for d in DEPTHS]
        scaled = [sum(vals)*100/(BB*SEATS*len(DEPTHS)) for vals in zip(*paired)]
        usage = meter.usage()
        turns = sum(group["challenger"].get("turns",0) for group in by_depth.values())
        hands = sum(group["challenger"].get("hands",0) for group in by_depth.values())
        result = dict(kind="paid_full_hand_ab", status=stop or "complete", settings=settings, usage=usage,
                      max_calls=max_calls, max_usd=max_usd, by_depth=by_depth, common_blocks=common,
                      delta_bb100=statistics.mean(scaled) if scaled else None, paired_ci95_bb100=bootstrap95(scaled),
                      usd_per_1000_hero_turns=1000*usage["known_usd"]/turns if not stop and turns else None,
                      usd_per_1000_hands=1000*usage["known_usd"]/hands if not stop and hands else None,
                      usd_per_1000_calls=1000*usage["known_usd"]/usage["attempts"] if usage["attempts"] else None,
                      elapsed_this_invocation_seconds=time.monotonic()-clock,
                      interpretation="Desafiante menos control, neto de rake. Cada bloque agrupa seis posiciones. "
                      "El IC percentil del 95 % por bloques condiciona a la biblioteca independiente de 80 manos "
                      "públicas por mesa y a los cinco rivales sintéticos. Pocos bloques con diferencias limitan "
                      "la interpretación de un intervalo estrecho o degenerado.")
        save_json(folder/"ab.json", result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUT)
    sub = parser.add_subparsers(dest="mode", required=True)
    dry = sub.add_parser("quote")
    dry.add_argument("--calibration-blocks", type=int, default=16)
    dry.add_argument("--targets", type=int, nargs="+", default=[128,256])
    paid = sub.add_parser("live")
    paid.add_argument("--blocks", type=int, required=True)
    paid.add_argument("--max-calls", type=int, required=True)
    paid.add_argument("--max-usd", type=float, required=True)
    args = parser.parse_args()
    if args.mode == "quote":
        result = quote(args.calibration_blocks, args.targets)
        save_json(args.output/"cotizacion-ab.json", result)
        print(json.dumps(result["targets"], indent=2))
    else:
        result = live(args.output, blocks=args.blocks, max_calls=args.max_calls, max_usd=args.max_usd)
        print(json.dumps({k: result[k] for k in ("status","common_blocks","usage","delta_bb100","paired_ci95_bb100")}))
        if result["status"] != "complete":
            raise SystemExit(2)


if __name__ == "__main__":
    main()
