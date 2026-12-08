#!/usr/bin/env python3
"""Compare serial fixed-setup seed batches using persistent binary workers.

Each trial sends one request, then reads one binary reply per seed. Timings
include request transfer, setup, simulation, encoding, and reply transfer;
caller validation and hashing are included; serialization, process startup and
warmup are excluded. Full replay and results-only measurements are separate.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import time

from replay_protocol import decode, read_wire


def positive(value):
    value = int(value)
    if value < 1:
        raise argparse.ArgumentTypeError('must be positive')
    return value


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def wire(request):
    return (json.dumps(request, separators=(',', ':'), ensure_ascii=False) + '\n').encode('utf-8')


def run_batch(worker, request, count, full):
    sequence = hashlib.sha256()
    start = time.perf_counter_ns()
    worker.stdin.write(request)
    worker.stdin.flush()
    for index in range(count):
        reply = read_wire(worker.stdout)
        packet = decode(reply)
        if 'error' in packet.metadata:
            raise ValueError(f'seed output {index} returned error: {packet.metadata["error"]}')
        if len(packet.metadata.get('results', [])) != 9:
            raise ValueError(f'seed output {index} does not contain nine results')
        if full and (packet.count == 0 or packet.horse_count != 9):
            raise ValueError(f'seed output {index} has invalid full-frame dimensions')
        if not full and (packet.count != 0 or packet.horse_count != 0):
            raise ValueError(f'seed output {index} unexpectedly contains frames')
        sequence.update(len(reply).to_bytes(8, 'little'))
        sequence.update(reply)
    return (time.perf_counter_ns() - start) / 1e6, sequence.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('input', type=Path, help='JSON file containing one nine-runner race request')
    parser.add_argument('--mode', choices=('results', 'full'), default='results')
    parser.add_argument('--count', type=positive, help='distinct seeds per batch (default: 120 results, 30 full)')
    parser.add_argument('--seed', type=int, default=20261208, help='seed generator seed')
    design = parser.add_mutually_exclusive_group()
    design.add_argument('--pairs', type=positive, default=1, help='AB/BA blocks (default: 1)')
    design.add_argument('--single-pass', action='store_true',
                        help='one non-balanced pair: baseline first, candidate second')
    parser.add_argument('--project-50k', action='store_true', help='show linear projections, not measured 50k times')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    count = args.count if args.count is not None else (30 if args.mode == 'full' else 120)
    raw = args.input.read_text(encoding='utf-8-sig').strip()
    request = json.loads(raw)
    if not isinstance(request, dict) or len(request.get('horses', [])) != 9:
        parser.error('input must be a single race request with nine horses')
    rng = random.Random(args.seed)
    seeds = rng.sample(range(1, 2**31), count)
    request.update(seeds=seeds, threads=1, omitFrames=args.mode == 'results',
                   retainAllFrames=args.mode == 'full')
    batch = wire(request)
    warm_request = dict(request, seeds=seeds[:1])
    warm = wire(warm_request)
    paths = {'baseline': args.baseline.resolve(), 'candidate': args.candidate.resolve()}
    hashes = {name: sha256(path.read_bytes()) for name, path in paths.items()}
    workers, samples, sequence_hashes = {}, {'baseline': [], 'candidate': []}, []
    try:
        for name, path in paths.items():
            workers[name] = subprocess.Popen([str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, env=dict(os.environ, GLOBALSIM_OUTPUT='binary-v1',
                                                   GLOBALSIM_REPLAY_WORKER='0'))
        warm_hashes = [run_batch(workers[name], warm, 1, args.mode == 'full')[1]
                       for name in ('baseline', 'candidate')]
        if warm_hashes[0] != warm_hashes[1]:
            raise ValueError('warmup replies differ')
        orders = ([('baseline', 'candidate')] if args.single_pass else
                  [('baseline', 'candidate'), ('candidate', 'baseline')] * args.pairs)
        for order in orders:
            hashes_this_pair = {}
            for name in order:
                duration, sequence = run_batch(workers[name], batch, count, args.mode == 'full')
                samples[name].append(duration)
                hashes_this_pair[name] = sequence
            if hashes_this_pair['baseline'] != hashes_this_pair['candidate']:
                raise ValueError(f'reply sequence differs: {hashes_this_pair}')
            sequence_hashes.append(hashes_this_pair['baseline'])
        if len(set(sequence_hashes)) != 1:
            raise ValueError('reply sequence changed between trials')
    finally:
        for worker in workers.values():
            if worker.stdin and not worker.stdin.closed:
                worker.stdin.close()
            try:
                worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()
            if worker.stdout:
                worker.stdout.close()
    ratios = [candidate / baseline for baseline, candidate in zip(samples['baseline'], samples['candidate'])]
    report = {'scope': 'single-thread persistent worker; request, setup, simulation, encoding, transfer, caller validation and hashing included; serialization, startup and warmup excluded',
              'mode': args.mode, 'seed_generator': args.seed, 'seeds_per_batch': count,
              'balanced_blocks': 0 if args.single_pass else args.pairs, 'request_sha256': sha256(batch),
              'binary_sha256': hashes, 'reply_sequence_sha256': sequence_hashes[0],
              'batch_ms': samples, 'candidate_over_baseline': ratios,
              'median_candidate_over_baseline': statistics.median(ratios)}
    if args.single_pass:
        report['design'] = 'single pass, non-balanced: baseline first, candidate second'
    if args.project_50k:
        report['projected_50000_seconds_not_measured'] = {
            name: statistics.median(values) / 1000 * 50000 / count
            for name, values in samples.items()}
    output = json.dumps(report, indent=2) + '\n'
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(output, encoding='utf-8')
    print(output, end='')


if __name__ == '__main__':
    try:
        main()
    except (OSError, EOFError, ValueError, KeyError) as exc:
        print(f'benchmark failed: {exc}', file=sys.stderr)
        sys.exit(1)
