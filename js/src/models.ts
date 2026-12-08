/** Request and reply shapes. These are the engine's JSON shapes, so plain objects work too. */
import type { EngineGround } from './enums.js';

export interface SkillEntry {
  skillId: string;
  level: number;
  isUnique: boolean;
  [field: string]: unknown;
}

/** One runner (a `horses` entry). Unlisted fields are passed to the engine unchanged. */
export interface Runner {
  speed: number;
  stamina: number;
  power: number;
  guts: number;
  wisdom: number;
  strategy: string;
  distanceAptitude: string;
  surfaceAptitude: string;
  strategyAptitude: string;
  charaId?: number;
  mood?: number;
  skills?: Array<SkillEntry | string | number>;
  [field: string]: unknown;
}

/** A race request; see docs/INTERFACE.md for every optional field. */
export interface RaceRequest {
  seed: number;
  courseId: number;
  groundCondition: EngineGround;
  weather: string;
  season: string;
  horses: Runner[];
  time?: string;
  grade?: string;
  skillData?: Record<string, unknown>;
  experimentalRetailGeometry?: boolean;
  [field: string]: unknown;
}

export interface RunnerResult {
  finishOrder: number;
  /** Enclosing simulation tick end. */
  finishTime: number;
  /** Interpolated crossing time; use this for numerical comparisons. */
  finishTimeRaw: number;
  [field: string]: unknown;
}

/** Reply metadata. `results` follows the request's runner order. */
export interface RaceResult {
  results: RunnerResult[];
  [field: string]: unknown;
}

export interface RunnerFrame {
  /** Wire field `pos`. */
  position: number;
  speed: number;
  hp: number;
  lane: number;
  temptationMode: number;
  /** -1 means there is no runner ahead. */
  blockFrontHorseIndex: number;
}

export interface RaceFrame {
  time: number;
  horses: RunnerFrame[];
}

/**
 * One skill effect in skill-table form: `modifier` is the value x 10000
 * (3500 is +0.35 m/s target speed, 550 is 5.5% recovery). `target` defaults to
 * 1, the runner itself.
 */
export interface ProcEffect {
  type: number;
  modifier: number;
  target?: number;
  targetValue?: number;
  /** How the value scales; 2 adds 1% of it per learned skill, up to 20 skills. */
  valueUsage?: number;
  additionalActivate?: number;
}

/**
 * One thing to estimate for runner `horseIndex`: a skill (`skillId`) or a
 * condition expression in skill-table syntax (`condition`, optionally with a
 * `precondition`). See docs/PROC-ESTIMATES.md.
 */
export interface ProcProbe {
  horseIndex: number;
  skillId?: string | number;
  condition?: string;
  precondition?: string;
  /** Apply the runner's wisdom lottery. Defaults: on for conditions, the skill's own flag for skills. */
  wisdomCheck?: boolean;
  label?: string;
  /**
   * Add the probe as a real skill that changes the race: `true` for a skill
   * (its own effects), or the effects to give a condition.
   */
  effects?: boolean | ProcEffect[];
  /** Level of a skill added with `effects: true` (1-10). */
  level?: number;
  /** Base seconds a condition's effects last, scaled by course kilometres. */
  duration?: number;
  /** Base seconds before a condition probe can fire again; defaults to once per race. */
  cooldown?: number;
}

/** Probes plus the seeds to run: `seeds`, or `samples` (default 1000) from `seedStart` (default 1). */
export interface ProcQuery {
  /** Optional: without probes the report is the race statistics alone. */
  probes?: ProcProbe[];
  samples?: number;
  seedStart?: number;
  seeds?: number[];
}

export interface ActivationStats { mean: number; min: number; max: number }

export interface ProcEstimate {
  label: string;
  horseIndex: number;
  skillId: string | null;
  condition: string | null;
  precondition: string | null;
  /**
   * `observed`: the runner's own skill, counted in the unchanged race. `probe`:
   * an observe-only probe. `added`: a skill given to the runner with effects.
   */
  mode: 'observed' | 'probe' | 'added';
  samples: number;
  activatedSeeds: number;
  activations: number;
  /** Probes only: the share of races in which the conditions were met, before the lottery. */
  conditionRate: number | null;
  conditionInterval: [number, number] | null;
  /** null for observed and added skills, whose own lottery is part of the rate. */
  wisdomCheck: boolean | null;
  wisdomChance: number | null;
  procRate: number;
  /** 95% Wilson score interval. */
  procInterval: [number, number];
  /** Seconds from the start, over races in which it fired. */
  firstActivationTime: ActivationStats | null;
  /** Metres; probes only. */
  firstActivationPosition: ActivationStats | null;
  /** Added skills only: every runner's statistics in the race with the skill. */
  results?: RunnerStats[];
}

/** One numeric result field over the races that reported it. */
export interface FieldStats {
  count: number;
  mean: number;
  /** Population standard deviation. */
  std: number;
  min: number;
  max: number;
}

/** One runner's `results` entries summarized over every simulated race. */
export interface RunnerStats {
  horseIndex: number;
  races: number;
  winRate: number;
  /** Share of races finishing in each place; index 0 is first. */
  placeRates: number[];
  /** 1 is first. */
  meanPlace: number | null;
  /** Every numeric field of the race reply's results, e.g. `finishTimeRaw`. */
  stats: Record<string, FieldStats>;
  /** Every boolean field: the share of races in which it was true. */
  rates: Record<string, number>;
}

export interface ProcReport {
  procEstimateVersion: number;
  samples: number;
  /** Every runner, in the unchanged race. */
  results: RunnerStats[];
  probes: ProcEstimate[];
}
