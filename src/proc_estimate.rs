//! Monte Carlo race statistics: each runner's `results` fields summarized over
//! many seeds, plus (optionally) how often a skill, or a hand-written
//! activation condition, fires for a given runner.
//!
//! A *probe* names a runner and either a skill ID or a condition expression.
//! A skill the runner already has is observed in the unchanged race. Anything
//! else becomes an observe-only probe skill (see `SkillDef::observe_only`):
//! its conditions are evaluated by the engine, but its activations do nothing
//! and are hidden from every other skill, runner and counter. Each such probe
//! runs in its own copy of the race, so probes never influence one another.
//! A probe can instead be *added* with effects (a skill's real effects, or
//! effects given with a condition): it is then an ordinary skill of the runner,
//! changes the race, and its lottery is drawn in the race.
//! See docs/PROC-ESTIMATES.md.
use crate::*;

/// First ID tried for the probe skill; the first one absent from the table is used.
const PROBE_ID_BASE: u64 = 1_990_000_000;
const MAX_SAMPLES: usize = 1_000_000;
const DEFAULT_SAMPLES: usize = 1000;
/// Default condition-probe cooldown in seconds: once per race, like nearly every skill.
const ONCE_PER_RACE: f64 = 500.0;
/// Two-sided 95% normal quantile for the Wilson score interval.
const Z95: f64 = 1.959963984540054;

enum Mode {
    /// The runner has this skill: count its activations in the unchanged race.
    Observed { skill_id: i64 },
    /// An observe-only copy of a skill, or a condition, in its own race variant.
    Probe { definition: Value },
    /// A real skill given to the runner in its own race variant: the table's
    /// own definition at `level` (`definition: None`), or a condition with effects.
    Added { definition: Option<Value>, skill_id: String, level: i32 },
}

struct Probe {
    label: String,
    horse: usize,
    skill_id: Option<String>,
    condition: Option<String>,
    precondition: Option<String>,
    mode: Mode,
    /// Whether the estimate applies the runner's wisdom lottery (probe mode only).
    wisdom_check: bool,
}

/// One seed's record for one probe.
#[derive(Clone, Copy, Default)]
struct Hit {
    count: u32,
    t: f64,
    pos: Option<f64>,
}

/// Estimate proc chances. `request` is an ordinary race request (its `seed`
/// is ignored); `query` holds `probes` and the seed selection. Returns the
/// report as a JSON object. See docs/PROC-ESTIMATES.md for both shapes.
pub fn estimate_procs(request: &str, query: &str) -> Result<String, String> {
    let report = estimate(json::parse(request)?, &json::parse(query)?)?;
    let mut out = String::new();
    json::to_string_into(&report, &mut out);
    Ok(out)
}

fn estimate(request: Value, query: &Value) -> Result<Value, String> {
    if query.as_object().is_none() { return Err("Proc query must be a JSON object".into()); }
    let mut request = match request.as_object() {
        Some(map) => map.clone(),
        None => return Err("Race request must be a JSON object".into()),
    };
    // Worker-only sampling keys have no meaning for a prepared race.
    for key in ["seeds", "threads", "omitFrames"] { request.remove(key); }
    request.entry("seed".into()).or_insert(json::num(1.0));
    let request = Value::Object(request);
    let spec = parse_race_spec(&request)?;
    let seeds = parse_seeds(query)?;
    let threads = parse_threads(query)?;
    let raw_skills = match request.get("skillData") {
        Some(data) => data.clone(),
        None => bundled_skills()?.clone(),
    };
    let table = raw_skills.as_object().ok_or("skillData must be an object keyed by skill ID")?;
    let probe_id = (PROBE_ID_BASE..).map(|id| id.to_string())
        .find(|id| !table.contains_key(id)).expect("unbounded ID range");
    // Probes are optional: without them the report is the race statistics alone.
    let no_probes = Vec::new();
    let probes = match query.get("probes") {
        None => &no_probes,
        Some(probes) => probes.as_array().ok_or("probes must be an array")?,
    }.iter().enumerate().map(|(i, probe)| parse_probe(probe, &spec, table)
        .map_err(|error| format!("probes[{i}]: {error}")))
    .collect::<Result<Vec<_>, String>>()?;
    let retail_initialization = ["experimentalRetailInitialization", "experimentalRetailSections", "experimentalRetailRuntime"]
        .iter().any(|key| request.get(key).and_then(Value::as_bool) == Some(true));

    // Each probe's own race, checked before anything runs so a probe the
    // engine cannot build fails at once rather than after the other races.
    let mut variants: Vec<Option<(String, String)>> = Vec::with_capacity(probes.len());
    for probe in &probes {
        let (id, definition, level) = match &probe.mode {
            Mode::Observed { .. } => { variants.push(None); continue; }
            Mode::Probe { definition } | Mode::Added { definition: Some(definition), .. } =>
                (probe_id.as_str(), Some(definition), 1),
            Mode::Added { definition: None, skill_id, level } => (skill_id.as_str(), None, *level),
        };
        let text = probe_request(&request, &raw_skills, probe.horse, id, definition, level)?;
        PreparedRace::new(&text).and_then(|mut race| race.check_skill(probe.horse, id))
            .map_err(|error| format!("{}: the engine cannot build this probe: {error}", probe.label))?;
        variants.push(Some((text, id.to_string())));
    }

    let mut hits: Vec<Vec<Hit>> = vec![Vec::new(); probes.len()];
    let mut variant_stats: Vec<Option<ResultStats>> = vec![None; probes.len()];
    // The unchanged race: every runner's statistics, and the skills runners
    // already have, observed in it.
    let observed: Vec<usize> = (0..probes.len()).filter(|&i| matches!(probes[i].mode, Mode::Observed { .. })).collect();
    let watch: Vec<(usize, i64)> = observed.iter().map(|&i| match probes[i].mode {
        Mode::Observed { skill_id } => (probes[i].horse, skill_id),
        _ => unreachable!(),
    }).collect();
    let mut text = String::new();
    json::to_string_into(&request, &mut text);
    let base = run_seeds(&text, &seeds, threads, &watch, true)?;
    for (slot, &i) in observed.iter().enumerate() {
        hits[i] = base.hits.iter().map(|seed| seed[slot]).collect();
    }
    for (i, (probe, variant)) in probes.iter().zip(&variants).enumerate() {
        let Some((text, id)) = variant else { continue };
        let numeric: i64 = id.parse().unwrap();
        // An added skill changes the race, so its race is summarized as well.
        let added = matches!(probe.mode, Mode::Added { .. });
        let run = run_seeds(text, &seeds, threads, &[(probe.horse, numeric)], added)
            .map_err(|error| format!("{}: {error}", probe.label))?;
        hits[i] = run.hits.into_iter().map(|seed| seed[0]).collect();
        if added { variant_stats[i] = Some(run.stats); }
    }

    let reports = probes.iter().zip(&hits).zip(&variant_stats).map(|((probe, hits), stats)| {
        let horse = &spec.horses[probe.horse];
        let chance = (matches!(probe.mode, Mode::Probe { .. }) && probe.wisdom_check
            && (retail_initialization || spec.wisdom_checks))
            .then(|| wisdom_chance(horse.wisdom, horse.mood, horse.team_rank, retail_initialization));
        let mut value = report(probe, hits, chance);
        if let (Value::Object(fields), Some(stats)) = (&mut value, stats) {
            fields.insert("results".into(), stats.to_value());
        }
        value
    }).collect();
    Ok(json::obj(vec![
        ("procEstimateVersion", json::num(2.0)),
        ("samples", json::num(seeds.len() as f64)),
        ("results", base.stats.to_value()),
        ("probes", json::arr(reports)),
    ]))
}

