"""Validate human choices against the formal, source-bound battle catalog."""

from __future__ import annotations

from arkrogue.core.wire_ids import BATTLE_INPUT_SCHEMA
from arkrogue.core.runtime_paths import STATE, PROGRAM

from arkrogue.core.errors import DomainError

import copy
from collections.abc import Mapping
import hashlib
import json
from pathlib import Path

from typing import Protocol


class BattleCatalog(Protocol):
    data: Mapping
    sha256: str

    def master_definitions(self) -> dict: ...


def catalog_collection(data, field):
    collection = getattr(data, "collection", None)
    return data[field] if collection is None else collection(field)


ENTRY_SCHEMA = "arkrogue-battle-configuration-v1"

PROJECT = PROGRAM
FROZEN_SCHEMA = BATTLE_INPUT_SCHEMA
INT32_MAX = 2**31 - 1
DEFAULT_REPEATABLE_OPERATORS = frozenset(
    {
        "char_504_rguard",
        "char_505_rcast",
        "char_506_rmedic",
        "char_507_rsnipe",
        "char_514_rdfend",
    }
)


def repeatable_operator(operator_id: str, catalog: BattleCatalog | None = None) -> bool:
    """Return whether multiple instances of operator_id may enter one battle squad."""
    if catalog is not None:
        configured = catalog.data.get("repeatable_operators")
        if configured is not None:
            return operator_id in configured
        entry = catalog_collection(catalog.data, "operators").get(operator_id) or {}
        eligibility = entry.get("catalog_eligibility") or {}
        if eligibility.get("is_not_obtainable") and str(
            entry.get("name", "")
        ).startswith("预备干员-"):
            return True
    return operator_id in DEFAULT_REPEATABLE_OPERATORS


class ConfigurationError(DomainError):
    """A named configuration field cannot produce a supported original input."""

    def __init__(
        self,
        message,
        *,
        code="configuration.invalid",
        path=None,
        phase=None,
        issues=None,
    ):
        super().__init__(
            message,
            code=code,
            path=path,
            phase=phase,
            context={"issues": issues} if issues else None,
        )


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ConfigurationError(f"JSON 对象包含重复字段：{key}")
        value[key] = item
    return value


def _invalid_constant(value):
    raise ConfigurationError(f"JSON 不允许非有限数值：{value}")


def load_json(path: Path) -> tuple[dict, str]:
    raw = path.read_bytes()
    value = json.loads(
        raw.decode("utf-8-sig"),
        object_pairs_hook=_unique_object,
        parse_constant=_invalid_constant,
    )
    if type(value) is not dict:
        raise ConfigurationError(
            "JSON 顶层必须是对象", code="configuration.field_type_invalid", path="/"
        )
    return value, digest(raw)


def save_json(path: Path, value: dict, *, overwrite=False):
    """Write explicitly; existing presets are protected unless overwrite is set."""
    from contextlib import nullcontext
    from arkrogue.core.state_access import state_lease

    with (
        state_lease(STATE)
        if path.resolve().is_relative_to(STATE.resolve())
        else nullcontext()
    ):
        data = (
            json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        ).encode()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb" if overwrite else "xb") as stream:
            stream.write(data)


def _object(value, fields, path, *, optional=()):
    if type(value) is not dict:
        raise ConfigurationError(
            f"{path} 必须是对象", code="configuration.field_type_invalid", path=path
        )
    unknown = set(value) - set(fields) - set(optional)
    missing = set(fields) - set(value)
    if unknown:
        raise ConfigurationError(
            f"{path} 有未知字段：{', '.join(sorted(unknown))}",
            code="configuration.field_unknown",
            path=path,
        )
    if missing:
        raise ConfigurationError(
            f"{path} 缺少字段：{', '.join(sorted(missing))}",
            code="configuration.input_required",
            path=path,
        )


def _integer(value, path, minimum=0, maximum=INT32_MAX):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ConfigurationError(
            f"{path} 必须是 {minimum}–{maximum} 的整数",
            code="configuration.input_required"
            if value is None
            else "configuration.field_range_invalid",
            path=path,
        )


def _reference(value, entries, path):
    if type(value) is not str or value not in entries:
        raise ConfigurationError(
            f"{path} 不是当前目录中的有效编号：{value!r}",
            code="configuration.input_required"
            if value is None
            else "configuration.reference_invalid",
            path=path,
        )
    return entries[value]


def _list(value, path):
    if type(value) is not list:
        raise ConfigurationError(f"{path} 必须是数组")


def _unlocked(condition, phase, level, path):
    if condition is None:
        return
    required_phase, required_level = condition["phase"], condition["level"]
    if phase < required_phase or (phase == required_phase and level < required_level):
        raise ConfigurationError(
            f"{path} 尚未解锁，需要精英化 {required_phase}、等级 {required_level}"
        )


