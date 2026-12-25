"""Prepare SimPool's local table projections after importing a PC client in ArkRogue.

stage_table supplies standard stage IDs, difficulty and squad restrictions.
crisis_v2_table supplies RecalRune stages and effects. Contract boards require separate data.
character_table, uniequip_table and favor_table support operator, skill, module
and trust checks when building a plan. These are partial tables for local use.
"""

import argparse
import json
from contextlib import closing
from pathlib import Path

# Only project fields consumed by the public stage, operator and rune APIs.
STAGE = "Torappu.StageTable"
CRISIS = "Torappu.CrisisV2SharedData"
PROJECTION = {
    STAGE: {"stages", "stageStartConds", "actCustomStageDatas"},
    "Torappu.StageData": {
        "stageId",
        "stageType",
        "difficulty",
        "performanceStageFlag",
        "diffGroup",
        "levelId",
        "zoneId",
        "code",
        "name",
        "hardStagedId",
        "mainStageId",
        "maxSlot",
        "isPredefined",
        "isHardPredefined",
        "isSkillSelectablePredefined",
        "isStoryOnly",
        "appearanceStyle",
    },
    CRISIS: {"recalRuneData"},
    "Torappu.RecalRuneSharedData": {"seasons"},
    "Torappu.RecalRuneSeasonData": {"stages"},
    "Torappu.RecalRuneStageData": {"stageId", "levelId", "levelName", "levelCode", "runes"},
    "Torappu.RecalRuneRuneData": {"runeId", "score", "essential", "exclusiveGroupId", "packedRune"},
    "Torappu.RuneData": {"key", "selector", "blackboard"},
    "Torappu.CharacterData": {
        "name",
        "position",
        "profession",
        "isNotObtainable",
        "maxPotentialLevel",
        "phases",
        "skills",
        "talents",
        "allSkillLvlup",
        "tokenKey",
    },
    "Torappu.CharacterData+PhaseData": {"rangeId", "maxLevel"},
    "Torappu.CharacterData+MainSkill": {
        "skillId",
        "overrideTokenKey",
        "initialUnlockCond",
        "specializeLevelUpData",
    },
    "Torappu.CharacterData+MainSkill+SpecializeLevelData": {"unlockCond"},
    "Torappu.CharacterData+SkillLevelCost": {"unlockCond"},
    "Torappu.TalentData": {"unlockCondition", "requiredPotentialRank", "tokenKey"},
    "Torappu.UniEquipTable": {"equipDict", "charEquip"},
    "Torappu.UniEquipData": {
        "charId",
        "tmplId",
        "type",
        "isSpecialEquip",
        "typeName1",
        "typeName2",
        "unlockEvolvePhase",
        "unlockLevel",
        "unlockFavors",
    },
}


def _prepare_runes(table, validate):
    """Keep native numeric selector masks, including composite values, in Player wire format."""
    seasons = table["recalRuneData"]["seasons"]
    if not seasons:
        raise ValueError("No RecalRune seasons found in this client")
    for season in seasons.values():
        for stage_id, stage in season["stages"].items():
            if stage["stageId"] != stage_id:
                raise ValueError(f"RecalRune stage ID mismatch for {stage_id}")
            packs = []
            for key, row in stage["runes"].items():
                pack = row["packedRune"]
                if row["runeId"] != key or pack["id"] != key:
                    raise ValueError(f"RecalRune ID mismatch for {stage_id}/{key}")
                for effect in pack["runes"]:
                    if effect.get("selector") is None:
                        effect.pop("selector", None)
                    if effect.get("blackboard") is None:
                        effect["blackboard"] = []
                packs.append(pack)
            validate("player/rune-packages.schema.json", packs)


def _label_rows(rows, metadata, fields):
    """Resolve symbols using the same client that defined the table layout."""
    labels = {
        field: {n: label for label, n in metadata.enum_values("Torappu." + kind).items()}
        for field, kind in fields.items()
    }
    for row in rows:
        for field, values in labels.items():
            if row[field] not in values:
                raise ValueError(f"Unknown {field} value {row[field]!r}")
            row[field] = values[row[field]]


def _stage_labels(table, metadata):
    rows = table["stages"]
    if not rows or any(row["stageId"] != key for key, row in rows.items()):
        raise ValueError("Missing or inconsistent StageDB entries")
    _label_rows(
        rows.values(),
        metadata,
        {
            "stageType": "StageType",
            "difficulty": "LevelData+Difficulty",
            "performanceStageFlag": "StageData+PerformanceStageFlag",
            "diffGroup": "StageDiffGroup",
            "appearanceStyle": "AppearanceStyle",
        },
    )
    required = (
        entry for cond in table["stageStartConds"].values() for entry in cond["requireChars"] or []
    )
    _label_rows(required, metadata, {"evolvePhase": "EvolvePhase"})


