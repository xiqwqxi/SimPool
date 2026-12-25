"""Describe the original battle inputs consumed by relics."""

from arkrogue.spec.battle_configuration import catalog_collection


def relic_inputs(catalog, *, rules=None, relic_ids=None):
    relics = catalog_collection(catalog.data, "relics")
    entries = (
        relics.items()
        if relic_ids is None
        else [(key, relics[key]) for key in dict.fromkeys(relic_ids)]
    )
    if not entries:
        return {}
    bindings = {
        row.get("outerName") or row.get("name"): key
        for key, row in catalog.data.get("theme_inputs", {})
        .get("charBuffData", {})
        .items()
    }
    result = {}
    for key, row in entries:
        features = {b["key"] for b in row.get("buffs", [])}
        binding = bindings.get(row["name"])
        result[key] = {
            "binding": binding,
            "random_target": bool(
                features
                & {"char_random_target_attribute", "layer_char_random_target_attribute"}
            ),
            "history_only": bool(
                features
                & {"layer_node_in", "layer_meet_node_types", "relic_layer_reward"}
            ),
            "zone_into_buff": "zone_into_buff" in features,
            **(rules(row, binding) if rules else {}),
        }
    return result
