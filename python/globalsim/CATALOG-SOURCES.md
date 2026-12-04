# Enum data provenance

Source: https://github.com/alpha123/uma-tools
Commit: `dfbeafb23253b238a0417ddd4dde70a36fd11d4f`

Inputs: `umalator-global/skillnames.json`, `umalator-global/umas.json`, `umalator-global/tracknames.json`, and the Global presets in `umalator/app.tsx`. GPL-3.0 license is included alongside this file.
Enums contain character IDs, not outfit/card IDs. Duplicate normalized skill names have an ID suffix so no distinct skills become enum aliases.
The catalog may include skills beyond the engine snapshot; enum membership does not guarantee that a supplied simulation skill table supports a skill.
`Skill.in_bundled_table` and the course table come from GlobalSim's `data/skill_data.json` and `data/course_data.json`; tracks without an upstream name are named by ID.
"(inherited)" skill IDs uma-tools invents for non-uniques (IDs starting with 9 that are not 6 digits long) are dropped; Global presets uma-tools lacks come from the generator's `SUPPLEMENTAL_PRESETS`.
