"""Build the supported material version's player-facing battle catalog."""

from __future__ import annotations

from arkrogue.core.files import atomic_json
from arkrogue.core.layout import directory_name

import json

from arkrogue.materials.catalog.store import CatalogReader, TableReader, sha256
from arkrogue.materials.catalog.stage_selection import select_stages
from arkrogue.materials.catalog.topic_extractors import extract_topic_extensions

# Original v29 ProfessionCategory / RoguelikeGameItemType enum defaults.
PLAYER_PROFESSIONS = {1, 2, 4, 8, 16, 32, 64, 512}
RELIC, BAND = 9, 12
TABLES = {
    "characters": ("character_table", "Torappu.CharacterData", True),
    "skills": ("skill_table", "Torappu.SkillDataBundle", True),
    "skins": ("skin_table", "Torappu.SkinTable", False),
    "modules": ("uniequip_table", "Torappu.UniEquipTable", False),
    "battle_modules": ("battle_equip_table", "Torappu.BattleEquipPack", True),
    "patches": ("char_patch_table", "Torappu.CharPatchData", False),
    "char_meta": ("char_meta_table", "Torappu.CharMetaTable", False),
    "favor": ("favor_table", "Torappu.FavorTable", False),
}


def read_tables(reader):
    values, sources = {}, {}
    for key, (filename, root_type, dictionary) in TABLES.items():
        values[key], sources[key] = reader.read_table(
            "gamedata/excel/" + filename, root_type, dictionary=dictionary
        )
    return values, sources


def read_topic(reader, topic_id):
    raw, source = reader.extract_text("gamedata/excel/roguelike_topic_table")
    from arkrogue.materials.formats.signed_assets import verify_signature

    verify_signature(raw, reader.public_key)
    topic_reader = TableReader(raw[128:], reader.schema)
    try:
        topic = topic_reader.selected_topic(topic_id)
    finally:
        topic_reader.close()
    source.update(
        signature_verified=True,
        encoding="RSA-MD5/FlatBuffer",
        root_type="Torappu.RoguelikeTopicTable",
        payload_sha256=sha256(raw[128:]),
        selected_topic=topic_id,
    )
    return topic, source


def favor_catalog(table):
    frames = table["favorFrames"]
    by_percent = {}
    for frame in frames:
        data = frame["data"]
        key = str(data["percent"])
        if key in by_percent:
            raise ValueError(f"信赖表有重复百分比：{key}")
        by_percent[key] = {
            "favor_point": data["favorPoint"],
            "battle_phase": data["battlePhase"],
            "frame_level": frame["level"],
        }
    if set(by_percent) != {str(i) for i in range(201)}:
        raise ValueError("原版信赖表没有完整覆盖 0–200 百分比")
    return {"max_favor": table["maxFavor"], "by_percent": by_percent, "raw": table}


def module_catalog(tables):
    result = {}
    for key, item in tables["modules"]["equipDict"].items():
        if key != item["uniEquipId"]:
            raise ValueError(f"模组表键与原版编号不符：{key}")
        battle = tables["battle_modules"].get(key)
        levels = [phase["equipLevel"] for phase in battle["phases"]] if battle else []
        if levels and levels != list(range(1, max(levels) + 1)):
            raise ValueError(f"原版模组等级不连续：{key}")
        result[key] = {
            "id": key,
            "name": item["uniEquipName"],
            "char_id": item["charId"],
            "template_id": item["tmplId"],
            "unlock_phase": item["unlockEvolvePhase"],
            "unlock_level": item["unlockLevel"],
            "max_level": max(levels) if levels else 0,
            "selectable": bool(levels),
            "unavailable_reason": None if levels else "no_original_battle_equip_pack",
            "raw": item,
            "battle_data": battle,
        }
    return result


