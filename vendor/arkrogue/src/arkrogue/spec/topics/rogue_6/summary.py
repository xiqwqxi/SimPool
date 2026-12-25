"""Describe the Black Forest effects shown in battle previews."""

from arkrogue.spec.descriptions import plain
from .triggered_scraps import SCRAPS


_BB_STAT_LABELS = (
    ("attack_speed", "攻击速度", False),
    ("atk", "攻击力", True),
    ("def", "防御力", True),
    ("max_hp", "生命值", True),
)


def _format_scaled_blackboard(buffs, stacks):
    parts = []
    for buff in buffs or ():
        bb = {
            row.get("key"): row.get("value")
            for row in (buff.get("blackboard") or ())
            if isinstance(row, dict) and isinstance(row.get("value"), (int, float))
        }
        for key, label, is_percent in _BB_STAT_LABELS:
            if key in bb and bb[key]:
                val = bb[key] * stacks
                if is_percent and abs(bb[key]) <= 2:
                    parts.append(f"{label} {val * 100:+g}%")
                else:
                    parts.append(f"{label} {val:+g}")
    return "、".join(parts)


def _step_from_blackboard(buffs):
    for buff in buffs or ():
        for row in buff.get("blackboard") or ():
            if (
                isinstance(row, dict)
                and row.get("key") in {"count", "step", "gold", "unit", "value"}
                and isinstance(row.get("value"), (int, float))
                and row["value"] > 0
            ):
                return row["value"]
    return None


