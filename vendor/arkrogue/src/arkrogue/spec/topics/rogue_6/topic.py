"""Black Forest specification fields and battle diagnostics."""

from collections import Counter
from functools import cache
from arkrogue.spec.battle_configuration import catalog_collection

import copy
import json
from pathlib import Path

from arkrogue.core.contracts import TopicResources

from arkrogue.spec.topics.rogue_6.box_layout import compile_boxes
from arkrogue.spec.battle_configuration import ENTRY_SCHEMA
from arkrogue.spec.topics.rogue_6.exploration_context import region_kind
from arkrogue.spec.relic_inputs import relic_inputs
from arkrogue.spec.topics import shared
from arkrogue.spec.topics.rogue_6.triggered_scraps import SCRAPS, WHITE_FISH
from arkrogue.spec.topics.rogue_6.validation import (
    _exploration_state,
    inventory_value_required,
)
from arkrogue.spec.stage_selection import resolve_stage_selection
from .stages import RELIC_STAGE_RULES, final_stage_id
from .relic_rules import relic_rules as relic_rules
from .summary import (
    battle_squad_description,
    relic_estimated_effect as relic_estimated_effect,
    summarize as summarize,
)

from arkrogue.spec.diagnostics import issue, pointer


from arkrogue.spec.compiler import (
    resolve_name,
    resolve_stage,
    _operators,
    _selection,
    has_hunting_variant,
)
from .validation import default_topic_options as default_topic_options
from .entry import expand as expand
from .catalog_views import catalog_rows as catalog_rows, stage_summary as stage_summary


squad_description = battle_squad_description

ID = "rogue_6"
DEFAULT_STAGE_ID = "ro6_n_1_2"
DEFAULT_INITIAL_STATE = {
    "initialHp": 8,
    "initialMaxHp": 8,
    "initialShield": 0,
    "initialGold": 8,
    "initialPopulation": 6,
}
NAME = "沉沦者的黑流树海"


def _duel_roots(topic):
    directory = f"ui/rogueliketopic/topics/{topic}/roguelikeduel/"
    return tuple(
        directory + name
        for name in (
            "roguelike_duel_ui_plugin",
            "roguelike_duel_camera_plugin",
            "panel_battle_start",
            "panel_battle_result",
        )
    ) + ("ui/rogueliketopic/topics/rogue_4/roguelikeduel/roguelike_duel_camera_plugin",)


resources = TopicResources(
    (
        "ui/rogueliketopic/topics/rogue_battle_topic_holder",
        "ui/rogueliketopic/topics/rogue_6/rogue_plugin",
    ),
    _duel_roots(ID),
)


def _exploration(value, catalog, diagnostics):
    settings = {
        "difficulty_id": None,
        "zone_id": None,
        "main_weather_id": None,
        "sub_weather_id": None,
        "floor": None,
        "zone_index": None,
        "normal_zone_visits": None,
        "in_weather": False,
        "is_weather_source": False,
        "variations": [],
        "developments": [],
        **value,
    }
    grade = settings.pop("grade", None)
    if grade is not None:
        grades = [
            key
            for key, row in catalog.data.get("extensions", {})
            .get("exploration", {})
            .get("difficulties", {})
            .items()
            if row["definition"]
            and row["definition"]["modeDifficulty"] == 2
            and row["definition"]["grade"] == grade
        ]
        if len(grades) != 1:
            diagnostics.add(
                "/topic/exploration/grade", "当前目录没有唯一匹配的保密等级"
            )
        else:
            settings["difficulty_id"] = grades[0]
    if not settings["in_weather"]:
        settings["is_weather_source"] = False
    diagnostics.check(
        "/topic/exploration",
        lambda: _exploration_state(
            settings,
            catalog,
            report=lambda field, message: diagnostics.add(
                "/topic/exploration" + ("/" + field if field else ""), message
            ),
        ),
    )
    return settings


def _selections(spec, catalog, diagnostics):
    data = catalog.data
    squad = None
    if spec.get("squad") is not None and diagnostics.usable("/squad"):
        squad = diagnostics.check(
            "/squad",
            lambda: _selection(
                spec["squad"], catalog_collection(data, "squads"), "/squad"
            ),
        )
        if squad is not None:
            diagnostics.check(
                "/squad",
                lambda: shared._item(
                    squad,
                    catalog_collection(data, "squads"),
                    "configuration.roguelike.squad",
                    squad=True,
                ),
            )
    relics = []
    if diagnostics.usable("/relics", subtree=False):
        for index, value in enumerate(spec.get("relics", [])):
            path = f"/relics/{index}"
            if diagnostics.usable(path):
                choice = diagnostics.check(
                    path,
                    lambda: _selection(value, catalog_collection(data, "relics"), path),
                )
                if choice is not None:
                    relics.append(choice)
    return squad, relics