def _skin(entry, phase, path):
    if entry["default_template_skin"]:
        skin_id = entry["default_template_skin"]
    else:
        eligible = [int(key) for key in entry["default_skins"] if int(key) <= phase]
        if not eligible:
            raise ConfigurationError(f"{path} 缺少该精英化阶段的原版默认外观")
        skin_id = entry["default_skins"][str(max(eligible))]
    skin = entry["skin_data"].get(skin_id)
    if skin is None or not skin["m_avatarId"] or not skin["m_battleSkin"]:
        raise ConfigurationError(f"{path} 的原版默认外观或头像数据不完整：{skin_id}")
    return skin_id, skin


def operator_skill(selected, entry, catalog, path):
    index = selected["skill_index"]
    skills = entry["skills"] or []
    if skills:
        _integer(index, path + ".skill_index", 1, len(skills))
    _integer(selected["skill_level"], path + ".skill_level", 1, 7)
    _integer(selected["mastery"], path + ".mastery", 0, 3)
    if not skills:
        if (
            index is not None
            or selected["skill_level"] != 1
            or selected["mastery"] != 0
        ):
            raise ConfigurationError(
                f"{path} 无技能，须设 skill_index=null、skill_level=1、mastery=0"
            )
        return {"skill_index": -1, "skill_id": None, "skill_level": 1}
    skill = skills[index - 1]
    skill_id = skill["skillId"]
    if not skill_id:
        raise ConfigurationError(f"{path}.skill_index 指向原版空技能条目")
    limit = next(row for row in entry["skill_limits"] if row["skill_id"] == skill_id)
    phase, level = selected["phase"], selected["level"]
    base, mastery = selected["skill_level"], selected["mastery"]
    if base > limit["max_skill_level"] or mastery > limit["max_mastery"]:
        raise ConfigurationError(f"{path} 技能等级或专精超过该技能的原版上限")
    if mastery:
        if base != limit["max_skill_level"]:
            raise ConfigurationError(f"{path} 专精前必须达到该技能的基础等级上限")
    condition = (
        skill["specializeLevelUpData"][mastery - 1]["unlockCond"]
        if mastery
        else skill["initialUnlockCond"]
    )
    _unlocked(
        condition, phase, level, path + (".mastery" if mastery else ".skill_index")
    )
    original_level = base + mastery
    if original_level > len(
        catalog_collection(catalog.data, "skills")[skill_id]["levels"]
    ):
        raise ConfigurationError(f"{path} 最终技能等级缺少原版技能数据")
    return {
        "skill_index": index - 1,
        "skill_id": skill_id,
        "skill_level": original_level,
    }


def _module(selected, entry, catalog, path):
    value = selected["module"]
    if value is None:
        return None
    _object(value, ("id", "level"), path + ".module")
    module = _reference(
        value["id"], catalog_collection(catalog.data, "modules"), path + ".module.id"
    )
    if (
        value["id"] not in entry["module_ids"]
        or not module["selectable"]
        or module["char_id"] != entry["base_id"]
        or module["template_id"] != selected["template_id"]
    ):
        raise ConfigurationError(f"{path}.module 不属于该角色模板的可用战斗模组")
    _integer(value["level"], path + ".module.level", 1, module["max_level"])
    if module["raw"]["isSpecialEquip"]:
        phase = next(
            row
            for row in module["battle_data"]["phases"]
            if row["equipLevel"] == value["level"]
        )
        game_tags = {
            part["validInGameTag"] for part in phase["parts"] if part["validInGameTag"]
        }
        # 原版按效果部分匹配模式；当前配置只开放集成战略。
        if game_tags and "roguelike" not in game_tags:
            raise ConfigurationError(
                f"{path}.module 的特限效果不适配集成战略，"
                f"原版模式标签为 {', '.join(sorted(game_tags))}"
            )
    # 解锁和升级模组的培养条件属于账号档案；战斗实例保留提供的装备对。
    # 原版按部件的条件消费特性、天赋和属性，不能在此删除整个模组。
    return copy.deepcopy(value)


def operator_growth(selected, catalog, path):
    """Validate shared identity and cultivation without stage or resource processing."""
    base = _reference(
        selected["id"], catalog_collection(catalog.data, "operators"), path + ".id"
    )
    template = selected["template_id"]
    if template is None:
        entry = base
    else:
        if (
            type(template) is not str
            or template not in catalog_collection(catalog.data, "templates")
            or template not in base["template_ids"]
        ):
            raise ConfigurationError(
                f"{path}.template_id 不属于该基础干员的附加模板；默认形态须用 null"
            )
        entry = _reference(
            template,
            catalog_collection(catalog.data, "templates"),
            path + ".template_id",
        )
    phase, level = selected["phase"], selected["level"]
    _integer(phase, path + ".phase")
    if str(phase) not in entry["max_levels"]:
        raise ConfigurationError(f"{path}.phase 不属于该角色模板的原版阶段")
    _integer(level, path + ".level", 1, entry["max_levels"][str(phase)])
    _integer(selected["potential"], path + ".potential", 1, entry["max_potential"])
    _integer(selected["trust"], path + ".trust", 0, 200)
    favor = catalog.data["favor"]["by_percent"].get(str(selected["trust"]))
    if favor is None:
        raise ConfigurationError(f"{path}.trust 缺少原版百分比帧")
    return base, entry, favor


