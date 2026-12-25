"""Resolve the player-facing stage hierarchy against a prepared catalog."""


def normalize_stage_selection(catalog, selection):
    """Normalize saved incident choices without changing their map identities."""
    if (
        type(selection) is not dict
        or selection.get("category") != "hunting"
        or type(selection.get("group_id")) is not str
    ):
        return selection
    group = catalog["stage_selection"]["groups"].get(selection.get("group_id"))
    if not group or group["category"] != "event":
        return selection
    result = {**selection, "category": "event"}
    matches = [
        option
        for option in group["options"]
        if option["variant"] == selection.get("variant")
        and option["difficulty"] == selection.get("difficulty")
    ]
    if len(matches) == 1:
        result["is_hunting"] = matches[0]["is_hunting"]
    return result


def stage_choices(
    catalog,
    *,
    layer=None,
    category=None,
    group_id=None,
    difficulty=None,
    is_hunting=None,
    variant=None,
):
    data = catalog["stage_selection"]
    groups = list(data["groups"].values())
    if layer is None:
        if any(
            value is not None
            for value in (category, group_id, difficulty, is_hunting, variant)
        ):
            raise ValueError("请先选择地图层级")
        return {
            "step": "layer",
            "items": [
                {"id": key, "name": name} for key, name in data["layers"].items()
            ],
        }
    if layer not in data["layers"]:
        raise ValueError("未知地图层级")
    groups = [g for g in groups if layer in g["layers"] or "cross_layer" in g["layers"]]
    if category is None:
        if any(
            value is not None for value in (group_id, difficulty, is_hunting, variant)
        ):
            raise ValueError("请先选择关卡类型")
        return {
            "step": "category",
            "items": [
                {"id": key, "name": name}
                for key, name in data["categories"].items()
                if any(g["category"] == key for g in groups)
            ],
        }
    groups = [g for g in groups if g["category"] == category]
    if group_id is None:
        if any(value is not None for value in (difficulty, is_hunting, variant)):
            raise ValueError("请先选择关卡")
        return {
            "step": "stage",
            "items": [{"id": g["id"], "name": g["name"]} for g in groups],
        }
    group = next((g for g in groups if g["id"] == group_id), None)
    if group is None:
        raise ValueError("该地图层级和类型中没有所选关卡")
    options = list(group["options"])
    # 没有专用追猎版本的领袖，沿用该地图并保留节点外事件上下文。
    if (
        category == "boss"
        and options
        and all("is_hunting" in o for o in options)
        and not any(o["is_hunting"] for o in options)
    ):
        options += [{**o, "is_hunting": True} for o in options]
    options = [
        o
        for o in options
        if (difficulty is None or o["difficulty"] == difficulty)
        and (is_hunting is None or o.get("is_hunting") == is_hunting)
        and (variant is None or o["variant"] == variant)
    ]
    return {"step": "variant", "items": options}


def resolve_stage_selection(catalog, selection):
    required = {"layer", "category", "group_id", "difficulty"}
    if (
        type(selection) is not dict
        or set(selection) - required - {"variant", "is_hunting"}
        or required - set(selection)
    ):
        raise ValueError(
            "stage_selection须填写 layer/category/group_id/difficulty，可选 is_hunting 和 variant"
        )
    if selection["difficulty"] not in ("normal", "emergency") or (
        "is_hunting" in selection and type(selection["is_hunting"]) is not bool
    ):
        raise ValueError(
            "stage_selection难度须为normal/emergency，is_hunting须为布尔值"
        )
    if any(type(selection[k]) is not str for k in ("layer", "category", "group_id")):
        raise ValueError("stage_selection层级、类型与关卡编号须为字符串")
    if "variant" in selection and type(selection["variant"]) is not str:
        raise ValueError("stage_selection.variant须为字符串")
    selection = normalize_stage_selection(catalog, selection)
    options = stage_choices(catalog, **selection)["items"]
    if len(options) != 1:
        if not options:
            raise ValueError("所选关卡没有对应的难度／追猎／地图变种")
        raise ValueError(
            "所选关卡有多个地图变种，请明确填写variant："
            + ", ".join(o["variant"] for o in options)
        )
    return options[0]