def _targets(
    rows, path, definitions, field, catalog, diagnostics, *, name_fields=("name",)
):
    targets = []
    for index, row in enumerate(rows):
        item_path = f"{path}/{index}"
        if not diagnostics.usable(item_path):
            continue
        errors_before = len(diagnostics.errors)
        key = diagnostics.check(
            item_path,
            lambda: resolve_name(
                row[field],
                definitions,
                item_path + "/" + field,
                name_fields=name_fields,
            ),
        )
        operators = []
        for slot, value in enumerate(row["operators"]):
            target_path = f"{item_path}/operators/{slot}"
            operators.append(
                diagnostics.check(
                    target_path,
                    lambda: resolve_name(
                        value,
                        catalog_collection(catalog.data, "operators"),
                        target_path,
                    ),
                )
            )
        if len(diagnostics.errors) == errors_before:
            targets.append((index, {field: key, "operators": operators}))
    return targets


def _entry_targets(
    spec, entry, options, catalog, battle_operators, relics, diagnostics
):
    data = catalog.data
    value = spec.get("entry", {})
    if not isinstance(value, dict):
        value = {}
    valid_roster = isinstance(spec.get("operators"), list) and len(
        battle_operators
    ) == len(spec["operators"])
    relics_complete = isinstance(spec.get("relics", []), list) and len(relics) == len(
        spec.get("relics", [])
    )
    selected = [
        {**relic, "features": catalog_collection(data, "relics")[relic["id"]]["buffs"]}
        for relic in relics
    ]
    emergency_path = "/emergency_operators"
    if diagnostics.usable(emergency_path, subtree=False):
        slots = Counter(row["base_id"] for row in battle_operators)
        for index, value_id in enumerate(spec.get("emergency_operators", [])):
            path = f"{emergency_path}/{index}"
            if not diagnostics.usable(path):
                continue
            key = diagnostics.check(
                path,
                lambda: resolve_name(
                    value_id, catalog_collection(data, "operators"), path
                ),
            )
            if key is not None:
                options["emergency_operators"].append(key)
                if valid_roster and slots[key] <= 0:
                    diagnostics.add(
                        path, "该干员不在出战编队中，或标记次数超过实际编队人数"
                    )
                slots[key] -= 1
    for field, key, definitions, name_fields in (
        (
            "char_buffs",
            "id",
            data["theme_inputs"]["charBuffData"],
            ("name", "outerName"),
        ),
        ("random_targets", "relic_id", catalog_collection(data, "relics"), ("name",)),
    ):
        path = f"/entry/{field}"
        if not diagnostics.usable(path, subtree=False):
            continue
        rows = _targets(
            value.get(field, []),
            path,
            definitions,
            key,
            catalog,
            diagnostics,
            name_fields=name_fields,
        )
        seen = set()
        for index, row in rows:
            item_path = f"{path}/{index}"
            identifier = row[key]
            if identifier in seen:
                diagnostics.add(
                    item_path + "/" + key, "重复配置，请合并同一来源的受益干员"
                )
            seen.add(identifier)
            entry[field].append(row)
            if valid_roster and (field == "char_buffs" or relics_complete):
                if field == "char_buffs":
                    diagnostics.check(
                        item_path,
                        lambda: shared._entry_char_buffs(
                            [row], battle_operators, catalog, start_index=index
                        ),
                    )
                else:
                    diagnostics.check(
                        item_path,
                        lambda: shared._entry_random_targets(
                            [row], battle_operators, selected, start_index=index
                        ),
                    )


