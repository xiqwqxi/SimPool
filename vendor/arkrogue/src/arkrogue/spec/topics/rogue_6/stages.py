"""Resolve the Black Forest map variants and original entry node context."""

from arkrogue.spec.battle_configuration import catalog_collection

RELIC_STAGE_ITEM = "rogue_6_relic_final_7"
RELIC_STAGE_BASES = frozenset(
    f"ro6_b_{i}{suffix}" for i in (1, 2, 3) for suffix in ("", "_b")
)
RELIC_STAGE_RULES = [
    (RELIC_STAGE_ITEM, base, base + "_dlc1") for base in sorted(RELIC_STAGE_BASES)
] + [("rogue_6_relic_final_10", "ro6_b_7", "ro6_b_7_b")]


def final_stage_id(catalog, stage_id, relics):
    """Resolve the map variant using relic possession."""
    for relic, base, target in RELIC_STAGE_RULES:
        if stage_id in (base, target):
            selected = target if any(row.get("id") == relic for row in relics) else base
            if selected not in catalog_collection(catalog, "stages"):
                raise ValueError("当前版本缺少藏品对应的首领关卡：" + selected)
            return selected
    return stage_id


def stage_effects(stage_id, relics, catalog):
    held = {row.get("id") for row in relics or []}
    return [
        {
            "relic_id": relic,
            "relic_name": catalog_collection(catalog, "relics")[relic]["name"],
        }
        for relic, _, target in RELIC_STAGE_RULES
        if target == stage_id and relic in held
    ]


def stage_context(catalog, stage_id, *, is_hunting=None):
    """Derive the entry context independently from the map's own difficulty."""
    entry = catalog["stage_selection"]["entries"][stage_id]
    hunting = entry["is_hunting"] if is_hunting is None else is_hunting
    category = entry["category"]
    stage = catalog_collection(catalog, "stages")[stage_id]
    if hunting:
        node_type = 0
    elif category == "duel":
        node_type = 262144
    elif category == "stronghold":
        node_type = 134217728
    elif category == "shop":
        node_type = 4096
    elif category in ("treasure", "challenge", "event"):
        node_type = 32
    elif category == "resident":
        node_type = 0
    else:
        node_type = 4 if stage["isBoss"] else 2 if stage["isElite"] else 1
    reconstructed = hunting or category in (
        "resident",
        "stronghold",
        "shop",
        "treasure",
        "challenge",
        "event",
    )
    return {
        "category": category,
        "is_hunting": hunting,
        "node_type": node_type,
        "node_context_source": "prts_reconstruction"
        if reconstructed
        else "original_entry",
        "node_context_note": "按PRTS节点外语义使用NONE，原版追猎元数据未取得，不能视为等价记录"
        if hunting
        else "按PRTS节点类别独立映射，未取得逐关原版入场记录"
        if reconstructed
        else None,
    }
