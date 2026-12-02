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
        "postflop_realization_cap": 0.12,
        "postflop_value_margin": 0.05,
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
    for (section, name), value in _OVERRIDES.items():
        merged.setdefault(section, {})[name] = value
    return merged


def deep_patches():
    return knobs()["deep_patches"]


def pressure_priors():
    return knobs()["postflop_pressure_priors"]


# Registro de perillas: el rango permitido para cada una. Es la correa del
# entrenador: la LLM solo puede proponer valores dentro de estos límites, y el
# validador los aplica de forma reversible.
KNOB_RANGES = {
    ("deep_patches", "sb_complete_min_depth_bb"): (10, 80),
    ("deep_patches", "set_mining_min_depth_bb"): (20, 100),
    ("deep_patches", "set_mining_cost_divisor"): (5, 40),
    ("deep_patches", "suited_connector_min_depth_bb"): (20, 100),
    ("deep_patches", "suited_connector_max_cost_bb"): (1, 10),
    ("deep_patches", "reads_max_depth_bb"): (10, 200),
    ("deep_patches", "postflop_realization_cap"): (0.02, 0.3),
    ("deep_patches", "postflop_value_margin"): (0.0, 0.25),
    ("postflop_pressure_priors", "width_raise"): (0.05, 0.4),
    ("postflop_pressure_priors", "width_bet"): (0.1, 0.6),
    ("postflop_pressure_priors", "bluff_raise"): (0.01, 0.15),
    ("postflop_pressure_priors", "bluff_bet"): (0.02, 0.2),
    ("sampling", "temperature"): (0.0, 0.5),
    ("sampling", "trials"): (16, 1000),
}


def validate_proposal(proposal):
    """Return (ok, error) for a proposed knob change."""
    section = proposal.get("seccion")
    name = proposal.get("perilla")
    value = proposal.get("valor")
    if (section, name) not in KNOB_RANGES:
        return False, f"perilla desconocida: {section}.{name}"
    low, high = KNOB_RANGES[(section, name)]
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False, f"valor no numérico: {value!r}"
    if not low <= value <= high:
        return False, f"valor fuera de rango [{low}, {high}]: {value}"
    return True, ""


_OVERRIDES = {}


def override(section, name, value):
    """Temporarily override a knob (used by the validator's challenger arm)."""
    _OVERRIDES[(section, name)] = value
    knobs.cache_clear()


def clear_overrides():
    _OVERRIDES.clear()
    knobs.cache_clear()


HISTORY = PARAMETERS.parent.parent / "runs" / "knob-history.json"


def apply(section, name, value, source="manual"):
    """Persist an approved knob change (atomic) + append to the history."""
    proposal = {"seccion": section, "perilla": name, "valor": value}
    ok, error = validate_proposal(proposal)
    if not ok:
        raise ValueError(error)
    current = knobs()[section].get(name)
    if current == value:
        return current
    try:
        data = json.loads(PARAMETERS.read_text())
    except (FileNotFoundError, ValueError):
        data = {}
    data.setdefault(section, {})[name] = value
    tmp = PARAMETERS.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    tmp.replace(PARAMETERS)
    knobs.cache_clear()
    history = []
    try:
        history = json.loads(HISTORY.read_text())
    except (FileNotFoundError, ValueError):
        pass
    history.append({"at": __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc).isoformat(),
                    "section": section, "name": name,
                    "from": current, "to": value, "source": source})
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    HISTORY.write_text(json.dumps(history, ensure_ascii=False, indent=2))
    return value


def change_history():
    try:
        return json.loads(HISTORY.read_text())
    except (FileNotFoundError, ValueError):
        return []
