"""Describe the Black Forest relic counters and original binding sources."""

COUNTERS = {
    "圆石祭坛": "已有永久加成层数",
    "仇名录": "累计击杀数",
    "佣兵的饰物": "已有加成层数",
    "厄运火杆": "已完成居民作战次数",
    "“鸡尾酒针”": "已触发追猎次数",
    "探测先锋": "已完成追猎次数",
    "襁褓巨龙": "获得后已进入区域次数",
}

# The source grants one operator per acquisition. Existing bindings can include
# earlier acquisitions and remain independent of the currently held relic.
SOURCE_PROFESSIONS = {
    "rogue_6_from_relic_1": (512, "先锋"),
    "rogue_6_from_relic_2": (32, "术师"),
    "rogue_6_from_relic_3": (1, "近卫"),
    "rogue_6_from_relic_4": (4, "重装"),
    "rogue_6_from_relic_5": (2, "狙击"),
    "rogue_6_from_relic_6": (8, "医疗"),
    "rogue_6_from_relic_7": (64, "特种"),
    "rogue_6_from_relic_8": (16, "辅助"),
}


def relic_rules(row, binding):
    profession = SOURCE_PROFESSIONS.get(binding)
    return {
        "counter": COUNTERS.get(row["name"]),
        "binding_source": {
            "profession": profession[0] if profession else None,
            "count": 2 if binding == "rogue_6_from_relic_15" else 1,
            "description": (
                f"每次获得时选择一名{profession[1]}干员；既有绑定可以保留多次获得的结果。"
                if profession
                else "获得时随机选择两名干员；此处选择已形成的受益者。"
                if binding == "rogue_6_from_relic_15"
                else "每次来源作用于一名干员；此处选择已形成的受益者。"
            ),
        }
        if binding
        else None,
        "inventory": {
            "悲伤的红": "count",
            "空床": "free",
            "树海贵宾套餐": "value",
        }.get(row["name"]),
        "state_driven": row["name"] == "金酒之杯",
    }