fn parse_seeds(query: &Value) -> Result<Vec<i64>, String> {
    let integer = |value: &Value, name: &str| value.as_f64()
        .filter(|n| n.fract() == 0.0 && n.abs() <= 9_007_199_254_740_991.0)
        .map(|n| n as i64).ok_or_else(|| format!("{name} must be an integer"));
    let seeds = if let Some(seeds) = query.get("seeds") {
        if query.get("samples").is_some() || query.get("seedStart").is_some() {
            return Err("Give either seeds or samples/seedStart, not both".into());
        }
        seeds.as_array().ok_or("seeds must be an array of integers")?
            .iter().map(|seed| integer(seed, "Each seed")).collect::<Result<Vec<_>, _>>()?
    } else {
        let samples = match query.get("samples") {
            None => DEFAULT_SAMPLES as i64,
            Some(value) => integer(value, "samples")?,
        };
        if !(1..=MAX_SAMPLES as i64).contains(&samples) {
            return Err(format!("samples must be from 1 to {MAX_SAMPLES}"));
        }
        let start = match query.get("seedStart") { None => 1, Some(value) => integer(value, "seedStart")? };
        let end = start.checked_add(samples).ok_or("seedStart + samples overflows")?;
        (start..end).collect()
    };
    if seeds.is_empty() || seeds.len() > MAX_SAMPLES {
        return Err(format!("Give from 1 to {MAX_SAMPLES} seeds"));
    }
    Ok(seeds)
}

fn parse_threads(query: &Value) -> Result<usize, String> {
    let threads = match query.get("threads").map(Value::as_f64) {
        None => 1,
        Some(Some(n)) if n == 0.0 => std::thread::available_parallelism().map_or(1, |n| n.get()),
        Some(Some(n)) if n.fract() == 0.0 && (1.0..=256.0).contains(&n) => n as usize,
        _ => return Err("threads must be an integer from 0 to 256".into()),
    };
    // wasm32-unknown-unknown has no threads; run a JS worker per instance instead.
    if cfg!(target_family = "wasm") && threads > 1 {
        return Err("threads is unavailable on WebAssembly; split seeds across Web Workers".into());
    }
    Ok(threads)
}

fn parse_probe(probe: &Value, spec: &RaceSpec, table: &BTreeMap<String, Value>) -> Result<Probe, String> {
    let known = ["horseIndex", "skillId", "condition", "precondition", "wisdomCheck", "label",
        "effects", "level", "duration", "cooldown"];
    let fields = probe.as_object().ok_or("must be an object")?;
    if let Some(key) = fields.keys().find(|key| !known.contains(&key.as_str())) {
        return Err(format!("unknown field {key:?}"));
    }
    let horse = probe.get("horseIndex").and_then(Value::as_f64)
        .filter(|n| n.fract() == 0.0 && *n >= 0.0 && (*n as usize) < spec.horses.len())
        .ok_or("horseIndex must be an index into the request's horses")? as usize;
    let wisdom_override = match probe.get("wisdomCheck") {
        None => None,
        Some(value) => Some(value.as_bool().ok_or("wisdomCheck must be a boolean")?),
    };
    let precondition = match probe.get("precondition") {
        None => None,
        Some(value) => Some(value.as_str().ok_or("precondition must be a string")?.to_string())
            .filter(|text| !text.is_empty()),
    };
    let label = match probe.get("label") {
        None => None,
        Some(value) => Some(value.as_str().ok_or("label must be a string")?.to_string()),
    };
    let seconds = |key: &str, positive: bool| -> Result<Option<f64>, String> {
        match probe.get(key) {
            None => Ok(None),
            Some(value) => value.as_f64().filter(|n| n.is_finite() && if positive { *n > 0.0 } else { *n >= 0.0 })
                .map(Some).ok_or_else(|| format!("{key} must be a {} number of seconds",
                    if positive { "positive" } else { "nonnegative" })),
        }
    };
    let duration = seconds("duration", false)?;
    let cooldown = seconds("cooldown", true)?;
    let skill_id = match probe.get("skillId") {
        None => None,
        Some(value) => Some(skill_id_and_level(value).map_err(|_| "skillId must be a string or integer")?.0),
    };
    match (skill_id, probe.get("condition")) {
        (Some(_), Some(_)) | (None, None) => Err("give exactly one of skillId and condition".into()),
        (Some(skill_id), None) => {
            if precondition.is_some() { return Err("precondition applies only to a condition probe".into()); }
            if duration.is_some() || cooldown.is_some() {
                return Err("duration and cooldown apply only to a condition probe; a skill keeps its own".into());
            }
            let effects = match probe.get("effects") {
                None => false,
                Some(value) => value.as_bool().ok_or("effects must be a boolean for a skill probe")?,
            };
            let level = match probe.get("level") {
                None => None,
                Some(_) if !effects => return Err("level applies only with effects: true".into()),
                Some(value) => Some(value.as_f64().filter(|n| n.fract() == 0.0 && (1.0..=10.0).contains(n))
                    .ok_or("level must be an integer from 1 to 10")? as i32),
            };
            let raw = table.get(&skill_id).ok_or_else(|| format!("skill {skill_id} is not in the race's skill table"))?;
            let label = label.unwrap_or_else(|| format!("skill {skill_id}"));
            let numeric = skill_id.parse::<i64>().map_err(|_| format!("skill ID {skill_id} is not numeric"))?;
            if spec.horses[horse].skills.iter().any(|(id, _, _)| *id == skill_id) {
                if effects {
                    return Err("the runner already has this skill, so it is observed with its own effects".into());
                }
                if wisdom_override.is_some() {
                    return Err("wisdomCheck applies only to skills the runner does not have; \
                        an owned skill's own lottery is part of the observed race".into());
                }
                return Ok(Probe { label, horse, skill_id: Some(skill_id), condition: None, precondition: None,
                    mode: Mode::Observed { skill_id: numeric }, wisdom_check: false });
            }
            if effects {
                if wisdom_override.is_some() {
                    return Err("wisdomCheck cannot be overridden for a skill added with its effects; \
                        its own lottery is drawn in the race".into());
                }
                return Ok(Probe { label, horse, skill_id: Some(skill_id.clone()), condition: None, precondition: None,
                    mode: Mode::Added { definition: None, skill_id, level: level.unwrap_or(1) }, wisdom_check: false });
            }
            let wisdom_check = wisdom_override.unwrap_or(raw.get("wisdomCheck").and_then(Value::as_f64) == Some(1.0));
            Ok(Probe { label, horse, skill_id: Some(skill_id), condition: None, precondition: None,
                mode: Mode::Probe { definition: probe_copy(raw)? }, wisdom_check })
        }
        (None, Some(condition)) => {
            let condition = condition.as_str().filter(|text| !text.trim().is_empty())
                .ok_or("condition must be a non-empty string")?.to_string();
            if probe.get("level").is_some() { return Err("level applies only to a skill probe".into()); }
            let wisdom_check = wisdom_override.unwrap_or(true);
            let cooldown = cooldown.unwrap_or(ONCE_PER_RACE);
            let mode = match probe.get("effects") {
                None => {
                    if duration.is_some() { return Err("duration applies only with effects".into()); }
                    Mode::Probe { definition: probe_definition(&condition, precondition.as_deref(), cooldown) }
                }
                Some(effects) => {
                    let effects = effects.as_array().filter(|effects| !effects.is_empty())
                        .ok_or("effects must be a non-empty array of effects for a condition probe")?
                        .iter().enumerate().map(|(i, effect)| parse_effect(effect)
                            .map_err(|error| format!("effects[{i}]: {error}")))
                        .collect::<Result<Vec<_>, String>>()?;
                    Mode::Added { definition: Some(skill_definition(&condition, precondition.as_deref(), effects,
                        duration.unwrap_or(0.0), cooldown, wisdom_check)), skill_id: String::new(), level: 1 }
                }
            };
            Ok(Probe { label: label.unwrap_or_else(|| condition.clone()), horse, skill_id: None,
                condition: Some(condition), precondition, mode, wisdom_check })
        }
    }
}

