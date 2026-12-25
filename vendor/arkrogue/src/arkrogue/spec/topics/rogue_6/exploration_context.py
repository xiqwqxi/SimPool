"""Resolve fixed-version weather stages and explicit region context."""

import copy


def weather_phase(exploration, catalog):
    definition = catalog["extensions"]["exploration"]["difficulties"].get(
        (exploration or {}).get("difficulty_id"), {}
    )
    return (definition.get("topic_extension") or {}).get("leftWeatherDesc")


def normalize_weather(exploration, catalog):
    result = copy.deepcopy(exploration)
    if type(result) is not dict:
        return result
    rows = catalog["extensions"]["exploration"]["main_weathers"]
    selected = rows.get(result.get("main_weather_id"))
    phase = weather_phase(result, catalog)
    if selected and phase in {"早期", "中期", "晚期"}:
        match = next(
            (
                row
                for row in rows.values()
                if row["type"] == selected["type"] and row["levelName"] == phase
            ),
            None,
        )
        if match:
            result["main_weather_id"] = match["id"]
    return result


def region_kind(exploration, catalog):
    value = exploration or {}
    zone = value.get("zone_id")
    if zone in catalog["extensions"]["exploration"]["zones"]:
        return (
            "portal"
            if zone in catalog["extensions"]["exploration"]["portal_zone_ids"]
            else "normal"
        )
    return value.get("region_kind")


def field_applicability(exploration, catalog):
    """Use the same context for sandbox visibility and effective battle inputs."""
    value = exploration or {}
    difficulty = catalog["extensions"]["exploration"]["difficulties"].get(
        value.get("difficulty_id"), {}
    )
    grade = (difficulty.get("definition") or {}).get("grade")
    main = weather_phase(value, catalog) != "无"
    return {
        "main_weather_id": main,
        "sub_weather_id": grade is None or grade >= 6,
        "in_weather": main and bool(value.get("main_weather_id")),
        "is_weather_source": main and bool(value.get("main_weather_id")),
        "variations": region_kind(value, catalog) != "normal",
    }
