"""Separate resource selection identity from each battle's numeric input."""

import copy
import hashlib
import json

from arkrogue.assets.planning.mode_spec import SELECTION_VERSION


def requirements_identity(snapshot, catalog):
    collection = getattr(catalog, "collection", None)
    read = catalog.__getitem__ if collection is None else collection
    operators = read("operators") if snapshot.get("operators") else {}
    templates = read("templates") if snapshot.get("operators") else {}
    value = copy.deepcopy(snapshot)
    for field in ("config_sha256", "game_import_source", "battle_seed"):
        value.pop(field, None)
    for field in ("seed", "hp", "max_hp", "shield", "gold", "remain_population"):
        value.get("roguelike", {}).pop(field, None)
    for operator in value.get("operators", []):
        template = operator.get("template_id")
        entry = (templates.get(template) if template else None) or operators.get(
            operator["id"]
        )
        data = entry.get("character", entry) if entry is not None else None
        for field in ("trust", "favor_point"):
            operator.pop(field, None)
        operator.pop("favor_battle_phase", None)
        if data is None:
            # The planner reports the reference using the signed tables.
            continue
        bundles = list(data.get("talents") or [])
        module = operator.get("module")
        if module:
            for phase in read("modules")[module["id"]]["battle_data"]["phases"]:
                if phase["equipLevel"] == module["level"]:
                    bundles.extend(
                        part.get("addOrOverrideTalentDataBundle") or {}
                        for part in phase["parts"]
                    )
        # The planner reads the level only when choosing these talent candidates.
        # Keep every threshold, including module overrides, rather than dropping it.
        thresholds = [1]
        for bundle in bundles:
            for candidate in bundle.get("candidates") or []:
                condition = candidate["unlockCondition"]
                if (
                    condition["phase"] == operator["phase"]
                    and condition["level"] <= operator["level"]
                ):
                    thresholds.append(condition["level"])
        operator["level"] = max(thresholds)
    return hashlib.sha256(
        json.dumps(
            [SELECTION_VERSION, value], sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