def _rogue_six(spec, catalog, diagnostics, stage_details):
    data = catalog.data
    options = default_topic_options()
    topic = spec.get("topic", {}) if diagnostics.usable("/topic", subtree=False) else {}
    selection = None
    if diagnostics.usable("/stage"):
        stage = spec["stage"]
        selection = diagnostics.check(
            "/stage",
            lambda: resolve_stage(
                stage["id"],
                data,
                hunting=topic.get("is_hunting")
                if diagnostics.usable("/topic/is_hunting")
                else None,
            ),
        )
    operators, battle_operators, warnings = _operators(spec, catalog, diagnostics)
    squad, relics = _selections(spec, catalog, diagnostics)
    if "exploration" in topic and diagnostics.usable("/topic/exploration"):
        options["exploration"] = _exploration(
            topic["exploration"], catalog, diagnostics
        )
    if "box_layout" in spec and diagnostics.usable("/box_layout"):
        options["box_layout"] = spec["box_layout"]
    if "wind_direction" in topic and diagnostics.usable("/topic/wind_direction"):
        options["wind_direction"] = topic["wind_direction"]
    if "scraps" in topic and diagnostics.usable("/topic/scraps"):
        scraps = topic["scraps"]
        for key in scraps["items"]:
            if key not in data.get("extensions", {}).get("scraps", {}):
                diagnostics.add(
                    pointer(("topic", "scraps", "items", key)),
                    "当前目录中没有该零件编号",
                )
        options.update(
            scrap_inventory={
                "count": sum(scraps["items"].values()),
                "limit": scraps["limit"],
                "value": scraps["value"],
            },
            scrap_items=scraps["items"],
            used_move_scrap=scraps.get("used_move_scrap", False),
        )
    entry = shared.empty_entry_state()
    if "special_enemies" in spec and diagnostics.usable("/special_enemies"):
        entry["special_enemies"] = spec["special_enemies"]
    _entry_targets(spec, entry, options, catalog, battle_operators, relics, diagnostics)
    initial = {
        "hp": 8,
        "max_hp": 8,
        "shield": 0,
        "gold": 8,
        "remain_population": 6,
    }
    values = spec.get("entry", {})
    if isinstance(values, dict):
        for key in initial:
            if key in values and diagnostics.usable(f"/entry/{key}"):
                initial[key] = values[key]
        if "initial_cost" in values and diagnostics.usable("/entry/initial_cost"):
            entry["initial_cost"] = values["initial_cost"]
    if (
        diagnostics.usable("/entry/hp")
        and diagnostics.usable("/entry/max_hp")
        and initial["hp"] > initial["max_hp"]
    ):
        diagnostics.add("/entry/hp", "目标生命值不能超过入场生命上限")
    if selection is not None:
        stage_id = resolve_stage_selection(data, selection)["stage_id"]
        stage_id = diagnostics.check(
            "/stage", lambda: final_stage_id(data, stage_id, relics)
        )
        if stage_id is not None:
            if "box_layout" in options:
                diagnostics.check(
                    "/box_layout",
                    lambda: compile_boxes(
                        options["box_layout"],
                        stage_id,
                        catalog,
                        stage_details=stage_details,
                    ),
                )
            if "special_enemies" in spec and diagnostics.usable("/special_enemies"):
                diagnostics.check(
                    "/special_enemies",
                    lambda: shared._entry_special_enemies(
                        entry["special_enemies"], stage_id, stage_details
                    ),
                )
    if (
        "wind_direction" in options
        and diagnostics.usable("/topic/exploration")
        and not (options["exploration"] or {}).get("in_weather")
    ):
        diagnostics.add("/topic/wind_direction", "仅在本场沙尘环境生效时可以指定风向")
    config = {
        "schema": ENTRY_SCHEMA,
        "material_version": data["material_version"],
        "topic_id": "rogue_6",
        "stage_selection": selection,
        "operators": operators,
        "roguelike": {
            **initial,
            "seed": spec.get("seed", 1),
            "entry": entry,
            "topic_options": options,
            "relics": relics,
            "squad": squad,
        },
    }
    return config, warnings


