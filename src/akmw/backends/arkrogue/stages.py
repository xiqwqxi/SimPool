"""Audit stage_table.json for standard single-squad Player experiments.

Eligibility here is about stage metadata. Availability of a local level asset,
operator compatibility and successful execution are checked separately.
"""

import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from akmw.contracts.errors import AKMWError

_TYPES = ("MAIN", "SUB", "ACTIVITY", "DAILY")
_GROUPS = ("NONE", "NORMAL", "EASY", "TOUGH", "ALL")
# Resource directories used by the corresponding special game modes in the
# activity table. Match complete directory names, never display codes or text.
_SPECIAL = re.compile(
    r"act\d+(?:v?autochess|v?multi|bossrush|vecb|break|v?halfidle|football|"
    r"arcade|museum|arkhub|dp|lock)",
    re.IGNORECASE,
)


def _audit(entry, mode):
    reasons = []
    if entry.get("stageType") not in _TYPES:
        reasons.append(f"stage_type:{entry.get('stageType')}")
    if entry.get("difficulty") not in ("NORMAL", "FOUR_STAR"):
        reasons.append(f"difficulty:{entry.get('difficulty')}")
    # ALL covers playable stages shared by environments too (12-16, S9-2).
    if entry.get("diffGroup") not in _GROUPS:
        reasons.append(f"diff_group:{entry.get('diffGroup')}")
    if entry.get("isStoryOnly"):
        reasons.append("story_only")
    level = entry.get("levelId")
    if not isinstance(level, str) or not level.strip():
        reasons.append("missing_level_id")
    elif ":" in level or "\\" in level or any(p in {"", ".", ".."} for p in level.split("/")):
        reasons.append("invalid_level_id")
    elif entry.get("stageType") == "ACTIVITY":
        parts = level.split("/")
        if len(parts) >= 3 and parts[0].lower() == "activities":
            if _SPECIAL.fullmatch(parts[1]):
                reasons.append(f"special_mode:{parts[1]}")
            elif parts[1].lower() == "act21side" and parts[2].lower() == "mission":
                reasons.append("special_mode:act21side_mission")
    if mode:
        reasons.append(f"override_game_mode:{mode}")
    # isHardPredefined on a regular stage describes its separate challenge
    # entry (e.g. TW-S-1). Do not reject the selectable regular squad.
    if (
        entry.get("isPredefined")
        or entry.get("isSkillSelectablePredefined")
        or (entry.get("difficulty") == "FOUR_STAR" and entry.get("isHardPredefined"))
        or entry.get("appearanceStyle") == "MAIN_PREDEFINED"
    ):
        reasons.append("predefined_squad")
    if entry.get("appearanceStyle") == "TRAINING":
        reasons.append("training")
    if entry.get("performanceStageFlag") == "PERFORMANCE_STAGE":
        reasons.append("performance_stage")
    slots = entry.get("maxSlot", -1)
    if type(slots) is not int or (slots != -1 and not 1 <= slots <= 12):
        reasons.append("invalid_max_slot")
    return reasons


def _requirements(stage_id, conditions):
    if type(conditions.get("isNotPass", False)) is not bool:
        raise ValueError(f"{stage_id}: invalid isNotPass")
    required = conditions.get("requireChars")
    if required is None:
        return {}
    if not isinstance(required, list):
        raise ValueError(f"{stage_id}: expected requireChars list")
    phases = {}
    for rule in required:
        char = rule.get("charId") if isinstance(rule, dict) else None
        if not isinstance(char, str) or not char.strip() or char in phases:
            raise ValueError(f"{stage_id}: invalid or duplicate requireChars charId {char!r}")
        phase = rule.get("evolvePhase")
        if phase is not None and phase not in ("PHASE_0", "PHASE_1", "PHASE_2"):
            raise ValueError(f"{stage_id}: invalid evolvePhase {phase!r} for {char}")
        phases[char] = int(phase[-1]) if phase else None
    return phases


