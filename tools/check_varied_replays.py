#!/usr/bin/env python3
"""Compare exact binary replays and serial latency on seeded accuracy fixtures.

Each case preserves a captured race setup, changes its seed, and requests every
frame. Workers remain alive; timing includes request transfer, parsing, race,
encoding and reply transfer, but excludes caller serialization and validation.
"""
import argparse
import collections
import gzip
import hashlib
import itertools
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import time

from replay_protocol import decode, read_wire

ROOT = Path(__file__).resolve().parents[1]


def positive(value):
    value = int(value)
    if value < 1:
        raise argparse.ArgumentTypeError('must be positive')
    return value


def digest(data):
    return hashlib.sha256(data).hexdigest()


def generate(count, seed, fixtures, field_size):
    paths = sorted(fixtures.glob('*.json.gz'))
    templates = []
    for path in paths:
        with gzip.open(path, 'rt', encoding='utf-8') as source:
            request = json.load(source)['input']
        if len(request.get('horses', [])) == field_size:
            templates.append((path, request))
    if not templates:
        raise ValueError(f'no {field_size}-runner accuracy fixtures in {fixtures}')
    rng = random.Random(seed)
    # Shuffle each cycle: every complete cycle covers every captured setup.
    used_seeds = set()
    index = 0
    while index < count:
        order = templates[:]
        rng.shuffle(order)
        for path, template in order:
            if index == count:
                break
            request = dict(template)
            race_seed = rng.randrange(1, 2**31)
            while race_seed in used_seeds:
                race_seed = rng.randrange(1, 2**31)
            used_seeds.add(race_seed)
            request['seed'] = race_seed
            request.pop('seeds', None)
            request['threads'] = 1
            request['omitFrames'] = False
            request['retainAllFrames'] = True
            wire = (json.dumps(request, separators=(',', ':'), ensure_ascii=False) + '\n').encode('utf-8')
            yield index, path.name, request, wire
            index += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--count', type=positive, default=168)
    parser.add_argument('--seed', type=int, default=20261208, help='workload generator seed')
    parser.add_argument('--field-size', type=positive, default=9,
                        help='fixture field size; separate runs give separate aggregates (default: 9)')
    parser.add_argument('--fixtures', type=Path, default=ROOT / 'tests/fixtures/accuracy')
    parser.add_argument('--report', type=Path, help='write JSON report to this path')
    parser.add_argument('--mismatch-dir', type=Path, default=Path('target/varied-replay-mismatch'))
    args = parser.parse_args()
    paths = {'baseline': args.baseline.resolve(), 'candidate': args.candidate.resolve()}
    binary_hashes = {name: digest(path.read_bytes()) for name, path in paths.items()}
    workers = {}
    timings = {'baseline': [], 'candidate': []}
    cases = []
    workload = hashlib.sha256()
    coverage = {'courses': collections.Counter(), 'field_sizes': collections.Counter(),
                'styles': collections.Counter()}
    failure = None
    try:
        for name, path in paths.items():
            workers[name] = subprocess.Popen([str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, env=dict(os.environ, GLOBALSIM_OUTPUT='binary-v1',
                                                   GLOBALSIM_REPLAY_WORKER='0'))
        workload_cases = generate(args.count, args.seed, args.fixtures, args.field_size)
        first = next(workload_cases)
        # Reuse the first request for a checked, unmeasured initialization pair.
        warmup_replies, warmup_errors = {}, {}
        for name in ('baseline', 'candidate'):
            worker = workers[name]
            worker.stdin.write(first[3])
            worker.stdin.flush()
            warmup_replies[name] = read_wire(worker.stdout)
            packet = decode(warmup_replies[name])
            if 'error' in packet.metadata or not packet.count or packet.horse_count != len(first[2]['horses']):
                warmup_errors[name] = packet.metadata.get('error', 'invalid frame or horse count')
        if warmup_errors or warmup_replies['baseline'] != warmup_replies['candidate']:
            args.mismatch_dir.mkdir(parents=True, exist_ok=True)
            (args.mismatch_dir / 'request.jsonl').write_bytes(first[3])
            for name, reply in warmup_replies.items():
                (args.mismatch_dir / f'{name}.bin').write_bytes(reply)
            details = {'phase': 'warmup', 'fixture': first[1], 'seed': first[2]['seed'],
                       'request_sha256': digest(first[3]), 'binary_sha256': binary_hashes,
                       'generator_seed': args.seed, 'errors': warmup_errors}
            (args.mismatch_dir / 'failure.json').write_text(json.dumps(details, indent=2) + '\n', encoding='utf-8')
            raise ValueError(f'warmup failed; reproduction saved to {args.mismatch_dir}')
        for index, fixture, request, wire in itertools.chain((first,), workload_cases):
            workload.update(wire)
            coverage['courses'][str(request.get('courseId'))] += 1
            coverage['field_sizes'][str(len(request.get('horses', [])))] += 1
            coverage['styles'].update(str(horse.get('strategy')) for horse in request.get('horses', []))
            replies, durations, errors = {}, {}, {}
            for name in (('baseline', 'candidate') if index % 2 == 0 else ('candidate', 'baseline')):
                worker = workers[name]
                start = time.perf_counter_ns()
                try:
                    worker.stdin.write(wire)
                    worker.stdin.flush()
                    replies[name] = read_wire(worker.stdout)
                    durations[name] = (time.perf_counter_ns() - start) / 1e6
                    packet = decode(replies[name])
                    if 'error' in packet.metadata or not packet.count or packet.horse_count != len(request['horses']):
                        errors[name] = str(packet.metadata.get('error', 'invalid frame or horse count'))
                except (OSError, EOFError, ValueError, KeyError) as exc:
                    errors[name] = str(exc)
            if errors or replies.get('baseline') != replies.get('candidate'):
                args.mismatch_dir.mkdir(parents=True, exist_ok=True)
                (args.mismatch_dir / 'request.jsonl').write_bytes(wire)
                for name, reply in replies.items():
                    (args.mismatch_dir / f'{name}.bin').write_bytes(reply)
                failure = {'index': index, 'fixture': fixture, 'seed': request['seed'],
                           'request_sha256': digest(wire), 'errors': errors,
                           'reply_sha256': {name: digest(reply) for name, reply in replies.items()},
                           'reproduction_dir': str(args.mismatch_dir.resolve())}
                (args.mismatch_dir / 'failure.json').write_text(json.dumps(
                    dict(failure, binaries=binary_hashes, generator_seed=args.seed), indent=2) + '\n', encoding='utf-8')
                break
            for name in timings:
                timings[name].append(durations[name])
            cases.append({'index': index, 'fixture': fixture, 'seed': request['seed'],
                          'request_sha256': digest(wire), 'ms': durations})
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
    totals = {name: sum(values) for name, values in timings.items()}
    report = {'scope': 'persistent serial workers; checked unmeasured warmup; full request and response transfer included; startup and caller validation excluded',
              'generator_seed': args.seed, 'field_size': args.field_size,
              'requested_cases': args.count, 'matched_cases': len(cases),
              'binary_sha256': binary_hashes, 'processed_workload_sha256': workload.hexdigest(),
              'coverage': coverage, 'total_ms': totals,
              'candidate_over_baseline_total': totals['candidate'] / totals['baseline'] if totals['baseline'] else None,
              'median_case_ratio': statistics.median(c['ms']['candidate'] / c['ms']['baseline'] for c in cases) if cases else None,
              'cases': cases, 'failure': failure}
    text = json.dumps(report, indent=2) + '\n'
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text, encoding='utf-8')
    print(text, end='')
    return 1 if failure else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError) as exc:
        print(f'comparison failed: {exc}', file=sys.stderr)
        sys.exit(1)
