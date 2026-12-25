"""Persistent operator defaults and explicit per-battle overrides."""

from __future__ import annotations

from arkrogue.core.runtime_paths import STATE

import copy
import hashlib
import json
import os
import uuid

from arkrogue.spec.battle_configuration import (
    catalog_collection,
    ConfigurationError,
    load_json,
    validate_configuration,
    _unlocked,
    _object,
    operator_growth,
    operator_skill,
)
from arkrogue.spec.battle_configuration import ENTRY_SCHEMA

PROFILE_SCHEMA = "arkrogue-operator-profile-v1"
PROFILE_PATH = STATE / "profiles/operators.json"
FIELDS = {"phase", "level", "potential", "trust", "skill_index", "module"}


_PROFILE_DRAFT_SCHEMA = "arkrogue-battle-draft-v1"


def identity(key, template=None):
    return key + ":" + (template or "")


def entry_for(catalog, key, template=None):
    base = catalog_collection(catalog.data, "operators").get(key)
    if base is None:
        raise ConfigurationError("干员不在当前版本目录中：" + str(key))
    if template is None:
        return base
    if template not in base["template_ids"] or template not in catalog_collection(
        catalog.data, "templates"
    ):
        raise ConfigurationError("职业模板不属于所选干员")
    return catalog_collection(catalog.data, "templates")[template]


def default_operator(catalog, key, template=None):
    entry = entry_for(catalog, key, template)
    phase = max(map(int, entry["max_levels"]))
    has_skill = bool(entry.get("skills"))
    return {
        "id": key,
        "template_id": template,
        "phase": phase,
        "level": entry["max_levels"][str(phase)],
        "potential": 1,
        "trust": 200,
        "skill_index": 1 if has_skill else None,
        "skill_level": min(7, entry["skill_limits"][0]["max_skill_level"])
        if has_skill
        else 1,
        "mastery": 0,
        "module": None,
    }


def skill_identity(catalog, operator, index=None):
    entry = entry_for(catalog, operator["id"], operator.get("template_id"))
    index = operator.get("skill_index") if index is None else index
    if index is None:
        return None
    if type(index) is not int or not 1 <= index <= len(entry.get("skills") or []):
        raise ConfigurationError("携带技能不属于所选干员")
    return entry["skills"][index - 1]["skillId"]


def tier_fields(tier):
    if type(tier) is not int or not 1 <= tier <= 10:
        raise ConfigurationError("技能档位必须为 1 至 10")
    return {"skill_level": min(tier, 7), "mastery": max(0, tier - 7)}


def profile_defaults(catalog, profile, key, template=None, *, skill_index=None):
    result = default_operator(catalog, key, template)
    stored = profile["operators"].get(identity(key, template))
    if stored:
        result.update({name: copy.deepcopy(stored[name]) for name in FIELDS})
        result["skill_level"] = stored["skill_level"]
        result["mastery"] = 0
    if skill_index is not None:
        result["skill_index"] = skill_index
    skill = skill_identity(catalog, result)
    if stored and skill:
        result["mastery"] = stored["masteries"].get(skill, 0)
    return result


def empty_profile():
    return {"schema": PROFILE_SCHEMA, "operators": {}}


def validate_operator_structure(draft, catalog):
    """Accept incomplete cultivation choices, but keep editor data well-formed."""
    _object(
        draft,
        FIELDS | {"id", "template_id", "skill_level", "masteries", "modules"},
        "draft",
    )
    if type(draft["id"]) is not str or (
        draft["template_id"] is not None and type(draft["template_id"]) is not str
    ):
        raise ConfigurationError("档案干员及职业模板身份无效", path="draft.id")
    entry = entry_for(catalog, draft["id"], draft["template_id"])
    for field in ("phase", "level", "potential", "trust", "skill_level"):
        if type(draft[field]) is not int:
            raise ConfigurationError("档案养成必须为整数", path="draft." + field)
    skill_identity(catalog, draft)
    skills = {row["skillId"] for row in entry.get("skills") or []}
    for field, allowed in (
        ("masteries", skills),
        ("modules", set(entry["module_ids"])),
    ):
        values = draft[field]
        if type(values) is not dict or set(values) - allowed:
            raise ConfigurationError("档案包含未知技能或模组", path="draft." + field)
        if any(type(value) is not int for value in values.values()):
            raise ConfigurationError("档案等级必须为整数", path="draft." + field)
    module = draft["module"]
    if module is not None:
        _object(module, {"id", "level"}, "draft.module")
        if type(module["id"]) is not str or type(module["level"]) is not int:
            raise ConfigurationError("默认模组记录无效", path="draft.module")
    return entry


