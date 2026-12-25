"""Resolve original box candidates to fixed-version original token and branch recipes."""

from arkrogue.spec.battle_configuration import catalog_collection

from arkrogue.core.contracts import BOX_TYPES


def compile_boxes(value, stage_id, catalog, *, stage_details=None):
    if value is None:
        return None
    if type(value) is not dict or set(value) != {"stage_id", "boxes"}:
        raise ValueError("宝箱布局需要关卡编号和宝箱列表")
    if value["stage_id"] != stage_id:
        raise ValueError("宝箱布局属于其他地图，请恢复或重新配置")
    if type(value["boxes"]) is not list:
        raise ValueError("宝箱布局必须为列表")
    if not value["boxes"]:
        return {"stage_id": stage_id, "boxes": [], "replace_types": sorted(BOX_TYPES)}
    if stage_details is None:
        raise ValueError("宝箱布局需要当前关卡的原版地图资料")
    current = stage_details(stage_id)
    candidates = {
        (row["type"], row["row"], row["col"]): row for row in current["box_candidates"]
    }
    result = []
    used_positions = set()
    used_groups = set()
    for row in value["boxes"]:
        if type(row) is not dict or set(row) != {"type", "row", "col"}:
            raise ValueError("宝箱需要类型、行和列")
        kind, y, x = row["type"], row["row"], row["col"]
        if type(kind) is not str or kind not in BOX_TYPES:
            raise ValueError("未知宝箱类型")
        candidate = (
            candidates.get((kind, y, x)) if type(y) is int and type(x) is int else None
        )
        if candidate is None:
            raise ValueError(f"{BOX_TYPES[kind]}在行 {y} 列 {x} 没有同场原版候选")
        group = candidate["exclusive_group"]
        if (y, x) in used_positions or (group is not None and group in used_groups):
            raise ValueError(f"行 {y} 列 {x} 的宝箱与已摆放宝箱互斥")
        used_positions.add((y, x))
        if group is not None:
            used_groups.add(group)
        field = candidate["field"]
        token = next(
            t
            for t in current["geometry"][field]["tokenInsts"]
            if t["alias"] == candidate["alias"]
        )
        branch = next(
            (
                p["valueStr"]
                for p in token.get("overrideSkillBlackboard") or []
                if p["key"] == "branch_id"
            ),
            "",
        )
        enemies = []
        if branch:
            for phase in current["geometry"]["branches"][branch]["phases"]:
                for action in phase["actions"]:
                    ref = next(
                        (
                            e
                            for e in current["enemy_references"]
                            if e["id"] == action["key"]
                        ),
                        None,
                    )
                    if ref is None:
                        raise ValueError("宝箱分支的敌人来源尚未确定")
                    enemies.append(
                        {
                            "id": ref["id"],
                            "level": ref["level"],
                            "use_db": ref["useDb"],
                            "override": ref["override"],
                        }
                    )
        result.append(
            {
                **row,
                "source_level_id": catalog_collection(catalog.data, "stages")[stage_id][
                    "levelId"
                ],
                "source_field": field,
                "source_alias": token["alias"],
                "branch_id": branch,
                "enemies": enemies,
                "phase": token["inst"]["phase"],
                "skill_index": token["skillIndex"],
                "skill_level": token["mainSkillLvl"],
            }
        )
    return {"stage_id": stage_id, "boxes": result, "replace_types": sorted(BOX_TYPES)}
