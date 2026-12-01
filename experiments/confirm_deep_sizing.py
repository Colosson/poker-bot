"""Run the frozen confirmation for each deep sizing cell (Paso 7.2 validation).

Each cell is tested independently against the same rig used for the 20 BB
cell: paired standard-vs-selected continuations on fresh deals. The multiway
cell is excluded (the rig requires exactly one live opponent).
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ATLAS = ROOT / "runs" / "ajuste-cash-deep-20261130" / "atlas-tamanos.json"
OUT_DIR = ROOT / "runs" / "ajuste-cash-deep-20261130"

CELLS = [
    ("40|OOP|two_pair_plus|HU", 40),
    ("60|OOP|top_pair_overpair|HU", 60),
    ("60|OOP|two_pair_plus|HU", 60),
    ("100|IP|top_pair_overpair|HU", 100),
    ("100|IP|two_pair_plus|HU", 100),
    ("100|OOP|top_pair_overpair|HU", 100),
    ("100|OOP|two_pair_plus|HU", 100),
]


def main():
    atlas = json.loads(ATLAS.read_text())
    selected = {key: cell["selected"] for key, cell in atlas["cells"].items()
                if cell.get("selected")}
    report = {}
    for cell, depth in CELLS:
        tag = selected.get(cell)
        if tag is None:
            report[cell] = {"status": "not_selected"}
            continue
        output = OUT_DIR / f"confirmacion-{cell.replace('|', '_')}.json"
        command = [sys.executable, "-m", "experiments.confirm_value_sizing",
                   "--depth", str(depth), "--cell", cell,
                   "--parameters", str(ATLAS), "--output", str(output)]
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
        if result.returncode != 0:
            report[cell] = {"status": "error", "selected": tag,
                            "stderr": result.stderr[-400:]}
            continue
        payload = json.loads(output.read_text())
        overall = payload["overall"]
        families = payload.get("descriptive_by_actual_rival_family", {})
        report[cell] = {
            "status": "ok", "selected": tag, "deals": overall["deals"],
            "delta_bb": overall["delta_bb"],
            "ci95_bb": overall["paired_ci95_bb"],
            "by_family": {f: fam.get("delta_bb") for f, fam in families.items()},
        }
        print(cell, "->", tag, "delta_bb:", overall["delta_bb"],
              "ci95:", overall["paired_ci95_bb"], flush=True)
    summary_path = OUT_DIR / "confirmacion-resumen.json"
    summary_path.write_text(json.dumps(report, indent=2))
    print("Resumen:", summary_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
