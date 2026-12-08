# Performance

## Primary optimization workload

The target use case is 50,000 race simulations with the same nine runners,
team assignments, and course, using varied seeds on one CPU thread.
Prioritize prepared reuse with fixed gates. Gate assignments may vary, so
measure gate permutations separately. Preserve exact replay behavior and
measure both full replay and results-only workloads while output scope is open.

Use modest batches and representative seeds for quick, low-CPU checks.
Label estimates for 50,000 races as projections and measure 50,000 races
for final confirmation in the chosen output mode. The 168-case replay
comparison checks fidelity across courses.

### Fixed-gate seed batches

Both comparisons reuse one nine-runner request with varied seeds.

```sh
python tools/benchmark_seed_batch.py path/to/baseline-worker.exe path/to/candidate-worker.exe examples/v77-race.jsonl --mode results --count 240 --pairs 1 --project-50k
python tools/benchmark_seed_batch.py path/to/baseline-worker.exe path/to/candidate-worker.exe examples/v77-race.jsonl --mode full --count 60 --pairs 1 --project-50k
```

For one measured 50,000-seed results-only comparison, run:

```sh
python tools/benchmark_seed_batch.py path/to/baseline-worker.exe path/to/candidate-worker.exe examples/v77-race.jsonl --mode results --count 50000 --seed 20261208 --single-pass --report target/perf/actual-50000-results.json
```

`--single-pass` runs one non-balanced pair, baseline first and candidate
second, after warmup; it checks the ordered reply sequence hash. The measured
result is in the [performance report](PERFORMANCE-REPORT.md). The full-replay
50,000-race values below remain projections.

One warmed, balanced AB/BA block on one thread compared the original release
baseline with the current machine-specific PGO candidate. Exact reply sequence
hashes matched. The median results-only batch of 240 seeds went from
1358.00 ms to 1081.36 ms, a 1.25× speedup. The median full-replay batch of
60 seeds went from 341.76 ms to 282.47 ms, a 1.21× speedup.

Linear projections for 50,000 fixed-gate races are 283 s before and 225 s
after for results-only output, and 285 s before and 235 s after for full
replay. The 5× optimization target remains open.

## Measured latency

The published v76 benchmark provides the PGO release baseline.

| Workload | Binary worker | Prepared Rust: numeric replay | Prepared Rust: binary packet |
|---|---:|---:|---:|
| 9 runners, 1600 m | 4.619 ms | 3.890 ms | 3.836 ms |
| 12 runners, 1200 m | 5.356 ms | 4.524 ms | 4.690 ms |
| 18 runners, 1600 m | 10.681 ms | 8.988 ms | 9.154 ms |

Values are mean individual-race latencies with every replay frame retained.
The benchmark used Windows, an Intel Core i7-14700K, Rust 1.97.1, portable
profile-guided optimization (PGO) and the default mimalloc allocator. Trials ran
on logical CPU 2 at above-normal priority. GlobalSim does not set process
affinity or priority itself. An ordinary release build uses different compiler
settings from this PGO build.

Worker timing includes request transfer, parsing, simulation, binary encoding
and complete reply transfer. Client encoding and decoding are excluded. Each
workload cycles through 30 seeds for 240 measured requests after five warmups.

Prepared timing includes fresh seed state, simulation, owned results and
cleanup; binary mode also includes packet encoding. Input preparation and pipe
transfer are excluded. Each workload has four trials of 180 measured races,
with five warmups per trial. See the [prepared API](IN-PROCESS.md) for ownership
and integration details.

Hardware, system load, roster, course and equipped skills affect latency.
Measure parallel throughput and results-only requests separately from full
replay latency.

## Local runtime profile

A Windows release build with Rust 1.92 and mimalloc ran the nine-runner
`examples/v77-race.jsonl` workload on one CPU thread. Section timers
sampled 500,000 retail ticks over 30 seeds. These shares are approximate
because the timers add overhead and cover only the field tick.

| Tick work | Share |
|---|---:|
| Passing and movement, including geometry and stamina | 44% |
| Lane and duel snapshot | 17% |
| Runner preparation and timers | 8% |
| Post-movement duel and field conditions | 7% |
| Rank update | 6% |
| Skill processing | 6% |
| Blocking, overlaps, and other tick work | 12% |