/// An effect that changes nothing: no receiver, no target selection, no draw.
fn null_effect() -> Value {
    json::obj(vec![("type", json::num(0.0)), ("target", json::num(1.0)),
        ("modifier", json::num(0.0)), ("valueUsage", json::num(1.0))])
}

/// Fields every probe definition shares. The lottery is applied analytically
/// (it would otherwise draw from the race's random sequence), and probes are
/// excluded from random-skill activation and green-skill counts.
fn probe_fields(rarity: f64, priority: f64, alternatives: Vec<Value>) -> Value {
    json::obj(vec![
        ("rarity", json::num(rarity)), ("priority", json::num(priority)),
        ("wisdomCheck", json::num(0.0)), ("tags", json::arr(Vec::new())),
        ("isGeneralSkill", Value::Bool(false)), ("observeOnly", Value::Bool(true)),
        ("alternatives", json::arr(alternatives)),
    ])
}

/// A condition probe's single alternative. Times are in seconds.
fn alternative(condition: &str, precondition: Option<&str>, effects: Vec<Value>, duration: f64, cooldown: f64) -> Value {
    json::obj(vec![
        ("condition", Value::String(condition.into())),
        ("precondition", Value::String(precondition.unwrap_or("").into())),
        // The skill table counts time in units of 1/10000 s.
        ("baseDuration", json::num(duration * 10000.0)), ("durationUsage", json::num(1.0)),
        ("cooldown", json::num(cooldown * 10000.0)),
        ("effects", json::arr(effects)),
    ])
}

fn probe_definition(condition: &str, precondition: Option<&str>, cooldown: f64) -> Value {
    probe_fields(1.0, 0.0, vec![alternative(condition, precondition, vec![null_effect()], 0.0, cooldown)])
}

/// An ordinary white skill with the given effects: it changes the race, and
/// its lottery (when `wisdom_check`) is drawn in the race like any skill's.
fn skill_definition(condition: &str, precondition: Option<&str>, effects: Vec<Value>, duration: f64,
                    cooldown: f64, wisdom_check: bool) -> Value {
    json::obj(vec![
        ("rarity", json::num(1.0)), ("priority", json::num(0.0)),
        ("wisdomCheck", json::num(if wisdom_check { 1.0 } else { 0.0 })), ("tags", json::arr(Vec::new())),
        ("alternatives", json::arr(vec![alternative(condition, precondition, effects, duration, cooldown)])),
    ])
}

/// One effect in skill-table form: `type`, `modifier` (the value x 10000),
/// optional `target` (1, the runner itself, by default) and the table's other fields.
fn parse_effect(effect: &Value) -> Result<Value, String> {
    let fields = effect.as_object().ok_or("must be an object")?;
    let integers = ["type", "target", "targetValue", "valueUsage", "additionalActivate"];
    if let Some(key) = fields.keys().find(|key| *key != "modifier" && !integers.contains(&key.as_str())) {
        return Err(format!("unknown field {key:?}"));
    }
    let mut out = BTreeMap::new();
    for key in integers {
        if let Some(value) = fields.get(key) {
            let n = value.as_f64().filter(|n| n.fract() == 0.0 && n.abs() <= i32::MAX as f64)
                .ok_or_else(|| format!("{key} must be an integer"))?;
            out.insert(key.to_string(), json::num(n));
        }
    }
    let kind = out.get("type").and_then(Value::as_f64).ok_or("type is required")?;
    if race_solver_builder::valid_skill_type(kind as i32).is_none() {
        return Err(format!("unsupported effect type {kind}"));
    }
    let modifier = fields.get("modifier").and_then(Value::as_f64).filter(|n| n.is_finite())
        .ok_or("modifier must be a finite number")?;
    out.insert("modifier".into(), json::num(modifier));
    out.entry("target".into()).or_insert(json::num(1.0));
    Ok(Value::Object(out))
}

/// A skill's conditions, durations and cooldowns with every effect nulled.
fn probe_copy(raw: &Value) -> Result<Value, String> {
    let alternatives = raw.get_array("alternatives")?.iter().map(|alternative| {
        let mut fields = alternative.as_object().ok_or("skill alternative must be an object")?.clone();
        fields.insert("effects".into(), json::arr(vec![null_effect()]));
        Ok(Value::Object(fields))
    }).collect::<Result<Vec<_>, String>>()?;
    let mut definition = probe_fields(raw.get_f64("rarity")?,
        raw.get("priority").and_then(Value::as_f64).unwrap_or(0.0), alternatives);
    if let (Value::Object(fields), Some(inactive)) = (&mut definition, raw.get("raceInactive")) {
        fields.insert("raceInactive".into(), inactive.clone());
    }
    Ok(definition)
}