def character_entry(key, data, base_id, tables, modules):
    skill_ids = [skill["skillId"] for skill in data["skills"] or [] if skill["skillId"]]
    missing = set(skill_ids) - tables["skills"].keys()
    if missing:
        raise ValueError(f"角色 {key} 引用不存在的技能：{sorted(missing)}")
    phase_limits = {str(i): phase["maxLevel"] for i, phase in enumerate(data["phases"])}
    default_skins = tables["skins"]["buildinEvolveMap"].get(key, {})
    patch_skin = tables["skins"]["buildinPatchMap"].get(base_id, {}).get(key)
    skin_ids = set(default_skins.values()) | ({patch_skin} if patch_skin else set())
    if not skin_ids:
        raise ValueError(f"角色缺少原版默认外观映射：{key}")
    skin_data = {}
    for skin_id in sorted(skin_ids):
        skin = tables["skins"]["charSkins"].get(skin_id)
        if skin is None:
            raise ValueError(f"角色 {key} 引用不存在的默认外观：{skin_id}")
        skin_data[skin_id] = skin
    default_skin_id = patch_skin or default_skins.get(0)
    if default_skin_id is None:
        raise ValueError(f"角色缺少零精英化或模板默认外观：{key}")
    module_ids = tables["modules"]["charEquip"].get(key, [])
    expected_template = None if key == base_id else key
    for module_id in module_ids:
        if module_id not in modules:
            raise ValueError(f"角色 {key} 引用不存在的模组：{module_id}")
        module = modules[module_id]
        if module["char_id"] != base_id or module["template_id"] != expected_template:
            raise ValueError(f"角色 {key} 的原版模组归属不一致：{module_id}")
    return {
        **data,
        "id": key,
        "base_id": base_id,
        "max_levels": phase_limits,
        "max_potential": data["maxPotentialLevel"] + 1,
        "skill_ids": skill_ids,
        "skill_limits": [
            {
                "skill_id": skill["skillId"],
                "unlock_condition": skill["initialUnlockCond"],
                "max_skill_level": len(tables["skills"][skill["skillId"]]["levels"])
                - len(skill["specializeLevelUpData"] or []),
                "max_mastery": len(skill["specializeLevelUpData"] or []),
                "mastery_unlock_conditions": [
                    row["unlockCond"] for row in skill["specializeLevelUpData"] or []
                ],
            }
            for skill in data["skills"] or []
            if skill["skillId"]
        ],
        "default_skins": {str(phase): skin for phase, skin in default_skins.items()},
        "default_template_skin": patch_skin,
        "default_skin_id": default_skin_id,
        "default_avatar": skin_data[default_skin_id]["m_avatarId"],
        "skin_data": skin_data,
        "module_ids": module_ids,
        "catalog_eligibility": {
            "kind": "player_profession",
            "is_not_obtainable": data["isNotObtainable"],
            "runtime_verified": False,
        },
    }


def operator_catalog(tables, modules):
    operators, templates, excluded = {}, {}, {}
    for key, data in tables["characters"].items():
        if data["profession"] not in PLAYER_PROFESSIONS:
            excluded[key] = {
                "profession": data["profession"],
                "reason": "non_player_profession",
            }
            continue
        operators[key] = character_entry(key, data, key, tables, modules)
        patch = tables["patches"]["infos"].get(key)
        operators[key]["template_ids"] = patch["tmplIds"] if patch else [key]
        operators[key]["default_template_id"] = patch["defaultPatch"] if patch else key
        for template_id in operators[key]["template_ids"]:
            if template_id == key:
                continue
            template = tables["patches"]["patchChars"].get(template_id)
            if template is None:
                raise ValueError(f"原版模板缺少角色数据：{key}/{template_id}")
            templates[template_id] = character_entry(
                template_id, template, key, tables, modules
            )
            templates[template_id]["unlock_conditions"] = tables["patches"][
                "unlockConds"
            ].get(template_id)
            templates[template_id]["detail"] = tables["patches"][
                "patchDetailInfoList"
            ].get(template_id)
    return operators, templates, excluded


