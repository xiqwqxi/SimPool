"""Validate Black Forest relics, entry choices and exploration parameters."""

from arkrogue.spec.battle_configuration import catalog_collection

from arkrogue.spec.battle_configuration import (
    ConfigurationError,
    _object,
    _integer,
    _reference,
    _list,
)
from arkrogue.spec.topics import shared


def validate_topic_options(options):
    path = "roguelike.topic_options"
    _object(
        options,
        ("scrap_inventory", "emergency_operators"),
        path,
        optional=(
            "used_move_scrap",
            "scrap_items",
            "wind_direction",
            "box_layout",
            "exploration",
            "setup",
        ),
    )


def compile_entry_state(
    value,
    options,
    operators,
    relics,
    catalog,
    stage_id,
    *,
    stage_details,
    operator_sources=None,
):
    from arkrogue.spec.topics.rogue_6.box_layout import compile_boxes

    path = "roguelike.topic_options"
    inventory = options["scrap_inventory"]
    _object(inventory, ("count", "limit", "value"), path + ".scrap_inventory")
    for key, number in inventory.items():
        if (
            key == "value"
            and number is None
            and not inventory_value_required({"relics": relics}, catalog)
        ):
            continue
        _integer(number, f"{path}.scrap_inventory.{key}")
    emergency = shared.emergency_operator_targets(
        options["emergency_operators"], operators, path + ".emergency_operators"
    )
    entry = shared.compile_entry_state(
        value,
        operators,
        relics,
        catalog,
        stage_id,
        stage_details=stage_details,
        operator_sources=operator_sources,
    )
    wind = options.get("wind_direction")
    if wind not in (None, "UP", "RIGHT", "DOWN", "LEFT"):
        raise ConfigurationError(
            "风向必须为上、右、下、左对应的原版方向", path=path + ".wind_direction"
        )
    try:
        boxes = compile_boxes(
            options.get("box_layout"), stage_id, catalog, stage_details=stage_details
        )
    except (OSError, ValueError) as error:
        raise ConfigurationError(str(error), path=path + ".box_layout") from error
    return {
        "emergency_operators": emergency,
        **entry,
        **({"box_layout": boxes} if boxes is not None else {}),
    }, {
        "scrap_inventory": dict(inventory),
        **({"wind_direction": wind} if wind is not None else {}),
    }


def default_topic_options():
    return {
        "scrap_inventory": {"count": 0, "limit": 0, "value": 0},
        "emergency_operators": [],
        "used_move_scrap": False,
        "scrap_items": {},
        "exploration": None,
    }


def inventory_value_required(rogue, catalog):
    """Only the fixed-version inventory-value battle buff consumes this value."""
    selected = list(rogue["relics"])
    if rogue.get("squad"):
        selected.append(rogue["squad"])
    return any(
        feature["key"] == "global_buff_normal"
        and any(
            pair["key"] == "key"
            and pair.get("valueStr") == "rogue_6_relic_inventory_value"
            for pair in feature["blackboard"]
        )
        for item in selected
        for feature in (
            catalog_collection(catalog.data, "relics").get(item["id"])
            or catalog_collection(catalog.data, "squads")[item["id"]]
        )["buffs"]
    )


def has_zone_into_buff(relics, catalog):
    if type(relics) is not list:
        return False
    return any(
        feature["key"] == "zone_into_buff"
        for item in relics
        if type(item) is dict and type(item.get("id")) is str
        for feature in catalog_collection(catalog.data, "relics")
        .get(item["id"], {})
        .get("buffs", [])
    )


def _exploration_state(value, catalog, *, report=None):
    """Validate requested context without inventing its combat effect records."""
    if value is None:
        return None
    path = "roguelike.topic_options.exploration"
    references = {
        "difficulty_id": "difficulties",
        "zone_id": "zones",
        "main_weather_id": "main_weathers",
        "sub_weather_id": "sub_weathers",
    }
    positions = {"floor": 1, "zone_index": 0, "normal_zone_visits": 0}
    flags = ("in_weather", "is_weather_source")
    selections = ("variations", "developments")
    _object(
        value,
        (*references, *positions, *flags, *selections),
        path,
        optional=("region_kind", "zone_into_visits"),
    )
    entries = catalog.data.get("extensions", {}).get("exploration")

    def reject(field, message):
        if report is None:
            raise ConfigurationError(message, path=f"{path}.{field}" if field else path)
        report(field, message)

    if type(entries) is not dict:
        reject("", f"{path} 需要重新生成包含探索资料的正式目录")
        return None
    invalid = set()
    for field, category in references.items():
        if value[field] is not None:
            try:
                _reference(value[field], entries[category], path + "." + field)
            except ConfigurationError as error:
                if report is None:
                    raise
                invalid.add(field)
                reject(field, str(error))
    for field, minimum in {**positions, "zone_into_visits": 0}.items():
        if value.get(field) is not None:
            _integer(value[field], path + "." + field, minimum)
    for field in flags:
        if value[field] is not None and type(value[field]) is not bool:
            raise ConfigurationError(f"{path}.{field} 必须是布尔值或 null")
    choices = {
        "variations": entries["variations"],
        "developments": entries["common_development"]["developments"],
    }
    for field, definitions in choices.items():
        _list(value[field], path + "." + field)
        seen = set()
        for index, key in enumerate(value[field]):
            try:
                _reference(key, definitions, f"{path}.{field}[{index}]")
            except ConfigurationError as error:
                if report is None:
                    raise
                reject(f"{field}/{index}", str(error))
                continue
            if key in seen:
                reject(f"{field}/{index}", f"{path}.{field} 重复配置：{key}")
            seen.add(key)
    from arkrogue.spec.topics.rogue_6.exploration_context import (
        normalize_weather,
        region_kind,
        weather_phase,
    )

    selected_kind = value.get("region_kind")
    if selected_kind not in (None, "normal", "portal"):
        reject("region_kind", f"{path}.region_kind 区域类型无效")
    if (
        selected_kind
        and value["zone_id"]
        and "zone_id" not in invalid
        and selected_kind != region_kind(value, catalog.data)
    ):
        reject("region_kind", "区域类型与已读取区域不一致，请重新选择区域")
    if len(value["variations"] or []) > 1:
        reject("variations", "乌托邦只能选择一个，请选择需要保留的效果")
    if (
        value["variations"]
        and "zone_id" not in invalid
        and region_kind(value, catalog.data) != "portal"
    ):
        reject("variations", "乌托邦仅在黑潭区域生效，请先选择黑潭区域或清除乌托邦")
    if value["main_weather_id"] and not invalid.intersection(
        {"difficulty_id", "main_weather_id"}
    ):
        phase = weather_phase(value, catalog.data)
        if phase == "无":
            reject("main_weather_id", "当前保密等级不启用实托邦，请清除理念选择")
        elif phase not in {"早期", "中期", "晚期"}:
            reject("main_weather_id", "请先选择整体难度，以确定实托邦阶段")
    definition = (
        entries["difficulties"].get(value["difficulty_id"], {}).get("definition")
    )
    if value["sub_weather_id"] and not invalid.intersection(
        {"difficulty_id", "sub_weather_id"}
    ):
        if not definition:
            reject("sub_weather_id", "请先选择整体难度，以确定实托邦方针是否启用")
        elif definition["grade"] < 6:
            reject("sub_weather_id", "实托邦方针从保密等级6开始启用，请清除方针选择")
    return normalize_weather(value, catalog.data)
