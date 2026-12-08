# Skill proc estimates

`estimate_procs` simulates one race over many seeds and reports every runner's
race statistics (win and place rates, and mean/std/min/max of each result field
such as finish time), the same summary as a normal batch of races. Probes add
how often a skill, or a hand-written activation condition, fires for a chosen
runner; they are optional. It is
available from Rust (`globalsim::estimate_procs`), Python
(`globalsim.estimate_procs`), the wasm binding (`estimateProcs`) and the
JavaScript package (`estimateProcs`).

## Python

```python
from globalsim import (Aptitude, ChampionsMeeting, ProcProbe, RaceBuilder, Skill, Strategy, Uma,
                       UmaBuilder, estimate_procs)

def runner(uma, strategy, *skills):
    builder = (UmaBuilder(uma).stats(speed=1200, stamina=900, power=1000, guts=600, wisdom=900)
               .strategy(strategy).aptitudes(distance=Aptitude.A, surface=Aptitude.A, strategy=Aptitude.A))
    for skill in skills:
        builder.skill(skill)
    return builder

race = RaceBuilder.champions_meeting(ChampionsMeeting.TAURUS_CUP).runners([
    runner(Uma.OGURI_CAP, Strategy.LATE_SURGER, Skill.PROFESSOR_OF_CURVATURE),
    runner(Uma.SPECIAL_WEEK, Strategy.PACE_CHASER)])
report = estimate_procs(race, [
    ProcProbe.skill(0, Skill.PROFESSOR_OF_CURVATURE),            # a skill runner 0 has
    ProcProbe.skill(1, Skill.PROFESSOR_OF_CURVATURE),            # as if runner 1 had it
    ProcProbe.condition(1, 'phase==1&corner!=0', label='mid-race corner'),
    ProcProbe.condition(0, 'order_rate<=50&remain_distance<=400', wisdom_check=False),
    ProcProbe.skill(1, Skill.PROFESSOR_OF_CURVATURE, effects=True),  # really give it to runner 1
], samples=2000, threads=0)
print(report)
report[3].proc_rate, report[3].proc_interval
report.results[1].win_rate, report.results[1]['finishTimeRaw'].mean
estimate_procs(race, samples=2000)  # race statistics only
```

```text
Race results (2000 races)
  Runner           Win    Top 3   Mean place  Finish time
  0. Oguri Cap     25.2%  100.0%  1.75        118.07s (sd 0.16)
  1. Special Week  74.8%  100.0%  1.25        117.99s (sd 0.14)

Proc chances
  Runner           Probe                                Proc   95% CI       Condition  Wit    First proc
  0. Oguri Cap     Professor of Curvature               90.5%  89.1%-91.7%  observed          58.6s
  1. Special Week  Professor of Curvature               90.0%  89.8%-90.0%  100.0%     90.0%  57.0s / 1093m
  1. Special Week  mid-race corner                      90.0%  89.8%-90.0%  100.0%     90.0%  21.5s / 401m
  0. Oguri Cap     order_rate<=50&remain_distance<=400  25.1%  23.3%-27.1%  25.1%             112.6s / 2272m
  1. Special Week  Professor of Curvature               90.2%  88.9%-91.5%  added             57.3s

With added skills
  Runner           Skill                   Win             Finish time
  1. Special Week  Professor of Curvature  74.8% -> 81.3%  117.99s (sd 0.14) -> 117.92s (sd 0.15)
```

"First proc" is the mean time (and, for probes, position) of the first
activation in the races where it fired. "With added skills" compares the
runner's results in the unchanged race with the race in which it has the
skill.

`race` is a `RaceBuilder` (no seed needed), a `RaceRequest`, a request dict or
request JSON. Runners are referred to by their index in the race's horses.
Seeds run from `seed_start` (default 1) for `samples` races, or pass `seeds=`
explicitly. `threads=0` uses every core; the simulations release the GIL.

## Probes

