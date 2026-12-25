"""Display original skill and equipment descriptions and cultivation attributes."""

import re

from arkrogue.spec.battle_configuration import (
    catalog_collection,
    default_configuration,
    validate_configuration,
)
from arkrogue.spec.operator_attributes import operator_attributes
from arkrogue.spec.operator_profiles import entry_for, skill_identity, tier_fields


def plain(text):
    text = (text or "").replace(r"\r\n", "\n").replace(r"\n", "\n").replace(r"\r", "\n")
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    return re.sub(r"<[^>]*>", "", text)


def render_description(template, blackboard):
    values = {
        row["key"].casefold(): (
            row.get("valueStr") if row.get("valueStr") is not None else row.get("value")
        )
        for row in blackboard or []
    }
    missing = []

    def replace(match):
        parts = match[1].split(":", 1)
        key = parts[0].casefold()
        negative = key.startswith("-")
        value = values.get(key[1:] if negative else key)
        if value is None:
            missing.append(parts[0])
            return "—"
        if isinstance(value, str):
            return value
        if negative:
            value = -value
        pattern = parts[1] if len(parts) > 1 else "0.##"
        if not re.fullmatch(r"[0#]+(?:\.[0#]+)?%?", pattern):
            missing.append(match[1])
            return "—"
        percent = pattern.endswith("%")
        digits = pattern.rstrip("%").partition(".")[2]
        rendered = f"{value * (100 if percent else 1):.{len(digits)}f}"
        if "#" in digits:
            rendered = rendered.rstrip("0").rstrip(".")
        return rendered + ("%" if percent else "")

    return {
        "text": re.sub(r"\{([^{}]+)\}", replace, plain(template)),
        "unresolved": missing,
    }


def _candidate_reason(operator, catalog, archive):
    try:
        if archive:
            from arkrogue.spec.operator_profiles import (
                FIELDS,
                empty_profile,
                identity,
                validate_profile,
            )

            profile = empty_profile()
            row = {
                key: operator[key]
                for key in FIELDS | {"id", "template_id", "skill_level"}
            }
            skills = (
                entry_for(catalog, operator["id"], operator["template_id"]).get(
                    "skills"
                )
                or []
            )
            index = operator["skill_index"]
            row["masteries"] = (
                {skills[index - 1]["skillId"]: operator["mastery"]}
                if index and operator["mastery"]
                else {}
            )
            module = operator["module"]
            row["modules"] = {module["id"]: module["level"]} if module else {}
            profile["operators"][identity(operator["id"], operator["template_id"])] = (
                row
            )
            validate_profile(profile, catalog)
        else:
            sample = default_configuration(catalog)
            sample["operators"] = [operator]
            validate_configuration(sample, catalog)
    except ValueError as error:
        return re.sub(
            r"configuration\.operators\[\d+\](?:\.[a-z_]+)*\s*", "", str(error)
        )
    return None


def _eligible_candidates(bundle, operator):
    if any(type(operator[key]) is not int for key in ("phase", "level", "potential")):
        return []
    selected = {}
    for candidate in (bundle or {}).get("candidates") or []:
        condition = candidate.get("unlockCondition") or {}
        threshold = (condition.get("phase") or 0, condition.get("level") or 1)
        if (operator["phase"], operator["level"]) >= threshold and operator[
            "potential"
        ] - 1 >= (candidate.get("requiredPotentialRank") or 0):
            selected[candidate.get("talentIndex", 0)] = candidate
    return list(selected.values())


def _base_talents(entry, operator):
    result = []
    for index, bundle in enumerate(entry.get("talents") or []):
        candidates = _eligible_candidates(bundle, operator)
        if candidates and not candidates[-1].get("isHideTalent"):
            candidate = candidates[-1]
            result.append(
                {
                    "index": index,
                    "name": candidate.get("name") or f"天赋{index + 1}",
                    "description": render_description(
                        candidate.get("description"), candidate.get("blackboard")
                    )["text"],
                }
            )
    return result


def _module_change(candidate, part, operator):
    condition = candidate.get("unlockCondition") or {}
    phase, level = condition.get("phase") or 0, condition.get("level") or 1
    potential = candidate.get("requiredPotentialRank") or 0
    requirements = []
    if phase or level > 1:
        requirements.append(f"{('未精英化', '精英一', '精英二')[phase]} {level}级")
    if potential:
        requirements.append(f"潜能{potential + 1}")
    active = (
        all(type(operator[key]) is int for key in ("phase", "level", "potential"))
        and (operator["phase"], operator["level"]) >= (phase, level)
        and operator["potential"] - 1 >= potential
    )
    if part.get("isToken"):
        requirements.append("作用于召唤物")
        active = False
    if part.get("validInGameTag") not in (None, "", "roguelike") or candidate.get(
        "validModeIndices"
    ):
        requirements.append("限定模式")
        active = False
    if part.get("validInMapTag"):
        requirements.append("需满足关卡条件")
        active = False
    return {
        "active": active,
        "condition": "；".join(requirements) or "无额外条件",
        "token": bool(part.get("isToken")),
    }


