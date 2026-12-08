"""Race statistics over many seeds, plus how often skills, or hand-written
activation conditions, proc.

Every report summarizes each runner's race results (win and place rates, and
mean/std/min/max of every numeric result field such as finish time). Probes
add proc chances on top.

A probe names a runner (its index in the race's horses) and either a skill or a
condition expression in the skill table's syntax, e.g. ``'phase==1&corner!=0'``.
A skill the runner already has is counted in the unchanged race. Anything else
is simulated as an observe-only probe that fires when its conditions hold but
has no effect on the race. Give a probe effects (a skill's own, or SkillEffects
with a condition) to add it as a real skill instead. See docs/PROC-ESTIMATES.md.
"""
import copy
import json
import math
from dataclasses import dataclass
from enum import IntEnum
from typing import Dict, Iterable, Iterator, Optional, Sequence, Tuple, Union

from . import _native
from .builder import _display_name
from .enums import Skill, Uma
from .models import RaceRequest

__all__ = ['ProcProbe', 'ProcEstimate', 'ProcReport', 'ActivationStats', 'EffectType', 'SkillEffect',
           'ValueUsage', 'FieldStats', 'RunnerStats', 'estimate_procs']


class EffectType(IntEnum):
    """Skill effect types the engine supports (the skill table's `type`)."""
    SPEED = 1
    STAMINA = 2
    POWER = 3
    GUTS = 4
    WISDOM = 5
    VISION = 8
    RECOVERY = 9
    START_DELAY_MULTIPLIER = 10
    PREFER_OUTSIDE_LANE = 11
    PREFER_INSIDE_LANE = 12
    EXTEND_RUSHING = 13
    SET_START_DELAY = 14
    CURRENT_SPEED = 21
    CURRENT_SPEED_WITH_NATURAL_DECELERATION = 22
    TARGET_SPEED = 27
    LANE_MOVE_SPEED = 28
    RUSHING_CHANCE = 29
    ACCELERATION = 31
    ALL_STATS = 32
    SET_TARGET_LANE = 35
    ACTIVATE_RANDOM_SKILL = 36
    ACTIVATE_RANDOM_GOLD = 37
    DEBUFF_IMMUNITY = 38
    EXTEND_EVOLVED_DURATION = 42


class ValueUsage(IntEnum):
    """How an effect's value scales (the skill table's `valueUsage`)."""
    DIRECT = 1
    #: +1% of the base value per skill the runner has learned (itself
    #: included), up to 20 skills: 0.35 becomes 0.42 at 20 skills.
    LEARNED_SKILLS = 2
    TEAM_SPEED = 3
    TEAM_STAMINA = 4
    TEAM_POWER = 5
    TEAM_GUTS = 6
    TEAM_WISDOM = 7
    RANDOM_1 = 8
    RANDOM_2 = 9
    CAREER_WINS = 10
    LATE_CORNER_OVERTAKES = 11
    FANS = 12
    HIGHEST_RAW_STAT = 13
    GREEN_SKILLS = 14


@dataclass(frozen=True)
class SkillEffect:
    """One effect, in natural units: m/s for speeds, m/s² for acceleration,
    points for stats, a fraction of max HP for recovery (0.055 is 5.5%).
    `target` is the skill table's target code; 1 (the runner itself) by default.
    `usage` scales the value, e.g. ValueUsage.LEARNED_SKILLS.
    """
    type: EffectType
    value: float
    target: int = 1
    usage: ValueUsage = ValueUsage.DIRECT

    def __post_init__(self):
        object.__setattr__(self, 'type', EffectType(self.type))
        object.__setattr__(self, 'usage', ValueUsage(self.usage))
        if isinstance(self.value, bool) or not isinstance(self.value, (int, float)) or not math.isfinite(self.value):
            raise ValueError('value must be a finite number')
        if type(self.target) is not int:
            raise TypeError('target must be an integer target code')

    def to_dict(self) -> dict:
        # The skill table stores every value multiplied by 10000.
        result = {'type': int(self.type), 'modifier': round(self.value * 10000), 'target': self.target}
        if self.usage != ValueUsage.DIRECT:
            result['valueUsage'] = int(self.usage)
        return result


