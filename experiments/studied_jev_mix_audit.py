"""Reapply stored family weights to the same draw, without contacting a model."""

import argparse
import json
from pathlib import Path

from .studied_jev_bench import DEFAULT, frozen_call


def audit(folder):
    return frozen_call("audit", str(Path(folder).resolve()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?", default=DEFAULT)
    folder = parser.parse_args().folder
    report = audit(folder)
    path = folder / "control-misma-extraccion.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(report, indent=2) + "\n")
    tmp.replace(path)
    print(f"{report['changed_spots_primary']}/{report['matched_spots']} changed on the same draw. {path}")


if __name__ == "__main__":
    main()
