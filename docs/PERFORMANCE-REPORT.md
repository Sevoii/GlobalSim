# Fixed-roster performance report

The primary target is 50,000 races on one CPU thread with the same nine runners, teams and course, varying the seed. The benchmarks below fix gates; gate assignments can also vary and require separate measurement. Prepared races reuse seed-independent setup while rebuilding mutable race state for each run. The choice between results-only and full-replay output remains open.

In a warmed, balanced AB/BA comparison of the original release baseline and the machine-specific PGO candidate, exact reply sequence hashes matched. A 240-seed results-only batch improved from 1,358.00 ms to 1,081.36 ms, **1.25×**. A 60-seed full-replay batch improved from 341.76 ms to 282.47 ms, **1.21×**. Linear 50,000-race projections are 283 to 225 seconds and 285 to 235 seconds respectively; these are projections, not measured 50,000-race runs. The **5× goal remains open**.

A later fixed-workload PGO build was **1.36×** faster than the original in results-only mode across six interleaved 240-seed batches per build, projecting 269 to 198 seconds for 50,000 races. Full replay was **1.30×** faster across four paired 60-seed batches, projecting 278 to 213 seconds. These are linear projections, not measured 50,000-race runs. Reply sequence hashes matched in both modes, and all 168 varied nine-runner full replays matched exactly.

Against a broader PGO build from the same source, the fixed-workload build improved median paired results-only time by only 0.9%, with mixed individual results. Its training used one 240-seed batch; the broader build used a mixed workload as individual requests. Training volume and shape both differed, so this comparison does not isolate either effect. The 5× goal remains open.

The runtime work reduces repeated preparation and field-tick costs while retaining independent per-seed state:

- Geometry sampling and rotation preserve exact behavior, including a shortcut for zero-offset positions on the rail.
- Lane, ordering and pacing work avoids repeated calculations; random work is deferred where the original draw behavior is preserved.
- A dense crowd index supports supplemental large-field workloads.
- A runtime configuration blueprint is reused with a fresh random generator for each seed. Prepared rosters also cache gate-derived starting positions and unique-skill IDs.
- Benchmark tools exercise fixed-setup batches in both output modes and compare exact binary replays across varied captured setups. PGO training supports the optimized builds.

The varied replay comparison passed **168 exact nine-runner cases**. The latest caches also passed all 168 exact cases, but a short benchmark was approximately **2% slower** than the earlier stock snapshot. That short result does not establish a speedup for those caches; use longer, controlled comparisons before attributing a performance effect.

An experiment combining retail rank-history tracking with the position snapshot matched all 168 varied replays but improved the median by only 0.57%, with mixed trial results, and was reverted. A field-wide priority-one skill-pass shortcut was also investigated; preparation can invoke callbacks that mutate pending skills, so a precomputed skip would require callback invalidation or another field scan. The existing per-runner empty-priority shortcut remains in use.

These numbers depend on hardware, build settings, roster, course, skills, and system load. The measurement commands, profiling details, and earlier comparisons are in [PERFORMANCE.md](PERFORMANCE.md).