/// `request` with skill `skill_id` given to runner `horse` at `level`, and
/// `definition`, when given, added to the skill table under that ID.
fn probe_request(request: &Value, raw_skills: &Value, horse: usize, skill_id: &str, definition: Option<&Value>,
                 level: i32) -> Result<String, String> {
    let mut map = request.as_object().unwrap().clone();
    if let Some(definition) = definition {
        let mut table = raw_skills.as_object().unwrap().clone();
        table.insert(skill_id.into(), definition.clone());
        map.insert("skillData".into(), Value::Object(table));
        // The skill table changed, so any signature of the supplied data no longer applies.
        map.remove("dataSignature");
    }
    let mut horses = map.get("horses").and_then(Value::as_array).cloned().ok_or("horses must be an array")?;
    let runner = horses[horse].as_object().ok_or("each horse must be an object")?;
    let mut runner = runner.clone();
    let mut skills = runner.get("skills").and_then(Value::as_array).cloned().unwrap_or_default();
    skills.push(json::obj(vec![("skillId", Value::String(skill_id.into())), ("level", json::num(level as f64))]));
    runner.insert("skills".into(), json::arr(skills));
    horses[horse] = Value::Object(runner);
    map.insert("horses".into(), json::arr(horses));
    let mut text = String::new();
    json::to_string_into(&Value::Object(map), &mut text);
    Ok(text)
}

/// The activation lottery's success chance, as the race computes it.
fn wisdom_chance(wisdom: f64, mood: i32, team_rank: i32, retail: bool) -> f64 {
    let base = race_solver_builder::ranked_base_stat(wisdom, mood, team_rank);
    if retail {
        // Retail initialization draws real(0, 100) against a float32 percentage.
        (100.0_f32 - 9000.0_f32 / base).max(20.0) as f64 / 100.0
    } else {
        (1.0 - 90.0 / base as f64).max(0.2)
    }
}

/// One field's running moments (Welford), mergeable across seed chunks.
#[derive(Clone, Copy)]
struct Moments { count: u64, mean: f64, m2: f64, min: f64, max: f64 }

impl Moments {
    fn new() -> Self { Self { count: 0, mean: 0.0, m2: 0.0, min: f64::INFINITY, max: f64::NEG_INFINITY } }

    fn add(&mut self, x: f64) {
        self.count += 1;
        let delta = x - self.mean;
        self.mean += delta / self.count as f64;
        self.m2 += delta * (x - self.mean);
        self.min = self.min.min(x);
        self.max = self.max.max(x);
    }

    fn merge(&mut self, other: &Moments) {
        if other.count == 0 { return; }
        if self.count == 0 { *self = *other; return; }
        let count = self.count + other.count;
        let delta = other.mean - self.mean;
        self.mean += delta * other.count as f64 / count as f64;
        self.m2 += other.m2 + delta * delta * self.count as f64 * other.count as f64 / count as f64;
        self.count = count;
        self.min = self.min.min(other.min);
        self.max = self.max.max(other.max);
    }

    fn to_value(&self) -> Value {
        // Population standard deviation over the races that reported the field.
        let std = if self.count > 0 { (self.m2 / self.count as f64).sqrt() } else { 0.0 };
        json::obj(vec![("count", json::num(self.count as f64)), ("mean", json::num(self.mean)),
            ("std", json::num(std)), ("min", json::num(self.min)), ("max", json::num(self.max))])
    }
}

/// One runner's `results` entries summarized over races. Every finite numeric
/// field gets moments and every boolean field a rate, so fields added to the
/// race reply are summarized without changes here.
#[derive(Clone, Default)]
struct RunnerStats {
    races: u64,
    numbers: BTreeMap<String, Moments>,
    /// (races true, races reporting the field)
    flags: BTreeMap<String, (u64, u64)>,
    /// Races finishing in each place (`finishOrder`, 0 = first).
    places: Vec<u64>,
}

impl RunnerStats {
    fn add(&mut self, result: &Value) {
        self.races += 1;
        let Some(fields) = result.as_object() else { return };
        for (key, value) in fields {
            if let Some(flag) = value.as_bool() {
                let entry = self.flags.entry(key.clone()).or_default();
                entry.0 += u64::from(flag);
                entry.1 += 1;
            } else if let Some(x) = value.as_f64().filter(|x| x.is_finite()) {
                self.numbers.entry(key.clone()).or_insert_with(Moments::new).add(x);
            }
        }
        if let Some(place) = result.get("finishOrder").and_then(Value::as_f64).filter(|n| *n >= 0.0 && n.fract() == 0.0) {
            let place = place as usize;
            if self.places.len() <= place { self.places.resize(place + 1, 0); }
            self.places[place] += 1;
        }
    }

    fn merge(&mut self, other: &RunnerStats) {
        self.races += other.races;
        for (key, moments) in &other.numbers {
            self.numbers.entry(key.clone()).or_insert_with(Moments::new).merge(moments);
        }
        for (key, (yes, total)) in &other.flags {
            let entry = self.flags.entry(key.clone()).or_default();
            entry.0 += yes;
            entry.1 += total;
        }
        if self.places.len() < other.places.len() { self.places.resize(other.places.len(), 0); }
        for (place, count) in other.places.iter().enumerate() { self.places[place] += count; }
    }

    fn to_value(&self, horse: usize, runners: usize) -> Value {
        let races = self.races.max(1) as f64;
        let mut places = self.places.clone();
        places.resize(places.len().max(runners), 0);
        let place = self.numbers.get("finishOrder").map(|m| m.mean + 1.0);
        json::obj(vec![
            ("horseIndex", json::num(horse as f64)),
            ("races", json::num(self.races as f64)),
            ("winRate", json::num(places.first().copied().unwrap_or(0) as f64 / races)),
            ("placeRates", json::arr(places.iter().map(|&n| json::num(n as f64 / races)).collect())),
            ("meanPlace", place.map_or(Value::Null, json::num)),
            ("stats", Value::Object(self.numbers.iter().map(|(key, m)| (key.clone(), m.to_value())).collect())),
            ("rates", Value::Object(self.flags.iter()
                .map(|(key, (yes, total))| (key.clone(), json::num(*yes as f64 / (*total).max(1) as f64))).collect())),
        ])
    }
}

/// Every runner's summary for one race variant.
#[derive(Clone, Default)]
struct ResultStats { runners: Vec<RunnerStats> }

impl ResultStats {
    fn add(&mut self, results: &[Value]) {
        if self.runners.len() < results.len() { self.runners.resize(results.len(), RunnerStats::default()); }
        for (runner, result) in self.runners.iter_mut().zip(results) { runner.add(result); }
    }

