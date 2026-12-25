"""Select directory fields used to configure one battle."""

from arkrogue.spec.catalog_views import catalog_rows as common_rows
from .summary import battle_squad_description
from .relic_rules import relic_rules
from .stages import RELIC_STAGE_RULES
from arkrogue.spec.descriptions import plain
from arkrogue.spec.topics.rogue_6.exploration_context import region_kind
from arkrogue.spec.topics.rogue_6.triggered_scraps import (
    HEART_GRASS,
    SCRAPS,
    WHITE_FISH,
)
from arkrogue.core.contracts import BOX_TYPES


def exploration_catalog(data):
    exploration = data["extensions"]["exploration"]
    grades = {
        definition["grade"]: (key, row)
        for key, row in exploration["difficulties"].items()
        if (definition := row["definition"]) and definition["modeDifficulty"] == 2
    }

    def rows(category, *, name="name", description="functionDesc", **fields):
        return [
            {
                "id": key,
                "name": row.get(name) or key,
                "description": plain(row.get(description)) if description else "",
                **{label: get_value(key, row) for label, get_value in fields.items()},
            }
            for key, row in category.items()
        ]

    char_buffs = [
        {
            "id": key,
            "name": row.get("outerName") or row.get("name") or key,
            "description": plain(row.get("functionDesc")),
        }
        for key, row in (data.get("theme_inputs") or {}).get("charBuffData", {}).items()
    ]

    return {
        "grades": [
            {
                "grade": grade,
                "difficulty_id": grades[grade][0] if grade in grades else None,
            }
            for grade in range(19)
        ],
        "grade_details": [
            {
                "grade": grade,
                "difficulty_id": grades[grade][0] if grade in grades else None,
                "weather_phase": (
                    (grades[grade][1].get("topic_extension") or {}).get(
                        "leftWeatherDesc"
                    )
                    if grade in grades
                    else None
                ),
                "description": (
                    plain((grades[grade][1].get("definition") or {}).get("ruleDesc"))
                    if grade in grades
                    else ""
                ),
            }
            for grade in range(19)
        ],
        "zones": rows(
            exploration["zones"],
            description="buffDescription",
            region_kind=lambda key, _: region_kind({"zone_id": key}, data),
        ),
        "main_weathers": rows(
            exploration["main_weathers"],
            phase=lambda _, row: row["levelName"],
            type=lambda _, row: row.get("type"),
        ),
        "sub_weathers": rows(exploration["sub_weathers"], min_grade=lambda *_: 6),
        "variations": rows(
            exploration["variations"], name="outerName", region_kind=lambda *_: "portal"
        ),
        "developments": rows(
            exploration["common_development"]["developments"],
            name="buffName",
            description=None,
            effects=lambda _, row: row.get("buffDisplayInfo") or [],
        ),
        "char_buffs": char_buffs,
    }


def _scraps(data):
    descriptions = {
        key: f"用加工品进入适用节点且本场不是追猎时，每件使我方攻击速度 +{row['attack_speed']}。"
        for key, row in SCRAPS.items()
    }
    descriptions[WHITE_FISH] = (
        "用加工品进入适用节点且本场不是追猎时，每件使入场护盾 +3。"
    )
    descriptions[HEART_GRASS] = "持有时每件使目标生命扣减量 +1，决斗关卡不生效。"
    return [
        {
            "id": key,
            "name": row["name"],
            "description": plain(row.get("usage")),
            "battle_trigger": descriptions.get(key),
            "node": row.get("node"),
        }
        for key, row in data.get("extensions", {}).get("scraps", {}).items()
    ]


def stage_summary(details):
    fields = ("id", "name", "level", "condition", "hidden_groups")
    enemies = [{key: row[key] for key in fields} for row in details["enemies"]]
    names = {row["id"]: row["name"] for row in enemies}
    return {
        "box_candidates": [
            {**box, "type_name": BOX_TYPES[box["type"]]}
            for box in details["box_candidates"]
        ],
        "events": [
            {**event, "enemy_name": names[event["enemy_id"]]}
            for event in details["events"]
        ],
        "hidden_groups": details["hidden_groups"],
        "enemies": enemies,
    }


def catalog_rows(kind, catalog):
    data = catalog.data
    if kind == "exploration":
        return exploration_catalog(data)
    if kind == "scraps":
        return _scraps(data)
    rows = common_rows(
        kind, catalog, rules=relic_rules, squad_description=battle_squad_description
    )
    if kind == "stages":
        relics = data.get("relics") or {}
        by_target = {
            target: {
                "id": relic_id,
                "name": relics[relic_id]["name"] if relic_id in relics else relic_id,
            }
            for relic_id, _, target in RELIC_STAGE_RULES
        }
        return [
            {**row, "required_relic": by_target[row["stage_id"]]}
            if row.get("stage_id") in by_target
            else row
            for row in rows
        ]
    return rows