def _effect_warnings(spec, catalog, config, compiled):
    warnings = []
    topic = spec.get("topic", {})
    exploration = topic.get("exploration", {})
    requested_stage = resolve_stage_selection(catalog.data, config["stage_selection"])[
        "stage_id"
    ]
    actual_stage = compiled[0]["stage"]["id"]
    if requested_stage != actual_stage:
        relics_table = catalog_collection(catalog.data, "relics")
        stages_table = catalog_collection(catalog.data, "stages")
        actual_name = stages_table.get(actual_stage, {}).get("name", actual_stage)
        for relic_id, base, target in RELIC_STAGE_RULES:
            relic_name = relics_table.get(relic_id, {}).get("name", relic_id)
            if requested_stage == target and actual_stage == base:
                warnings.append(
                    issue(
                        "/stage",
                        "cli.stage_variant_relic_missing",
                        f"所选变体关卡需要携带「{relic_name}」，未携带时实际将进入基础关「{actual_name}」。",
                    )
                )
                break
            if requested_stage == base and actual_stage == target:
                warnings.append(
                    issue(
                        "/stage",
                        "cli.stage_variant_relic_active",
                        f"已携带「{relic_name}」，实际将自动进入变体关「{actual_name}」。",
                    )
                )
                break
    if not exploration.get("in_weather"):
        if "main_weather_id" in exploration:
            warnings.append(
                issue(
                    "/topic/exploration/main_weather_id",
                    "cli.weather_uncovered",
                    "本场未处于天气覆盖范围，所选实托邦效果不会生效。",
                )
            )
        if exploration.get("is_weather_source"):
            warnings.append(
                issue(
                    "/topic/exploration/is_weather_source",
                    "cli.weather_source_ignored",
                    "本场未处于天气覆盖范围，天气源标记未计入。",
                )
            )
    rogue = config["roguelike"]
    selected = rogue["entry"]
    bindings = {row["id"] for row in selected["char_buffs"]}
    targets = {row["relic_id"] for row in selected["random_targets"]}
    metadata = relic_inputs(
        catalog, rules=relic_rules, relic_ids=(row["id"] for row in rogue["relics"])
    )
    for index, (source, relic) in enumerate(
        zip(spec.get("relics", []), rogue["relics"])
    ):
        key = relic["id"]
        inputs = metadata[key]
        name = catalog_collection(catalog.data, "relics")[key]["name"]
        path = f"/relics/{index}"
        if inputs["counter"] and isinstance(source, str):
            warnings.append(
                issue(
                    path,
                    "cli.relic_counter_default",
                    f"「{name}」的{inputs['counter']}沿用默认层数 1，可用对象明确填写 layer。",
                )
            )
        if inputs["zone_into_buff"] and "zone_into_visits" not in exploration:
            warnings.append(
                issue(
                    "/topic/exploration/zone_into_visits",
                    "cli.relic_visits_missing",
                    f"「{name}」缺少累计入区次数，本场未计入该入区增益。",
                )
            )
        if inputs["binding"] and inputs["binding"] not in bindings:
            warnings.append(
                issue(
                    "/entry/char_buffs",
                    "cli.relic_binding_missing",
                    f"「{name}」缺少既有受益干员，本场未计入这项绑定增益。",
                )
            )
        if inputs["random_target"] and key not in targets:
            warnings.append(
                issue(
                    "/entry/random_targets",
                    "cli.relic_target_missing",
                    f"「{name}」未指定受益干员，本场交由原版随机选择。",
                )
            )
    if "scraps" not in topic and inventory_value_required(rogue, catalog):
        warnings.append(
            issue(
                "/topic/scraps",
                "cli.scrap_value_default",
                "当前分队或藏品需要零件库存估值，本场沿用默认值 0。",
            )
        )
    scraps = topic.get("scraps", {})
    hunting = compiled[0]["stage"]["is_hunting"]
    for key in scraps.get("items", {}):
        if key in SCRAPS or key == WHITE_FISH:
            if hunting or not scraps.get("used_move_scrap"):
                reason = "本场为追猎关卡" if hunting else "本场未使用加工品进入"
                name = catalog.data["extensions"]["scraps"][key]["name"]
                warnings.append(
                    issue(
                        pointer(("topic", "scraps", "items", key)),
                        "cli.scrap_not_triggered",
                        f"{reason}，零件「{name}」的移动触发效果不会生效。",
                    )
                )
    return warnings


def validate_compiled(spec, compiled, diagnostics):
    if "wind_direction" in spec.get("topic", {}) and not compiled[1]["wind_available"]:
        diagnostics.add("/topic/wind_direction", "仅在本场沙尘环境生效时可以指定风向")


def stage_hints(catalog, selection, details):
    return {
        "has_hunting_variant": has_hunting_variant(catalog, selection),
        "box_candidate_count": len(details.get("box_candidates", [])),
        "special_enemy_event_count": sum(
            bool(row["special"]) for row in details.get("events", [])
        ),
    }


