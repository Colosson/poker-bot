"""Reproduce the original short-stack bank using its pinned source snapshot."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "runs" / "estudio-short-stack-20261128"
DEPTHS = (10, 20, 30)
SPOTS = ("unopened", "limped", "facing_open", "postflop")
CAP_USD = .006
CAP_CALLS = 24
POLICY_SEED = 447310
SOURCE = ROOT / "experiments" / "frozen" / "studied-jev-v1.zip"
SOURCE_SHA256 = "87132f039b9ec92a54c8feec5d0653a16b4986ae57ea09223478d65d502ca7af"

# The original fingerprint includes its runner and all strategy source bytes.
# Import it in a fresh process so currently installed strategies cannot alter its replay.
_RUN = """
import json
from pathlib import Path
import sys
from experiments import studied_jev_bench as bench, studied_jev_mix_audit as mix
call, args = json.load(sys.stdin)
if call == "run":
    value = bench.run(Path(args[0]), live=args[1])
elif call == "audit":
    value = mix.audit(Path(args[0]))
elif call == "bank":
    value = bench.bank()
elif call == "spot":
    value = bench._spot(*args)
elif call == "fingerprint":
    value = bench._fingerprint()
else:
    raise ValueError("Unknown frozen entry point")
print(json.dumps(value))
"""


def frozen_call(entry, *args):
    raw = SOURCE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SOURCE_SHA256:
        raise ValueError("The archived study source changed")
    with TemporaryDirectory() as tmp:
        with ZipFile(io.BytesIO(raw)) as files:
            files.extractall(tmp)
        result = subprocess.run([sys.executable, "-E", "-B", "-c", _RUN], cwd=tmp, text=True,
                                input=json.dumps([entry, args]), capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.rstrip())
    return json.loads(result.stdout)


def _fingerprint():
    return frozen_call("fingerprint")


def _spot(depth, scenario, attempt):
    return tuple(frozen_call("spot", depth, scenario, attempt))


def bank():
    cases, unavailable = frozen_call("bank")
    return [tuple(case) for case in cases], unavailable


def run(folder, *, live=False):
    return frozen_call("run", str(Path(folder).resolve()), live)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT)
    parser.add_argument("--live", action="store_true", help="Run the original bank and record usage")
    args = parser.parse_args()
    result = run(args.output, live=args.live)
    print(json.dumps({k: v for k, v in result.items() if k != "cases"}, indent=2))
    if result.get("status", "complete") != "complete":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
