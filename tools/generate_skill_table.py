#!/usr/bin/env python3
"""Generate the engine skill table from a Global client master.mdb.

    python tools/generate_skill_table.py <master.mdb> [--out data/global-skill-data.json] [--check]

Reads the SQLite master database read-only (Python stdlib only) and writes one
entry per ``skill_data`` row in the field layout of ``data/v70-skill-data.json``
(the layout ``load_skill_value`` in ``src/lib.rs`` reads). A provenance file is
written beside the table (``<out stem>.provenance.json``); it records the
skill count and content hashes, never the database path.

Column -> field mapping (``N`` = alternative 1..2, ``M`` = ability 1..3)
------------------------------------------------------------------------

Skill level (``skill_data`` row):

    id                         -> object key (decimal string; keys sorted numerically)
    rarity                     -> rarity          (1 white, 2 gold, 3/4/5 unique, 6 evolved)
    activate_lot               -> wisdomCheck     (1 = wisdom activation lottery, 0 = always)
    priority                   -> priority        (0 for every current row)
    tag_id                     -> tags            ('401/403' -> [401, 403]; '' -> [])
                                                  (601..615 mark green skills for valueUsage 14)
    is_general_skill           -> isGeneralSkill  (bool)
    (no usable alternative)    -> raceInactive: true, alternatives: []
                                  (only emitted then; the engine default is false.
                                  Rows like 1000011 are event placeholders with no
                                  condition; v70 marks them the same way.)

Alternative N is emitted when condition_N is non-empty and not '0' (the master
writes an unused second branch as '' and, for 100101111, as '0'):

    condition_N                -> condition
    precondition_N             -> precondition    ('' = none)
    float_ability_time_N       -> baseDuration    (seconds x10000; negative = permanent;
                                                  engine divides by 10000 and scales by
                                                  durationUsage)
    ability_time_usage_N       -> durationUsage   (1 = course distance/1000 scaling;
                                                  other values special, see SKILLS.md)
    float_cooldown_time_N      -> cooldown        (seconds x10000)

Ability M of alternative N is emitted when ability_type_N_M != 0:

    ability_type_N_M           -> type
    target_type_N_M            -> target
    target_value_N_M           -> targetValue
    additional_activate_type_N_M -> additionalActivate
    ability_value_usage_N_M    -> valueUsage      (1 fixed; 3-7 team stat; 8/9 random;
                                                  10 career wins; 12 fans; 13 max raw
                                                  stat; 14 green-skill count; ...)
    float_ability_value_N_M    -> modifier        (raw master amount, x10000; NOT
                                                  pre-multiplied by any usage factor)
    ability_value_level_usage_N_M -> selects levelModifiers:
        1 -> skill_level_value rows for ability_type == type, ordered by level,
             float_ability_value_coef / 10000 (10 entries, index = level-1).
             Empty list when the type has no rows: the engine then falls back to
             its built-in LEVEL_MULTIPLIER_* arrays.
        any other value is rejected (none exist in the current master; extend
        this script deliberately if one appears).

Output is compact JSON (``separators=(',', ':')``), UTF-8, newline-terminated,
with a fixed key order per object, so the same master always yields the same
bytes.
"""
import argparse
import hashlib
import json
import os
import sqlite3
import sys

GENERATOR_VERSION = 1

SKILL_KEYS = ("rarity", "wisdomCheck", "priority", "tags", "alternatives", "isGeneralSkill")


def level_tables(db):
    tables = {}
    for ability_type, level, coef in db.execute(
            "SELECT ability_type, level, float_ability_value_coef FROM skill_level_value "
            "ORDER BY ability_type, level"):
        tables.setdefault(ability_type, []).append((level, coef))
    out = {}
    for ability_type, rows in tables.items():
        levels = [lv for lv, _ in rows]
        if levels != list(range(1, len(levels) + 1)):
            raise ValueError(f"skill_level_value type {ability_type}: non-contiguous levels {levels}")
        out[ability_type] = [round(coef / 10000, 6) for _, coef in rows]
    return out


def tags_of(raw):
    raw = str(raw).strip()
    return [int(t) for t in raw.split("/") if t != ""] if raw else []