def _operator_labels(characters, modules, metadata):
    _label_rows(
        characters.values(),
        metadata,
        {
            "profession": "ProfessionCategory",
            "position": "BuildableType",
        },
    )
    _label_rows(
        modules["equipDict"].values(),
        metadata,
        {
            "unlockEvolvePhase": "EvolvePhase",
            "type": "UniEquipType",
        },
    )
    conditions = []
    for unit in characters.values():
        for skill in unit["skills"] or []:
            skill["unlockCond"] = skill.pop("initialUnlockCond")
            skill["levelUpCostCond"] = skill.pop("specializeLevelUpData") or []
            conditions.append(skill["unlockCond"])
            conditions.extend(x["unlockCond"] for x in skill["levelUpCostCond"])
        conditions.extend(x["unlockCond"] for x in unit["allSkillLvlup"] or [])
        for talent in unit["talents"] or []:
            conditions.extend(x["unlockCondition"] for x in (talent or {}).get("candidates") or [])
    _label_rows(filter(None, conditions), metadata, {"phase": "EvolvePhase"})


def _read_tables(reader, client):
    from arkrogue.core.client_version import BINARY_PATH, METADATA_PATH
    from arkrogue.core.contracts import validate
    from arkrogue.materials.catalog.store import TableReader
    from arkrogue.materials.formats.il2cpp_metadata import Il2CppMetadataReader, table_declarations
    from arkrogue.materials.formats.index_reader import Materials, ObjectReader, ResourceIndex
    from arkrogue.materials.formats.signed_assets import verify_signature
    from arkrogue.materials.formats.table_schema import TableSchema

    metadata = Il2CppMetadataReader(reader.read_file(BINARY_PATH), reader.read_file(METADATA_PATH))
    schema = TableSchema(
        reader.metadata_sha256, table_declarations((STAGE, CRISIS), metadata.table_fields)
    )
    # Some imports leave RecalRune in the official client. Use ArkRogue's verified
    # overlay lookup for both tables without modifying its fixed material manifest.
    index = ResourceIndex(reader.resource_index)
    with closing(index.connection):
        objects = ObjectReader(reader.unity, index, Materials(reader.materials, client))

        def read(stem, root):
            logical_name = reader.resolve("gamedata/excel/" + stem)["logical_name"]
            raw = objects.text(index.asset(logical_name))
            verify_signature(raw, reader.public_key)
            with closing(TableReader(raw[128:], schema, projection=PROJECTION)) as table:
                return table.object(table.indirect(0), root, stem)

        stage = read("stage_table", STAGE)
        crisis = read("crisis_v2_table", CRISIS)
    _stage_labels(stage, metadata)
    _prepare_runes(crisis, validate)

    def imported(stem, root, dictionary=False):
        data, _ = reader.read_table(
            "gamedata/excel/" + stem,
            "Torappu." + root,
            dictionary=dictionary,
            projection=PROJECTION,
        )
        return data

    characters = imported("character_table", "CharacterData", dictionary=True)
    modules = imported("uniequip_table", "UniEquipTable")
    _operator_labels(characters, modules, metadata)
    return {
        "stage_table": stage,
        "crisis_v2_table": crisis,
        "character_table": characters,
        "uniequip_table": modules,
        "favor_table": imported("favor_table", "FavorTable"),
    }


def prepare(client, out, state=None):
    from arkrogue.core.files import atomic_output
    from arkrogue.core.layout import ResourceLayout
    from arkrogue.core.runtime_paths import CODEC_SOURCE, PYTHON_TOOLS, STATE
    from arkrogue.materials.catalog.store import CatalogReader
    from arkrogue.materials.context import material_directory

    client = Path(client).resolve(strict=True)
    if not client.is_dir():
        raise ValueError("Pass the PC client directory, not an executable")
    state = Path(state or STATE).resolve()
    layout = ResourceLayout(state)
    directory = material_directory(state=state)
    with closing(
        CatalogReader(
            layout.materials(directory),
            layout.catalog(directory) / "resources.sqlite",
            PYTHON_TOOLS,
            CODEC_SOURCE,
            state=state,
            persist_schema=False,
        )
    ) as reader:
        tables = _read_tables(reader, client)
    for name, value in tables.items():
        with atomic_output(Path(out) / f"{name}.json") as stream:
            json.dump(value, stream, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return {
        "stages": len(tables["stage_table"]["stages"]),
        "recalrune_seasons": len(tables["crisis_v2_table"]["recalRuneData"]["seasons"]),
        "characters": len(tables["character_table"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, required=True, help="Root of the imported PC client")
    parser.add_argument("--out", type=Path, required=True, help="Private local table directory")
    parser.add_argument("--state", type=Path, help="ArkRogue state (default: active installation)")
    args = parser.parse_args()
    print(json.dumps(prepare(args.client, args.out, args.state)))


if __name__ == "__main__":
    main()