def load_catalog(path: Path) -> dict:
    """Index every stage, retaining unavailable variants and their exclusion reasons."""
    table = json.loads(path.read_bytes())
    if not isinstance(table, dict) or not isinstance(table.get("stages"), dict):
        raise ValueError("expected stage_table.json with a stages object")
    custom = table.get("actCustomStageDatas", {})
    start = table.get("stageStartConds", {})
    if not isinstance(custom, dict) or not isinstance(start, dict):
        raise ValueError("expected objects for actCustomStageDatas and stageStartConds")
    catalog = {}
    for stage_id, entry in table["stages"].items():
        if not stage_id.strip() or not isinstance(entry, dict) or entry.get("stageId") != stage_id:
            raise ValueError(f"stageId does not match stage table key {stage_id!r}")
        for key in ("code", "name", "stageType", "difficulty", "diffGroup"):
            if entry.get(key) is not None and not isinstance(entry[key], str):
                raise ValueError(f"{stage_id}: invalid {key}")
        override, conditions = custom.get(stage_id, {}), start.get(stage_id, {})
        if not isinstance(override, dict) or not isinstance(conditions, dict):
            raise ValueError(f"{stage_id}: invalid custom stage data or start conditions")
        reasons = _audit(entry, override.get("overrideGameMode"))
        phases = _requirements(stage_id, conditions)
        slots = entry.get("maxSlot", -1)
        catalog[stage_id] = dict(
            id=stage_id,
            code=entry.get("code") or "",
            name=entry.get("name") or "",
            level_id=entry.get("levelId") or "",
            zone_id=entry.get("zoneId"),
            stage_type=entry.get("stageType"),
            difficulty=entry.get("difficulty"),
            diff_group=entry.get("diffGroup"),
            max_slot=12 if slots == -1 else slots,
            main_stage_id=entry.get("mainStageId"),
            hard_stage_id=entry.get("hardStagedId"),
            appearance=entry.get("appearanceStyle"),
            required_chars=list(phases),
            required_phases=phases,
            first_clear_only=conditions.get("isNotPass", False),
            supported=not reasons,
            reasons=reasons,
        )
    return catalog


def _describe(rows):
    return ", ".join(
        f"{r['id']} ({r['difficulty']}/{r['diff_group']}, {', '.join(r['reasons']) or 'eligible'})"
        for r in sorted(rows, key=lambda r: r["id"])
    )


def _filter(rows, difficulty, group, stage_type):
    for name, selector in (
        ("difficulty", difficulty),
        ("diff_group", group),
        ("stage_type", stage_type),
    ):
        if selector is not None:
            if not isinstance(selector, str) or not selector.strip():
                raise ValueError(f"invalid {name} selector")
            value = selector.strip().upper()
            rows = [r for r in rows if r[name] == value]
    return rows