def operator_details(operator, catalog, *, archive=False):
    entry = entry_for(catalog, operator["id"], operator["template_id"])
    talents = _base_talents(entry, operator)
    skills = []
    for index, declared in enumerate(entry.get("skills") or []):
        key = declared["skillId"]
        rows = catalog_collection(catalog.data, "skills")[key]["levels"]
        levels = []
        for tier, row in enumerate(rows[:10], 1):
            candidate = {**operator, "skill_index": index + 1, **tier_fields(tier)}
            candidate["module"] = None
            reason = _candidate_reason(candidate, catalog, archive)
            rendered = render_description(row["description"], row.get("blackboard"))
            levels.append(
                {
                    "tier": tier,
                    "description": rendered["text"],
                    "incomplete": bool(rendered["unresolved"]),
                    "allowed": reason is None,
                    "reason": reason,
                    "sp_cost": (row.get("spData") or {}).get("spCost"),
                    "duration": row.get("duration"),
                    "skill_type": row.get("skillType"),
                }
            )
        skills.append(
            {"id": key, "index": index + 1, "name": rows[0]["name"], "levels": levels}
        )
    modules = []
    for key in entry["module_ids"]:
        data = catalog_collection(catalog.data, "modules")[key]
        if not data["selectable"]:
            continue
        levels = []
        for level in range(1, data["max_level"] + 1):
            candidate = {
                **operator,
                "skill_index": 1 if entry.get("skills") else None,
                "skill_level": 1,
                "mastery": 0,
                "module": {"id": key, "level": level},
            }
            reason = _candidate_reason(candidate, catalog, archive)
            phase = next(
                p for p in data["battle_data"]["phases"] if p["equipLevel"] == level
            )
            attributes = [
                {
                    "name": row["key"],
                    "label": {
                        "atk": "攻击",
                        "def": "防御",
                        "max_hp": "生命",
                        "attack_speed": "攻击速度",
                        "magic_resistance": "法抗",
                        "block_cnt": "阻挡数",
                        "cost": "部署费用",
                        "respawn_time": "再部署时间",
                    }[row["key"]],
                    "value": row["value"],
                }
                for row in phase.get("attributeBlackboard") or []
            ]
            text, traits, talent_changes = [], [], []
            preview_phase, preview_level = max(
                (operator["phase"] or 0, operator["level"] or 1),
                (data["unlock_phase"], data["unlock_level"]),
            )
            preview = {**operator, "phase": preview_phase, "level": preview_level}
            for part in phase.get("parts") or []:
                for field in (
                    "overrideTraitDataBundle",
                    "addOrOverrideTalentDataBundle",
                ):
                    for candidate in _eligible_candidates(part.get(field), preview):
                        description = (
                            candidate.get("upgradeDescription")
                            or candidate.get("additionalDescription")
                            or candidate.get("overrideDescripton")
                            or candidate.get("description")
                        )
                        if description:
                            rendered = render_description(
                                description, candidate.get("blackboard")
                            )["text"]
                            text.append(rendered)
                            status = _module_change(candidate, part, operator)
                            if field == "overrideTraitDataBundle":
                                traits.append({"description": rendered, **status})
                            else:
                                index = candidate.get("talentIndex", -1)
                                before = next(
                                    (row for row in talents if row["index"] == index),
                                    {},
                                )
                                talent_changes.append(
                                    {
                                        "index": index,
                                        "name": candidate.get("name")
                                        or before.get("name")
                                        or "新增天赋",
                                        "before": before.get("description")
                                        or "当前阶段尚未解锁此天赋",
                                        "after": rendered,
                                        **status,
                                    }
                                )
            levels.append(
                {
                    "level": level,
                    "allowed": reason is None,
                    "reason": reason,
                    "attributes": attributes,
                    "description": "\n".join(dict.fromkeys(text)),
                    "trait_changes": traits,
                    "talent_changes": talent_changes,
                }
            )
        modules.append(
            {
                "id": key,
                "name": data["name"],
                "special": bool(data["raw"]["isSpecialEquip"]),
                "levels": levels,
            }
        )
    return {
        "name": entry["name"],
        "description": plain(entry.get("description")),
        "max_levels": entry["max_levels"],
        "skills": skills,
        "modules": modules,
        "talents": talents,
        "attributes": operator_attributes(operator, entry, catalog, modules),
        "skill_id": skill_identity(catalog, operator),
    }
