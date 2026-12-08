#!/usr/bin/env python3
"""Compare two already-built benchmark_prepared executables, sequentially.

Each invocation prepares its own race and warms up; only the executable's
reported mean replay time is compared. Executables must use the same input,
seed schedule, repeat count and output protocol.
"""

import argparse
import json
import math
import statistics
import subprocess
import sys


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def measure(executable, race_input, repeats, mode):
    output = subprocess.check_output(
        [executable, race_input, str(repeats), mode], text=True
    )
    result = json.loads(output)
    mean = float(result["mean_ms"])
    frames = result["total_frames"]
    if (result["mode"] != mode or result["runs"] != 30 * repeats
            or not math.isfinite(mean) or mean <= 0
            or not isinstance(frames, int) or frames <= 0):
        raise ValueError(f"invalid benchmark result from {executable}: {result}")
    return mean, frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", help="baseline benchmark executable")
    parser.add_argument("candidate", help="candidate benchmark executable")
    parser.add_argument("input", help="race JSON input")
    parser.add_argument("--mode", choices=("numeric", "binary"), default="numeric")
    parser.add_argument("--pairs", type=positive_int, default=2,
                        help="number of balanced AB/BA blocks (default: 2)")
    parser.add_argument("--repeats", type=positive_int, default=1,
                        help="30 measured seeds per executable invocation (default: 1)")
    args = parser.parse_args()

    samples = {"baseline": [], "candidate": []}
    ratios = []
    frames = None
    executables = {"baseline": args.baseline, "candidate": args.candidate}
    # Each block has both orders, mitigating drift without concurrent CPU load.
    for _ in range(args.pairs):
        for order in (("baseline", "candidate"), ("candidate", "baseline")):
            pair = {}
            for name in order:
                mean, count = measure(executables[name], args.input, args.repeats, args.mode)
                if frames is None:
                    frames = count
                elif count != frames:
                    raise ValueError(f"frame count mismatch: expected {frames}, got {count} from {name}")
                pair[name] = mean
                samples[name].append(mean)
            ratios.append(pair["candidate"] / pair["baseline"])

    report = {
        "mode": args.mode, "input": args.input, "repeats": args.repeats,
        "balanced_blocks": args.pairs, "measured_runs_per_invocation": 30 * args.repeats,
        "total_frames_including_warmup": frames,
        "trial_mean_ms": samples, "candidate_over_baseline": ratios,
        "median_candidate_over_baseline": statistics.median(ratios),
        "ratio_range": [min(ratios), max(ratios)],
        "trial_mean_range_ms": {name: [min(values), max(values)]
                                for name, values in samples.items()},
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, json.JSONDecodeError) as error:
        print(f"benchmark failed: {error}", file=sys.stderr)
        sys.exit(1)
