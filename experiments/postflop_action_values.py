"""Estimate the value of the recorded Jev probabilities at reached postflop decisions, offline."""
import argparse
import copy
import hashlib
import json
import math
import random
import sqlite3
import statistics
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from experiments import postflop_ab as ab
from experiments.new_opponents import FAMILIES, choose_opponent
from experiments.postflop_advice import assess

DRAWS = 24
EVALUATION_SEED = 281131041


def play_out(origin, first_action, cards, hero, roster, mix_seed, opponent_seed):
    game = copy.deepcopy(origin)
    game._deck = list(cards)
    game.act(first_action)
    while not game.done:
        view = game.view(observer=game.actor)
        if game.actor == hero:
            # All subsequent choices use the same local reference policy.
            chosen = assess(view, seed=mix_seed, reads={})["local"]
        else:
            chosen = choose_opponent(view, opponent_seed, roster[game.actor])
        game.act(chosen)
    return game.seats[hero].stack


def evaluate_turn(*, game, roster, receipt, depth, focal, block, hero, seq, plan=None, **_unused):
    if game.street not in ab.STREETS or hero != game.actor or seq != game.seq:
        raise ValueError("Se requiere el turno postflop del agente")
    local = receipt["local_family_weights"]
    hybrid = receipt["applied_family_weights"]
    if set(local) != set(hybrid) or "raise" not in local or len(local) != 2:
        raise ValueError("La continuación presupone dos familias, una de ellas agresiva")
    passive, = set(local) - {"raise"}
    raise_id = receipt["local_raise_target"]
    legal = {a["id"] for a in game.view(observer=hero)["legal"]}
    if (passive not in ("check","call","fold") or passive not in legal or raise_id not in legal
            or not raise_id.startswith("raise_to_")):
        raise ValueError("Las acciones del recibo deben pertenecer al menú observado")
    for weights in (local,hybrid):
        if (any(type(w) not in (int,float) or not math.isfinite(w) or not 0 <= w <= 1
                for w in weights.values()) or not math.isclose(sum(weights.values()),1.,abs_tol=1e-8)):
            raise ValueError("Probabilidades inválidas en el recibo")
    if plan is not None and (raise_id != plan["raise_target"] or local != ab.advisor.family_weights(plan)):
        raise ValueError("El recibo difiere del plan local reconstruido")
    rng = random.Random(ab.common.seed_for("qvalue", EVALUATION_SEED, depth, focal, block, hero, seq))
    live = [s for s in roster if game.seats[s].status in ("active", "all_in")]
    family = roster[live[0]].family if len(live) == 1 else "multiway"
    public_style = None
    if len(live) == 1 and plan is not None:
        public_style = next((r["style"] for r in plan.get("observed_rivals", []) if r["seat"] == live[0]), None)
    initial_cards = sorted(game._deck)
    outcomes = []
    for _ in range(DRAWS):
        cards = initial_cards[:]
        rng.shuffle(cards)
        seeds = (rng.getrandbits(64), rng.getrandbits(64))
        aggressive = play_out(game, raise_id, cards, hero, roster, *seeds)
        waiting = play_out(game, passive, cards, hero, roster, *seeds)
        outcomes.append((aggressive - waiting) / game.big_blind_amount)
    shift = hybrid["raise"] - local["raise"]
    return dict(depth=depth, focal=focal, block=block, hero=hero, seq=seq, rival=family, street=game.street,
                inferred_public_style=public_style,
                action_gap_bb=statistics.mean(outcomes), change_raise_probability=shift,
                mix_gain_bb=shift * statistics.mean(outcomes),
                mc_standard_error_bb=abs(shift)*statistics.stdev(outcomes)/math.sqrt(len(outcomes)))