def convert_row(row, levels):
    alternatives = []
    for n in (1, 2):
        condition = row[f"condition_{n}"]
        if not condition or condition == "0":
            continue
        effects = []
        for m in (1, 2, 3):
            ability_type = row[f"ability_type_{n}_{m}"]
            if not ability_type:
                continue
            level_usage = row[f"ability_value_level_usage_{n}_{m}"]
            if level_usage != 1:
                raise ValueError(f"skill {row['id']} ability {n}_{m}: unsupported "
                                 f"ability_value_level_usage {level_usage}")
            effects.append({
                "type": ability_type,
                "target": row[f"target_type_{n}_{m}"],
                "targetValue": row[f"target_value_{n}_{m}"],
                "additionalActivate": row[f"additional_activate_type_{n}_{m}"],
                "valueUsage": row[f"ability_value_usage_{n}_{m}"],
                "modifier": row[f"float_ability_value_{n}_{m}"],
                "levelModifiers": list(levels.get(ability_type, [])),
            })
        alternatives.append({
            "condition": condition,
            "precondition": row[f"precondition_{n}"] or "",
            "baseDuration": row[f"float_ability_time_{n}"],
            "durationUsage": row[f"ability_time_usage_{n}"],
            "cooldown": row[f"float_cooldown_time_{n}"],
            "effects": effects,
        })
    entry = {
        "rarity": row["rarity"],
        "wisdomCheck": row["activate_lot"],
        "priority": row["priority"],
        "tags": tags_of(row["tag_id"]),
        "alternatives": alternatives,
        "isGeneralSkill": row["is_general_skill"] == 1,
    }
    if not alternatives:
        entry["raceInactive"] = True
    return entry


def source_digest(db):
    """sha256 over the rows this script reads, independent of file layout."""
    h = hashlib.sha256()
    for table in ("skill_data", "skill_level_value"):
        cur = db.execute(f"SELECT * FROM {table} ORDER BY id")
        h.update(table.encode() + b"\0" + json.dumps([d[0] for d in cur.description]).encode())
        for r in cur:
            h.update(json.dumps(list(r), ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
    return h.hexdigest()


def build(mdb_path):
    uri = "file:" + os.path.abspath(mdb_path).replace("\\", "/") + "?mode=ro&immutable=1"
    db = sqlite3.connect(uri, uri=True)
    db.row_factory = sqlite3.Row
    try:
        levels = level_tables(db)
        rows = db.execute("SELECT * FROM skill_data ORDER BY id").fetchall()
        table = {str(r["id"]): convert_row(r, levels) for r in rows}
        digest = source_digest(db)
    finally:
        db.close()
    with open(mdb_path, "rb") as f:
        file_hash = hashlib.sha256(f.read()).hexdigest()
    return table, digest, file_hash


def render(table):
    return json.dumps(table, ensure_ascii=False, separators=(",", ":")) + "\n"


def main(argv=None):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("mdb", help="path to the Global client's master.mdb (read-only)")
    p.add_argument("--out", default=os.path.join(root, "data", "global-skill-data.json"))
    p.add_argument("--check", action="store_true", help="exit 1 if the output is out of date; write nothing")
    args = p.parse_args(argv)

    table, digest, file_hash = build(args.mdb)
    text = render(table)
    counts = {}
    for e in table.values():
        counts[str(e["rarity"])] = counts.get(str(e["rarity"]), 0) + 1
    provenance = {
        "generator": "tools/generate_skill_table.py",
        "generatorVersion": GENERATOR_VERSION,
        "source": "Global client master.mdb (skill_data, skill_level_value)",
        "skillCount": len(table),
        "skillCountByRarity": dict(sorted(counts.items(), key=lambda kv: int(kv[0]))),
        "raceInactive": [k for k, e in table.items() if e.get("raceInactive")],
        "sourceRowsSha256": digest,
        "masterMdbSha256": file_hash,
        "outputSha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }
    prov_text = json.dumps(provenance, indent=2) + "\n"
    prov_path = os.path.splitext(args.out)[0] + ".provenance.json"

    if args.check:
        def same(path, want):
            try:
                with open(path, encoding="utf-8", newline="") as f:
                    return f.read() == want
            except FileNotFoundError:
                return False
        ok = same(args.out, text) and same(prov_path, prov_text)
        print(f"generate_skill_table: {'up to date' if ok else 'OUT OF DATE'} ({len(table)} skills)")
        return 0 if ok else 1
    for path, content in ((args.out, text), (prov_path, prov_text)):
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
    print(f"generate_skill_table: wrote {len(table)} skills to {os.path.relpath(args.out, root)} "
          f"({len(text.encode('utf-8'))} bytes); source rows sha256 {digest[:16]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