def validate_profile(value, catalog):
    if (
        type(value) is not dict
        or set(value) != {"schema", "operators"}
        or value["schema"] != PROFILE_SCHEMA
        or type(value["operators"]) is not dict
    ):
        raise ConfigurationError("干员档案格式不受支持")
    result = copy.deepcopy(value)
    for key, row in result["operators"].items():
        entry = validate_operator_structure(row, catalog)
        if key != identity(row["id"], row["template_id"]):
            raise ConfigurationError("干员档案字段或身份不完整：" + str(key))
        skills = {s["skillId"]: i + 1 for i, s in enumerate(entry.get("skills") or [])}
        selected = {
            name: copy.deepcopy(row[name])
            for name in FIELDS | {"id", "template_id", "skill_level"}
        }
        selected["mastery"] = row["masteries"].get(skill_identity(catalog, selected), 0)
        # An account may own sandbox equipment. Mode eligibility is checked
        # when forming a battle, independently from ownership in this archive.
        equipment = selected["module"]
        selected["module"] = None
        operator_growth(selected, catalog, "干员档案")
        operator_skill(selected, entry, catalog, "干员档案")
        if row["skill_level"] >= 2:
            upgrades = entry["allSkillLvlup"]
            index = row["skill_level"] - 2
            if index >= len(upgrades):
                raise ConfigurationError("档案基础技能等级缺少原版培养条件")
            _unlocked(
                upgrades[index]["unlockCond"],
                row["phase"],
                row["level"],
                "档案基础技能等级",
            )
        for skill, mastery in row["masteries"].items():
            if not 0 <= mastery <= 3:
                raise ConfigurationError("专精等级必须为 0 至 3")
            if mastery:
                alternative = {
                    **selected,
                    "skill_index": skills[skill],
                    "mastery": mastery,
                }
                operator_skill(alternative, entry, catalog, "干员档案")
        for module, level in row["modules"].items():
            data = catalog_collection(catalog.data, "modules").get(module)
            if (
                data is None
                or module not in entry["module_ids"]
                or not data["selectable"]
                or type(level) is not int
                or not 1 <= level <= data["max_level"]
            ):
                raise ConfigurationError("档案模组归属或等级无效：" + module)
            if row["phase"] < data["unlock_phase"] or (
                row["phase"] == data["unlock_phase"]
                and row["level"] < data["unlock_level"]
            ):
                raise ConfigurationError("档案模组尚未解锁：" + data["name"])
            point = catalog.data["favor"]["by_percent"][str(row["trust"])][
                "favor_point"
            ]
            required_favor = (data["raw"]["unlockFavors"] or {}).get(str(level), 0)
            if point < required_favor:
                raise ConfigurationError("档案模组的信赖不足：" + data["name"])
        if equipment is not None and (
            type(equipment) is not dict
            or set(equipment) != {"id", "level"}
            or equipment["id"] not in row["modules"]
            or type(equipment["level"]) is not int
            or not 1 <= equipment["level"] <= row["modules"][equipment["id"]]
        ):
            raise ConfigurationError("默认模组不属于档案中的可用模组")
    return result


def load_profile(catalog, path=PROFILE_PATH):
    return (
        validate_profile(load_json(path)[0], catalog)
        if path.exists()
        else empty_profile()
    )


def save_profile(value, catalog, path=PROFILE_PATH):
    value = validate_profile(value, catalog)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return value


def normalize_document(value, catalog, *, validate=True):
    if type(value) is not dict:
        raise ConfigurationError(
            "配置草稿必须是对象", code="configuration.field_type_invalid", path="draft"
        )
    if "stage_selection" in value:
        from arkrogue.spec.stage_selection import normalize_stage_selection

        value = {
            **value,
            "stage_selection": normalize_stage_selection(
                catalog.data, value["stage_selection"]
            ),
        }
    if value.get("schema") == _PROFILE_DRAFT_SCHEMA:
        if type(value.get("operators")) is not list:
            raise ConfigurationError("战斗方案缺少编队")
        value = copy.deepcopy(value)
        from arkrogue.spec.operator_pool import normalize_pool

        normalize_pool(value)
        for row in value.get("operator_pool", value["operators"]):
            if (
                type(row) is not dict
                or not {"id", "template_id", "overrides", "skill_tiers"} <= set(row)
                or set(row)
                - {
                    "id",
                    "template_id",
                    "overrides",
                    "skill_tiers",
                    "source_inst_id",
                    "battle_masters",
                }
                or type(row["overrides"]) is not dict
                or set(row["overrides"]) - FIELDS
                or type(row["skill_tiers"]) is not dict
            ):
                raise ConfigurationError("战斗方案的单场覆盖字段无效")
        return copy.deepcopy(value)
    if validate:
        validate_configuration(value, catalog)
    else:
        from arkrogue.spec.battle_configuration import _object, _list, operator_input

        _object(
            value,
            ("schema", "material_version", "operators", "roguelike"),
            "configuration",
            optional=(
                "stage_id",
                "stage_selection",
                "operator_pool",
                "topic_id",
            ),
        )
        if value["schema"] != ENTRY_SCHEMA:
            raise ConfigurationError("configuration.schema 不受支持")
        _list(value["operators"], "configuration.operators")
        for index, operator in enumerate(value["operators"]):
            operator_input(operator, catalog, f"configuration.operators[{index}]")
    result = copy.deepcopy(value)
    if "entry" not in result["roguelike"]:
        from arkrogue.spec.topics.shared import empty_entry_state

        result["roguelike"]["entry"] = empty_entry_state()
    result["schema"] = _PROFILE_DRAFT_SCHEMA
    result["operators"] = []
    for row in value["operators"]:
        skill = skill_identity(catalog, row)
        result["operators"].append(
            {
                "id": row["id"],
                "template_id": row["template_id"],
                "overrides": {name: copy.deepcopy(row[name]) for name in FIELDS},
                "skill_tiers": {skill: row["skill_level"] + row["mastery"]}
                if skill
                else {},
            }
        )
        if "battle_masters" in row:
            result["operators"][-1]["battle_masters"] = copy.deepcopy(
                row["battle_masters"]
            )
    return result