def _effect_hints(spec, catalog, config, compiled, stage_details):
    topic = spec.get("topic", {})
    frozen, projection = compiled
    details = stage_details(frozen["stage"]["id"]) if stage_details is not None else {}
    map_hints = stage_hints(catalog.data, config["stage_selection"], details)
    exploration = frozen["roguelike"].get("exploration")
    checks = (
        (
            map_hints["box_candidate_count"] and "box_layout" not in spec,
            "/box_layout",
            "box_layout",
            "本场有原版宝箱候选格，可用 catalog stage 查询并填写 box_layout。",
        ),
        (
            map_hints["special_enemy_event_count"] and "special_enemies" not in spec,
            "/special_enemies",
            "special_enemies",
            "本场有随机特殊敌人事件，可用 catalog stage 查询并填写 special_enemies。",
        ),
        (
            map_hints["has_hunting_variant"] and not frozen["stage"]["is_hunting"],
            "/topic/is_hunting",
            "hunting_variant",
            "当前关卡可选择追猎变种，可将 topic.is_hunting 设为 true。",
        ),
        (
            projection["wind_available"] and "wind_direction" not in topic,
            "/topic/wind_direction",
            "wind_direction",
            "本场沙尘环境生效，可用 wind_direction 指定风向。",
        ),
        (
            exploration
            and region_kind(exploration, catalog.data) == "portal"
            and "variations" not in topic.get("exploration", {}),
            "/topic/exploration/variations",
            "portal_variation",
            "本场处于黑潭，可选择一项乌托邦效果。",
        ),
    )
    return [
        issue(path, "cli." + code, message)
        for show, path, code, message in checks
        if show
    ]


adapt_spec = _rogue_six
effect_warnings = _effect_warnings
effect_hints = _effect_hints
supports_stage_preview = True


_FIELDS = (
    (
        "/topic/is_hunting",
        "追猎",
        "关卡",
        "stage.hints.has_hunting_variant",
        "只在关卡有可用追猎变种时生效。",
    ),
    ("/topic/wind_direction", "风向", "天气", None, "只有沙尘天气生效时才能指定。"),
    ("/topic/exploration/grade", "保密等级", "探索", "exploration.grades", None),
    ("/topic/exploration/zone_id", "区域", "探索", "exploration.zones", None),
    ("/topic/exploration/floor", "楼层", "探索", None, None),
    ("/topic/exploration/zone_index", "区域序号", "探索", None, None),
    (
        "/topic/exploration/normal_zone_visits",
        "累计进入普通区域次数",
        "探索",
        None,
        "含本次进入，用于计算随经过普通区域递增的难度强化（黑潭不计）。",
    ),
    (
        "/topic/exploration/zone_into_visits",
        "获得藏品后进入区域次数",
        "探索",
        None,
        "仅携带“进入区域触发加成”类藏品（如襁褓巨龙）时需要填写。",
    ),
    (
        "/topic/exploration/region_kind",
        "区域类型",
        "探索",
        None,
        "普通区域或特殊/传送区域（如黑潭）；选择区域后自动对应。",
    ),
    (
        "/topic/exploration/main_weather_id",
        "实托邦理念",
        "天气",
        "exploration.main_weathers",
        None,
    ),
    (
        "/topic/exploration/sub_weather_id",
        "实托邦方针",
        "天气",
        "exploration.sub_weathers",
        None,
    ),
    (
        "/topic/exploration/in_weather",
        "天气覆盖",
        "天气",
        None,
        "当前节点处于实托邦覆盖范围内时开启。",
    ),
    (
        "/topic/exploration/is_weather_source",
        "位于天气源",
        "天气",
        None,
        "当前节点为实托邦源点时开启（需同时勾选天气覆盖）。",
    ),
    ("/topic/exploration/variations", "乌托邦", "探索", "exploration.variations", None),
    (
        "/topic/exploration/developments",
        "生命游戏",
        "探索",
        "exploration.developments",
        None,
    ),
    ("/topic/scraps/items", "零件与数量", "零件", "scraps", None),
    ("/topic/scraps/limit", "库存容量", "零件", None, None),
    ("/topic/scraps/value", "库存估值", "零件", None, None),
    ("/topic/scraps/used_move_scrap", "使用加工品进入", "零件", None, None),
)


@cache
def _topic_schema():
    return json.loads(Path(__file__).with_name("topic.schema.json").read_bytes())


def describe():
    return {
        "id": ID,
        "name": NAME,
        "capabilities": [
            "hunting",
            "exploration",
            "scraps",
            "wind_direction",
            "box_layout",
            "special_enemies",
        ],
        "catalog_extensions": ["exploration", "scraps"],
        "topic_schema": copy.deepcopy(_topic_schema()),
        "fields": [
            {
                "path": path,
                "label": label,
                "group": group,
                "source": source,
                "description": description,
            }
            for path, label, group, source, description in _FIELDS
        ],
    }


def normalize_profile_options(options, catalog):
    from .exploration_context import normalize_weather

    if options.get("exploration") is not None:
        options["exploration"] = normalize_weather(options["exploration"], catalog.data)