def topic_items(detail, item_type):
    result = {}
    for key, item in detail["items"].items():
        if item["type"] != item_type:
            continue
        effects = detail["relics"].get(key)
        if effects is None:
            raise ValueError(f"主题物品缺少原版效果条目：{key}")
        result[key] = {
            **item,
            "buffs": effects["buffs"],
            "relic_params": detail["relicParams"].get(key),
            "band_ref": detail["bandRef"].get(key) if item_type == BAND else None,
        }
    return result


def build_common_catalog(reader):
    tables, table_sources = read_tables(reader)
    modules = module_catalog(tables)
    operators, templates, excluded = operator_catalog(tables, modules)
    skills = {
        skill_id: {"id": skill_id, **tables["skills"][skill_id]}
        for row in list(operators.values()) + list(templates.values())
        for skill_id in row["skill_ids"]
    }
    return {
        "schema": "arkrogue-common-catalog-v1",
        "material_version": reader.manifest["hot_update_version"],
        "material_files_digest_sha256": reader.manifest["files_digest_sha256"],
        "sources": {**reader.sources, "tables": table_sources},
        "operators": operators,
        "templates": templates,
        "skills": skills,
        "modules": modules,
        "favor": favor_catalog(tables["favor"]),
        "character_meta": tables["char_meta"],
        "subprofessions": tables["modules"]["subProfDict"],
        "completeness": {
            "source_character_count": len(tables["characters"]),
            "excluded_characters": excluded,
        },
    }


def build_topic_catalog(reader, topic_id):
    topic, source = read_topic(reader, topic_id)
    if topic_id not in topic["topics"] or topic_id not in topic["details"]:
        raise ValueError(f"原版主题表中找不到主题：{topic_id}")
    detail = topic["details"][topic_id]
    stages = detail["stages"]
    for key, stage in stages.items():
        if stage["id"] != key or not stage["name"] or not stage["levelId"]:
            raise ValueError(f"主题 {topic_id} 的关卡身份或实际关卡路径不完整：{key}")
    repeatable = {
        key
        for key, row in (
            (topic.get("constant") or {}).get("predefinedChars") or {}
        ).items()
        if row.get("recruitType") == 8
    }
    repeatable.update(
        extra_id
        for ticket in (detail.get("recruitTickets") or {}).values()
        for extra_id in (ticket.get("extraCharIds") or ())
    )
    return {
        "schema": "arkrogue-topic-catalog-v1",
        "topic_id": topic_id,
        "material_version": reader.manifest["hot_update_version"],
        "sources": {
            "manifest": reader.sources["manifest"],
            "tables": {"topic": source},
        },
        "theme": topic["topics"][topic_id],
        "stages": stages,
        "stage_selection": select_stages(topic_id, stages),
        "relics": topic_items(detail, RELIC),
        "squads": topic_items(detail, BAND),
        "theme_inputs": {
            key: detail[key]
            for key in (
                "init",
                "difficulties",
                "charBuffData",
                "squadBuffData",
                "gameConst",
            )
        },
        "repeatable_operators": sorted(repeatable),
        "extensions": extract_topic_extensions(topic_id, topic),
    }


def write_catalogs(
    materials,
    resources,
    catalog_dir,
    python_tools,
    codec_source,
    *,
    topic_ids,
    metadata=None,
):
    reader = CatalogReader(
        materials, resources, python_tools, codec_source, metadata=metadata
    )
    try:
        topic_ids = tuple(
            dict.fromkeys(directory_name(topic_id) for topic_id in topic_ids)
        )
        if not topic_ids:
            raise ValueError("至少需要一个主题目录")
        common = build_common_catalog(reader)
        topics = {
            topic_id: build_topic_catalog(reader, topic_id) for topic_id in topic_ids
        }
        if (materials / "manifest.json").read_bytes() != reader.manifest_bytes:
            raise ValueError("固定材料清单在目录生成期间变化，本次结果不发布")
        for topic_id, catalog in topics.items():
            atomic_json(catalog_dir / "topics" / f"{topic_id}.json", catalog)
        atomic_json(catalog_dir / "common-catalog.json", common)
        print(
            json.dumps({"output": str(catalog_dir.resolve()), "topics": list(topics)})
        )
    finally:
        reader.close()