In four alternating baseline and candidate trials of 210 prepared runs each,
mean full-frame numeric replay time went from 5.45 ms to 5.24 ms for the
bundled race and from 12.60 ms to 12.20 ms with an 18-runner roster built
from the same entrants. The nine-runner binary replay went from 5.65 ms to
5.62 ms. These ordinary release builds used the same compiler settings as
each other.

With results-only worker output, a 240-seed request for the bundled roster
took 1.30 s before the changes and 1.25 s afterward on one thread. These
are medians of four warmed trials and include request transfer and replies.

An independent Windows instruction-pointer profile attributed 28.1% of
52,907 samples from the prepared benchmark executable to the runner movement
function, 6.7% to world-position evaluation, and 6.5% to the nearby lane
scan. Inlining folds some field-loop work into its caller.
With 100 runners on the experimental grid, the same profiler attributed
31.4% of 107,350 executable samples to the nearby lane scan and 24.8% to
movement. The grid uses its own starting layout without world geometry.

A later build skipped rotation when a runner was on the rail and the
zero-offset result could be returned exactly. Across six interleaved trials
of 180 prepared runs, the median trial mean for nine-runner numeric replay
went from 5.38 ms to 5.14 ms. The corresponding 18-runner timings were
11.88 ms and 11.90 ms. These trials used the previous optimization pass as
their reference.

Training a portable PGO build on one-, nine-, and 18-runner variants, with
both replay encodings, brought the nine-runner numeric replay to 4.33 ms
and the 18-runner numeric replay to 10.47 ms. In the same interleaved
comparison, the original unprofiled engine took 5.31 ms and 12.87 ms.

A follow-up build deferred live peer reads until the pacing controller
needed them. Skipping the visibility division for peers inside the narrowest
part of the cone cut ordinary release timings from 5.16 to 4.98 ms for
nine runners and from 12.62 to 12.36 ms for 18 runners. On the experimental
100-runner grid, the median of three 30-run trials went from 211.79 to
208.04 ms.

Sharing cached crowd-neighbor tests across passing searches cut the
experimental 100-runner numeric replay from 221.58 to 196.29 ms in a later
paired run. The cache applies to 32–128 runners with finite snapshot positions
and reads live lanes during each search. All 24 comparison packets across
32-, 64-, 100-, and 120-runner grids matched byte-for-byte.

In separate nine-runner comparisons, cached animation scaling reduced
numeric replay from 5.28 to 5.14 ms, and specialized course rotation
reduced it from 5.28 to 5.07 ms. Both preserve the captured numerical
behavior at float rounding boundaries.

The latest single-thread, full-frame comparison used four interleaved
trials of 90 prepared races. Values are medians of trial means.

| Full replay | Original release | Current release | Current machine-specific PGO |
|---|---:|---:|---:|
| 9 runners, numeric | 5.35 ms | 5.05 ms | 4.07 ms |
| 18 runners, numeric | 12.40 ms | 11.95 ms | 9.76 ms |
| 9 runners, binary | 5.52 ms | 5.21 ms | 4.13 ms |

## Benchmark a local build

Run these commands from the repository root. The included example provides a
complete race request; use a representative JSONL workload for your application.

```sh
cargo build --release --locked
python tools/benchmark.py --engine target/release/race_engine_rs_v2.exe --inputs examples/v77-race.jsonl --full-frames --repeats 30
python tools/benchmark_replay.py --engine target/release/race_engine_rs_v2.exe --inputs examples/v77-race.jsonl --repeats 30 --report target/replay-benchmark.json
```

Omit `.exe` on Linux or macOS. The first benchmark measures JSON worker latency;
the second compares full-frame JSON and binary replies. Both accept
`--baseline path/to/engine` for a paired comparison with a separate build.

Measure prepared Rust calls with the included benchmark example:

```sh
cargo run --release --locked --example benchmark_prepared -- examples/v77-race.jsonl 6 numeric
cargo run --release --locked --example benchmark_prepared -- examples/v77-race.jsonl 6 binary
```