    fn merge(&mut self, other: &ResultStats) {
        if self.runners.len() < other.runners.len() { self.runners.resize(other.runners.len(), RunnerStats::default()); }
        for (runner, theirs) in self.runners.iter_mut().zip(&other.runners) { runner.merge(theirs); }
    }

    fn to_value(&self) -> Value {
        let count = self.runners.len();
        json::arr(self.runners.iter().enumerate().map(|(i, runner)| runner.to_value(i, count)).collect())
    }
}

/// What one race variant produced: per-seed probe records, and the result
/// summary when requested.
#[derive(Default)]
struct Run { hits: Vec<Vec<Hit>>, stats: ResultStats }

impl Run {
    fn append(&mut self, other: Run) {
        self.hits.extend(other.hits);
        self.stats.merge(&other.stats);
    }
}

/// Run `seeds` and record, per seed, each watched (horse, skill)'s activations,
/// summarizing every runner's results when `collect`.
fn run_seeds(text: &str, seeds: &[i64], threads: usize, watch: &[(usize, i64)], collect: bool)
             -> Result<Run, String> {
    let prepare = || PreparedRace::new(text);
    let threads = threads.min(seeds.len());
    if threads <= 1 {
        return run_chunk(&mut prepare()?, seeds, watch, collect, &|| false);
    }
    run_threads(&prepare, seeds, threads, watch, collect)
}

fn run_chunk(race: &mut PreparedRace, seeds: &[i64], watch: &[(usize, i64)], collect: bool,
             stop: &dyn Fn() -> bool) -> Result<Run, String> {
    let mut run = Run::default();
    for &seed in seeds {
        if stop() { break; }
        let reply = race.run_value(seed, false).map_err(|error| format!("seed {seed}: {error}"))?;
        run.hits.push(observe(&reply, watch));
        if collect {
            if let Some(results) = reply.get("results").and_then(Value::as_array) { run.stats.add(results); }
        }
    }
    Ok(run)
}

#[cfg(not(target_family = "wasm"))]
fn run_threads(prepare: &(dyn Fn() -> Result<PreparedRace, String> + Sync), seeds: &[i64], threads: usize,
               watch: &[(usize, i64)], collect: bool) -> Result<Run, String> {
    use std::sync::atomic::{AtomicBool, Ordering};
    let failed = AtomicBool::new(false);
    // Fixed contiguous chunks, merged in order, so the summary does not depend
    // on thread timing. A prepared race is confined to its thread.
    let size = seeds.len().div_ceil(threads);
    let parts: Vec<Result<Run, String>> = std::thread::scope(|scope| {
        let workers: Vec<_> = seeds.chunks(size).map(|chunk| scope.spawn(|| {
            let result = prepare().and_then(|mut race|
                run_chunk(&mut race, chunk, watch, collect, &|| failed.load(Ordering::Relaxed)));
            if result.is_err() { failed.store(true, Ordering::Relaxed); }
            result
        })).collect();
        workers.into_iter().map(|worker| worker.join().unwrap_or_else(|_| Err("Proc estimate thread panicked".into())))
            .collect()
    });
    let mut run = Run::default();
    for part in parts { run.append(part?); }
    Ok(run)
}

#[cfg(target_family = "wasm")]
fn run_threads(_: &dyn Fn() -> Result<PreparedRace, String>, _: &[i64], _: usize,
               _: &[(usize, i64)], _: bool) -> Result<Run, String> {
    unreachable!("parse_threads rejects threads on WebAssembly")
}

fn observe(reply: &Value, watch: &[(usize, i64)]) -> Vec<Hit> {
    let mut hits = vec![Hit::default(); watch.len()];
    for event in reply.get("skillEvents").and_then(Value::as_array).into_iter().flatten() {
        let (Some(horse), Some(skill)) = (event.get("horseIndex").and_then(Value::as_f64),
                                          event.get("skillId").and_then(Value::as_f64)) else { continue };
        let t = event.get("t").and_then(Value::as_f64).unwrap_or(f64::NAN);
        for (hit, &(want_horse, want_skill)) in hits.iter_mut().zip(watch) {
            if horse != want_horse as f64 || skill != want_skill as f64 { continue; }
            if hit.count == 0 || t < hit.t {
                (hit.t, hit.pos) = (t, event.get("pos").and_then(Value::as_f64));
            }
            hit.count += 1;
        }
    }
    hits
}

fn wilson(successes: usize, samples: usize) -> (f64, f64) {
    let (k, n) = (successes as f64, samples as f64);
    let p = k / n;
    let z2 = Z95 * Z95;
    let denominator = 1.0 + z2 / n;
    let center = (p + z2 / (2.0 * n)) / denominator;
    let half = Z95 * (p * (1.0 - p) / n + z2 / (4.0 * n * n)).sqrt() / denominator;
    // The bounds are exact at the extremes; avoid rounding just inside them.
    (if successes == 0 { 0.0 } else { (center - half).max(0.0) },
     if successes == samples { 1.0 } else { (center + half).min(1.0) })
}

fn interval(bounds: (f64, f64), scale: f64) -> Value {
    json::arr(vec![json::num(bounds.0 * scale), json::num(bounds.1 * scale)])
}

fn summary(values: impl Iterator<Item = f64> + Clone) -> Value {
    let count = values.clone().count();
    if count == 0 { return Value::Null; }
    let mean = values.clone().sum::<f64>() / count as f64;
    let min = values.clone().fold(f64::INFINITY, f64::min);
    let max = values.fold(f64::NEG_INFINITY, f64::max);
    json::obj(vec![("mean", json::num(mean)), ("min", json::num(min)), ("max", json::num(max))])
}

