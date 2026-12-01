"""Run the first-bet sizing training for deep stacks (Paso 7.1: 40/60/100 BB).

Writes to a separate folder so the calibrated 10/20 BB parameters stay intact
until the new ones are confirmed (confirm_value_sizing.py).
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import experiments.train_value_sizing as training  # noqa: E402

training.DEPTHS = (40, 60, 100)
FOLDER = ROOT / "runs" / "ajuste-cash-deep-20261130"
FOLDER.mkdir(parents=True, exist_ok=True)


def main():
    training.run(blocks=16384, draws=6, workers=3, output=FOLDER)
    return 0


if __name__ == "__main__":
    sys.exit(main())