@dataclass(frozen=True)
class ProcProbe:
    """One thing to estimate. Use ProcProbe.skill() or ProcProbe.condition()."""
    horse: int
    skill_id: Optional[str] = None
    expression: Optional[str] = None  # a condition probe's condition
    precondition: Optional[str] = None
    wisdom_check: Optional[bool] = None
    label: Optional[str] = None
    add_effects: bool = False  # skill probes: add the skill with its own effects
    level: Optional[int] = None  # with add_effects
    effects: Tuple[SkillEffect, ...] = ()  # condition probes: add a skill with these effects
    duration: Optional[float] = None  # base seconds, with effects
    cooldown: Optional[float] = None  # base seconds, condition probes

    def __post_init__(self):
        if type(self.horse) is not int or self.horse < 0:
            raise ValueError('horse must be a nonnegative runner index')
        if (self.skill_id is None) == (self.expression is None):
            raise ValueError('Give exactly one of a skill and a condition')
        if self.precondition is not None and self.expression is None:
            raise ValueError('precondition applies only to a condition probe')
        object.__setattr__(self, 'effects', tuple(self.effects))
        if not all(isinstance(e, SkillEffect) for e in self.effects):
            raise TypeError('effects must be SkillEffect values')
        if self.skill_id is not None and (self.effects or self.duration is not None or self.cooldown is not None):
            raise ValueError('effects, duration and cooldown apply to condition probes; '
                             'use add_effects=True to add a skill with its own effects')
        if self.expression is not None and (self.add_effects or self.level is not None):
            raise ValueError('add_effects and level apply to skill probes')
        if self.level is not None and not (self.add_effects and type(self.level) is int and 1 <= self.level <= 10):
            raise ValueError('level must be an integer from 1 to 10, given with add_effects=True')
        if self.duration is not None and not self.effects:
            raise ValueError('duration applies only with effects')
        for name, positive in (('duration', False), ('cooldown', True)):
            value = getattr(self, name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                      or not math.isfinite(value) or value < 0 or positive and value == 0):
                raise ValueError(f'{name} must be a {"positive" if positive else "nonnegative"} number of seconds')

    @classmethod
    def skill(cls, horse: int, skill: Union[Skill, int, str], *, effects: bool = False,
              level: Optional[int] = None, wisdom_check: Optional[bool] = None,
              label: Optional[str] = None) -> 'ProcProbe':
        """A skill's proc chance for runner `horse`.

        If the runner has the skill, its activations in the race are counted,
        including its own wisdom lottery. Otherwise the skill's conditions are
        probed as if the runner had it; `wisdom_check` overrides whether its
        lottery applies (by default, as the skill table says). With
        `effects=True` the skill is instead added to the runner for real, at
        `level`, so it changes the race and draws its own lottery.
        """
        if type(effects) is not bool:
            raise TypeError('effects must be a boolean for a skill probe')
        if isinstance(skill, bool) or not isinstance(skill, (Skill, int, str)):
            raise TypeError('skill must be a Skill member, an integer ID, or a decimal string')
        skill_id = str(int(skill)) if isinstance(skill, int) else skill
        if not skill_id.isdecimal():
            raise ValueError(f'Skill ID must be decimal: {skill_id!r}')
        if label is None:
            label = _skill_label(skill_id)
        return cls(horse, skill_id=skill_id, wisdom_check=wisdom_check, label=label, add_effects=effects,
                   level=level)

    @classmethod
    def condition(cls, horse: int, condition: str, *, precondition: Optional[str] = None,
                  effects: Iterable[SkillEffect] = (), duration: Optional[float] = None,
                  cooldown: Optional[float] = None, wisdom_check: bool = True,
                  label: Optional[str] = None) -> 'ProcProbe':
        """How often `condition` (skill-table syntax; ``&`` is AND, ``@`` is OR)
        holds at some point in the race for runner `horse`.

        Like most skills, the probe fires at most once per race unless given a
        `cooldown`. With `wisdom_check` (the default) the reported proc rate also
        applies the runner's wisdom lottery; the condition-only rate is reported
        as well. With `effects`, the runner gets a real skill with those effects
        lasting `duration`, which changes the race and draws its lottery in it.
        Like the skill table's, `duration` and `cooldown` are base seconds,
        scaled by the course's length in kilometres.
        """
        if not isinstance(condition, str) or not condition.strip():
            raise ValueError('condition must be a non-empty string')
        if precondition is not None and not isinstance(precondition, str):
            raise TypeError('precondition must be a string')
        if type(wisdom_check) is not bool:
            raise TypeError('wisdom_check must be a boolean')
        return cls(horse, expression=condition, precondition=precondition or None,
                   wisdom_check=wisdom_check, label=label, effects=tuple(effects), duration=duration,
                   cooldown=cooldown)

    def to_dict(self) -> dict:
        result = {'horseIndex': self.horse}
        for key, value in (('skillId', self.skill_id), ('condition', self.expression),
                           ('precondition', self.precondition), ('wisdomCheck', self.wisdom_check),
                           ('label', self.label), ('level', self.level), ('duration', self.duration),
                           ('cooldown', self.cooldown)):
            if value is not None:
                result[key] = value
        if self.add_effects:
            result['effects'] = True
        elif self.effects:
            result['effects'] = [effect.to_dict() for effect in self.effects]
        return result