fn report(probe: &Probe, hits: &[Hit], wisdom_chance: Option<f64>) -> Value {
    let samples = hits.len();
    let fired: Vec<&Hit> = hits.iter().filter(|hit| hit.count > 0).collect();
    let bounds = wilson(fired.len(), samples);
    let rate = fired.len() as f64 / samples as f64;
    // Observed and added skills draw their own lottery in the race; only
    // observe-only probes separate the condition from the lottery.
    let observed = !matches!(probe.mode, Mode::Probe { .. });
    let scale = wisdom_chance.unwrap_or(1.0);
    let text = |value: &Option<String>| value.as_ref().map_or(Value::Null, |text| Value::String(text.clone()));
    json::obj(vec![
        ("label", Value::String(probe.label.clone())),
        ("horseIndex", json::num(probe.horse as f64)),
        ("skillId", text(&probe.skill_id)),
        ("condition", text(&probe.condition)),
        ("precondition", text(&probe.precondition)),
        ("mode", Value::String(match probe.mode {
            Mode::Observed { .. } => "observed", Mode::Probe { .. } => "probe", Mode::Added { .. } => "added",
        }.into())),
        ("samples", json::num(samples as f64)),
        ("activatedSeeds", json::num(fired.len() as f64)),
        ("activations", json::num(hits.iter().map(|hit| hit.count as f64).sum())),
        // Probes measure the condition alone; the lottery is applied below.
        ("conditionRate", if observed { Value::Null } else { json::num(rate) }),
        ("conditionInterval", if observed { Value::Null } else { interval(bounds, 1.0) }),
        // An observed or added skill's own lottery is already part of its rate.
        ("wisdomCheck", if observed { Value::Null } else { Value::Bool(wisdom_chance.is_some()) }),
        ("wisdomChance", wisdom_chance.map_or(Value::Null, json::num)),
        ("procRate", json::num(rate * scale)),
        ("procInterval", interval(bounds, scale)),
        ("firstActivationTime", summary(fired.iter().map(|hit| hit.t))),
        ("firstActivationPosition", summary(fired.iter().filter_map(|hit| hit.pos))),
    ])
}

#[cfg(test)]
mod tests {
    use super::*;

