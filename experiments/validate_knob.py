"""Validador de propuestas del entrenador (Paso 3).

Cada propuesta de perilla se prueba con repartos duplicados: la misma mesa
(cartas, posiciones, rivales y ruido) se juega dos veces, una con las perillas
actuales (control) y otra con el cambio (retador). Como todo lo demás es
idéntico, la diferencia de fichas es atribuible al cambio. Se aprueba solo si
el límite inferior del intervalo de confianza 95% del delta es positivo
(regla de evidencia de Mateo). Cuesta 0 tokens.

Uso: python3 -m experiments.validate_knob [--blocks 1024] [--workers 3]
     Lee runs/coach-proposals.json y escribe el veredicto de cada propuesta.
"""

import argparse
import hashlib
import json
import math
import random
import statistics
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from cash_strategy import knobs as knob_module
from experiments.new_opponents import choose_opponent, session_roster
from experiments.postflop_advice import assess
from experiments.short_stack_ab import BB, seed_for, table

SEED = 991231771
DEPTHS = (20, 50)
SEATS = 6
BLOCKS = 1024
PROPOSALS = ROOT / "runs" / "coach-proposals.json"
OUTPUT = ROOT / "runs" / "validaciones"


def play_deal(depth, block, hero, *, overrides):
    """Play one duplicated deal for one arm; returns the hero's net chips."""
    if overrides is None:
        knob_module.clear_overrides()
    else:
        (section, name), value = overrides
        knob_module.override(section, name, value)
    rng = random.Random(seed_for("knob-validate-deal", SEED, depth, block, hero))
    game = table(depth, rng.getrandbits(64))
    roster = session_roster(rng.getrandbits(64), hero)
    mix, noise = rng.getrandbits(64), rng.getrandbits(64)
    start = game.seats[hero].stack + game.seats[hero].committed
    history = []
    while not game.done and not game.seats[hero].folded:
        actor = game.actor
        view = game.view(observer=actor)
        if actor == hero:
            view["preflop_history"] = history
            assessed = assess(view, seed=mix, reads={})
            action = assessed["local"]
        else:
            action = choose_opponent(view, noise, roster[actor])
        if game.street == "preflop":
            history.append({"seat": actor, "chosen": action})
        game.act(action)
    seat = game.seats[hero]
    return seat.stack + seat.committed - start


def batch(args):
    first, count, overrides = args
    deltas = []
    for block in range(first, first + count):
        for depth in DEPTHS:
            for hero in range(SEATS):
                control = play_deal(depth, block, hero, overrides=None)
                challenger = play_deal(depth, block, hero, overrides=overrides)
                deltas.append((challenger - control) / BB)
    return deltas


def bootstrap95(values, draws=4000, seed=SEED):
    rng = random.Random(seed_for("knob-validate-bootstrap", seed, tuple(values[:8])))
    means = sorted(statistics.mean(rng.choices(values, k=len(values))) for _ in range(draws))
    lo = math.floor((len(means) - 1) * 0.025)
    hi = math.ceil((len(means) - 1) * 0.975)
    return means[lo], means[hi]


def verdict(values):
    """Approved / rejected / inconclusive per the evidence rule."""
    mean = statistics.mean(values)
    lo, hi = bootstrap95(values)
    if lo > 0:
        return "aprobada", mean, (lo, hi)
    if hi < 0:
        return "rechazada", mean, (lo, hi)
    return "inconclusa", mean, (lo, hi)


def validate(proposal, blocks=BLOCKS, workers=3):
    overrides = ((proposal["seccion"], proposal["perilla"]), proposal["valor_propuesto"])
    tasks = [(i, min(128, blocks - i), overrides) for i in range(0, blocks, 128)]
    deltas = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for result in pool.map(batch, tasks):
            deltas.extend(result)
    status, mean, interval = verdict(deltas)
    return {
        "propuesta": proposal,
        "estado": status,
        "delta_bb_medio": round(mean, 4),
        "ci95_bb": [round(x, 4) for x in interval],
        "manos_por_brazo": len(deltas),
        "profundidades_bb": list(DEPTHS),
        "fuente": {"seed": SEED, "blocks": blocks, "seats": SEATS},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blocks", type=int, default=BLOCKS)
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    if not PROPOSALS.exists():
        print("No hay propuestas pendientes (runs/coach-proposals.json).")
        return 1
    data = json.loads(PROPOSALS.read_text())
    pending = data.get("propuestas", [])
    if not pending:
        print("No hay propuestas válidas pendientes.")
        return 0
    OUTPUT.mkdir(parents=True, exist_ok=True)
    results = []
    for proposal in pending:
        print(f"Validando {proposal['seccion']}.{proposal['perilla']}: "
              f"{proposal.get('valor_actual')} → {proposal.get('valor_propuesto')} ...",
              flush=True)
        result = validate(proposal, blocks=args.blocks, workers=args.workers)
        results.append(result)
        print(f"  → {result['estado']} (delta {result['delta_bb_medio']:+.4f} BB/mano, "
              f"CI95 {result['ci95_bb']})", flush=True)
    (OUTPUT / "veredictos.json").write_text(
        json.dumps({"resultados": results}, ensure_ascii=False, indent=2))
    print(f"\nVeredictos: {OUTPUT / 'veredictos.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
