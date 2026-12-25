"""Validate selected operator talents against supplied catalog definitions."""


def validate_masters(selected, catalog):
    rows = selected.get("battle_masters", [])
    if type(rows) is not list:
        raise ValueError("战斗精通必须为列表")
    if not rows:
        return []
    definitions = catalog.master_definitions()
    result, seen = [], set()
    for row in rows:
        if (
            type(row) is not dict
            or set(row) != {"id", "level"}
            or type(row["id"]) is not str
        ):
            raise ValueError("战斗精通记录无效")
        definition = definitions.get(row["id"])
        if (
            not definition
            or definition["charId"] != selected["id"]
            or row["id"] in seen
        ):
            raise ValueError("战斗精通不属于该干员或记录重复")
        if type(row["level"]) is not int or row["level"] not in {
            c["level"] for c in definition["candidates"]
        }:
            raise ValueError("战斗精通等级不在原版目录中")
        seen.add(row["id"])
        result.append(dict(row))
    return result
