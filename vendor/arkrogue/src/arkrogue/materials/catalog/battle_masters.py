"""Read the current theme's original special-operator battle talents."""

from functools import lru_cache
from arkrogue.core.runtime_paths import STATE

from arkrogue.materials.catalog.battle_details import BattleDetails
from arkrogue.materials.catalog.store import TableReader


@lru_cache(maxsize=4)
def master_catalog(catalog_sha256, *, state=STATE):
    from arkrogue.materials.catalog.store import catalog_reference
    from arkrogue.materials.formats.signed_assets import verify_signature

    catalog = catalog_reference(catalog_sha256, state=state)
    reader = BattleDetails(catalog, state=catalog.state, version=catalog.version)
    try:
        meta, _ = reader.reader.read_table(
            "gamedata/excel/char_meta_table", "Torappu.CharMetaTable"
        )
        asset = reader.reader.resolve("gamedata/excel/char_master_table")
        raw = reader.objects.text(reader.index.asset(asset["logical_name"]))
        verify_signature(raw, reader.reader.public_key)
        parser = TableReader(raw[128:], reader.reader.schema)
        try:
            values = parser.value(
                parser.field(parser.indirect(0), 0),
                "System.Collections.Generic.Dictionary`2<System.String, Torappu.CharacterData+MasterDataBundle>",
                "masters",
            )
        finally:
            parser.close()
        return {
            key: {
                **basic,
                "candidates": values[key]["candidates"],
                "source": asset["logical_name"],
            }
            for key, basic in meta["charMasterDataMap"].items()
            if basic["charId"] == "char_4230_mcnist" and basic["masterType"] == 2
        }
    finally:
        reader.close()


def imported_masters(character, catalog):
    raw = character.get("m_masterDict") or {}
    if type(raw) is not dict:
        raise ValueError("额外天赋记录必须为原版字典")
    if not raw:
        return []
    masters = master_catalog(catalog.sha256, state=catalog.state)
    # 只有本主题机械师战斗精通已接入；其他角色的非空记录继续报告。
    if character.get("charId") != "char_4230_mcnist":
        raise ValueError("当前干员的额外天赋尚未适配")
    known = {f"master_mcnist_{i}" for i in range(1, 7)}
    if set(raw) - known:
        raise ValueError("机械师包含未知额外天赋编号")
    return [{"id": key, "level": level} for key, level in raw.items() if key in masters]
