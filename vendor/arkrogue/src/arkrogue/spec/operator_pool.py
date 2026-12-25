"""Keep prepared operators separate from the members entering one battle."""

from __future__ import annotations
from arkrogue.spec.battle_configuration import catalog_collection


import copy


def operator_identity(row):
    instance = row.get("source_inst_id")
    return (
        ("source", instance)
        if type(instance) is int
        else ("local", row.get("id"), row.get("template_id"))
    )


def normalize_pool(document):
    if "operator_pool" not in document:
        return
    pool = document["operator_pool"]
    if type(pool) is not list or any(type(row) is not dict for row in pool):
        raise ValueError("候选干员列表格式无效")
    identities = [operator_identity(row) for row in pool]
    if len(set(identities)) != len(identities):
        raise ValueError("候选干员包含重复实例")
    # Active edits are authoritative when an older editor updates only the squad.
    for row in document["operators"]:
        key = operator_identity(row)
        if key in identities:
            pool[identities.index(key)] = copy.deepcopy(row)
        else:
            identities.append(key)
            pool.append(copy.deepcopy(row))


def battle_entry(value, configuration, catalog):
    """Project known benched bindings only; invalid references remain errors."""
    entry = copy.deepcopy(value)
    pool = configuration.get("operator_pool")
    if type(entry) is not dict or type(pool) is not list:
        return entry
    if any(type(row) is not dict or type(row.get("id")) is not str for row in pool):
        raise ValueError("候选干员包含无效身份")
    from collections import Counter

    active_ids = {row["id"] for row in configuration["operators"]}
    active_counts = Counter(row["id"] for row in configuration["operators"])
    active_instances = {
        row["source_inst_id"]
        for row in configuration["operators"]
        if type(row.get("source_inst_id")) is int
    }
    known = (
        catalog_collection(catalog.data, "operators")
        if catalog is not None
        else {row["id"] for row in pool}
    )
    pool_known_ids = {row["id"] for row in pool if row["id"] in known}
    benched = pool_known_ids - active_ids
    if type(entry.get("emergency_operators")) is list:
        kept_counts = Counter()
        kept_emergency = []
        for key in entry["emergency_operators"]:
            if key not in pool_known_ids:
                kept_emergency.append(key)
            elif kept_counts[key] < active_counts[key]:
                kept_counts[key] += 1
                kept_emergency.append(key)
        entry["emergency_operators"] = kept_emergency
    if type(entry.get("char_buffs")) is list:
        kept = []
        for record in entry["char_buffs"]:
            if type(record) is dict and type(record.get("operators")) is list:
                previous = record["operators"]
                inst_ids = record.get("source_inst_ids")
                if type(inst_ids) is list and len(inst_ids) == len(previous):
                    filtered = [
                        (op_id, inst_id)
                        for op_id, inst_id in zip(previous, inst_ids)
                        if inst_id in active_instances or op_id not in pool_known_ids
                    ]
                    record["operators"] = [op_id for op_id, _ in filtered]
                    record["source_inst_ids"] = [inst_id for _, inst_id in filtered]
                else:
                    record["operators"] = [
                        key for key in previous if key not in benched
                    ]
                if previous and not record["operators"]:
                    continue
            kept.append(record)
        entry["char_buffs"] = kept
    return entry
