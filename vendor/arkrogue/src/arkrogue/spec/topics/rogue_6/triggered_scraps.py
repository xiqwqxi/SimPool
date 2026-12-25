"""Resolve this battle's scrap effects from the inventory before movement."""

SCRAPS = {
    "rogue_6_scrap_P_01": {"name": "白模鸟", "attack_speed": 50},
    "rogue_6_scrap_P_04": {"name": "涂装黎博利", "attack_speed": 35},
}
WHITE_FISH = "rogue_6_scrap_P_03"
HEART_GRASS = "rogue_6_scrap_G_17"
DUEL_NODE = 262144
RULE_SET = "rl06-triggered-scraps-2026-11-05-v3"


def scrap_entry_effects(entry, definitions, *, node_type, hunting):
    if entry is None:
        entry = {}
    elif type(entry) is not dict:
        raise ValueError("本场零件输入必须为对象")
    move = entry.get("used_move_scrap", False)
    items = entry.get("scrap_items")
    if move is not None and type(move) is not bool:
        raise ValueError("使用加工品进入本场必须为明确的是或否")
    if items is not None and (
        type(items) is not dict
        or any(
            key not in definitions or type(count) is not int or not 1 <= count <= 99
            for key, count in items.items()
        )
    ):
        raise ValueError("移动前零件明细包含未知零件或无效件数")
    if not hunting and move is None:
        raise ValueError("请在入场状态确认本场是否使用加工品进入")
    if items is None:
        if (move and not hunting) or (entry.get("scrap_inventory") or {}).get("count"):
            raise ValueError("请在零件箱确认零件明细，以核对本场零件效果")
        items = {}
    # RoguelikeDuelGameMode.OnApplyingGlobalModifier cancels life point changes.
    heart_grass = items.get(HEART_GRASS, 0) if node_type != DUEL_NODE else 0
    if not move or hunting:
        return [], 0, heart_grass
    triggered = [
        {"id": key, "count": items[key]}
        for key in SCRAPS
        if key in items and definitions[key]["node"] & node_type
    ]
    shield = (
        3 * items[WHITE_FISH]
        if WHITE_FISH in items and definitions[WHITE_FISH]["node"] & node_type
        else 0
    )
    return triggered, shield, heart_grass