def operator_input(selected, catalog, path):
    _object(
        selected,
        (
            "id",
            "template_id",
            "phase",
            "level",
            "potential",
            "trust",
            "skill_index",
            "skill_level",
            "mastery",
            "module",
        ),
        path,
        optional=("source_inst_id", "battle_masters"),
    )
    if "source_inst_id" in selected:
        _integer(selected["source_inst_id"], path + ".source_inst_id")
    base, entry, favor = operator_growth(selected, catalog, path)
    phase = selected["phase"]
    template = selected["template_id"]
    level = selected["level"]
    from arkrogue.spec.operator_masters import validate_masters

    try:
        masters = validate_masters(selected, catalog)
    except ValueError as error:
        raise ConfigurationError(str(error), path=path + ".battle_masters") from error
    skin_id, skin = _skin(entry, phase, path)
    return {
        "id": selected["id"],
        "base_id": base["base_id"],
        "template_id": template,
        "phase": phase,
        "level": level,
        "potential_rank": selected["potential"] - 1,
        "favor_battle_phase": favor["battle_phase"],
        **operator_skill(selected, entry, catalog, path),
        "skin_id": skin_id,
        "avatar_id": skin["m_avatarId"],
        "sub_profession_id": entry["subProfessionId"],
        "module": _module(selected, entry, catalog, path),
        "battle_masters": masters,
    }


def validate_configuration(
    configuration: dict, catalog: BattleCatalog, *, stage_details=None
):
    """Check choices and report unresolved input mappings separately."""
    from arkrogue.spec.resolution.compiler import expand_configuration

    expanded, issues, _ = expand_configuration(
        configuration, catalog, stage_details=stage_details
    )
    return {
        "stage_id": expanded["stage"]["id"],
        "input_mapping_ready": not issues,
        "unresolved_inputs": issues,
    }


def freeze_configuration(
    configuration: dict,
    catalog: BattleCatalog,
    *,
    config_sha256=None,
    stage_details=None,
):
    """Freeze original values; callers loading a file supply that file's SHA-256."""
    from arkrogue.spec.resolution.compiler import compile_configuration

    return compile_configuration(
        configuration,
        catalog,
        config_sha256=config_sha256,
        stage_details=stage_details,
    )[0]


def default_configuration(catalog: BattleCatalog, *, stage_id=None, topic_id=None):
    from arkrogue.spec.topics.registry import LEGACY_TOPIC_ID, get_topic
    from arkrogue.spec.topics.shared import empty_entry_state

    data = catalog.data
    topic = get_topic(
        data.get("topic_id", LEGACY_TOPIC_ID) if topic_id is None else topic_id
    )
    if stage_id is None:
        stage_id = getattr(topic, "DEFAULT_STAGE_ID", None)
        if stage_id is None:
            stage_id = next(iter(data["stages"]), None)
    init = getattr(topic, "DEFAULT_INITIAL_STATE", None)
    if init is None:
        init = next(
            (
                row
                for row in (data.get("theme_inputs", {}).get("init") or ())
                if (row["modeId"], row["modeGrade"]) == (2, 0)
            ),
            None,
        )
    if init is None:
        raise ValueError(f"主题目录缺少常规难度 0 的入场初始值：{topic.ID}")

    result = {
        "schema": ENTRY_SCHEMA,
        "material_version": data["material_version"],
        "stage_id": stage_id,
        "operators": [
            {
                "id": key,
                "template_id": None,
                "phase": 1,
                "level": 55,
                "potential": 1,
                "trust": 0,
                "skill_index": 1,
                "skill_level": 7,
                "mastery": 0,
                "module": None,
            }
            for key in ("char_123_fang", "char_124_kroos")
        ],
        "roguelike": {
            "seed": 1,
            "hp": init["initialHp"],
            "max_hp": init["initialMaxHp"] or init["initialHp"],
            "shield": init["initialShield"],
            "gold": init["initialGold"],
            "remain_population": init["initialPopulation"],
            "relics": [],
            "squad": None,
            "entry": empty_entry_state(),
            "topic_options": topic.default_topic_options(),
        },
    }
    # Keep the original entry document shape for the legacy topic.
    if topic.ID != LEGACY_TOPIC_ID:
        result["topic_id"] = topic.ID
    validate_configuration(result, catalog)
    return result