@dataclass(frozen=True)
class ActivationStats:
    mean: float
    min: float
    max: float

    @classmethod
    def _from(cls, value) -> Optional['ActivationStats']:
        return None if value is None else cls(value['mean'], value['min'], value['max'])


@dataclass(frozen=True)
class FieldStats:
    """One numeric result field over the races that reported it."""
    count: int
    mean: float
    std: float  # population standard deviation
    min: float
    max: float


@dataclass(frozen=True)
class RunnerStats:
    """One runner's race results summarized over every simulated race."""
    horse: int
    races: int
    win_rate: float
    place_rates: Tuple[float, ...]  # index 0 is first place
    mean_place: Optional[float]  # 1 is first
    stats: Dict[str, FieldStats]  # every numeric field of the race reply's results
    rates: Dict[str, float]  # every boolean field: the share of races it was true

    def __getitem__(self, field: str) -> FieldStats:
        return self.stats[field]

    @classmethod
    def _from(cls, value: dict) -> 'RunnerStats':
        return cls(int(value['horseIndex']), int(value['races']), value['winRate'], tuple(value['placeRates']),
                   value['meanPlace'], {k: FieldStats(int(v['count']), v['mean'], v['std'], v['min'], v['max'])
                                        for k, v in value['stats'].items()}, dict(value['rates']))


def _runner_stats(values) -> Optional[Tuple[RunnerStats, ...]]:
    return None if values is None else tuple(RunnerStats._from(v) for v in values)


@dataclass(frozen=True)
class ProcEstimate:
    label: str
    horse: int
    skill_id: Optional[str]
    condition: Optional[str]
    precondition: Optional[str]
    mode: str  # 'observed' (the runner's own skill), 'probe' (observe-only) or 'added' (with effects)
    samples: int
    activated_seeds: int
    activations: int
    condition_rate: Optional[float]  # probes only: before the wisdom lottery
    condition_interval: Optional[Tuple[float, float]]
    wisdom_check: Optional[bool]  # None for observed and added skills: their lottery is in the rate
    wisdom_chance: Optional[float]
    proc_rate: float
    proc_interval: Tuple[float, float]  # 95% Wilson interval
    first_activation_time: Optional[ActivationStats]  # seconds after the start
    first_activation_position: Optional[ActivationStats]  # metres; probes only
    results: Optional[Tuple[RunnerStats, ...]] = None  # added skills: the race with the skill

    @property
    def skill(self) -> Optional[Skill]:
        try:
            return None if self.skill_id is None else Skill(int(self.skill_id))
        except ValueError:
            return None

    @classmethod
    def _from(cls, value: dict) -> 'ProcEstimate':
        pair = lambda v: None if v is None else (v[0], v[1])
        return cls(value['label'], int(value['horseIndex']), value['skillId'], value['condition'],
                   value['precondition'], value['mode'], int(value['samples']),
                   int(value['activatedSeeds']), int(value['activations']), value['conditionRate'],
                   pair(value['conditionInterval']), value['wisdomCheck'], value['wisdomChance'],
                   value['procRate'], pair(value['procInterval']),
                   ActivationStats._from(value['firstActivationTime']),
                   ActivationStats._from(value['firstActivationPosition']), _runner_stats(value.get('results')))