def resolve_document(document, profile, catalog, *, validate=True):
    document = normalize_document(document, catalog, validate=validate)
    result = copy.deepcopy(document)
    result["schema"] = ENTRY_SCHEMA

    def resolve_choice(choice):
        selected = profile_defaults(
            catalog,
            profile,
            choice["id"],
            choice["template_id"],
            skill_index=choice["overrides"].get("skill_index"),
        )
        selected.update(copy.deepcopy(choice["overrides"]))
        if "source_inst_id" in choice:
            selected["source_inst_id"] = choice["source_inst_id"]
        if "battle_masters" in choice:
            selected["battle_masters"] = copy.deepcopy(choice["battle_masters"])
        skill = skill_identity(catalog, selected)
        entry = entry_for(catalog, selected["id"], selected["template_id"])
        valid_skills = {s["skillId"] for s in entry.get("skills") or []}
        if set(choice["skill_tiers"]) - valid_skills:
            raise ConfigurationError("单场技能档位包含其他干员的技能")
        for tier in choice["skill_tiers"].values():
            tier_fields(tier)
        if skill in choice["skill_tiers"]:
            selected.update(tier_fields(choice["skill_tiers"][skill]))
        return selected

    result["operators"] = [resolve_choice(choice) for choice in document["operators"]]
    if "operator_pool" in document:
        result["operator_pool"] = [
            resolve_choice(choice) for choice in document["operator_pool"]
        ]
    options = result["roguelike"].get("topic_options", {})
    if type(options) is dict:
        options.pop("setup", None)
        from arkrogue.spec.topics.registry import get_topic

        topic_id = result.get("topic_id") or catalog.data.get("topic_id")
        normalize = getattr(get_topic(topic_id), "normalize_profile_options", None)
        if normalize:
            normalize(options, catalog)
    if validate:
        validate_configuration(result, catalog)
    return result


def profile_revision(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def profile_changes(previous, incoming, catalog):
    """Return human-readable changes before replacing the complete archive."""
    changes = []

    def describe(field, value, row):
        if value is None:
            return "未设置"
        if field == "module":
            return (
                catalog_collection(catalog.data, "modules")[value["id"]]["name"]
                + f" {value['level']}级"
            )
        if field == "skill_index":
            skill = skill_identity(catalog, row, value)
            return (
                catalog_collection(catalog.data, "skills")[skill]["levels"][0]["name"]
                if skill
                else "无技能"
            )
        if field == "masteries":
            return (
                "、".join(
                    catalog_collection(catalog.data, "skills")[key]["levels"][0]["name"]
                    + f" 专精{level}"
                    for key, level in value.items()
                    if level
                )
                or "无专精"
            )
        if field == "modules":
            return (
                "、".join(
                    catalog_collection(catalog.data, "modules")[key]["name"]
                    + f" {level}级"
                    for key, level in value.items()
                )
                or "未记录拥有模组"
            )
        return str(value)

    labels = {
        "phase": "精英化",
        "level": "等级",
        "potential": "潜能",
        "trust": "信赖",
        "skill_index": "默认技能",
        "skill_level": "技能基础等级",
        "masteries": "技能专精",
        "modules": "拥有模组",
        "module": "默认模组",
    }
    for key in sorted(previous["operators"].keys() | incoming["operators"].keys()):
        before = previous["operators"].get(key)
        after = incoming["operators"].get(key)
        if before == after:
            continue
        row = after or before
        name = entry_for(catalog, row["id"], row["template_id"])["name"]
        fields = [
            {
                "name": label,
                "before": describe(field, before.get(field), before)
                if before
                else "未收录",
                "after": describe(field, after.get(field), after)
                if after
                else "移除记录",
            }
            for field, label in labels.items()
            if not before or not after or before[field] != after[field]
        ]
        changes.append(
            {
                "name": name,
                "kind": "新增"
                if before is None
                else "移除"
                if after is None
                else "更新",
                "fields": fields,
            }
        )
    return changes