def summarize(rows, blocks_per_cell):
    if not rows:
        return dict(decisions=0, blocks_with_decisions=0, gain_per_decision_bb=None,
                    conditional_mc_se_bb=None, ci95_bb=None, ci99_bb=None)
    if type(blocks_per_cell) is not int or blocks_per_cell < 1:
        raise ValueError("Se requiere al menos un bloque por estrato")
    mean = statistics.mean(row["mix_gain_bb"] for row in rows)
    by_table = defaultdict(lambda: defaultdict(float))
    for r in rows:
        if not 0 <= r["block"] < blocks_per_cell:
            raise ValueError("Identificador de bloque fuera del diseño")
        by_table[r["depth"], r["focal"]][r["block"]] += r["mix_gain_bb"] - mean
    observed_blocks = sum(len(group) for group in by_table.values())
    mc_se = math.sqrt(sum(r["mc_standard_error_bb"]**2 for r in rows))/len(rows)
    result = dict(decisions=len(rows), blocks_with_decisions=observed_blocks,
                  gain_per_decision_bb=mean, conditional_mc_se_bb=mc_se, ci95_bb=None, ci99_bb=None)
    if observed_blocks < 2 or blocks_per_cell < 2:
        return result
    # Delta-method SE for a ratio (sum gains / observed opportunities), within each preassigned
    # depth/lineup stratum. Keep blocks with no qualifying opportunity in each stratum's variance.
    var = 0.
    for observed in by_table.values():
        values = list(observed.values()) + [0.] * (blocks_per_cell - len(observed))
        var += blocks_per_cell * statistics.variance(values)
    se = math.sqrt(var) / len(rows)
    result.update(ci95_bb=[mean-1.96*se,mean+1.96*se],ci99_bb=[mean-2.576*se,mean+2.576*se])
    return result


def run(folder):
    folder = Path(folder)
    study = json.loads((folder/"ab.json").read_text())
    if study["status"] != "complete":
        raise ValueError("Se necesitan todos los recibos del A/B")
    blocks = study["settings"]["blocks_per_cell"]
    expected = ab.settings(blocks)
    if any(ab.common.encoded(study["settings"].get(key)) != ab.common.encoded(expected[key])
           for key in ("sources","engine_and_equity_sha256","families","depths_bb","holdout_seed","training_seed",
                       "warmup_hands_per_lineup","temperature","trials","model_share","small_blind","big_blind",
                       "rake_bps","rake_cap_bb")):
        raise ValueError("Los parámetros o fuentes locales difieren del A/B archivado")
    ledger = folder / "ab.sqlite3"
    with closing(sqlite3.connect(f"file:{ledger}?mode=ro", uri=True)) as db:
        keys = db.execute("select distinct depth, block, hero from ab_turn where receipt is not null "
                          "order by depth,block,hero").fetchall()
    rows = []
    def record(**args):
        rows.append(evaluate_turn(**args))
    with ab.ReceiptReader(ledger) as reader:
        for depth, cell_block, hero in keys:
            block, focal_idx = divmod(cell_block, len(FAMILIES))
            ab.play(depth, FAMILIES[focal_idx], block, hero, ab.HOLDOUT, meter=reader, on_advice=record)
    distinct = {(r["depth"],r["focal"],r["block"],r["hero"],r["seq"]) for r in rows}
    if len(rows) != len(distinct) or len(rows) != study["usage"]["ok"]:
        raise ValueError("Los nodos reconstruidos no coinciden con los recibos válidos")
    result = dict(kind="conditional_mixture_ev", draws_per_turn=DRAWS, seed=EVALUATION_SEED,
                  analysis_source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  simulations=len(rows)*2*DRAWS, api_calls=0, cost_usd=0, all_turns=summarize(rows, blocks),
                  by_rival={f:summarize([r for r in rows if r["rival"]==f], blocks) for f in (*FAMILIES, "multiway")},
                  protocol="Every recorded mixed decision of the hybrid. Condition on that simulation's private "
                    "hands, prior burns and observed board. Independently shuffle only the undealt cards and vary policy noise, "
                    "with the same draws in both branches. No hidden cards enter a player decision. "
                    "All later actions follow the local policy. The estimated gain is (hybrid bet frequency "
                    "minus local bet frequency) times (expected stack after betting minus after the passive action). "
                    "Values are BB per queried decision. The standard error clusters by independent lineup/deck "
                    "block, stratifies by depth and lineup, and accounts for the realized number of opportunities. "
                    "Cluster intervals require at least two observed blocks and two planned blocks per cell. "
                    "The separately reported conditional Monte Carlo SE holds the observed decisions fixed. "
                    "99% intervals address five individual opponent types approximately (Bonferroni).",
                  turns=rows)
    ab.common.save_json(folder/"valor-postflop.json",result)
    return result


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--folder",type=Path,default=ab.OUT)
    result=run(cli.parse_args().folder)
    print(json.dumps({k:result[k] for k in ("simulations","all_turns","by_rival")},indent=2))
