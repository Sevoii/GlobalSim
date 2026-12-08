"""GlobalSim prepared race and binary replay API."""
try:
    from . import _native
except ImportError as error:
    raise ImportError(
        "globalsim's Rust extension (globalsim._native) could not be loaded. "
        "In a source checkout, build it with `maturin develop --release`; "
        "otherwise install a globalsim wheel for this platform."
    ) from error
from .native_engine import NativeRace
from .capi import CGlobalSim, CHandle
from .prepared import PreparedRace
from .models import RaceRequest, Runner, RaceFrame, RunnerFrame
from .builder import Aptitude, Strategy, UmaBuilder
from .enums import Skill, Uma
from .courses import ChampionsMeeting, Track
from .race import (Course, DistanceCategory, Grade, Ground, Layout, RaceBuilder, RacePreset,
                   Season, Surface, Time, Turn, Weather)
from .replay_protocol import FIELDS, Replay, decode, read_reply, read_wire
from .procs import (ActivationStats, EffectType, ProcEstimate, ProcProbe, ProcReport, SkillEffect,
                    ValueUsage, estimate_procs)

__all__ = ["PreparedRace", "NativeRace", "CGlobalSim", "CHandle", "RaceRequest", "Runner", "RaceFrame", "RunnerFrame",
           "Replay", "FIELDS", "decode", "read_reply", "read_wire",
           "Aptitude", "Strategy", "UmaBuilder", "Skill", "Uma",
           "ChampionsMeeting", "Track", "Course", "DistanceCategory", "Grade", "Ground", "Layout",
           "RaceBuilder", "RacePreset", "Season", "Surface", "Time", "Turn", "Weather",
           "ProcProbe", "ProcEstimate", "ProcReport", "ActivationStats", "EffectType", "SkillEffect",
           "ValueUsage", "estimate_procs"]