    fn request() -> String {
        let runner = r#"{"speed":1200,"stamina":900,"power":1000,"guts":600,"wisdom":900,"strategy":"Senkou",
            "distanceAptitude":"A","surfaceAptitude":"A","strategyAptitude":"A","mood":0,"skills":[]}"#;
        format!(r#"{{"seed":1,"courseId":10504,"groundCondition":"Good","weather":"Sunny","season":"Spring",
            "horses":[{runner},{runner},{runner}]}}"#)
    }

    fn probe(report: &Value, i: usize) -> &Value { &report.get_array("probes").unwrap()[i] }

    #[test]
    fn wilson_interval_brackets_the_rate() {
        let (lo, hi) = wilson(50, 100);
        assert!((lo - 0.4038).abs() < 1e-3 && (hi - 0.5962).abs() < 1e-3);
        assert_eq!(wilson(0, 10).0, 0.0);
        assert_eq!(wilson(10, 10).1, 1.0);
    }

    #[test]
    fn wisdom_chance_matches_the_lottery_formula() {
        assert!((wisdom_chance(900.0, 0, 0, false) - 0.9).abs() < 1e-12);
        assert!((wisdom_chance(900.0, 0, 0, true) - 0.9).abs() < 1e-6);
        assert_eq!(wisdom_chance(50.0, 0, 0, false), 0.2);
    }

    #[test]
    fn certain_and_impossible_conditions() {
        let query = r#"{"samples":4,"probes":[
            {"horseIndex":0,"condition":"phase>=0","wisdomCheck":false,"label":"always"},
            {"horseIndex":1,"condition":"phase==1&phase==2","wisdomCheck":false},
            {"horseIndex":2,"condition":"phase>=0"}]}"#;
        let report = json::parse(&estimate_procs(&request(), query).unwrap()).unwrap();
        assert_eq!(report.get_f64("samples").unwrap(), 4.0);
        let always = probe(&report, 0);
        assert_eq!(always.get_str("label").unwrap(), "always");
        assert_eq!(always.get_str("mode").unwrap(), "probe");
        assert_eq!(always.get_f64("procRate").unwrap(), 1.0);
        assert!(always.get("firstActivationPosition").unwrap().get_f64("min").is_ok());
        assert_eq!(probe(&report, 1).get_f64("procRate").unwrap(), 0.0);
        assert!(probe(&report, 1).get("firstActivationTime").unwrap().is_null());
        // The default wisdom check scales the certain condition by the lottery.
        let checked = probe(&report, 2);
        assert_eq!(checked.get_f64("conditionRate").unwrap(), 1.0);
        let chance = checked.get_f64("wisdomChance").unwrap();
        assert!((checked.get_f64("procRate").unwrap() - chance).abs() < 1e-12);
    }

    #[test]
    fn probes_leave_the_race_unchanged() {
        let mut race = PreparedRace::new(&request()).unwrap();
        let before = race.run_value(7, false).unwrap();
        let value = json::parse(&request()).unwrap();
        let raw = bundled_skills().unwrap();
        let text = probe_request(&value, raw, 0, "1990000000",
            Some(&probe_definition("phase>=1&order_rate<=50", None, ONCE_PER_RACE)), 1).unwrap();
        let after = PreparedRace::new(&text).unwrap().run_value(7, false).unwrap();
        assert!(before.get("results").unwrap().bitwise_eq(after.get("results").unwrap()));
        let probe_events = after.get_array("skillEvents").unwrap().iter()
            .filter(|event| event.get_f64("skillId").ok() == Some(1990000000.0)).count();
        let other_events = |reply: &Value| reply.get_array("skillEvents").unwrap().iter()
            .filter(|event| event.get_f64("skillId").ok() != Some(1990000000.0)).count();
        assert!(probe_events <= 1);
        assert_eq!(other_events(&before), other_events(&after));
    }

    #[test]
    fn skills_that_count_activations_do_not_see_probes() {
        // Real skills that fire once their runner has activated any skill.
        let counter = |condition: &str| json::parse(&format!(r#"{{"rarity":1,"wisdomCheck":0,"alternatives":[{{
            "condition":"{condition}","precondition":"","baseDuration":30000,"cooldown":5000000,
            "effects":[{{"type":27,"target":1,"modifier":1500}}]}}]}}"#)).unwrap();
        let mut value = json::parse(&request()).unwrap();
        let mut table = bundled_skills().unwrap().as_object().unwrap().clone();
        table.insert("1990000500".into(), counter("activate_count_all>=1"));
        table.insert("1990000501".into(), counter("is_activate_any_skill==1"));
        let raw = Value::Object(table);
        if let Value::Object(map) = &mut value {
            map.insert("skillData".into(), raw.clone());
            if let Some(Value::Array(horses)) = map.get_mut("horses") {
                if let Value::Object(runner) = &mut horses[0] {
                    runner.insert("skills".into(), json::arr(vec![
                        Value::String("1990000500".into()), Value::String("1990000501".into())]));
                }
            }
        }
        let counted = |definition: &Value| {
            let text = probe_request(&value, &raw, 0, "1990000000", Some(definition), 1).unwrap();
            let reply = PreparedRace::new(&text).unwrap().run_value(5, false).unwrap();
            assert!(reply.get_array("skillEvents").unwrap().iter()
                .any(|event| event.get_f64("skillId").ok() == Some(1990000000.0)), "the probe fires");
            reply.get_array("skillEvents").unwrap().iter()
                .filter(|event| matches!(event.get_f64("skillId").ok(), Some(id) if id == 1990000500.0 || id == 1990000501.0))
                .count()
        };
        let probe = probe_definition("phase>=0", None, ONCE_PER_RACE);
        assert_eq!(counted(&probe), 0);
        // The same probe without observeOnly would trigger both counters.
        let mut visible = probe.clone();
        if let Value::Object(fields) = &mut visible { fields.insert("observeOnly".into(), Value::Bool(false)); }
        assert_eq!(counted(&visible), 2);
    }

    #[test]
    fn owned_skills_are_observed_and_others_probed() {
        let mut value = json::parse(&request()).unwrap();
        let skill = bundled_skills().unwrap().as_object().unwrap().keys()
            .find(|id| id.len() == 6 && id.starts_with('2')).unwrap().clone();
        if let Value::Object(map) = &mut value {
            if let Some(Value::Array(horses)) = map.get_mut("horses") {
                if let Value::Object(runner) = &mut horses[0] {
                    runner.insert("skills".into(), json::arr(vec![Value::String(skill.clone())]));
                }
            }
        }
        let mut text = String::new();
        json::to_string_into(&value, &mut text);
        let query = format!(r#"{{"seeds":[1,2,3],"threads":2,"probes":[
            {{"horseIndex":0,"skillId":"{skill}"}},{{"horseIndex":1,"skillId":{skill}}}]}}"#);
        let report = json::parse(&estimate_procs(&text, &query).unwrap()).unwrap();
        assert_eq!(probe(&report, 0).get_str("mode").unwrap(), "observed");
        assert!(probe(&report, 0).get("conditionRate").unwrap().is_null());
        assert_eq!(probe(&report, 1).get_str("mode").unwrap(), "probe");
        assert_eq!(probe(&report, 1).get_f64("samples").unwrap(), 3.0);
    }

    #[test]
    fn effects_make_the_probe_a_real_skill() {
        // A large target-speed boost early in the race: it must fire every
        // race (no lottery) and change runner 0's finish.
        let query = r#"{"seeds":[1,2,3],"probes":[
            {"horseIndex":0,"condition":"phase==0","wisdomCheck":false,"duration":30,
             "effects":[{"type":27,"modifier":5000}],"label":"boost"},
            {"horseIndex":0,"condition":"phase==0","wisdomCheck":false}]}"#;
        let report = json::parse(&estimate_procs(&request(), query).unwrap()).unwrap();
        let boost = probe(&report, 0);
        assert_eq!(boost.get_str("mode").unwrap(), "added");
        assert_eq!(boost.get_f64("procRate").unwrap(), 1.0);
        assert!(boost.get("conditionRate").unwrap().is_null() && boost.get("wisdomCheck").unwrap().is_null());
        assert_eq!(probe(&report, 1).get_str("mode").unwrap(), "probe");

        let value = json::parse(&request()).unwrap();
        let effect = parse_effect(&json::parse(r#"{"type":27,"modifier":5000}"#).unwrap()).unwrap();
        let text = probe_request(&value, bundled_skills().unwrap(), 0, "1990000000",
            Some(&skill_definition("phase==0", None, vec![effect], 30.0, ONCE_PER_RACE, false)), 1).unwrap();
        let finish = |reply: &Value| reply.get_array("results").unwrap()[0].get("finishTimeRaw").cloned();
        let before = PreparedRace::new(&request()).unwrap().run_value(1, false).unwrap();
        let after = PreparedRace::new(&text).unwrap().run_value(1, false).unwrap();
        assert!(!finish(&before).unwrap().bitwise_eq(&finish(&after).unwrap()), "the effect changes the race");
    }

    #[test]
    fn added_table_skills_and_cooldowns() {
        let skill = bundled_skills().unwrap().as_object().unwrap().iter()
            .find(|(id, raw)| id.len() == 6 && id.starts_with('2') && raw.get_f64("wisdomCheck").ok() == Some(1.0))
            .map(|(id, _)| id.clone()).unwrap();
        let query = format!(r#"{{"samples":4,"probes":[
            {{"horseIndex":0,"skillId":"{skill}","effects":true,"level":3}},
            {{"horseIndex":1,"condition":"phase>=0","wisdomCheck":false,"cooldown":5}}]}}"#);
        let report = json::parse(&estimate_procs(&request(), &query).unwrap()).unwrap();
        let added = probe(&report, 0);
        assert_eq!(added.get_str("mode").unwrap(), "added");
        assert_eq!(added.get_str("skillId").unwrap(), skill);
        // A 5 s base cooldown (scaled by course km) on an always-true condition fires repeatedly.
        let repeating = probe(&report, 1);
        assert!(repeating.get_f64("activations").unwrap() >= 4.0 * 5.0);
    }

    #[test]
    fn target_speed_scales_with_learned_skills() {
        // 0.35 base; +1% of base per learned skill (itself included), capped at 20 skills.
        PreparedRace::new(&request()).unwrap(); // course tables
        let skill = |condition: &str, usage: i32| json::parse(&format!(r#"{{"rarity":1,"wisdomCheck":0,"alternatives":[{{
            "condition":"{condition}","precondition":"","baseDuration":18000,"cooldown":5000000,
            "effects":[{{"type":27,"target":1,"modifier":3500,"valueUsage":{usage}}}]}}]}}"#)).unwrap();
        let mut table = bundled_skills().unwrap().as_object().unwrap().clone();
        table.insert("1990000600".into(), skill("phase>=0", 2));
        table.insert("1990000601".into(), skill("phase>=0", 1));
        for k in 0..30 { table.insert(format!("19900007{k:02}"), skill("phase==1&phase==2", 1)); }
        let mut probe = probe_definition("phase>=0", None, ONCE_PER_RACE);
        if let Value::Object(fields) = &mut probe { fields.insert("observeOnly".into(), Value::Bool(true)); }
        table.insert("1990000000".into(), probe);
        let table = std::rc::Rc::new(load_skill_value(&Value::Object(table)).unwrap());
        let conditions: &'static _ = Box::leak(Box::new(activation_conditions::build_conditions()));
        let spec = parse_race_spec(&json::parse(&request()).unwrap()).unwrap();
        let modifier = |others: usize, id: &str| race_solver_builder::with_skills(table.clone(), || {
            let mut builder = new_builder(conditions, 1, 0, &spec, &spec.horses[0], false, &mut None).unwrap();
            builder.add_skill(id, 1);
            builder.add_skill("1990000000", 1); // a probe is not a learned skill
            for k in 0..others { builder.add_skill(&format!("19900007{k:02}"), 1); }
            let solvers = builder.build().unwrap();
            solvers[0].pending_skills.iter().find(|skill| skill.skill_id == id).unwrap().effects[0].modifier
        });
        for (others, expected) in [(0, 0.3535), (4, 0.3675), (19, 0.42), (30, 0.42)] {
            assert!((modifier(others, "1990000600") - expected).abs() < 1e-9, "{others} others");
        }
        assert!((modifier(19, "1990000601") - 0.35).abs() < 1e-9, "usage 1 does not scale");
    }

    #[test]
    fn race_statistics_summarize_every_runner() {
        let report = json::parse(&estimate_procs(&request(), r#"{"samples":6}"#).unwrap()).unwrap();
        assert_eq!(report.get_array("probes").unwrap().len(), 0);
        let results = report.get_array("results").unwrap();
        assert_eq!(results.len(), 3);
        let mut wins = 0.0;
        for (i, runner) in results.iter().enumerate() {
            assert_eq!(runner.get_f64("horseIndex").unwrap(), i as f64);
            assert_eq!(runner.get_f64("races").unwrap(), 6.0);
            let places = runner.get_array("placeRates").unwrap();
            assert_eq!(places.len(), 3);
            assert!((places.iter().map(|p| p.as_f64().unwrap()).sum::<f64>() - 1.0).abs() < 1e-12);
            wins += runner.get_f64("winRate").unwrap();
            let time = runner.get("stats").unwrap().get("finishTimeRaw").unwrap();
            assert_eq!(time.get_f64("count").unwrap(), 6.0);
            assert!(time.get_f64("min").unwrap() <= time.get_f64("mean").unwrap());
            assert!(time.get_f64("mean").unwrap() <= time.get_f64("max").unwrap());
            assert!(time.get_f64("std").unwrap() >= 0.0);
            let place = runner.get_f64("meanPlace").unwrap();
            assert!((1.0..=3.0).contains(&place));
            // Booleans (e.g. hpEmptyOnRace) appear when the runtime reports them.
            assert!(runner.get("rates").unwrap().as_object().is_some());
        }
        assert!((wins - 1.0).abs() < 1e-12, "one winner per race");
    }

    #[test]
    fn statistics_match_a_plain_loop_and_are_stable_across_threads() {
        let seeds: Vec<i64> = (1..=5).collect();
        let mut race = PreparedRace::new(&request()).unwrap();
        let times: Vec<f64> = seeds.iter().map(|&seed| race.run_value(seed, false).unwrap()
            .get_array("results").unwrap()[1].get_f64("finishTimeRaw").unwrap()).collect();
        let mean = times.iter().sum::<f64>() / times.len() as f64;
        let std = (times.iter().map(|t| (t - mean) * (t - mean)).sum::<f64>() / times.len() as f64).sqrt();
        let summary = |threads: usize| {
            let report = json::parse(&estimate_procs(&request(),
                &format!(r#"{{"seeds":[1,2,3,4,5],"threads":{threads}}}"#)).unwrap()).unwrap();
            report.get_array("results").unwrap()[1].get("stats").unwrap().get("finishTimeRaw").unwrap().clone()
        };
        let one = summary(1);
        assert!((one.get_f64("mean").unwrap() - mean).abs() < 1e-9);
        assert!((one.get_f64("std").unwrap() - std).abs() < 1e-9);
        assert_eq!(one.get_f64("min").unwrap(), times.iter().copied().fold(f64::INFINITY, f64::min));
        let three = summary(3);
        assert!(three.bitwise_eq(&summary(3)), "the same thread count gives the same bits");
        assert!((three.get_f64("mean").unwrap() - mean).abs() < 1e-9);
    }

    #[test]
    fn added_probes_report_their_own_race() {
        let query = r#"{"samples":4,"probes":[
            {"horseIndex":0,"condition":"phase==0","wisdomCheck":false,"duration":30,"effects":[{"type":27,"modifier":5000}]},
            {"horseIndex":0,"condition":"phase==0","wisdomCheck":false}]}"#;
        let report = json::parse(&estimate_procs(&request(), query).unwrap()).unwrap();
        let added = probe(&report, 0).get_array("results").unwrap();
        assert_eq!(added.len(), 3);
        let mean = |results: &[Value]| results[0].get("stats").unwrap().get("finishTimeRaw").unwrap().get_f64("mean").unwrap();
        assert!(mean(added) != mean(report.get_array("results").unwrap()), "the boost changes runner 0's race");
        assert!(probe(&report, 1).get("results").is_none(), "observe-only probes leave the race unchanged");
    }

    #[test]
    fn invalid_queries_are_rejected() {
        for (query, message) in [
            (r#"{"probes":{}}"#, "probes must be an array"),
            (r#"{"probes":[{"horseIndex":3,"condition":"phase==1"}]}"#, "horseIndex"),
            (r#"{"probes":[{"horseIndex":0}]}"#, "exactly one"),
            (r#"{"probes":[{"horseIndex":0,"condition":"phase==1","skillId":1}]}"#, "exactly one"),
            (r#"{"probes":[{"horseIndex":0,"condition":"phase==1","extra":1}]}"#, "unknown field"),
            (r#"{"probes":[{"horseIndex":0,"skillId":"1"}]}"#, "not in the race's skill table"),
            (r#"{"probes":[{"horseIndex":0,"condition":"no_such_condition==1"}]}"#, "cannot build"),
            (r#"{"samples":0,"probes":[{"horseIndex":0,"condition":"phase==1"}]}"#, "samples"),
            (r#"{"seeds":[1],"samples":2,"probes":[{"horseIndex":0,"condition":"phase==1"}]}"#, "either"),
            (r#"{"probes":[{"horseIndex":0,"condition":"phase==1","effects":[]}]}"#, "non-empty array"),
            (r#"{"probes":[{"horseIndex":0,"condition":"phase==1","effects":[{"type":99,"modifier":1}]}]}"#, "unsupported effect type"),
            (r#"{"probes":[{"horseIndex":0,"condition":"phase==1","effects":[{"type":27}]}]}"#, "modifier"),
            (r#"{"probes":[{"horseIndex":0,"condition":"phase==1","effects":[{"type":27,"modifier":1,"x":1}]}]}"#, "unknown field"),
            (r#"{"probes":[{"horseIndex":0,"condition":"phase==1","duration":3}]}"#, "only with effects"),
            (r#"{"probes":[{"horseIndex":0,"condition":"phase==1","cooldown":0}]}"#, "positive"),
            (r#"{"probes":[{"horseIndex":0,"condition":"phase==1","level":2}]}"#, "skill probe"),
            (r#"{"probes":[{"horseIndex":0,"skillId":"200331","level":2}]}"#, "effects: true"),
            (r#"{"probes":[{"horseIndex":0,"skillId":"200331","effects":true,"wisdomCheck":false}]}"#, "cannot be overridden"),
            (r#"{"probes":[{"horseIndex":0,"skillId":"200331","cooldown":3}]}"#, "condition probe"),
        ] {
            let error = estimate_procs(&request(), query).unwrap_err();
            assert!(error.contains(message), "{query}: {error}");
        }
    }
}
