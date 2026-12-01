"""Smoke del validador: una propuesta de ejemplo con pocos bloques."""
import json
import sys
from pathlib import Path

sys.path.insert(0, ".")

import experiments.validate_knob as validator


def main():
    validator.PROPOSALS = Path("/tmp/test-proposals.json")
    json.dump({"propuestas": [{"seccion": "deep_patches", "perilla": "reads_max_depth_bb",
                               "valor_actual": 60, "valor_propuesto": 100,
                               "razon": "prueba", "confianza": "baja"}]},
              open(validator.PROPOSALS, "w"))
    validator.OUTPUT = Path("/tmp/validaciones-test")
    proposal = json.loads(validator.PROPOSALS.read_text())["propuestas"][0]
    result = validator.validate(proposal, blocks=24, workers=2)
    print("estado:", result["estado"], "| delta:", result["delta_bb_medio"],
          "| ci95:", result["ci95_bb"], "| manos:", result["manos_por_brazo"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