The repetition argument selects batches of 30 seeds, so `6` measures 180 races
after five warmups. Preparation time is reported separately. This example
accepts one race request; use input with `retainAllFrames: true` when measuring
full replays.

### Compare nine-runner single-thread latency

Build both variants and save their worker and prepared benchmark executables
under distinct paths. Running comparisons between builds and other heavy
activity reduces timing noise.

```sh
python tools/check_varied_replays.py path/to/baseline-worker.exe path/to/candidate-worker.exe --report target/varied-replays.json
python tools/benchmark_prepared.py path/to/baseline-prepared.exe path/to/candidate-prepared.exe examples/v77-race.jsonl --mode numeric
python tools/benchmark_prepared.py path/to/baseline-prepared.exe path/to/candidate-prepared.exe examples/v77-race.jsonl --mode binary
```

The varied replay check defaults to 168 fresh, distinct seeds across captured
nine-runner fixtures. It forces one thread and full frames, compares every
binary reply byte for byte, and reports per-request and aggregate timings.
Its persistent-worker timing includes request parsing, simulation, replay
encoding and pipe transfer. A checked warmup is excluded from the totals.
Use `--count` and `--seed` to adjust the workload. Use `--field-size` for
supplemental runs with a different roster size.

The prepared comparison uses the benchmark example's fixed seed schedule,
excludes preparation and process startup, and runs balanced, sequential
baseline/candidate pairs. Its short defaults are two AB/BA blocks and 30
measured races per invocation. Increase `--pairs` for more paired samples or
`--repeats` for more 30-race batches per sample. Check the reported sample
and ratio ranges when judging small changes.

In one comparison before the experimental flat-scan change, all 168 full
binary replies matched across 40 nine-runner captured setups and 26 courses.
Worker totals were 1837.818 ms for the baseline and 1568.9677 ms for the
CPU-specific PGO candidate, about 1.17x faster. A separate prepared v77
comparison measured roughly 5.18 ms versus 4.14 ms, about 1.28x faster.
These measurements describe that machine and workload, not a guaranteed gain.

For independent worker throughput:

```sh
python tools/benchmark_throughput.py --engine target/release/race_engine_rs_v2.exe --inputs examples/v77-race.jsonl --workers 1 2 4 --report target/throughput.json
```

Keep inputs, runtime settings, output mode and build configuration consistent
when comparing measurements. [Testing](TESTING.md) covers correctness checks.

## Build and output options

The default `fast-alloc` feature enables mimalloc and requires a C toolchain.
Add `--no-default-features` to use the platform allocator. The
[allocator license](../licenses/mimalloc.txt) and
[binding license](../licenses/mimalloc-rust.txt) are included.

For profile-guided compilation of the worker and prepared library:

```sh
rustup component add llvm-tools-preview
python tools/build_pgo.py --inputs examples/v77-race.jsonl --features fast-alloc --train-binary --train-native --output target/pgo/race_engine_rs_v2.exe --library-output target/pgo/globalsim.dll --benchmark-output target/pgo/benchmark_prepared.exe
```

Use `--profdata` to select a compatible LLVM executable already installed on
the machine. Use `--work-dir` to put intermediate files in a new directory
of your choice.

On Linux or macOS, omit `.exe` and use `libglobalsim.so` or `libglobalsim.dylib`
for the library output. Replace the example with representative courses,
rosters, skills and frame settings for production training; repeat `--inputs`
to combine files. `--train-native` exercises prepared calls three times per
input. Add `--native` only when deployment supports the build CPU's features.

JSON is the default worker output. Set `GLOBALSIM_OUTPUT=binary-v1` for the
[lossless binary protocol](BINARY-REPLAY.md). Set `GLOBALSIM_REPLAY_WORKER=1` to
overlap JSON encoding with simulation for eligible full-frame requests.
Prepared calls expose numeric results or explicitly selected serialization.

For one setup across seeds, send a worker request with `seeds` and optionally
`threads`; `omitFrames` selects results-only output. See
[seed sampling](INTERFACE.md#seed-sampling) for the request fields.
