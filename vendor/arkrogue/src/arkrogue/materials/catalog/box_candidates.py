"""Extract the selectable box positions from the matching original level."""

from arkrogue.core.contracts import BOX_TYPES


def box_candidates(geometry, waves, hidden_groups, *, hard):
    """Keep native template identity and verified mutually exclusive groups."""
    activations = {}
    for wave_index, wave in enumerate(waves):
        for fragment_index, fragment in enumerate(wave.get("fragments") or []):
            for action in fragment.get("actions") or []:
                if action.get("actionType") != 6:
                    continue
                group = (
                    action.get("hiddenGroup")
                    or fragment.get("hiddenGroup")
                    or wave.get("hiddenGroup")
                )
                if group and hidden_groups.get(group) is not True:
                    continue
                random_group = action.get("randomSpawnGroupKey")
                exclusive = (
                    f"{wave_index}:{fragment_index}:{random_group}"
                    if random_group
                    else None
                )
                activations.setdefault(action["key"], []).append(exclusive)

    fields = ("predefines", "hardPredefines") if hard else ("predefines",)
    tokens = {}
    for field in fields:
        for token in (geometry.get(field) or {}).get("tokenInsts") or []:
            tokens[token["alias"]] = (field, token)

    candidates = {}
    ambiguous = set()
    for alias, (field, token) in tokens.items():
        kind = token["inst"]["characterKey"]
        if kind not in BOX_TYPES:
            continue
        choices = activations.get(alias, [])
        if token.get("hidden") and len(choices) != 1:
            continue
        position = token["position"]
        key = (kind, position["row"], position["col"])
        if key in candidates:
            ambiguous.add(key)
            continue
        candidates[key] = {
            "type": kind,
            **position,
            "field": field,
            "alias": alias,
            "exclusive_group": choices[0] if len(choices) == 1 else None,
        }
    return [row for key, row in candidates.items() if key not in ambiguous]
