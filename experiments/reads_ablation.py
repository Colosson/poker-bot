"""Local-only paired ablation of opponent reads in full simulated cash hands."""

import argparse
from collections import Counter
from hashlib import sha256
from pathlib import Path
import statistics
import time

from cash_strategy import studied_jev as sampler
from cash_strategy.short_stack import decide_study
from experiments import short_stack_ab as ab
from strategy.match import bootstrap95, strategy_fingerprint


HOLDOUT = 261129704
DEPTHS = (10, 20)
DEFAULT = ab.OUT / "ablacion-lecturas.json"


class LocalArm:
    """The A/B harness asks this in-memory callback only at positive-support mixed nodes."""

    def __init__(self, use_reads):
        self.use_reads = use_reads
        self.adjustments = Counter()
        self.switches = Counter()
        self.first_switch = None
        self.mixed = 0

    def decision(self, key, view, with_reads, mix_seed, uniform_draw):
        self.mixed += 1
        clean = {k: value for k, value in view.items() if k != "opponent_reads"}
        without_reads = decide_study(clean, seed=mix_seed, temperature=ab.TEMP, trials=ab.TRIALS)
        weights_plain = sampler.family_weights(without_reads)
        weights_reads = sampler.family_weights(with_reads)
        if set(weights_plain) != set(weights_reads) or with_reads["raise_target"] != without_reads["raise_target"]:
            raise ValueError("Reader changed action support or sizes; mixed-node ablation no longer applies")
        read_action = sampler.local_control(with_reads, uniform_draw=uniform_draw)["chosen"]
        plain_action = sampler.local_control(without_reads, uniform_draw=uniform_draw)["chosen"]
        if any(abs(weights_plain[k]-weights_reads[k]) > 1e-12 for k in weights_plain):
            reason = with_reads["read_adjustment"]
            if not reason:
                raise ValueError("Policy weights changed for an unexplained reason")
            self.adjustments[reason] += 1
        if read_action != plain_action:
            self.switches[with_reads["read_adjustment"]] += 1
            if self.first_switch is None:
                self.first_switch = (key, sha256(ab.encoded(view).encode()).hexdigest(), uniform_draw,
                                     plain_action, read_action)
        return {"chosen": read_action if self.use_reads else plain_action}

    def records(self, original):
        # ab.play's 'changed' is relative to its usual read-enabled control, which is not the baseline here.
        cleaned = {k:v for k,v in original.items() if k != "changed" and not k.startswith("switch_")}
        if cleaned.get("mixed",0) != self.mixed:
            raise ValueError("Incomplete local audit of mixed turns")
        return dict(**cleaned, weights_changed_turns=sum(self.adjustments.values()),
                    sampled_changes_on_own_trajectory=sum(self.switches.values()))


def same_tally(left, right, *, include_audits=False):
    ignored = {"changed", "weights_changed_turns", "sampled_changes_on_own_trajectory"}
    for key in set(left) | set(right):
        if include_audits or (key not in ignored and not key.startswith("switch_")):
            if left.get(key, 0) != right.get(key, 0):
                return False
    return True


def play_pair(depth, block, hero, seed, validate_vanilla):
    # Both callbacks always use local_control's identical draw. No Meter, credential or model client is created.
    policies = {"control": LocalArm(False), "challenger": LocalArm(True)}
    records, reasons = {}, {}
    for name, policy in policies.items():
        result = ab.play(depth, block, hero, seed, meter=policy, challenger=True)
        records[name] = policy.records(result)
        reasons[name] = (policy.adjustments, policy.switches)
    if policies["control"].first_switch != policies["challenger"].first_switch:
        raise ValueError("First actual action divergence differs between paired hands")
    diverged = policies["control"].first_switch is not None
    if not diverged and not same_tally(records["control"], records["challenger"],include_audits=True):
        raise ValueError("Hands diverged without an observable change of action")
    if validate_vanilla:
        vanilla = ab.play(depth, block, hero, seed)
        if not same_tally(vanilla, records["challenger"]):
            raise ValueError("Read-enabled arm differs from the original A/B local control")
    return records, reasons, diverged


def summary(rows):
    control = ab.arm_summary(row for pair in rows for row in pair["control"])
    reads = ab.arm_summary(row for pair in rows for row in pair["challenger"])
    scale = 100/(ab.BB*ab.SEATS)
    deltas = [scale*sum(b["net_chips"]-a["net_chips"] for a,b in zip(pair["control"],pair["challenger"]))
              for pair in rows]
    return {"control":control, "with_reads":reads, "delta_bb100":statistics.mean(deltas),
            "paired_ci95_bb100":bootstrap95(deltas), "completed_blocks":len(rows), "block_deltas_bb100":deltas,
            "hands_with_actual_first_divergence":sum(p["diverged"] for p in rows),
            "blocks_with_nonzero_delta":sum(d!=0 for d in deltas),
            "hands_with_different_net":sum(a["net_chips"]!=b["net_chips"] for p in rows
                                          for a,b in zip(p["control"],p["challenger"]))}