@dataclass(frozen=True)
class ProcReport:
    samples: int
    probes: Tuple[ProcEstimate, ...]
    runner_names: Tuple[str, ...] = ()
    raw: Optional[dict] = None
    results: Tuple[RunnerStats, ...] = ()  # every runner, in the unchanged race

    def __iter__(self) -> Iterator[ProcEstimate]:
        return iter(self.probes)

    def __len__(self) -> int:
        return len(self.probes)

    def __getitem__(self, index: int) -> ProcEstimate:
        return self.probes[index]

    def _name(self, horse: int) -> str:
        return f'{horse}. ' + (self.runner_names[horse] if horse < len(self.runner_names) else 'Runner')

    def __str__(self) -> str:
        lines = [f'Race results ({self.samples} races)']
        lines += _table([('Runner', 'Win', 'Top 3', 'Mean place', 'Finish time')] + [
            (self._name(r.horse), _percent(r.win_rate), _percent(sum(r.place_rates[:3])),
             '' if r.mean_place is None else f'{r.mean_place:.2f}', _time(r.stats.get('finishTimeRaw')))
            for r in self.results])
        if not self.probes:
            return '\n'.join(lines)
        rows = [('Runner', 'Probe', 'Proc', '95% CI', 'Condition', 'Wit', 'First proc')]
        added = []
        for p in self.probes:
            when = ''
            if p.first_activation_time is not None:
                when = f'{p.first_activation_time.mean:.1f}s'
                if p.first_activation_position is not None:
                    when += f' / {p.first_activation_position.mean:.0f}m'
            rows.append((self._name(p.horse), p.label, _percent(p.proc_rate),
                         f'{_percent(p.proc_interval[0])}-{_percent(p.proc_interval[1])}',
                         p.mode if p.condition_rate is None else _percent(p.condition_rate),
                         '' if p.wisdom_chance is None else _percent(p.wisdom_chance), when))
            if p.results is not None and p.horse < len(p.results) and p.horse < len(self.results):
                base, mine = self.results[p.horse], p.results[p.horse]
                added.append((self._name(p.horse), p.label, f'{_percent(base.win_rate)} -> {_percent(mine.win_rate)}',
                              f'{_time(base.stats.get("finishTimeRaw"))} -> {_time(mine.stats.get("finishTimeRaw"))}'))
        lines += ['', 'Proc chances'] + _table(rows)
        if added:
            lines += ['', 'With added skills'] + _table([('Runner', 'Skill', 'Win', 'Finish time')] + added)
        return '\n'.join(lines)


def estimate_procs(race, probes: Iterable[ProcProbe] = (), *, samples: int = 1000, seed_start: int = 1,
                   seeds: Optional[Sequence[int]] = None, threads: int = 1) -> ProcReport:
    """Simulate the race over many seeds; report every runner's result
    statistics and each probe's proc chance. Probes are optional.

    `race` is a RaceRequest, a RaceBuilder (its seed is not needed), a request
    dict, or request JSON. Seeds run from `seed_start` for `samples` races
    unless `seeds` lists them. `threads=0` uses every core.
    """
    request = _request_dict(race)
    probes = list(probes)
    if not all(isinstance(p, ProcProbe) for p in probes):
        raise TypeError('probes must be ProcProbe values')
    query = {'probes': [p.to_dict() for p in probes], 'threads': threads}
    if seeds is not None:
        query['seeds'] = [int(s) for s in seeds]
    else:
        query.update(samples=samples, seedStart=seed_start)
    raw = json.loads(_native.estimate_procs(json.dumps(request, separators=(',', ':')),
                                            json.dumps(query, separators=(',', ':'))))
    return ProcReport(int(raw['samples']), tuple(ProcEstimate._from(p) for p in raw['probes']),
                      tuple(_runner_label(h) for h in request.get('horses', [])), raw,
                      _runner_stats(raw['results']))


def _request_dict(race) -> dict:
    from .race import RaceBuilder  # avoid an import cycle
    if isinstance(race, RaceBuilder):
        if race._seed is None:
            race = copy.copy(race).seed(1)  # the seed is ignored; build() just requires one
        race = race.build()
    if isinstance(race, RaceRequest):
        return race.to_dict()
    if isinstance(race, (str, bytes, bytearray)):
        race = json.loads(race)
    if not isinstance(race, dict):
        raise TypeError('race must be a RaceRequest, RaceBuilder, request dict, or request JSON')
    return race


def _skill_label(skill_id: str) -> str:
    try:
        return _display_name(Skill(int(skill_id)))
    except ValueError:
        return f'skill {skill_id}'


def _runner_label(horse) -> str:
    try:
        return Uma(horse.get('charaId')).label
    except (ValueError, AttributeError):
        return 'Runner'


def _percent(value: float) -> str:
    return f'{value * 100:.1f}%'


def _time(stats: Optional[FieldStats]) -> str:
    return '' if stats is None else f'{stats.mean:.2f}s (sd {stats.std:.2f})'


def _table(rows) -> list:
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return ['  ' + '  '.join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows]