def resolve(catalog: dict, query: str, *, difficulty=None, group=None, stage_type=None) -> dict:
    """Resolve one exact ID or one code, with independent difficulty and environment axes."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("stage ID or code required")
    needle = query.strip().casefold()
    matches = [r for key, r in catalog.items() if key.casefold() == needle]
    if not matches:
        matches = [r for r in catalog.values() if r["code"].casefold() == needle]
        if difficulty is None:
            difficulty = "NORMAL"
    if not matches:
        raise ValueError(f"unknown stage ID or code {query!r}")
    candidates = _filter(matches, difficulty, group, stage_type)
    if not candidates:
        raise ValueError(
            f"{query!r} has no variant for {difficulty=}, {group=}, {stage_type=}. "
            f"Available: {_describe(matches)}"
        )
    if group is None:
        regular = [r for r in candidates if r["diff_group"] in ("NORMAL", "NONE")]
        candidates = regular or candidates
    playable = [r for r in candidates if r["supported"]]
    if not playable:
        raise ValueError(f"unsupported stage {query!r} — {_describe(candidates)}")
    if len(playable) > 1:
        raise ValueError(f"ambiguous stage {query!r}, specify a stage ID — {_describe(playable)}")
    return playable[0]


def level_index(state: Path) -> tuple[str, dict[str, int]]:
    """Use the same logical asset names as ResourceBridge, without unpacking bundles."""
    versions = json.loads((state / "game-versions.json").read_bytes())
    active = versions["active"]
    directory = versions["installed"][active]["directory"]
    if not isinstance(directory, str) or not re.fullmatch("[a-zA-Z0-9_-]+", directory):
        raise ValueError("Invalid active catalog directory")
    index = (state / "catalog" / directory / "resources.sqlite").resolve(strict=True)
    try:
        with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(
                "SELECT logical_name, count(*) FROM assets "
                "WHERE logical_name GLOB 'gamedata/levels/*' GROUP BY logical_name"
            )
            return active, {k.removeprefix("gamedata/levels/"): n for k, n in rows}
    except sqlite3.Error as exc:
        raise AKMWError("DATA_INCOMPLETE", "Cannot read the active ArkRogue level index") from exc


def query(
    path: Path,
    key=None,
    *,
    difficulty=None,
    group=None,
    stage_type=None,
    include_unavailable=False,
    state=None,
) -> dict:
    """Return one resolved stage, or counts of filtered records and optionally their rows."""
    catalog = load_catalog(path)
    if state is not None:
        active, levels = level_index(state)
        for row in catalog.values():
            row["level_indexed"] = levels.get(row["level_id"].lower()) == 1
    if key is not None:
        row = resolve(catalog, key, difficulty=difficulty, group=group, stage_type=stage_type)
        if state is not None:
            row["catalog"] = active
        return row
    matches = _filter(list(catalog.values()), difficulty, group, stage_type)
    playable = [row for row in matches if row["supported"]]
    rows = matches if include_unavailable else playable
    result = dict(total=len(matches), supported=len(playable), matched=len(rows))
    if state is not None:
        indexed = [r for r in playable if r["level_indexed"]]
        result.update(
            catalog=active,
            indexed=len(indexed),
            missing_level=len(playable) - len(indexed),
            distinct_levels=len({r["level_id"].lower() for r in indexed}),
            indexed_by_stage_type=dict(sorted(Counter(r["stage_type"] for r in indexed).items())),
        )
    for field in ("stage_type", "difficulty", "diff_group"):
        counts = Counter(row[field] or "UNKNOWN" for row in rows)
        result[f"by_{field}"] = dict(sorted(counts.items()))
    if stage_type is not None:
        result["rows"] = rows
    return result


def validate_plans(plans, table: Path, *, states=()) -> list[str]:
    """Preflight standard plans and return advisory first-clear restrictions."""
    ordinary = [(i, p) for i, p in enumerate(plans) if p["runes"] == []]
    if not ordinary:
        return []
    catalog = load_catalog(table.with_name("stage_table.json"))
    return validate_indexed(ordinary, catalog, (level_index(state) for state in states))


def validate_indexed(ordinary, catalog, indexes) -> list[str]:
    """Reuse the same StageDB and slot maps for many individual screen requests."""
    errors = []
    advisories = []
    for i, plan in ordinary:
        stage = plan["stage"]
        label = f"plan[{i}] {stage!r}"
        row = catalog.get(stage)
        if row is None:
            errors.append(f"{label}: expected an exact stageId from stage_table.json")
            continue
        if not row["supported"]:
            errors.append(f"{label}: unsupported stage ({', '.join(row['reasons'])})")
            continue
        squad = plan["operators"]
        if len(squad) > row["max_slot"]:
            errors.append(f"{label}: {len(squad)} operators exceed maxSlot {row['max_slot']}")
        # Offline plans have no account progression. A first-clear rule is
        # advisory, whereas an unconditional squad restriction must hold.
        for char, phase in row["required_phases"].items():
            if any(
                op.get("id") == char
                and (phase is None or (type(op.get("phase")) is int and op["phase"] >= phase))
                for op in squad
            ):
                continue
            requirement = f" at PHASE_{phase} or higher" if phase is not None else ""
            message = f"requireChars needs {char}{requirement}"
            if row["first_clear_only"]:
                advisories.append(f"{label}: first-clear only, {message}")
            else:
                errors.append(f"{label}: {message}")
    if errors:
        raise ValueError("; ".join(errors))
    # Check each slot before starting any Player. A missing map must not
    # silently select the regular environment of a different stage.
    for active, levels in indexes:
        unavailable = [
            p["stage"]
            for _, p in ordinary
            if levels.get(catalog[p["stage"]]["level_id"].lower()) != 1
        ]
        if unavailable:
            raise AKMWError(
                "DATA_INCOMPLETE",
                f"Missing or ambiguous level in {active}: " + ", ".join(dict.fromkeys(unavailable)),
            )
    return advisories
