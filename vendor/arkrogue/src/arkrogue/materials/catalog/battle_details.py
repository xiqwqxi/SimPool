"""Read map declarations and base enemy values for the configuration screen."""

from __future__ import annotations

from arkrogue.core.runtime_paths import STATE, PYTHON_TOOLS, CODEC_SOURCE
from arkrogue.materials.context import client_source, material_directory
from arkrogue.core.layout import ResourceLayout

import copy
import re
from functools import lru_cache

from arkrogue.materials.catalog.store import (
    CatalogReader,
    TableReader,
    catalog_reference,
)


SPECIAL_ENEMIES = frozenset(
    {
        "enemy_2001_duckmi",
        "enemy_2002_bearmi",
        "enemy_2034_sythef",
        "enemy_2085_skzjxd",
        "enemy_2125_dylnpp",
    }
)


def level_hidden_groups(runes, difficulty):
    """Resolve only groups declared by original difficulty-masked level runes."""
    groups = {}
    for rune in runes or []:
        if rune.get("key") != "level_hidden_group_enable":
            continue
        key = next(
            (
                row.get("valueStr")
                for row in rune.get("blackboard") or []
                if row["key"] == "key"
            ),
            None,
        )
        if key:
            active = ((rune.get("difficultyMask") or 0) & difficulty) == difficulty
            groups[key] = groups.get(key, False) or active
    return groups


def special_enemy_events(waves, enemies, normal_route_count):
    """Preserve original action coordinates for saved special-enemy choices."""
    known = {row["id"] for row in enemies}
    events = []
    for wave_index, wave in enumerate(waves):
        for fragment_index, fragment in enumerate(wave.get("fragments") or []):
            for action_index, action in enumerate(fragment.get("actions") or []):
                key = action.get("key")
                if key not in SPECIAL_ENEMIES or key not in known:
                    continue
                route_index = action.get("routeIndex")
                if action.get("useExtraRoute") and route_index is not None:
                    route_index += normal_route_count
                events.append(
                    {
                        "id": f"{wave_index}:{fragment_index}:{action_index}",
                        "wave": wave_index,
                        "fragment": fragment_index,
                        "action": action_index,
                        "action_type": action.get("actionType", 0),
                        "enemy_id": key,
                        "special": True,
                        "special_selectable": bool(action.get("randomSpawnGroupKey")),
                        "route_index": route_index,
                        "original_route_index": action.get("routeIndex"),
                        "extra_route": bool(action.get("useExtraRoute")),
                        "action_delay": action.get("preDelay") or 0,
                        "interval": action.get("interval", 0),
                        "count": action.get("count", 0),
                        "hidden_group": action.get("hiddenGroup")
                        or fragment.get("hiddenGroup")
                        or wave.get("hiddenGroup"),
                    }
                )
    return events


def merge_defined(previous, update):
    result = copy.deepcopy(previous)
    for key, value in (update or {}).items():
        if isinstance(value, dict) and "m_defined" in value:
            if value["m_defined"]:
                result[key] = value["m_value"]
        elif isinstance(value, dict):
            result[key] = merge_defined(result.get(key) or {}, value)
        elif value is not None:
            result[key] = value
    return result


