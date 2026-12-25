"""Compile Black Forest entry choices once for previews and frozen input."""

from arkrogue.spec.battle_configuration import catalog_collection

import copy
from arkrogue.spec.battle_configuration import ConfigurationError, _integer, _reference
from arkrogue.spec.operator_pool import battle_entry
from arkrogue.spec.stage_selection import resolve_stage_selection
from .stages import final_stage_id, stage_context
from arkrogue.spec.topics.shared import (
    _item,
    empty_entry_state,
    shared_inputs,
    validate_header,
)
from arkrogue.spec.topics.rogue_6.effects import compile_background
from arkrogue.spec.topics.rogue_6.validation import (
    _exploration_state,
    compile_entry_state,
    validate_topic_options,
)


def expand(configuration, catalog, *, stage_details, allow_unknown_zone_visits=False):
    validate_header(
        configuration,
        catalog,
        optional=(
            "stage_id",
            "stage_selection",
            "operator_pool",
            "topic_id",
        ),
    )
    if ("stage_id" in configuration) == ("stage_selection" in configuration):
        raise ConfigurationError(
            "须且只能填写stage_id或stage_selection其中之一",
            code="configuration.stage_selection_conflict",
            path="stage_selection",
        )
    choice = None
    try:
        if "stage_selection" in configuration:
            choice = resolve_stage_selection(
                catalog.data, configuration["stage_selection"]
            )
        stage_id = choice["stage_id"] if choice else configuration["stage_id"]
        stage_id = final_stage_id(
            catalog.data,
            stage_id,
            configuration["roguelike"]["relics"],
        )
        stage = _reference(
            stage_id,
            catalog_collection(catalog.data, "stages"),
            "configuration.stage_id",
        )
        context = stage_context(
            catalog.data, stage_id, is_hunting=choice["is_hunting"] if choice else None
        )
    except ValueError as error:
        raise ConfigurationError(str(error)) from error
    elite, boss = stage["isElite"], stage["isBoss"]
    node_type = context["node_type"]
    difficulty = 2 if elite else 1
    if stage["difficulty"] != difficulty or (elite and boss):
        raise ConfigurationError("所选关卡的原版节点类型与难度字段不一致")
    operators, rogue, relics, squad = shared_inputs(configuration, catalog)
    options = rogue.get("topic_options", {})
    validate_topic_options(options)
    entry, topic_entry = compile_entry_state(
        (
            battle_entry(rogue["entry"], configuration, catalog)
            if "entry" in rogue
            else empty_entry_state()
        ),
        battle_entry(options, configuration, catalog),
        operators,
        relics,
        catalog,
        stage_id,
        stage_details=stage_details,
        operator_sources=configuration["operators"],
    )
    expanded = {
        "stage": {
            "id": stage["id"],
            "code": stage["code"],
            "name": stage["name"],
            "level_id": stage["levelId"],
            "difficulty": difficulty,
            "node_type": node_type,
            "category": context["category"],
            "is_hunting": context["is_hunting"],
            "node_context_source": context["node_context_source"],
            "node_context_note": context["node_context_note"],
            **(
                {"selection": copy.deepcopy(configuration["stage_selection"])}
                if choice
                else {}
            ),
        },
        "operators": operators,
        # This version's original RoguelikeTopicMode.NORMAL enum value is 2.
        "roguelike": {
            **copy.deepcopy(
                {key: value for key, value in rogue.items() if key != "topic_options"}
            ),
            "topic_id": "rogue_6",
            "mode": 2,
            "relics": relics,
            "squad": squad,
            "entry": entry,
            "topic_entry": topic_entry,
            **(
                {
                    "exploration": _exploration_state(
                        options["exploration"],
                        catalog,
                    )
                }
                if "exploration" in options
                else {}
            ),
        },
    }
    expanded_rogue = expanded["roguelike"]
    from arkrogue.spec.topics.rogue_6.triggered_scraps import scrap_entry_effects

    scrap_issues = []
    triggered, scrap_shield, heart_grass = [], 0, 0
    try:
        triggered, scrap_shield, heart_grass = scrap_entry_effects(
            options,
            catalog.data.get("extensions", {}).get("scraps", {}),
            node_type=node_type,
            hunting=context["is_hunting"],
        )
        shield = rogue["shield"] + scrap_shield
        _integer(shield, "roguelike.shield（计入白模鱼）")
        expanded_rogue["shield"] = shield
    except ValueError as error:
        scrap_issues.append(str(error))
    effect_projection = {}
    effects, issues = compile_background(
        expanded_rogue.get("exploration"),
        catalog.data,
        expanded_rogue,
        triggered=triggered,
        scrap_shield=scrap_shield,
        heart_grass=heart_grass,
        projection=effect_projection,
        resident_battle=context["category"] == "resident",
        allow_unknown_zone_visits=allow_unknown_zone_visits,
    )
    issues.extend(scrap_issues)
    if effects is not None:
        expanded_rogue["generated_effects"] = effects
        if "squad_upgrade" in effects:
            target = effects["squad_upgrade"]["to"]
            expanded_rogue["squad"] = _item(
                {"id": target, "layer": squad["layer"]},
                catalog_collection(catalog.data, "squads"),
                "configuration.roguelike.squad",
                squad=True,
            )
    wind_available = any(
        rune["key"] == "env_system_new"
        and any(
            pair["key"] == "key" and pair.get("valueStr") == "env_047_rogue6_storm"
            for pair in rune["blackboard"]
        )
        for rune in (effects or {}).get("runes", [])
    )
    if not wind_available:
        topic_entry.pop("wind_direction", None)
    projection = {
        "wind_available": wind_available,
        "triggered": triggered,
        "scrap_shield": scrap_shield,
        "heart_grass": heart_grass,
        "difficulty_effects": effect_projection.get(
            "difficulty_effects", {"outer_buffs": [], "runes": []}
        ),
    }
    return expanded, issues, projection