| Probe | What is measured |
|---|---|
| Skill the runner has | Its activations in the unchanged race (`mode: "observed"`), including its own wisdom lottery. |
| Skill the runner lacks | The skill's conditions, preconditions, durations and cooldowns, as if the runner had it (`mode: "probe"`). |
| Condition | A condition expression (and optional precondition), fired at most once per race unless given a `cooldown` (`mode: "probe"`). |
| Skill or condition with effects | A real skill given to the runner, which changes the race (`mode: "added"`); see [Adding effects](#adding-effects). |

Conditions use the skill table's syntax: `&` joins terms, `@` separates
alternatives, e.g. `phase>=2&order_rate<=50@remain_distance<=200`. Any
condition name the engine implements can be used; see
[Skills](SKILLS.md) and `activation_conditions.rs`. An expression the engine
cannot build is rejected rather than silently reported as 0%.

### How probes run

A probe is a skill with a single null effect, marked `observeOnly`. The engine
evaluates its conditions like any other skill, but the activation changes
nothing: it is not counted by `activate_count_*` or `is_activate_any_skill`,
triggers no additional activations, is invisible to other runners'
advantage-skill observers, and cannot be picked by random-skill effects. Each
probe runs in its own copy of the race, so probes never affect one another, and
skills a runner already has are observed in the race exactly as requested.

Probes whose conditions are deterministic leave the race byte-identical. A
condition with a sampled window (any `*_random` term) draws its window from the
race's random sequence, exactly as a real skill would, so those races differ
from the unprobed ones; the estimate is then the rate for a runner that has
such a skill, which is what is being asked.

### Adding effects

By default a probe only watches. Give it effects to make it a real skill
instead: it changes the race, counts toward other skills' activation
conditions, and its wisdom lottery is drawn in the race, so the reported rate
already includes it (`conditionRate` and `wisdomCheck` are `null`).

```python
from globalsim import EffectType, SkillEffect

estimate_procs(race, [
    # Give runner 1 the skill itself, at level 3.
    ProcProbe.skill(1, Skill.PROFESSOR_OF_CURVATURE, effects=True, level=3),
    # A custom skill: +0.35 m/s target speed for 3 base seconds on the final corner.
    ProcProbe.condition(1, 'is_finalcorner==1&corner!=0',
                        effects=[SkillEffect(EffectType.TARGET_SPEED, 0.35)], duration=3),
])
```

`SkillEffect` values use natural units: m/s for speeds, m/s² for acceleration,
points for stats, and a fraction of max HP for recovery (`0.055` is 5.5%).
`target` is the skill table's target code, 1 (the runner) by default.

`usage` scales an effect's value (`ValueUsage`, the table's `valueUsage`).
`ValueUsage.LEARNED_SKILLS` (2) adds 1% of the base value for each skill the
runner has learned, itself included, counting at most 20 skills. For example,
a target-speed skill with base value 0.35 and a 1.8 s base duration:

```python
ProcProbe.condition(0, 'phase==2&corner!=0', duration=1.8, effects=[
    SkillEffect(EffectType.TARGET_SPEED, 0.35, usage=ValueUsage.LEARNED_SKILLS)])
# 5 learned skills: 0.35 x 1.05 = 0.3675 m/s; 20 or more: 0.35 x 1.20 = 0.42 m/s
```

Learned skills are the distinct skill IDs in the runner's `skills`. Probes
without effects are not counted. The usual level multiplier applies before
this scaling.
`duration` and `cooldown` are base seconds; like the skill table's, the race
scales them by the course's length in kilometres. A condition with effects
lasts 0 seconds by default (enough for recovery) and fires once per race
unless given a `cooldown`; `wisdom_check` decides whether it has a lottery.
An added skill is a white skill: random-skill effects can select it, but it
has no green tag.

Each added probe still runs in its own copy of the race, so it cannot affect
other probes, and observed skills are always counted in the unchanged race.

### Wisdom lottery

A probe's own lottery is not drawn, because a draw would also shift the race's
random sequence. The condition is measured on its own (`conditionRate`) and the
lottery is applied analytically: `procRate = conditionRate × wisdomChance`,
where `wisdomChance` is `max(20%, 1 − 90/baseWisdom)` and base wisdom includes
mood and team rank, as the race computes it. A condition probe applies the
lottery by default (`wisdom_check=False` turns it off, e.g. for unique-style
skills); a skill probe follows the skill table's `wisdomCheck` unless
overridden. Requests with `wisdomChecks: false` and no retail initialization
skip the lottery for probes too.