def relic_estimated_effect(item, relic_input, rogue):
    """Estimate dynamic relic bonus from settled entry state and original blackboard."""
    if not isinstance(relic_input, dict):
        return None
    buffs = item.get("buffs") or ()
    entry = rogue.get("entry") or {}
    topic_entry = rogue.get("topic_entry") or {}
    scraps = topic_entry.get("scrap_inventory")
    if scraps is None:
        scraps = topic_entry.get("scraps") or {}

    if relic_input.get("state_driven"):
        gold = rogue.get("gold")
        if gold is None:
            gold = entry.get("gold") or 0
        gold = int(gold)
        step = _step_from_blackboard(buffs)
        if step:
            stacks = int(gold // step)
            bonus = _format_scaled_blackboard(buffs, stacks)
            if bonus:
                return f"当前 {gold} 源石锭（{stacks} 档）→ 预计 {bonus}"
        return f"按当前入场源石锭（{gold}）实时结算"

    inventory = relic_input.get("inventory")
    if inventory == "count":
        count = int(scraps.get("count") or 0)
        bonus = _format_scaled_blackboard(buffs, count)
        return (
            f"当前零件总数 {count} → 预计 {bonus}"
            if bonus
            else f"按当前零件总数（{count}）实时结算"
        )
    if inventory == "free":
        limit = int(scraps.get("limit") or 0)
        count = int(scraps.get("count") or 0)
        free = max(0, limit - count)
        bonus = _format_scaled_blackboard(buffs, free)
        return (
            f"当前零件空余格数 {free} → 预计 {bonus}"
            if bonus
            else f"按当前零件空余格数（{free}）实时结算"
        )
    if inventory == "value":
        value = int(scraps.get("value") or 0)
        step = _step_from_blackboard(buffs)
        if step:
            stacks = int(value // step)
            bonus = _format_scaled_blackboard(buffs, stacks)
            if bonus:
                return f"当前零件估值 {value}（{stacks} 档）→ 预计 {bonus}"
        return f"按当前零件总估值（{value}）实时结算"
    return None


def battle_squad_description(key, fallback=""):
    return {
        "rogue_6_band_7": "所有我方单位的攻击力、防御力和生命值各 +15%。",
        "rogue_6_band_22": "可同时部署人数 +2。",
    }.get(key, plain(fallback))


def summarize(configuration, catalog, compiled, sources):
    snapshot, projection = compiled
    rogue = snapshot["roguelike"]
    triggered = projection.get("triggered", [])
    shield = projection.get("scrap_shield", 0)
    heart_grass = projection.get("heart_grass", 0)
    scrap_preview = {"attack_speed": 0, "shield": 0}
    for row in triggered:
        recipe = SCRAPS[row["id"]]
        speed = row["count"] * recipe["attack_speed"]
        scrap_preview["attack_speed"] += speed
        sources.append(
            {
                "category": "零件触发",
                "name": recipe["name"],
                "description": f"本场触发 {row['count']} 件，我方攻击速度 +{speed}",
                "targets": [],
            }
        )
    scrap_preview["shield"] = shield
    if heart_grass:
        sources.append(
            {
                "category": "零件效果",
                "name": "恋心草",
                "description": f"持有 {heart_grass} 件，目标生命扣减量 +{heart_grass}",
                "targets": [],
            }
        )
        scrap_preview["life_point_loss_add"] = heart_grass
    if shield:
        sources.append(
            {
                "category": "零件触发",
                "name": "白模鱼",
                "description": f"入场护盾 +{shield}",
                "targets": [],
            }
        )

    exploration = rogue.get("exploration")
    if exploration:
        data = catalog.data["extensions"]["exploration"]
        if exploration["difficulty_id"] is not None:
            definition = data["difficulties"][exploration["difficulty_id"]][
                "definition"
            ]
            generated = projection["difficulty_effects"]
            descriptions = []
            for record in generated["runes"]:
                if record["key"] != "enemy_attribute_mul":
                    continue
                values = {
                    row["key"]: row.get("valueStr") or row["value"]
                    for row in record["blackboard"]
                }
                target = {"ELITE": "精英敌人", "BOSS": "首领"}.get(
                    values.get("enemy_level_type"), "敌人"
                )
                if record.get("enemy_db_id"):
                    continue
                attribute_labels = (
                    ("atk", "攻击"),
                    ("def", "防御"),
                    ("max_hp", "生命"),
                )
                attributes = "、".join(
                    f"{name} ×{values[key]:.4g}"
                    for key, name in attribute_labels
                    if key in values
                )
                if attributes:
                    descriptions.append(target + "：" + attributes)
            for record in generated["outer_buffs"]:
                values = {
                    row["key"]: row.get("valueStr") or row["value"]
                    for row in record["blackboard"]
                }
                if record["key"] == "level_char_limit_add":
                    descriptions.append(f"我方可同时部署人数 {values['value']:+g}")
            for row in catalog.data["extensions"]["exploration"][
                "difficulties"
            ].values():
                other = row["definition"]
                if (
                    other
                    and other["modeDifficulty"] == definition["modeDifficulty"]
                    and 11 <= other["grade"] <= definition["grade"]
                ):
                    descriptions.append(plain(other.get("ruleDesc")))
            sources.append(
                {
                    "category": "难度",
                    "name": f"保密等级 {definition['grade']}",
                    "description": "；".join(filter(None, descriptions))
                    or "此等级没有额外的战斗数值修正",
                    "targets": [],
                    "condition": f"累计进入普通区域 {exploration['normal_zone_visits']} 次"
                    if exploration["normal_zone_visits"] is not None
                    else "按本场难度生效",
                }
            )
        for field, category, label in [
            ("main_weather_id", "main_weathers", "实托邦"),
            ("sub_weather_id", "sub_weathers", "方针"),
        ]:
            key = exploration[field]
            if key:
                item = data[category][key]
                sources.append(
                    {
                        "category": label,
                        "name": " · ".join(
                            filter(None, [item["name"], item.get("levelName")])
                        ),
                        "description": plain(item.get("functionDesc")),
                        "targets": [],
                        "active": exploration["in_weather"]
                        if field == "main_weather_id"
                        else None,
                        "condition": "覆盖状态尚未指定"
                        if field == "main_weather_id"
                        and exploration["in_weather"] is None
                        else "探索收益由已填写的入场资源承接"
                        if field == "sub_weather_id"
                        else "本场处于对应理想域时生效",
                    }
                )
        for key in exploration["variations"]:
            item = data["variations"][key]
            sources.append(
                {
                    "category": "乌托邦",
                    "name": item.get("name") or item.get("outerName") or "区域变异",
                    "description": plain(item.get("functionDesc")),
                    "targets": [],
                }
            )
        for key in exploration["developments"]:
            item = data["common_development"]["developments"][key]
            labels = {
                "display_bat_attack": "我方攻击力",
                "display_bat_def": "我方防御力",
                "display_bat_max_hp": "我方生命值",
                "display_bat_char_limit": "可同时部署人数",
            }
            effects = [
                f"{labels[d['displayType']]} +{d['displayNum']:g}{'' if d['displayType'] == 'display_bat_char_limit' else '%'}"
                for d in item.get("buffDisplayInfo") or []
                if d["displayType"] in labels
            ]
            if not effects:
                continue
            sources.append(
                {
                    "category": "生命游戏",
                    "name": item["buffName"],
                    "description": "；".join(effects),
                    "targets": [],
                }
            )
    return {
        "preview_hidden_groups": dict.fromkeys(
            ("shsdgo", "shsdgo2", "shsdgo3", "shsdgo4")
        ),
        "scrap_preview": scrap_preview,
        "exploration": exploration,
        "topic_entry": rogue.get("topic_entry", {}),
    }
