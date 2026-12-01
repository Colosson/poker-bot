"""Perillas del motor local (cargadas de parameters.json, con valores históricos).

El entrenador en segundo plano propone cambios a este archivo; el validador
A/B los aprueba. Cargar con los valores actuales no cambia el comportamiento.
"""

import json
from functools import lru_cache
from pathlib import Path

PARAMETERS = Path(__file__).with_name("parameters.json")

DEFAULTS = {
    "deep_patches": {
        "sb_complete_min_depth_bb": 30,
        "set_mining_min_depth_bb": 40,
        "set_mining_cost_divisor": 20,
        "suited_connector_min_depth_bb": 40,
        "suited_connector_max_cost_bb": 4,
        "reads_max_depth_bb": 60,
    },
    "postflop_pressure_priors": {
        "width_raise": 0.15,
        "width_bet": 0.32,
        "bluff_raise": 0.035,
        "bluff_bet": 0.06,
        "multiway_width_factor": 0.83,
        "prior_barrel_decay": 0.12,
    },
    "sampling": {"temperature": 0.35, "trials": 72},
}


@lru_cache(maxsize=1)
def knobs():
    try:
        data = json.loads(PARAMETERS.read_text())
    except (FileNotFoundError, ValueError):
        data = {}
    merged = {}
    for section, values in DEFAULTS.items():
        merged[section] = dict(values)
        merged[section].update(data.get(section) or {})
    return merged


def deep_patches():
    return knobs()["deep_patches"]


def pressure_priors():
    return knobs()["postflop_pressure_priors"]
