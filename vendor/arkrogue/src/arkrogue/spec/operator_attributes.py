"""Display-only attributes from the fixed client's character and equipment data."""

from arkrogue.spec.battle_configuration import catalog_collection

import struct


# Original AttributeType, AttributesData field and equipment blackboard key.
FIELDS = {
    0: ("maxHp", "max_hp"),
    1: ("atk", "atk"),
    2: ("def", "def"),
    3: ("magicResistance", "magic_resistance"),
    4: ("cost", "cost"),
    5: ("blockCnt", "block_cnt"),
    7: ("attackSpeed", "attack_speed"),
    21: ("respawnTime", "respawn_time"),
}
FLOAT_FIELDS = {"magicResistance", "attackSpeed"}


def _single(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def _display_value(field, value):
    return _single(value) if field in FLOAT_FIELDS else round(value)


def _interpolate(frames, position, field):
    lower = frames[0]
    for upper in frames:
        if position <= upper["level"]:
            start = lower["data"][field] or 0
            if lower is upper:
                return start
            stop = upper["data"][field] or 0
            fraction = _single(
                (position - lower["level"]) / (upper["level"] - lower["level"])
            )
            value = _single(start + _single(_single(stop - start) * fraction))
            return _display_value(field, value)
        lower = upper
    return lower["data"][field] or 0


def operator_attributes(operator, entry, catalog, modules):
    phase, level = operator["phase"], operator["level"]
    potential, trust = operator["potential"], operator["trust"]
    if any(type(value) is not int for value in (phase, level, potential, trust)):
        return {"issue": "请先明确精英化、等级、潜能和信赖"}
    if (
        not 1 <= level <= entry["max_levels"].get(str(phase), 0)
        or not 1
        <= potential
        <= catalog_collection(catalog.data, "operators")[operator["id"]][
            "max_potential"
        ]
        or not 0 <= trust <= 200
    ):
        return {"issue": "当前养成超出原版范围"}
    if not entry.get("phases") or not entry["phases"][phase].get("attributesKeyFrames"):
        return {"issue": "当前干员缺少原版属性数据"}
    frames = entry["phases"][phase]["attributesKeyFrames"]
    trust_frames = entry.get("favorKeyFrames")
    trust_phase = catalog.data["favor"]["by_percent"][str(trust)]["battle_phase"]
    potential_additions = {}
    for rank in (entry.get("potentialRanks") or [])[: potential - 1]:
        buff = (rank.get("buff") or {}).get("attributes") or {}
        for modifier in buff.get("attributeModifiers") or []:
            kind = modifier["attributeType"]
            if kind not in FIELDS:
                continue
            if (
                modifier["formulaItem"] != 0
                or modifier["loadFromBlackboard"]
                or modifier["fetchBaseValueFromSourceEntity"]
            ):
                return {"issue": "当前潜能含有未核对的属性修正"}
            potential_additions[kind] = (
                potential_additions.get(kind, 0) + modifier["value"]
            )
    equipment = {}
    issue = None
    if operator["module"] is not None:
        selection = operator["module"]
        selected = next((row for row in modules if row["id"] == selection["id"]), None)
        tier = (
            next(
                (
                    row
                    for row in selected["levels"]
                    if row["level"] == selection["level"]
                ),
                None,
            )
            if selected
            else None
        )
        if tier and tier["allowed"]:
            equipment = {row["name"]: row["value"] for row in tier["attributes"]}
        else:
            issue = tier["reason"] if tier else "所选模组或等级尚未明确"
    result = {}
    for kind, (field, equip_key) in FIELDS.items():
        basic = _interpolate(frames, level, field)
        favor = _interpolate(trust_frames, trust_phase, field) if trust_frames else 0
        value = _display_value(field, basic + favor)
        if equip_key in equipment and equipment[equip_key] is None:
            result[field] = None
        else:
            result[field] = _display_value(
                field,
                value + potential_additions.get(kind, 0) + equipment.get(equip_key, 0),
            )
    if issue:
        result["issue"] = "未计入所选模组：" + issue
    return result