def run(blocks=512, seed=HOLDOUT):
    if blocks < 2 or seed in (ab.HOLDOUT, ab.CALIBRATION, ab.TRAINING):
        raise ValueError("Use at least two blocks and an independent holdout seed")
    started = time.monotonic()
    sources = ab.frozen_sources()
    engine = strategy_fingerprint()
    by_depth = {}
    expected_parity_comparisons = 0
    for depth in DEPTHS:
        pairs = []
        adjustments = {arm:Counter() for arm in ("control","challenger")}
        switches = {arm:Counter() for arm in adjustments}
        for block in range(blocks):
            pair = {"control":[], "challenger":[], "diverged":0}
            for hero in range(ab.SEATS):
                validate = block in (0, blocks-1)
                records, reasons, diverged = play_pair(depth, block, hero, seed, validate)
                expected_parity_comparisons += int(validate)
                pair["diverged"] += int(diverged)
                for arm in adjustments:
                    pair[arm].append(records[arm])
                    adjustments[arm].update(reasons[arm][0])
                    switches[arm].update(reasons[arm][1])
            pairs.append(pair)
        row = summary(pairs)
        for arm, name in (("control","control"),("challenger","with_reads")):
            row[name]["weight_changes_by_read"] = dict(adjustments[arm])
            row[name]["action_changes_by_read"] = dict(switches[arm])
        by_depth[str(depth)] = row
    if sources != ab.frozen_sources() or engine != strategy_fingerprint():
        raise ValueError("Frozen A/B inputs changed before the local ablation finished")
    paired = [statistics.mean(z) for z in zip(*(r["block_deltas_bb100"] for r in by_depth.values()))]
    report = {"kind":"local_opponent_read_ablation", "status":"complete","seed":seed,"depths_bb":list(DEPTHS),
              "seats":ab.SEATS,"blocks_per_depth":blocks,"hands_per_arm":blocks*len(DEPTHS)*ab.SEATS,
              "by_depth":by_depth,"delta_bb100":statistics.mean(paired),"paired_ci95_bb100":bootstrap95(paired),
              "hands_with_actual_first_divergence":sum(r["hands_with_actual_first_divergence"] for r in by_depth.values()),
              "hands_with_different_net":sum(r["hands_with_different_net"] for r in by_depth.values()),
              "vanilla_control_replays_verified":expected_parity_comparisons,
              "inference_calls":0,"input_tokens":0,"output_tokens":0,"cost_usd":0,
              "settings":{"big_blind":ab.BB,"small_blind":ab.BB//2,"rake_bps":500,"rake_cap_bb":3,"ante":0,
                          "warmup_hands":ab.WARMUP,"warmup_seed":ab.TRAINING,"temperature":ab.TEMP,"trials":ab.TRIALS,
                          "ab_holdout_seed_excluded":ab.HOLDOUT,"calibration_seed_excluded":ab.CALIBRATION},
              "sha256":{**sources,"engine_and_equity":engine,
                        "experiments/reads_ablation.py":sha256(Path(__file__).read_bytes()).hexdigest()},
              "elapsed_seconds":round(time.monotonic()-started,3),
              "method":[
                  "Control omits the opponent_reads field. Treatment uses the original read-enabled local policy. Both use identical cards, opponent actions' random stream, family draw and warmup within each pair; all six positions rotate. Only the local policy acts.",
                  "The reader reweights positive local families at mixed nodes only and preserves support and sizes. At every mixed turn both plans were evaluated with the same draw separately on each arm's trajectory. A changed decision means different executed actions for that exact observed state.",
                  "First divergence is verified to be the same public-state digest, turn, draw and actions in both trajectories. Hands without divergence must have identical action counters and net result. The read arm is also checked against the standard harness at every seat of the first and last block in each depth.",
                  "80 independent warmup hands per depth/seat/layout are shared by both arms and are fixed across the holdout. Each library uses synthetic opponent profiles; true labels are not supplied to the hero.",
                  "Differences are net of actual rake in BB per 100 hands, treatment minus control. Pointwise 95% percentile bootstrap takes 1,000 draws of complete six-seat blocks. The combined result equally weights both depths by block. These intervals condition on the simulation, rules and fixed warmup."
              ]}
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--blocks",type=int,default=512)
    cli.add_argument("--seed",type=int,default=HOLDOUT)
    cli.add_argument("--output",type=Path,default=DEFAULT)
    args = cli.parse_args()
    result = run(args.blocks,args.seed)
    ab.save_json(args.output,result)
    print(f'{result["hands_per_arm"]} hands/arm; {result["delta_bb100"]:+.4f} BB/100; {args.output}')


if __name__ == "__main__":
    main()
