# Fixed-roster performance report

The primary target is 50,000 races on one CPU thread with the same nine runners, teams and course, varying the seed. The benchmarks below fix gates; gate assignments can also vary and require separate measurement. Prepared races reuse seed-independent setup while rebuilding mutable race state for each run. The choice between results-only and full-replay output remains open.

In a warmed, balanced AB/BA comparison of the original release baseline and the machine-specific PGO candidate, exact reply sequence hashes matched. A 240-seed results-only batch improved from 1,358.00 ms to 1,081.36 ms, **1.25×**. A 60-seed full-replay batch improved from 341.76 ms to 282.47 ms, **1.21×**. Linear 50,000-race projections are 283 to 225 seconds and 285 to 235 seconds respectively; these are projections, not measured 50,000-race runs. The **5× goal remains open**.

A later fixed-workload PGO build was **1.36×** faster than the original in results-only mode across six interleaved 240-seed batches per build, projecting 269 to 198 seconds for 50,000 races. Full replay was **1.30×** faster across four paired 60-seed batches, projecting 278 to 213 seconds. These are linear projections, not measured 50,000-race runs. Reply sequence hashes matched in both modes, and all 168 varied nine-runner full replays matched exactly.

A subsequent **measured 50,000-race results-only run** took 267.1018182 seconds for the baseline and 198.2332436 seconds for the fixed-workload candidate, a **1.3474×** speedup. The ordered reply sequence hash matched across all 50,000 seeds. This was one non-balanced serial pair, baseline first, on one CPU thread, using the fixed nine-runner v77 fixture and gates with seed generator 20261208. The timing includes request transfer, setup, simulation, encoding, reply transfer, validation and hashing; it excludes serialization, process startup and warmup. The earlier full-replay 50,000-race figure remains a projection. The run report is [actual-50000-results.json](../target/perf/actual-50000-results.json).

Against a broader PGO build from the same source, the fixed-workload build improved median paired results-only time by only 0.9%, with mixed individual results. Its training used one 240-seed batch; the broader build used a mixed workload as individual requests. Training volume and shape both differed, so this comparison does not isolate either effect. The 5× goal remains open.

The runtime work reduces repeated preparation and field-tick costs while retaining independent per-seed state:

- Geometry sampling and rotation preserve exact behavior, including a shortcut for zero-offset positions on the rail.
- Lane, ordering and pacing work avoids repeated calculations; random work is deferred where the original draw behavior is preserved.
- A dense crowd index supports supplemental large-field workloads.
- A runtime configuration blueprint is reused with a fresh random generator for each seed. Prepared rosters also cache gate-derived starting positions and unique-skill IDs.
- Benchmark tools exercise fixed-setup batches in both output modes and compare exact binary replays across varied captured setups. PGO training supports the optimized builds.

The varied replay comparison passed **168 exact nine-runner cases**. The latest caches also passed all 168 exact cases, but a short benchmark was approximately **2% slower** than the earlier stock snapshot. That short result does not establish a speedup for those caches; use longer, controlled comparisons before attributing a performance effect.

An experiment combining retail rank-history tracking with the position snapshot matched all 168 varied replays but improved the median by only 0.57%, with mixed trial results, and was reverted. A field-wide priority-one skill-pass shortcut was also investigated; preparation can invoke callbacks that mutate pending skills, so a precomputed skip would require callback invalidation or another field scan. The existing per-runner empty-priority shortcut remains in use.

A lateral movement base-rate cache matched all 168 varied replays, but its median time was only 0.32% lower, with three wins and three losses. The result was below measurement noise, so the cache was reverted.

An initial shared indexed-roster snapshot build matched all 168 varied replays and had 1.20% lower median elapsed time, with four wins and two losses; individual ratios ranged from 0.74 to 1.21. The results were unstable, so the experiment was reverted. This build preceded a final wrapper-only compatibility edit.

An experimental scalar lockstep pilot advances separate races in tick-major order using the same production tick, scoring, frame capture, finish detection, and result construction. The targeted command `cargo test --locked --lib --features experimental-lockstep lockstep -- --nocapture` passed field-state and RNG comparisons, and a bitwise comparison of complete nine-runner retail replay values across four seed entries (three distinct seeds) against separately run races. This is limited fixture coverage; broad replay parity and any speedup remain unverified.

An AVX finish-crossing experiment passed three targeted tests, including full-replay equality and floating-point boundary cases. In a results-only 16-seed release ABBA run, scalar batches took 472.447 and 469.673 ms; AVX batches took 467.797 and 470.711 ms, about 0.38% lower at the median. The small difference did not establish a useful gain, so the AVX experiment was reverted; the scalar lockstep pilot remains.

An AVX blocking broad-phase candidate compiled in release mode and matched all 168 varied full replays. Its median time was 0.28% lower, with three wins in six trials; the difference did not establish a useful gain, so the candidate was reverted. Its direct boundary unit test was not run.

A per-runner corner-event cursor matched all 168 varied replays, but its median time was only 0.36% lower with three wins in six trials, so it was reverted. Its direct cursor boundary test was not run.

A bounded-quaternion unit-norm shortcut matched all 168 varied replays and had 0.29% lower median time, with four wins in six trials. This did not establish a measurable gain, so it was reverted. Its direct unit test was not run.

A current Windows instruction-pointer profile sampled 1,200 prepared numeric-replay runs of v77 over 30 repeating seeds. It recorded 11,456 samples in the executable image and 430 outside it. Of the in-image samples, 27.6% mapped to `step_forward_retail_with_roster`, 21.2% to `RaceField::step_all`, 6.6% to the `collect_nearby` closure, and 5.8% to `CourseGeometry::position`. Inlining can blur the division between the field step and movement. Hot movement call-site lines map to lane target selection (3.9%), geometry advance (3.0%), and pace update (3.0%); these are sample attributions, not isolated function timings.

One profiled candidate deferred construction of lane-target-only context until target selection needed it. The existing movement pass constructs the complete `retail_lane_context` before updating targets, even when `target_sorted` can return an existing lane target early. The candidate retained values required by target updates, including feature-gated checks, while preserving the post-rushing-callback refresh and random draw timing.

A deferred lane-target context candidate compiled in release mode and matched all 168 varied full replays. Its median time was 0.38% lower, with four wins in six trials; the difference did not establish a useful gain, so it was reverted. Its direct early-return test was not run.

Boxing the per-solver skill scan index initially gave a 2.18% lower median results-only time, with five wins in six trials. A repeat using a fresh 240-seed batch instead gave a 1.46% higher median, with one win in six; full replay was 1.38% higher, with two wins in four. All 168 varied full replays and the batch sequence hashes matched. The candidate was reverted because the repeat did not support a gain; its layout size probe was not run.

A prepared-roster cache of raw effect descriptors had a 0.20% higher median time, with two faster trials out of six. All 168 varied full replays and the fixed-batch reply hash matched. The candidate was reverted; its direct cache test was not run. The existing immutable expression parsing and stateless skill-data caches remain in use.

An overlap snapshot fusion compiled in release mode and matched all 168 varied full replays and the fixed-batch reply hash. Median time was 3.12% higher, with no faster trials out of six, so the candidate was reverted. Its direct callback test was not run.

These numbers depend on hardware, build settings, roster, course, skills, and system load. The measurement commands, profiling details, and earlier comparisons are in [PERFORMANCE.md](PERFORMANCE.md).

The fixed-nine lane collection and blocking specialization matched 168 varied full replays. Median results-only time was 2.44% lower initially and 1.03% higher on a fresh seed set. The specialization was reverted.
