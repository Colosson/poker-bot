"""Paired persistent six-seat practice sessions with paid advice only on mixed postflop decisions."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import time

from cash_strategy.opponent_reads import TableReads
from experiments.cash_session import action_event
from experiments.short_stack_ab import Meter, ROOT, encoded, frozen_sources, observe, save_json, seed_for
from strategy.match import strategy_fingerprint
from strategy.match_checkpoint import MAX_INPUT, MatchPaused, RETRYABLE, usd
from strategy.policy import MODEL
from table.engine import Game


OUT = ROOT / "runs" / "postflop-nuevos-20261128"
BB, ENTRY, MAX_ENTRY, SEATS = 10_000, 100_000, 300_000, 6
HERO, MAX_CALLS, MAX_USD = 0, 300, .03
HOLDOUT, CALIBRATION = 20261128401, 20261128402
ARMS = ("control", "jev")


def settings(master, hands):
    sources = frozen_sources()
    for module in ("postflop_cash500", "new_opponents", "postflop_advice", "cash_session"):
        p = Path(__file__).with_name(module + ".py")
        sources[str(p.relative_to(ROOT))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return dict(scope="persistent_postflop_paired_cash", version=1, master_seed=master,
                seats=SEATS, hero_seat=HERO, hands_per_arm=hands, currency="simulated_COP", small_blind_cop=BB//2,
                big_blind_cop=BB, buy_in_min_cop=ENTRY, buy_in_max_cop=MAX_ENTRY,
                initial_stacks_cop=[ENTRY]*SEATS, rebuy_cop=ENTRY, rebuy_trigger="zero before the next hand",
                rake_bps=500, rake_cap_bb=3, no_flop_no_drop=True, temperature=.35, model_share=.25,
                equity_trials=72, provider_model=MODEL, weight_adjustment_enabled=False,
                sources=sources, engine_and_policy_sha256=strategy_fingerprint())


def paid_action(meter, key, view, plan, seed, draw):
    """Successful receipts replay. Each transient retry is separately committed and capped by the shared ledger."""
    while True:
        try:
            return meter.decision(key, view, plan, seed, draw)
        except MatchPaused as exc:
            if str(exc) != "provider_fallback":
                raise
            previous = meter.db.execute(
                "SELECT attempt,status FROM decision WHERE n=? AND deal=? AND hero=? AND seq=? ORDER BY attempt DESC LIMIT 1",
                key).fetchone()
            retryable = previous and (previous["status"] in RETRYABLE or previous["status"].startswith("http_5"))
            if not retryable or previous["attempt"] >= 3:
                raise
            time.sleep(2**(previous["attempt"]-1))


class Trajectory:
    def __init__(self, master, roster):
        self.master = master
        self.roster = roster
        self.game = Game(SEATS, seed_for("cash500-deck", master), stacks=[ENTRY]*SEATS,
                         small_blind=BB//2, big_blind=BB, buy_in_bb=MAX_ENTRY//BB, rake_bps=500, rake_cap_bb=3)
        self.reads = TableReads(SEATS)
        self.hands = []

    def play(self, number, meter=None, saved=None):
        from experiments.new_opponents import choose_opponent
        from experiments.postflop_advice import assess

        game = self.game
        opening = [ENTRY]*SEATS
        rebuys = [0]*SEATS
        if number > 1:
            prior = self.hands[-1]["closing"]
            rebuys = [ENTRY if amount == 0 else 0 for amount in prior]
            opening = [a + r for a, r in zip(prior, rebuys)]
            game.next_hand(stacks=opening)
        self.reads.start_hand(number)
        public_reads = self.reads.for_hero(HERO)
        history, trace = [], []
        mix_seed = seed_for("cash500-hero", self.master, number)
        noise = seed_for("cash500-opponents", self.master, number)
        cards = game.view(observer=HERO)["seats"][HERO]["cards"]
        while not game.done:
            actor = game.actor
            view = game.view(observer=actor)
            if saved is not None:
                action = saved["actions"][len(trace)]
                if any(action[k] != view[v] for k, v in
                       (("seat","actor"), ("seq","seq"), ("pot","pot"), ("street","street"), ("board","board"))):
                    raise ValueError("La traza pública de la mano guardada cambió")
                chosen = action["chosen"]
            elif actor == HERO:
                view["preflop_history"] = list(history)
                assessment = assess(view, seed=mix_seed, reads=public_reads)
                eligible = assessment["eligible"]
                local = assessment["local"]
                if eligible and (view["street"] not in ("flop", "turn", "river") or not assessment["mixed"]):
                    raise ValueError("Sólo se admite consejo en un estado mixto postflop")
                receipt = None
                if eligible and meter is not None:
                    receipt = paid_action(meter, (SEATS, number, HERO, view["seq"]), view,
                                          assessment["plan"], mix_seed, assessment["uniform_draw"])
                    if receipt["local_action_same_draw"] != local:
                        raise ValueError("El control del recibo no coincide con el sorteo local")
                chosen = receipt["chosen"] if receipt else local
                action = action_event(view, chosen, receipt or assessment["plan"])
                action.update(eligible=eligible, local=local, mixed=assessment["mixed"], advised=bool(receipt),
                              context=assessment["plan"]["context"], position=assessment["plan"]["position"],
                              effective_bb=assessment["plan"]["effective_bb"])
                if receipt:
                    action["advice"] = {field: receipt[field] for field in (
                        "raw_jev_family", "jev_probabilities", "local_family_weights", "applied_family_weights",
                        "uniform_draw", "local_raise_target", "cost_usd")}
            else:
                chosen = choose_opponent(view, noise, self.roster[actor])
                action = action_event(view, chosen, None)
            observe(self.reads, view, chosen)
            if view["street"] == "preflop":
                history.append({"seat": actor, "chosen": chosen})
            game.act(chosen)
            trace.append(action)
        self.reads.finish_hand()
        end = game.view(observer=HERO)
        closing = [s["stack"] for s in end["seats"]]
        if sum(opening) != sum(closing) + end["rake"]:
            raise ValueError("El total de fichas de la mesa no coincide con el rake")
        result = dict(hand=number, button=end["button"], opening=opening, closing=closing, rebuys=rebuys,
                      hero_net_cop=closing[HERO]-opening[HERO], table_rake_cop=end["rake"],
                      gross_pot_cop=end["final_pot"], hero_cards=cards, board=end["board"], actions=trace)
        if saved is not None and result != saved:
            raise ValueError("El cierre de la mano guardada difiere de su reproducción")
        self.hands.append(result)
        return result


def aggregate(hands):
    n = len(hands)
    if not n:
        return {"hands": 0}
    by_seat = []
    for seat in range(SEATS):
        rebuys = sum(h["rebuys"][seat] for h in hands)
        final = hands[-1]["closing"][seat]
        net = final - ENTRY - rebuys
        if net != sum(h["closing"][seat] - h["opening"][seat] for h in hands):
            raise ValueError("Saldo de jugador incoherente")
        by_seat.append(dict(seat=seat, starting_cop=ENTRY, rebuys=rebuys//ENTRY, rebuy_cop=rebuys,
                            total_invested_cop=ENTRY+rebuys, ending_cop=final, net_cop=net, bb100=100*net/(n*BB)))
    rake = sum(h["table_rake_cop"] for h in hands)
    if sum(s["net_cop"] for s in by_seat) != -rake:
        raise ValueError("El rake de la mesa difiere de la suma de los resultados")
    actions = [a for h in hands for a in h["actions"] if a["seat"] == HERO]
    by_street = {}
    for street in ("preflop", "flop", "turn", "river"):
        group = [a for a in actions if a["street"] == street]
        by_street[street] = dict(turns=len(group), mixed=sum(a["mixed"] for a in group),
                                 eligible=sum(a["eligible"] for a in group), calls=sum(a["advised"] for a in group),
                                 changed=sum(a["local"] != a["chosen"] for a in group))
    return dict(hands=n, hero=by_seat[HERO], seats=by_seat, table_rake_cop=rake,
                table_rake_bb100=100*rake/(n*BB), turns=len(actions), eligible=sum(a["eligible"] for a in actions),
                successful_calls=sum(a["advised"] for a in actions), changed=sum(a["local"] != a["chosen"] for a in actions),
                by_street=by_street)


def paired(control, jev):
    if len(control) != len(jev):
        raise ValueError("Las dos trayectorias tienen diferente cantidad de manos")
    for a, b in zip(control, jev):
        n = min(len(a["board"]), len(b["board"]))
        if (a["hand"] != b["hand"] or a["hero_cards"] != b["hero_cards"] or
                a["button"] != b["button"] or a["board"][:n] != b["board"][:n]):
            raise ValueError("Se perdieron los repartos comunes")


def quote(folder=OUT, hands=500):
    from experiments.new_opponents import session_roster
    start = time.monotonic()
    roster = session_roster(seed_for("cash500-roster", CALIBRATION), hero=HERO)
    t = Trajectory(CALIBRATION, roster)
    for i in range(1, hands+1):
        t.play(i)
    stats = aggregate(t.hands)
    history = json.loads((ROOT / "runs/mejoras-jev-20261128/ab.json").read_text())
    source = history["advice_by_context"]["postflop"]
    average_tokens = source["input_tokens"] / source["valid_calls"]
    estimated_calls = stats["eligible"] * 500 / hands
    result = dict(status="offline", calibration_hands=hands, predicted_hands=500, seed=CALIBRATION,
                  calibration_hero_turns=stats["turns"], calibration_eligible=stats["eligible"],
                  by_street=stats["by_street"], expected_calls=estimated_calls, historical_mean_input_tokens=average_tokens,
                  expected_usd=usd(round(estimated_calls*average_tokens)), reserve_per_attempt_usd=usd(MAX_INPUT),
                  cap_calls=MAX_CALLS, cap_usd=MAX_USD, elapsed_seconds=time.monotonic()-start,
                  provider_calls=0, note="Predicción de frecuencia con otra baraja, otro elenco y recorrido local.")
    save_json(Path(folder)/"cash500-cotizacion.json", result)
    return result


def run(folder=OUT, *, hands=500, max_calls=MAX_CALLS, max_usd=MAX_USD, sender=None, master=HOLDOUT):
    from experiments.new_opponents import session_roster
    if (type(hands) is not int or not 1 <= hands <= 500 or type(max_calls) is not int or
            not 1 <= max_calls <= MAX_CALLS or not math.isfinite(max_usd) or not 0 < max_usd <= MAX_USD):
        raise ValueError("Los topes permitidos son 500 manos, 300 llamadas y USD 0,03")
    folder = Path(folder)
    info = settings(master, hands)
    roster = session_roster(seed_for("cash500-roster", master), hero=HERO)
    roster_info = {str(s): dict(individual_id=r.individual_id, family=r.family) for s, r in roster.items()}
    info["opponents_for_evaluation"] = roster_info
    arms = {name: Trajectory(master, roster) for name in ARMS}
    if sender is None:
        from credentials import enable_jev
        enable_jev()
        if not os.getenv("TYPESAFE_API_KEY"):
            raise MatchPaused("missing_key")
    folder.mkdir(parents=True, exist_ok=True)
    with Meter(folder / "cash500.sqlite3", info, max_calls, max_usd, sender=sender) as meter:
        meter.ledger.retry_transient = True
        completed = 0
        try:
            for number in range(1, hands+1):
                for idx, name in enumerate(ARMS):
                    cached = meter.completed(idx, number)
                    result = arms[name].play(number, meter=meter if name == "jev" else None, saved=cached)
                    if cached is None:
                        meter.complete(idx, number, result)
                completed = number
        except MatchPaused as exc:
            status = dict(status=str(exc), completed_pairs=completed, settings=info, usage=meter.usage(),
                          max_usd=max_usd, max_calls=max_calls)
            save_json(folder / "cash500-estado.json", status)
            return status
        usage = meter.usage()
    ca, cb = arms["control"].hands, arms["jev"].hands
    paired(ca, cb)
    control, challenger = aggregate(ca), aggregate(cb)
    if challenger["successful_calls"] != usage["ok"] or challenger["eligible"] != usage["ok"]:
        raise ValueError("Los consejos aplicados y los recibos difieren")
    raw = "".join(encoded({"hand": i+1, "control": a, "jev": b})+"\n" for i,(a,b) in enumerate(zip(ca,cb)))
    output = folder / "cash500-manos.jsonl"
    tmp = output.with_suffix(".jsonl.tmp")
    tmp.write_bytes(raw.encode())
    tmp.replace(output)
    delta = challenger["hero"]["net_cop"] - control["hero"]["net_cop"]
    first_divergence = next((b["hand"] for b in cb if any(
        a.get("advised") and a["chosen"] != a["local"] for a in b["actions"])), None)
    results = dict(status="complete", settings=info, hands_per_arm=hands, total_hands=2*hands, control=control,
                   jev=challenger, delta_jev_minus_control_cop=delta, delta_bb100=delta*100/(hands*BB),
                   usage=usage, max_calls=max_calls, max_usd=max_usd, model=MODEL, paired_checks=hands,
                   first_advice_change_hand=first_divergence,
                   hands_with_different_hero_net=sum(a["hero_net_cop"] != b["hero_net_cop"] for a,b in zip(ca,cb)),
                   hand_log=output.name, hand_log_sha256=hashlib.sha256(raw.encode()).hexdigest(),
                   scope="Una sesión emparejada. Los stacks y las lecturas públicas evolucionan por separado; "
                         "las diferencias posteriores pueden proceder de decisiones anteriores.")
    save_json(folder/"cash500.json", results)
    save_json(folder/"cash500-estado.json", dict(status="complete", completed_pairs=completed, usage=usage))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["quote", "live"])
    parser.add_argument("--output", type=Path, default=OUT)
    parser.add_argument("--max-calls", type=int, default=MAX_CALLS)
    parser.add_argument("--max-usd", type=float, default=MAX_USD)
    args = parser.parse_args()
    if args.mode == "quote":
        print(json.dumps(quote(args.output), indent=2))
        return
    result = run(args.output, max_calls=args.max_calls, max_usd=args.max_usd)
    print(json.dumps({k: result.get(k) for k in ("status", "hands_per_arm", "delta_bb100", "usage")}, indent=2))
    if result["status"] != "complete":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
