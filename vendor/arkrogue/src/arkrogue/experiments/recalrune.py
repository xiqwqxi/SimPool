"""Compile a captured RecalRune selection into a Player v1 input.

The Player still uses a normal roguelike node as its transport. Only the
material identities and resolved operator slots come from the template.
The requested seed is an experimental input, not a native seed observation.
"""

from copy import deepcopy
import json
from pathlib import Path

from arkrogue.core.contracts import validate
from arkrogue.materials.formats.il2cpp_metadata import Il2CppMetadataReader
from arkrogue.spec.resolution.models import identity


# Native opening life for these two RecalRune stages. H11-1 has no
# global_lifepoint rune, so a generic two-life envelope would change the fight.
_OPENING_LIFE = {"level_recalrune_01-01": 2, "level_recalrune_02-04": 3}


def _packages(stage, runes):
    """Preserve native order and check the entire selection, including defaults."""
    if not isinstance(runes, (list, tuple)) or not all(
        isinstance(key, str) and key for key in runes
    ):
        raise ValueError("Expected the ordered native rune IDs")
    selected = set(runes)
    entries = stage["runes"]
    if len(selected) != len(runes) or selected - entries.keys():
        raise ValueError("Unknown or repeated RecalRune ID")
    groups = {}
    for key, row in entries.items():
        group = row["exclusiveGroupId"] or key
        groups.setdefault(group, []).append(key)
    for group, keys in groups.items():
        essential = {key for key in keys if entries[key]["essential"]}
        chosen = selected.intersection(keys)
        if len(chosen) > 1 or (essential and not chosen & essential):
            raise ValueError(f"Invalid selection for RecalRune group {group}")
    packs = []
    for key in runes:
        row = entries[key]
        pack = row["packedRune"]
        if row["runeId"] != key or pack["id"] != key:
            raise ValueError(f"RecalRune package identity mismatch for {key}")
        packs.append(pack)
    return packs


def _selector_enums(client):
    metadata = Il2CppMetadataReader(
        (client / "GameAssembly.dll").read_bytes(),
        (
            client / "Arknights_Data/il2cpp_data/Metadata/global-metadata.dat"
        ).read_bytes(),
    )
    return {
        field["name"]: metadata.enum_values(field["type"])
        for field in metadata.fields("Torappu.RuneData+Selector")
        if field["kind"] == 17
    }


def _selector_mask(value, values):
    mask = 0
    for label in value.split(","):
        try:
            mask |= values[label.strip()]
        except KeyError as error:
            raise ValueError(f"Unknown RecalRune selector label {label!r}") from error
    return mask


def build_recalrune(
    frozen: dict,
    *,
    stage_id: str,
    runes,
    seed: int,
    table_path: Path,
    client: Path,
    selectors=None,
    crisis=None,
) -> dict:
    """Bind a resolved team to a native stage, explicit rune list and seed."""
    validate("player/battle-input.schema.json", frozen)
    if frozen["roguelike"]["topic_id"] != "rogue_6":
        raise ValueError("Expected a rogue_6 Player v1 template")
    if type(seed) is not int or not 0 <= seed <= 2147483646:
        raise ValueError("Seed outside the Player v1 range")
    if crisis is not None:
        # A CC map can be reused across seasons. Keep node IDs in the plan
        # and transmit the original, ordered PackedRune IDs to the Player.
        if (
            crisis["schema"] != "akmw-crisis/1"
            or stage_id != crisis["stage"]
            or not stage_id.startswith(("crisis_v2_", "level_rune_", "tr_level_rune_"))
            or runes != ["archive_base", *crisis["nodes"]]
            or len(crisis["packs"]) != len(crisis["nodes"])
            or not crisis["level_id"].startswith(("Obt/Crisis/V2/", "Obt/Rune/"))
            or type(crisis["life"]) is not int
            or crisis["life"] < 1
        ):
            raise ValueError("Invalid crisis selection")
        stage = dict(
            levelId=crisis["level_id"],
            levelName=crisis["name"],
            levelCode=crisis["code"],
        )
        packs = deepcopy(crisis["packs"])
        life = crisis["life"]
    else:
        if stage_id not in _OPENING_LIFE:
            raise ValueError(f"Unsupported RecalRune stage {stage_id}")
        seasons = json.loads(table_path.read_bytes())["recalRuneData"]["seasons"]
        matches = [
            season["stages"][stage_id]
            for season in seasons.values()
            if stage_id in season["stages"]
        ]
        if len(matches) != 1 or matches[0]["stageId"] != stage_id:
            raise ValueError(f"Expected one matching RecalRune stage {stage_id}")
        stage = matches[0]
        packs = _packages(stage, runes)
        life = _OPENING_LIFE[stage_id]
    enums = None
    for pack in packs:
        for rune in pack["runes"]:
            selector = rune.get("selector", {})
            for key, value in selector.items():
                if isinstance(value, str):
                    if enums is None:
                        enums = (selectors or _selector_enums)(client)
                    selector[key] = _selector_mask(value, enums.get(key, {}))

    result = {
        "schema": frozen["schema"],
        "material_version": frozen["material_version"],
        "catalog_sha256": frozen["catalog_sha256"],
        "source_manifest_sha256": frozen["source_manifest_sha256"],
        "operators": deepcopy(frozen["operators"]),
        "stage": {
            "id": stage_id,
            "level_id": stage["levelId"],
            "name": stage["levelName"],
            "code": stage["levelCode"],
            "difficulty": 1,
            "node_type": 1,
        },
        "rune_packages": packs,
        "roguelike": {
            "topic_id": "rogue_6",
            "seed": seed,
            "hp": life,
            "max_hp": life,
            "shield": 0,
            "gold": 0,
            "remain_population": 0,
            "relics": [],
            "squad": None,
            "entry": {
                "char_buffs": [],
                "emergency_operators": [],
                "random_targets": [],
                "special_enemies": {"stage_id": stage_id, "events": []},
            },
        },
    }
    result["config_sha256"] = identity(result)
    validate("player/battle-input.schema.json", result)
    return result