## Report

### Race statistics

`results` (Python `report.results`) has one entry per runner, summarizing the
`results` entry of each race reply over all seeds of the unchanged race:

| Field | Meaning |
|---|---|
| `horseIndex`, `races` | The runner, and the races summarized |
| `winRate`, `placeRates` | Share of races won, and finishing in each place (index 0 is first) |
| `meanPlace` | Mean finishing place, 1 being first |
| `stats` | For every numeric result field (`finishTimeRaw`, `finishTime`, `startDelayTime`, `lastSpurtStartDistance`, ...): `count`, `mean`, `std` (population), `min`, `max` |
| `rates` | For every boolean result field (`hpEmptyOnRace` in retail-runtime races): the share of races it was true |

Fields the reply gains later are summarized without changes. Each probe that
adds a real skill (`mode: "added"`) also carries its own `results`: the same
summary for the race in which the runner has the skill. Observe-only probes
leave the race unchanged, so they have none. With `threads`, seeds are split
into fixed chunks and merged in order, so a given thread count always gives
the same numbers.

### Proc chances

| Field | Meaning |
|---|---|
| `samples`, `activatedSeeds`, `activations` | Races run, races in which it fired, total activations |
| `conditionRate`, `conditionInterval` | Probes only: share of races in which the conditions were met |
| `mode` | `observed`, `probe` or `added` |
| `wisdomCheck`, `wisdomChance` | Whether the lottery was applied, and its chance (`null` for observed and added skills) |
| `procRate`, `procInterval` | The estimate and its 95% Wilson score interval |
| `firstActivationTime` | Mean/min/max seconds of the first activation, over races in which it fired |
| `firstActivationPosition` | Mean/min/max metres of the first activation (probes only) |

`procInterval` describes sampling error only. It does not cover how far the
engine's configuration departs from the game; see [Accuracy](ACCURACY.md).
Estimates use the request's runtime settings, so start from the validated v77
example to estimate under that configuration.

## JSON interface

Rust, wasm and the Python extension's `_native.estimate_procs` take the race
request and a query, both as JSON text, and return the report as JSON text
(`{"procEstimateVersion": 2, "samples", "results", "probes"}`). `probes` may be
left out:

```json
{
  "probes": [
    {"horseIndex": 0, "skillId": "200331"},
    {"horseIndex": 1, "condition": "phase==1&corner!=0", "precondition": "", "wisdomCheck": true, "label": "mid corner"},
    {"horseIndex": 1, "skillId": "200331", "effects": true, "level": 3},
    {"horseIndex": 2, "condition": "phase==2", "effects": [{"type": 27, "modifier": 3500}], "duration": 3, "cooldown": 30}
  ],
  "samples": 1000,
  "seedStart": 1,
  "threads": 1
}
```

In JSON, effects use the skill table's form: `type` (see `EffectType` or
`SkillType` in `race_solver.rs`), `modifier` (the value x 10000), and optional
`target`, `targetValue`, `valueUsage` (2 for learned-skill scaling) and
`additionalActivate`. `level` (1-10)
applies to a skill added with `effects: true`; `duration` and `cooldown`
(seconds) apply to condition probes.

Give `seeds` (an array) or `samples`/`seedStart`, not both (at most 1,000,000
seeds). `threads` (0 = all cores) is native only; WebAssembly rejects values
above 1.

## JavaScript

```js
import { estimateProcs } from 'globalsim';

const report = await estimateProcs(request, {
  samples: 1000,
  probes: [{ horseIndex: 0, condition: 'phase==1&corner!=0', label: 'mid corner' }],
});
report.probes[0].procRate;
report.results[0].stats.finishTimeRaw.mean;
(await estimateProcs(request, { samples: 1000 })).results; // statistics only
```

`estimateProcs` loads the engine and any course geometry it needs. It runs on
the calling thread; to use several cores, give each Web Worker a disjoint
`seeds` array and add their `activatedSeeds` and `samples` together.