class BattleDetails:
    def __init__(
        self,
        catalog,
        *,
        state=STATE,
        version=None,
        python_tools=PYTHON_TOOLS,
        codec_source=CODEC_SOURCE,
        check_same_thread=True,
        persist_schema=True,
    ):
        self.state = state
        self.version = version
        self.python_tools = python_tools
        self.codec_source = codec_source
        self.catalog = catalog
        collection = getattr(catalog.data, "collection", None)
        if collection is None:
            self.stages = catalog.data["stages"]
            self.operators = catalog.data["operators"]
        else:
            self.stages = collection("stages")
            self.operators = collection("operators")
        key = material_directory(state=self.state, version=self.version)
        directory = ResourceLayout(self.state).catalog(key)
        self.reader = CatalogReader(
            ResourceLayout(self.state).materials(key),
            directory / "resources.sqlite",
            self.python_tools,
            self.codec_source,
            state=self.state,
            check_same_thread=check_same_thread,
            persist_schema=persist_schema,
        )
        self.enemies = None
        self.enemy_rows = {}
        self.handbook = None
        self.tokens = None
        from arkrogue.materials.formats.index_reader import (
            ResourceIndex,
            Materials,
            ObjectReader,
        )

        try:
            source = client_source(key, state=self.state)
            materials = Materials(self.reader.materials, source)
            self.index = ResourceIndex(
                directory / "resources.sqlite", check_same_thread=check_same_thread
            )
            try:
                self.objects = ObjectReader(self.reader.unity, self.index, materials)
            except BaseException:
                self.index.connection.close()
                raise
        except BaseException:
            self.reader.close()
            raise

    def close(self):
        if self.enemies is not None:
            self.enemies.close()
        if self.tokens is not None:
            self.tokens.close()
        self.reader.close()
        self.index.connection.close()

    def source_stamps(self, key):
        from pathlib import Path
        from arkrogue.core.layout import os_path
        from arkrogue.materials.verification import file_identity

        stage = self.stages[key]
        asset = self.index.asset("gamedata/levels/" + stage["levelId"].lower())
        bundle = self.index.bundles[asset["bundle_id"]]["name"]
        source = self.objects.materials.bundle(bundle)
        paths = [self.reader.resource_index, self.objects.materials.manifest_path]
        if source["fixed"]:
            paths.append(Path(source["path"]))
        paths.extend(
            self.reader.materials / "client" / relative
            for relative in self.reader._verified
        )
        return {
            "local": [
                (str(path), file_identity(os_path(path).stat())) for path in paths
            ],
            "level_bundle": {
                "path": source["relative_path"],
                "sha256": source["sha256"],
                "fixed": source["fixed"],
            },
        }

    def stage(self, key, *, preview=False):
        from arkrogue.materials.formats.signed_assets import verify_signature

        stage = self.stages[key]
        logical = "gamedata/levels/" + stage["levelId"].lower()
        raw = self.objects.text(self.index.asset(logical))
        source = {"logical_name": logical}
        verify_signature(raw, self.reader.public_key)
        parser = TableReader(memoryview(raw)[128:], self.reader.schema)
        try:
            root = parser.indirect(0)
            fields = parser.fields("Torappu.LevelData")
            refs_index = next(
                i for i, row in enumerate(fields) if row["name"] == "enemyDbRefs"
            )
            position = parser.field(root, refs_index)
            references = []
            if position is not None:
                vector = parser.indirect(position)
                count = parser.unpack("I", vector)
                if count > 10000 or vector + 4 + count * 4 > len(parser.data):
                    raise ValueError("关卡敌人引用越界")
                for i in range(count):
                    table = parser.indirect(vector + 4 + i * 4)
                    row = parser.object(
                        table,
                        "Torappu.LevelData+EnemyDataDbReference",
                        "enemy",
                        {"id", "level", "useDb"},
                    )
                    override = parser.field(table, 3)
                    row["override"] = (
                        parser.object(
                            parser.indirect(override),
                            "Torappu.EnemyDatabase+EnemyData",
                            "enemy.override",
                        )
                        if override is not None
                        else {}
                    )
                    references.append(row)
            waves_index = next(
                i for i, row in enumerate(fields) if row["name"] == "waves"
            )
            waves = (
                parser.value(
                    parser.field(root, waves_index),
                    fields[waves_index]["type"],
                    "waves",
                )
                or []
            )
            geometry = parser.object(
                root,
                "Torappu.LevelData",
                "level",
                {
                    "mapData",
                    "tilesDisallowToLocate",
                    "routes",
                    "extraRoutes",
                    "branches",
                    "predefines",
                    "hardPredefines",
                    "runes",
                },
            )
        finally:
            parser.close()
        if self.enemies is None:
            enemies, _ = self.reader.keyed_table(
                "gamedata/levels/enemydata/enemy_database"
            )
            try:
                self.handbook, _ = self.reader.read_table(
                    "gamedata/excel/enemy_handbook_table",
                    "Torappu.EnemyHandBookDataGroup",
                )
                self.enemy_offsets, self.enemy_element = enemies.key_offsets(
                    "Torappu.EnemyDatabase", "enemies", "key"
                )
            except BaseException:
                enemies.close()
                raise
            self.enemies = enemies
        conditional = {}
        for wave in waves:
            for fragment in wave.get("fragments") or []:
                for action in fragment.get("actions") or []:
                    if action.get("key"):
                        conditional.setdefault(action["key"], set()).add(
                            action.get("hiddenGroup")
                            or action.get("randomSpawnGroupKey")
                            or action.get("randomSpawnGroupPackKey")
                            or fragment.get("hiddenGroup")
                            or wave.get("hiddenGroup")
                            or ""
                        )
        rows = []
        book = self.handbook.get("enemyData") or self.handbook.get("enemies") or {}
        for ref in references:
            value = {}
            if ref["useDb"]:
                if ref["id"] not in self.enemy_rows:
                    offset = self.enemy_offsets.get(ref["id"])
                    self.enemy_rows[ref["id"]] = (
                        self.enemies.value(offset, self.enemy_element, ref["id"])
                        if offset is not None
                        else None
                    )
                enemy = self.enemy_rows[ref["id"]]
                for version in sorted(
                    enemy["value"] if enemy else (), key=lambda row: row["level"] or 0
                ):
                    if (version["level"] or 0) <= (ref["level"] or 0):
                        value = merge_defined(value, version["enemyData"])
            value = merge_defined(value, ref["override"])
            guide = book.get(ref["id"], {}) if isinstance(book, dict) else {}
            groups = conditional.get(ref["id"], set())
            row = {
                "id": ref["id"],
                "name": value.get("name") or guide.get("name") or "未命名敌人",
                "level": ref["level"] or 0,
                "condition": "条件出场"
                if groups and "" not in groups
                else "正常波次"
                if groups
                else "条件出场（事件或动态引用）",
                "hidden_groups": sorted(g for g in groups if g),
            }
            if preview:
                rows.append(row)
                continue
            attrs = value.get("attributes") or {}
            rows.append(
                {
                    "id": row["id"],
                    "icon_id": value.get("prefabKey") or ref["id"],
                    **row,
                    "hp": attrs.get("maxHp"),
                    "atk": attrs.get("atk"),
                    "def": attrs.get("def"),
                    "magic_resistance": attrs.get("magicResistance"),
                    "move_speed": attrs.get("moveSpeed"),
                    "mass": attrs.get("massLevel"),
                    "abilities": [
                        re.sub(r"<[^>]*>", "", row["text"])
                        for row in guide.get("abilityList") or []
                        if row.get("text")
                    ],
                    "description": guide.get("description")
                    or value.get("description")
                    or "",
                    "attack_type": value.get("applyWay"),
                    "class_type": value.get("levelType"),
                }
            )
        from arkrogue.materials.catalog.box_candidates import box_candidates

        hidden_groups = level_hidden_groups(geometry.get("runes"), stage["difficulty"])
        summary = {
            "events": special_enemy_events(
                waves, rows, len(geometry.get("routes") or [])
            ),
            "hidden_groups": hidden_groups,
            "box_candidates": box_candidates(
                geometry, waves, hidden_groups, hard=stage["difficulty"] == 2
            ),
        }
        if preview:
            return {"enemies": rows, **summary}

        if self.tokens is None:
            self.tokens, _ = self.reader.keyed_table("gamedata/excel/token_table")
        devices = []
        for field in ("predefines", "hardPredefines"):
            for token in (geometry.get(field) or {}).get("tokenInsts") or []:
                identity = token["inst"]["characterKey"]
                token_row = self.tokens.read_entry_by_key(
                    "Torappu.CharacterData", None, "key", identity
                )
                data = (
                    token_row["value"]
                    if token_row
                    else (self.operators.get(identity) or {})
                )
                devices.append(
                    {
                        "id": identity,
                        "alias": token["alias"],
                        "name": data.get("name") or identity,
                        "position": token["position"],
                        "hidden": token["hidden"],
                        "field": field,
                    }
                )
        return {
            "id": key,
            "name": stage["name"],
            "description": stage.get("description"),
            "enemies": rows,
            "enemy_references": references,
            "devices": devices,
            "geometry": geometry,
            "waves": waves,
            **summary,
            "scope": "关卡基础信息，包含原版等级与关卡覆盖，不包含本场难度和藏品等加成",
            "source": source,
        }


def read_stage_details(catalog, stage_id):
    """Read from the catalog's fixed materials for a standalone query."""
    version = (
        catalog.version
        or catalog_reference(catalog.sha256, state=catalog.state).version
    )
    reader = BattleDetails(catalog, state=catalog.state, version=version)
    try:
        return reader.stage(stage_id)
    finally:
        reader.close()


@lru_cache(maxsize=32)
def cached_stage_details(catalog_sha256, stage_id):
    """Cache plain verified values; no SQLite handles cross thread boundaries."""
    return read_stage_details(catalog_reference(catalog_sha256), stage_id)
