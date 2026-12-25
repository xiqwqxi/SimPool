"""Plan one frozen battle's official AB roots without loading game code.

The original complete index owns names and package dependencies. This module
selects only the frozen battle and follows its serialized dynamic references;
it does not register replacement paths, download files, or convert resources.
"""

from __future__ import annotations

from arkrogue.core.client_version import METADATA_PATH
from arkrogue.core.wire_ids import BATTLE_INPUT_SCHEMA
from arkrogue.core.layout import ResourceLayout
from arkrogue.materials.verification import file_stamp
from arkrogue.assets.planning.mode_spec import (
    SELECTION_VERSION,
    battle_resource_mode,
)
from arkrogue.assets.planning.consumers import (
    BLACKBOARD_RESOURCE_ACTIONS,
    CARD_EFFECT_PLUGIN_COMPONENTS,
    CONSUMED_ACTION_TYPES,
    CREATE_BUFF_WITH_OVERRIDE_EFFECT,
    EMIT_PROJECTILE_FROM_PROJECTILE,
    ENVIRONMENT_COMPONENT_FIELD_NAMES,
    PROJECTILE_ARRAY_FIELD_NAMES,
    PROJECTILE_SCALAR_FIELD_NAMES,
    SPINE_EFFECT_OPTION_FIELDS,
    VIGIL_WOLF_OPTION_FIELDS,
    action_nodes,
    action_resources,
    component_resources,
    is_explicit_effect_option_path,
)
from arkrogue.assets.planning.request import checksum
from arkrogue.assets.planning.rune_blackboard import read_blackboard
from arkrogue.assets.deploy.scene_pairs import TABLE_NAME, load_scene_pairs

import hashlib
import json
import re
from collections import defaultdict, deque, OrderedDict
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path, PurePosixPath
from types import SimpleNamespace


from arkrogue.assets.planning.references import (
    open_reference_index,
    shared_reference_identity,
)
from arkrogue.assets.planning import (
    COMMON_EFFECTS,
    COMMON_ROOTS,
    DIALOGUE_ACTION_HOLDER,
    EffectsPlanningMixin,
    LEVEL_DIALOGUE_KEYS,
    Materials,
    ObjectReader,
    PUBLIC_SERVICE_ROOTS,
    ROUTES,
    ResourceIndex,
    SERVICE_TABLE_STEMS,
    StagesPlanningMixin,
    TABLE_STEMS,
    UnitsPlanningMixin,
    normalized,
    pointers,
    sha256,
    walk_strings,
)

__all__ = [
    "COMMON_EFFECTS",
    "COMMON_ROOTS",
    "DIALOGUE_ACTION_HOLDER",
    "LEVEL_DIALOGUE_KEYS",
    "Materials",
    "ObjectReader",
    "PUBLIC_SERVICE_ROOTS",
    "Planner",
    "ROUTES",
    "ResourceIndex",
    "SERVICE_TABLE_STEMS",
    "TABLE_STEMS",
    "normalized",
    "plan_snapshot",
    "planning_environment",
    "pointers",
    "sha256",
    "walk_strings",
]


class Planner(
    UnitsPlanningMixin,
    StagesPlanningMixin,
    EffectsPlanningMixin,
):
    def __init__(
        self,
        snapshot,
        catalog,
        index,
        materials,
        objects,
        metadata: Path | None,
        public_key: str,
        table_reader=None,
        table_cache=None,
        hub_cache=None,
        references=None,
        scene_table_cache=None,
        progress=None,
        topic_resources=None,
    ):
        self.topic_resources = topic_resources
        self.snapshot, self.catalog = snapshot, catalog
        self.game_tag = "roguelike"
        self.index, self.materials, self.objects = index, materials, objects
        self.metadata, self._public_key = metadata, public_key
        self.keyed_readers = {}
        self.pending_facts = {}
        self.table_reader = table_reader
        self.references = references
        self.progress = progress or (lambda _: None)
        self.table_cache = table_cache if table_cache is not None else {}
        self.scene_table_cache = (
            scene_table_cache if scene_table_cache is not None else {}
        )
        self.tables: dict[str, dict] = {}
        self.table_sources: list[dict] = []
        self.templates: dict | None = None
        self.visited_templates: set[str] = set()
        self.visited_buffs: set[str] = set()
        self.feature_classifications: list[dict] = []
        self.required_tables: dict[str, str] = {}
        self.level_data: dict | None = None
        self.scene_name = None
        self.default_icon_reference = None
        self.audio_plan: dict | None = None
        self.audio_identities: set[str] = set()
        self.required_audio_banks: set[str] = set()
        self.voice_skins: dict[str, dict] = {}
        self.has_boss = False
        self.roots: dict[str, dict] = {}
        self.pending: deque[str] = deque()
        self.projectile_sources: dict[str, set[str]] = defaultdict(set)
        self.deferred_stop_target_issues: list[tuple[str, str]] = []
        self.issues: list[dict] = []
        self.graphs: list[dict] = []
        self.hubs = hub_cache if hub_cache is not None else {}
        self.enemy_ids: set[tuple[str, int, str, bool]] = set()
        self.token_ids: set[tuple[str, int, int | None, int]] = set()

    def issue(self, subject, reason, *, code=None):
        row = {"subject": subject, "reason": str(reason)}
        if code is not None:
            row["code"] = code
        if row not in self.issues:
            self.issues.append(row)

    def fact(self, kind, key, read, *, complete=None):
        if self.references is None:
            return read()
        return self.references.resolve(kind, key, read, complete=complete)

    def catalog_row(self, group, key, *, required=False):
        collection = getattr(self.catalog, "collection", None)
        entries = self.catalog[group] if collection is None else collection(group)
        return entries[key] if required else entries.get(key)

    def service_table(self, stem, reason):
        self.add(self.index.table_name(stem), reason)

    def asset_fact(self, kind, asset, read, *, complete=None):
        if self.references is None:
            return read()
        bundle = self.index.bundles[asset["bundle_id"]]["name"]
        source = self.materials.bundle(bundle)
        key = [source["sha256"], asset["logical_name"], asset["original_path"]]
        if kind == "references":
            # Dynamic scans resolve external scripts through this version's index.
            key.extend((self.materials.manifest_sha256, SELECTION_VERSION))
        return self.references.resolve(kind, key, read, complete=complete)

    @property
    def public_key(self):
        return self._public_key() if callable(self._public_key) else self._public_key

    def signature_identity(self):
        identity = getattr(self.table_reader, "signature_source_sha256", None)
        return (
            ("key_asset", identity, self.table_reader.schema.sha256)
            if identity is not None
            else checksum(self.public_key)
        )

    def flush_facts(self):
        save = getattr(self.catalog, "save_planner_rows", None)
        if save is not None and self.pending_facts:
            save(
                (stem, identity, value)
                for (stem, identity), value in self.pending_facts.items()
            )
        self.pending_facts.clear()

    def close_keyed_readers(self):
        for reader, _, _, _ in self.keyed_readers.values():
            reader.close()
        self.keyed_readers.clear()

    def table_fact(self, kind, stem, read):
        asset, relative = self.table_reader.text_source(stem)
        source = self.materials.verify(relative)
        identity = (
            source["sha256"],
            relative,
            asset["logical_name"],
            asset["original_path"],
            asset.get("object_name"),
            self.signature_identity(),
        )
        key = ("fact", kind, *identity)
        if key not in self.table_cache:
            if kind == "audio" or stem == "gamedata/excel/charword_table":
                value, provenance = self.cached_fact(stem, key, read)
            else:
                value, provenance = read()
            if "bundle_id" in provenance:
                provenance = {**provenance, "bundle_id": asset["bundle_id"]}
            self.table_cache[key] = value, provenance
        return self.table_cache[key]

    def cached_fact(self, stem, key, read):
        lookup = getattr(self.catalog, "planner_row", None)
        value = lookup(stem, key) if lookup is not None else None
        if value is None:
            value = read()
            if lookup is not None and getattr(self.catalog, "save_planner_rows", None):
                self.pending_facts[stem, key] = value
        return value

    def add(self, name, reason, *, optional=False):
        if not name:
            self.issue(reason, "必需资源映射为空")
            return
        try:
            name = normalized(name)
            asset = (
                self.index.asset(name, allow_missing=True)
                if optional
                else self.index.asset(name)
            )
        except ValueError as error:
            self.issue(name, f"{error}；请求来源：{reason}")
            return
        if asset is None:
            return
        if name not in self.roots:
            self.roots[name] = {**asset, "reasons": []}
            self.pending.append(name)
            self.audio_identities.add(name.rsplit("/", 1)[-1])
        if reason not in self.roots[name]["reasons"]:
            self.roots[name]["reasons"].append(reason)

    def add_common_roots(self, reason):
        # Runtime Lua imports follow the current official resource index.
        names = tuple(dict.fromkeys((*COMMON_ROOTS, *self.index.lua_scripts())))
        assets_many = getattr(self.index, "assets_many", None)
        if assets_many is not None:
            assets_many(names)
        for name in names:
            self.add(name, reason)

    def route(self, category, key, reason):
        self.add(ROUTES[category] + key, reason)

    def require_tables(self) -> bool:
        from arkrogue.assets.conversion.player_builder import BOOTSTRAP_TABLES

        expected, mapped = set(BOOTSTRAP_TABLES), set(TABLE_STEMS)
        if expected != mapped:
            self.issue(
                "required_table_contract",
                {
                    "missing_table_mappings": sorted(expected - mapped),
                    "unexpected_table_mappings": sorted(mapped - expected),
                },
            )
            return False
        complete = True
        for table, path_id in BOOTSTRAP_TABLES.items():
            if table == "CampaignDB":
                continue  # StageType.CAMPAIGN selects it after StageDB lookup.
            if self.game_tag != "roguelike" and table == "RoguelikeTopicDB":
                continue
            try:
                logical = self.index.table_name(TABLE_STEMS[table])
                self.add(
                    logical,
                    f"Player-required {table}; sharedassets1.assets/{path_id} prod.assetPath",
                )
                self.required_tables[table] = logical
            except ValueError as error:
                complete = False
                self.issue(table, error)
        return complete

    def table(self, stem, root_type, *, dictionary=False, projection=None):
        if stem not in self.tables:
            if self.table_reader is None:
                raise ValueError(f"缺少原版表读取器：{stem}")
            asset = self.index.asset(self.index.table_name(stem))
            bundle = self.index.bundles[asset["bundle_id"]]["name"]
            source_identity = self.materials.bundle(bundle)["sha256"]
            cache_key = (stem, root_type, dictionary, source_identity)
            fact = f"table:{root_type}:{dictionary}"
            options = {"dictionary": dictionary}
            if projection is not None:
                fields = tuple(
                    (name, tuple(sorted(keys)))
                    for name, keys in sorted(projection.items())
                )
                cache_key += (fields,)
                fact += f":{fields!r}"
                options["projection"] = projection
            if cache_key not in self.table_cache:
                self.table_cache[cache_key] = self.table_fact(
                    fact,
                    stem,
                    lambda: self.table_reader.read_table(stem, root_type, **options),
                )
            value, source = self.table_cache[cache_key]
            self.tables[stem] = value
            self.table_sources.append(source)
            self.add(source["logical_name"], "selected original table lookup")
        return self.tables[stem]

    def service_table_row(self, stem, root_type, key, *, section=""):
        if self.table_reader is None or not hasattr(self.table_reader, "keyed_table"):
            values = (
                self.table(stem, root_type)
                if section
                else self.table(stem, root_type, dictionary=True)
            )
            if section == "enemies":
                return next(
                    (
                        entry["value"]
                        for entry in values[section]
                        if entry["key"] == key
                    ),
                    None,
                )
            return (values[section] if section else values).get(key)

        asset, cache_key = self.keyed_identity(stem, root_type, section)
        row_key = cache_key + (key,)
        if row_key not in self.table_cache:

            def read():
                reader, source, offsets, element = self._keyed_reader(
                    stem, root_type, section, cache_key
                )
                position = offsets.get(key)
                value = (
                    reader.value(position, element, key)["value"]
                    if position is not None
                    else None
                )
                return value, source

            self.table_cache[row_key] = self.cached_fact(stem, row_key, read)
        value, source = self.table_cache[row_key]
        source = {**source, "bundle_id": asset["bundle_id"]}
        if source not in self.table_sources:
            self.table_sources.append(source)
            self.add(source["logical_name"], "selected original table lookup")
        return value

    def keyed_identity(self, stem, root_type, section):
        asset, relative = self.table_reader.text_source(stem)
        identity = self.materials.verify(relative)["sha256"]
        return asset, (
            "keyed",
            stem,
            root_type,
            section,
            identity,
            self.signature_identity(),
        )

    def warm_keyed_rows(self, stem, root_type, section=""):
        _, identity = self.keyed_identity(stem, root_type, section)
        marker = ("complete", *identity)
        if self.catalog.planner_row(stem, marker) is True:
            return
        reader, source, offsets, element = self._keyed_reader(
            stem, root_type, section, identity
        )

        def rows():
            for key, offset in offsets.items():
                if key is not None:
                    yield (
                        stem,
                        (*identity, key),
                        [reader.value(offset, element, key)["value"], source],
                    )
            yield stem, marker, True

        self.catalog.save_planner_rows(rows())

    def _keyed_reader(self, stem, root_type, section, cache_key):
        reader_key = cache_key + ("reader",)
        if reader_key not in self.keyed_readers:
            reader, source = self.table_reader.keyed_table(stem)
            try:
                offsets, element = reader.key_offsets(root_type, section or None, "key")
            except BaseException:
                reader.close()
                raise
            self.keyed_readers[reader_key] = reader, source, offsets, element
        return self.keyed_readers[reader_key]

    def level_scene_pairs(self):
        stem = TABLE_NAME
        if stem not in self.tables:
            if stem not in self.scene_table_cache:
                raw, source = self.table_reader.extract_text(stem)
                version = SimpleNamespace(
                    directory=self.materials.root.name,
                    material_version=self.materials.manifest["hot_update_version"],
                )
                pairs = load_scene_pairs(
                    ResourceLayout(self.materials.root.parents[1]),
                    version,
                    raw,
                    self.public_key,
                )
                self.scene_table_cache[stem] = (
                    pairs,
                    {
                        **source,
                        "signature_verified": True,
                        "encoding": "runtime-cache/RSA-MD5",
                    },
                )
            value, source = self.scene_table_cache[stem]
            self.tables[stem] = value
            self.table_sources.append(source)
        return self.tables[stem]

    def template_table(self):
        if self.templates is None:
            # Converter8 is unsigned BSON. Only decode data, never instantiate
            # its $type declarations or select unrelated templates.
            from bson import BSON

            name = "gamedata/battle/buff_template_data"
            asset = self.index.asset(name)
            bundle = self.index.bundles[asset["bundle_id"]]["name"]
            identity = self.materials.bundle(bundle)["sha256"]
            cache_key = (name, "BSON", True, identity)
            if cache_key not in self.table_cache:
                self.table_cache[cache_key] = BSON(self.objects.text(asset)).decode()
            self.templates = self.table_cache[cache_key]
        return self.templates

    def template_data(self, key):

        row = self.template_table().get(key)
        if row is None:
            raise ValueError(f"原版BuffTemplateDB不存在模板：{key}")
        return row

    def template(self, key, reason):
        if not key or key in self.visited_templates:
            return
        self.visited_templates.add(key)
        try:
            row = self.template_data(key)
            source = f"{reason}; template[{key}]"
            self.consume(row, source)
            if key == "svash2_s_2[build]":
                trigger = row["eventToActions"]["ON_BUFF_TRIGGER"][0]
                self.template_effect_defaults(
                    trigger["_succeedNodes"][0], ("effect",), source
                )
            elif key == "svash2_s_2[build][effect]":
                start = row["eventToActions"]["ON_BUFF_START"][0]
                self.template_effect_defaults(
                    start, ("effect_first", "effect_second"), source
                )
        except (ValueError, KeyError, IndexError, FileNotFoundError) as error:
            self.issue(key, error)

    def template_effect_defaults(self, action, keys, reason):
        # 两个范围分支在外观替换前将各自的默认资源名复制到 effect。
        if action.get("$type") != (
            "Torappu.Battle.Action.Nodes+EnsureBlackboardDefaultValue, Assembly-CSharp"
        ):
            raise ValueError("技能模板的特效黑板初始化动作不匹配")
        for key in keys:
            matches = [
                row["valStr"] for row in action["_defaultSettings"] if row["key"] == key
            ]
            if len(matches) != 1 or not isinstance(matches[0], str) or not matches[0]:
                raise ValueError(f"技能模板缺少唯一的特效黑板资源名：{key}")
            self.route("effect", matches[0], f"{reason}; _defaultSettings[{key}]")

    def buff(self, key, reason):
        if not key or key in self.visited_buffs:
            return
        self.visited_buffs.add(key)
        try:
            row = self.service_table_row("gamedata/buff_table", "Torappu.BuffData", key)
            if row is None:
                raise ValueError(f"原版BuffDB不存在指定Buff：{key}")
            self.consume(row, f"{reason}; BuffDB[{key}]")
        except (ValueError, KeyError, FileNotFoundError) as error:
            self.issue(key, error)

    def consume(self, value, reason, *, operator=None):
        self.collect_audio_identities(value)
        for field, text in walk_strings(value, skip_db_buffs=True):
            self.dynamic_field(reason, 0, field, text, operator=operator)
        self.consume_templates(value, reason)
        self.consume_serialized_actions(value, reason)

    def emit_consumers(self, references, reason, emit):
        for kind, target in references:
            if kind == "issue":
                emit(kind, reason, target)
            else:
                emit(kind, target, reason)

    @staticmethod
    def buff_blackboard_rows(buff):
        rows = buff.get("blackboard") or []
        # FullSerializer 先取出 $content，再将其中的数组反序列化为黑板条目。
        if isinstance(rows, dict) and rows.get("$type") == "Torappu.Blackboard":
            rows = rows.get("$content")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("Buff 黑板必须包含条目数组")
        return rows

    def buff_blackboard_resources(self, buff, reason, emit=None):
        emit = self.follow_reference if emit is None else emit
        blackboard = {
            row["key"]: row["valueStr"]
            for row in self.buff_blackboard_rows(buff)
            if isinstance(row.get("valueStr"), str)
        }
        for node in action_nodes(self.template_data(buff["templateKey"])):
            if node["$type"].split(",", 1)[0] in BLACKBOARD_RESOURCE_ACTIONS:
                self.emit_consumers(action_resources(node, blackboard), reason, emit)

    def peak_performance_effect(self, buff, field, reason, emit):
        # Reset66092 strips the child's buff-key prefix from inherited values.
        # TryGetBuff79643 merges a DB-backed row's own blackboard into the copy.
        effect = read_blackboard(self.buff_blackboard_rows(buff)).get(field, {})
        if key := effect.get("valueStr"):
            emit("effect", key, f"{reason}; BuffData.blackboard.{field}")

    def consume_serialized_actions(
        self,
        value,
        reason,
        emit=None,
        *,
        stop_targetless_candidate=False,
        derived_projectiles=None,
    ):
        emit = self.follow_reference if emit is None else emit
        for field, text in walk_strings(value, skip_db_buffs=True):
            if not field.endswith(".SerializedState"):
                continue
            try:
                state = json.loads(text)
                if state is not None and not isinstance(state, (dict, list)):
                    raise ValueError("SerializedState必须是动作对象或数组")
                for node in action_nodes(state):
                    name = node["$type"].split(",", 1)[0]
                    if not name.startswith("Torappu.Battle.Action.Nodes+"):
                        continue
                    if (
                        stop_targetless_candidate
                        and name == "Torappu.Battle.Action.Nodes+CreateEffect"
                        and node.get("_targetType") == "TARGET"
                        and not node.get("_effectKey")
                    ):
                        # OnProjectileStop (72544) runs event 3 before SelectorHitBehaviour
                        # (88460); when traceTarget is null, Execute98894 exits early.
                        emit(
                            "stop_target_effect_issue",
                            reason,
                            "CreateEffect的动态effect黑板来源尚未提供",
                        )
                        continue
                    if name in BLACKBOARD_RESOURCE_ACTIONS:
                        resources = action_resources(node)
                        if (
                            derived_projectiles is not None
                            and name == EMIT_PROJECTILE_FROM_PROJECTILE
                        ):
                            derived_projectiles.update(
                                target
                                for kind, target in resources
                                if kind == "projectile" and isinstance(target, str)
                            )
                        self.emit_consumers(resources, reason, emit)
                    self.consume_templates(node, reason, emit, serialized=True)
            except (ValueError, KeyError, TypeError) as error:
                emit("issue", reason, f"SerializedState动作资源解析失败：{error}")

    def collect_audio_identities(self, value, *, identities=None, emit=None):
        if identities is None:
            identities = self.audio_identities
        if emit is None:
            emit = self.follow_reference
        # Only selected object graphs and consumed rows reach this method.
        # The audio selector matches bank identities, not every client entry.
        for field, text in walk_strings(value):
            identities.add(text)
            if field.endswith(".SerializedState"):
                try:
                    state = json.loads(text)
                except ValueError as error:
                    emit("issue", "selected_serialized_audio_state", str(error))
                    continue
                identities.update(text for _, text in walk_strings(state))

    def hub(self, name, key, reason):
        self.add(name, reason)
        if name not in self.roots:
            return
        try:
            value = self.hub_entry(name, key, self.roots[name])
            if not isinstance(value, str) or not value:
                if key.lower() not in self.hubs[name] and name in {
                    "arts/charavatars/avatar_hub",
                    "arts/enemies/ahub_enemy_icons",
                }:
                    if self.scene_name is None and self.default_icon_reference is None:
                        raise ValueError("缺少当前场景，不能核对原版默认图")
                    self.scene_default_icon()
                    self.feature_classifications.append(
                        {
                            "subject": f"{name}[{key}]",
                            "resource_consumption": "original_art_collection_default_icon",
                            "reference": self.default_icon_reference,
                        }
                    )
                    return
                raise ValueError(f"原版Hub未包含本场键：{key}")
            self.add(value, f"{reason}; {name}[{key}]")
        except (ValueError, KeyError, FileNotFoundError) as error:
            self.issue(f"{name}[{key}]", error)

    def scene_default_icon(self):
        if self.scene_name is None:
            raise ValueError("缺少当前场景，不能核对原版默认图")
        if self.default_icon_reference is None:
            self.default_icon_reference = self.objects.default_icon(
                self.index.asset(self.scene_name)
            )
        self.add(
            self.default_icon_reference["logical_name"],
            "ArtCollection._defaultIcon original fallback",
        )

    def hub_entry(self, name, key, asset):
        if name not in self.hubs:
            self.hubs[name] = self.asset_fact(
                "hub:ignore-case", asset, lambda: self.read_hub(asset)
            )
        key = key.lower()
        value = self.hubs[name].get(key)
        return value

    def read_hub(self, asset):
        data = self.objects.locate(asset).read_typetree()
        # AutoPackSpriteHub 使用 OrdinalIgnoreCase 查找资源键。
        keys, values = [key.lower() for key in data["_keys"]], data["_values"]
        if len(keys) != len(values) or len(set(keys)) != len(keys):
            raise ValueError("Hub键值长度或唯一性不符")
        return dict(zip(keys, values))

    def scan(self, checkpoint=None):
        while self.pending:
            if checkpoint is not None:
                checkpoint()
            name = self.pending.popleft()
            asset = self.roots[name]
            scene = name.startswith("scenes/")
            if not scene and not asset["original_path"].lower().endswith(
                (".prefab", ".asset")
            ):
                continue
            # Lookup hubs contain the complete client map; only hub(key) selects
            # values. Walking every value here would expand the whole client.
            if name in COMMON_ROOTS and (
                "hub" in name or name.endswith("template_holder")
            ):
                continue
            try:
                facts = self.asset_fact(
                    "references",
                    asset,
                    lambda: self.scan_asset(name, asset, scene),
                    complete=lambda value: value["complete"],
                )
                self.graphs.append({"logical_name": name, "objects": facts["objects"]})
                self.audio_identities.update(facts["audio"])
                derived_only = set(facts.get("derived_only_projectiles") or ())
                for kind, target, reason in facts["references"]:
                    if kind == "projectile" and isinstance(target, str) and target:
                        source_kind = "derived" if target in derived_only else "direct"
                        self.projectile_sources[ROUTES["projectile"] + target].add(
                            source_kind
                        )
                    if kind == "stop_target_effect_issue":
                        self.deferred_stop_target_issues.append((target, reason))
                        continue
                    self.follow_reference(kind, target, reason)
            except (ValueError, KeyError, FileNotFoundError) as error:
                self.issue(name, error)
        for target, reason in self.deferred_stop_target_issues:
            if self.projectile_sources.get(target) != {"derived"}:
                self.issue(target, reason)
        self.deferred_stop_target_issues.clear()

    def _allows_targetless_stop_actions(self, asset, rows):
        component_class_of = getattr(self.objects, "component_class", None)
        if component_class_of is None:
            return False
        has_simple_projectile = False
        for path_id, kind, data in rows:
            if kind != "MonoBehaviour":
                continue
            component_class = component_class_of(asset, path_id, data)
            if component_class == "Torappu.Battle.SimpleProjectile":
                has_simple_projectile = True
            elif (
                component_class == "Torappu.Battle.Projectiles.SelectorHitBehaviour"
                and data.get("_onlyCheckHitWhenStop") != 1
            ):
                return False
        return has_simple_projectile

    def scan_asset(self, name, asset, scene):
        rows = list(self.objects.scene(asset) if scene else self.objects.graph(asset))
        audio = set()
        references = []
        derived_projectiles = set()
        targetless_stop_layout = None

        def emit(kind, target, reason):
            references.append([kind, target, reason])

        try:
            for path_id, kind, data in rows:
                if kind != "MonoBehaviour":
                    continue
                if name == DIALOGUE_ACTION_HOLDER and "_actionCommands" in data:
                    # Only selected action IDs use the holder's command blackboards.
                    continue
                component_class = None
                script = data.get("m_Script")
                if (
                    not scene and isinstance(script, dict) and script.get("m_PathID")
                ) or any(
                    field in data
                    for field in (
                        "_projectileBuffs",
                        "_tokenToSpawn",
                        "_effectSettings",
                        "_cardEffectPluginName",
                        "_deckEffectBuffKey",
                        "_replaceEffectPairs",
                        "_fakeProjectileConfigs",
                        "_effect",
                        "_triggeredEffectShowStatus",
                        "_cardBuffEffectPluginKey",
                        "_avalancheFxKeys",
                        *ENVIRONMENT_COMPONENT_FIELD_NAMES,
                        *PROJECTILE_ARRAY_FIELD_NAMES,
                        *PROJECTILE_SCALAR_FIELD_NAMES,
                        "_additionalProjectiles",
                        *VIGIL_WOLF_OPTION_FIELDS,
                        *SPINE_EFFECT_OPTION_FIELDS,
                    )
                ):
                    component_class = self.objects.component_class(asset, path_id, data)
                    self.emit_consumers(
                        component_resources(component_class, data), name, emit
                    )
                self.collect_audio_identities(data, identities=audio, emit=emit)
                self.prefab_blackboard_resources(name, data, emit)
                for field, value in walk_strings(data, skip_db_buffs=True):
                    self.dynamic_field(
                        name,
                        path_id,
                        field,
                        value,
                        emit=emit,
                        component_class=component_class,
                    )
                self.consume_templates(data, name, emit)
                stop_targetless_candidate = False
                if (
                    not scene
                    and data.get("_ev") == 3
                    and data.get("_overwriteActions") == 1
                    and getattr(self.objects, "component_class", None) is not None
                ):
                    action_class = component_class or self.objects.component_class(
                        asset, path_id, data
                    )
                    if (
                        action_class
                        == "Torappu.Battle.Projectiles.ProjectileActionBehaviour"
                    ):
                        if targetless_stop_layout is None:
                            targetless_stop_layout = (
                                self._allows_targetless_stop_actions(asset, rows)
                            )
                        stop_targetless_candidate = targetless_stop_layout
                self.consume_serialized_actions(
                    data,
                    name,
                    emit,
                    stop_targetless_candidate=stop_targetless_candidate,
                    derived_projectiles=derived_projectiles,
                )
        except (ValueError, KeyError, FileNotFoundError) as error:
            emit("issue", name, str(error))
        direct_projectiles = {
            target
            for kind, target, _ in references
            if kind == "projectile" and isinstance(target, str)
        } - derived_projectiles
        return {
            "objects": len(rows),
            "audio": sorted(audio),
            "references": references,
            "derived_only_projectiles": sorted(
                derived_projectiles - direct_projectiles
            ),
            "complete": all(kind != "issue" for kind, _, _ in references),
        }

    def follow_reference(self, kind, target, reason, *, operator=None):
        if kind == "asset":
            self.add(target, reason)
        elif kind == "issue":
            self.issue(target, reason)
        elif kind == "template":
            self.template(target, reason)
        elif kind == "buff":
            self.buff(target, reason)
        elif kind == "enemy":
            self.enemy(target, reason)
        elif kind == "token":
            if operator is None:
                self.token(target, reason)
            else:
                self.token(
                    target,
                    reason,
                    operator["phase"],
                    skill_index=operator["skill_index"],
                    skill_level=operator["skill_level"],
                )
        elif kind == "token_instance":
            self.predefined_token(target, reason)
        elif kind == "effect_preload":
            self.add(ROUTES["effect"] + target, reason, optional=True)
        else:
            self.route(kind, target, reason)

    def consume_templates(self, value, reason, emit=None, *, serialized=False):
        emit = self.follow_reference if emit is None else emit
        if isinstance(value, dict):
            if value.get("loadFromDB") and value.get("buffKey"):
                # The runtime uses the DB template and override fields, while
                # TryGetBuff79643 preserves this row's blackboard.
                if value["buffKey"] == "peak_performance[inf]":
                    self.peak_performance_effect(value, "effect", reason, emit)
                emit("buff", value["buffKey"], reason)
                return
            raw_type = value.get("$type")
            action_type = (
                raw_type.split(",", 1)[0] if isinstance(raw_type, str) else None
            )
            if action_type == "Torappu.Battle.Action.Nodes+CreateBuffById":
                # GatherBuffs skips dynamic keys; prepare the runtime fallback.
                emit("buff", value.get("_buffKey"), reason)
            if template := value.get("templateKey"):
                emit("template", template, reason)
                if (
                    serialized
                    and value.get("buffKey")
                    and value.get("overrideEffectKey")
                ):
                    emit("effect", value["overrideEffectKey"], reason)
                if value.get("buffKey"):
                    if template == "peak_performance":
                        self.peak_performance_effect(value, "effect", reason, emit)
                    elif template in {"phenxi_t_1[peak]", "humus_s_2[peak]"}:
                        self.peak_performance_effect(
                            value, "peak_performance.effect", reason, emit
                        )
                self.buff_blackboard_resources(value, reason, emit)
            if action_type in CONSUMED_ACTION_TYPES:
                self.emit_consumers(action_resources(value), reason, emit)
            for field, item in value.items():
                self.consume_templates(
                    item,
                    reason,
                    emit,
                    serialized=serialized
                    and not (
                        action_type == CREATE_BUFF_WITH_OVERRIDE_EFFECT
                        and field == "_buff"
                    ),
                )
        elif isinstance(value, list):
            for item in value:
                self.consume_templates(item, reason, emit, serialized=serialized)

    def prefab_blackboard_resources(self, source, data, emit=None):
        emit = self.follow_reference if emit is None else emit
        # This template passes its effect blackboard through nested BuffData.
        # Keep the verified consumer until inherited action inputs are resolved.
        consumers = {
            ROUTES["globalbuff"] + "enemy_get_damage[levitateandmassloss]": (
                "effect",
                ("_buffs",),
            ),
        }
        consumer = consumers.get(source)
        if consumer is None:
            return
        key, fields = consumer
        for field in fields:
            for buff in data.get(field) or []:
                for parameter in buff.get("blackboard") or []:
                    value = parameter.get("valueStr")
                    if parameter.get("key") == key and value:
                        emit(key, value, f"{source}; BuffData.blackboard.{key}")

    def dynamic_field(
        self,
        source,
        path_id,
        field,
        value,
        *,
        operator=None,
        emit=None,
        component_class=None,
    ):
        if emit is None:

            def emit(kind, target, reason):
                self.follow_reference(kind, target, reason, operator=operator)

        reason = f"{source} object{path_id}{field}={value}"
        field_path = re.sub(r"\[\d+\]", "", field).lower()
        leaf = field_path.rsplit(".", 1)[-1]
        if (
            (
                component_class in CARD_EFFECT_PLUGIN_COMPONENTS
                and field_path == "._cardeffectpluginname"
            )
            or (
                component_class == "Torappu.Battle.Act44SideBattleManager"
                and field_path in {"._cardbuffeffectpluginkey", "._screeneffectkey"}
            )
            or (
                component_class == "Torappu.Battle.Act46SideBattleManager"
                and field_path
                in {
                    "._avalanchefxkeys",
                    "._edgelinerenderereffectkey",
                    "._addspeffectkey",
                }
            )
            or is_explicit_effect_option_path(component_class, field_path)
        ):
            # 这些字段已由对应组件的资源收集规则处理。
            return
        if (
            component_class == "Torappu.Battle.Effects.PauseAnotherEffect"
            and field_path == "._effect"
        ):
            # Entity.GetBuffEffect 查询已存在的实例，暂停操作本身不加载资源。
            return
        if (
            component_class == "Torappu.Battle.Kalts2StatesRecorder"
            and field_path == "._deckeffectbuffkey"
        ):
            # _DoApplyPunishCardBuff 以此键结束卡牌增益。
            return
        if (
            component_class == "Torappu.Battle.WangStoneTriggerManager"
            and field_path == "._triggeredeffectshowstatus"
        ):
            # OnEnvChanged receives this status while _PlayTriggeredLineEffect
            # loads the separate _triggeredLineEffectKey.
            return
        if component_class == "Torappu.Battle.CharacterSkinHooker":
            if field_path == "._replaceeffectpairs.toeffect":
                # GatherEffects 收集替换目标，来源键用于匹配和预载排除。
                emit("effect", value, reason)
                return
            if field_path == "._replaceeffectpairs.fromeffect":
                return
        if (
            component_class == "Torappu.Battle.EnvEffectToTile"
            and leaf == "effectbbkey"
        ):
            # EnvEffectToTile68535 reads this as a blackboard key. 68537
            # preloads effectKey and extraLoadKeys, handled by component_resources.
            return
        if source == ROUTES["environment"] + "env_027_rogue2enroll3" and leaf in {
            "_mutationeffectdeckbuffkey",
            "_ascensioneffectdeckbuffkey",
        }:
            # Rogue2InfectionManager70878 assigns DeckBuff identifiers, not art.
            return
        # DeckBuff.cardEffectType is an enum, not an asset key.
        if field.lower().endswith("._deckbuff.cardeffecttype"):
            return
        if leaf in {
            "m_name",
            "name",
            "animkey",
            "animname",
            "_animkey",
            "_endanimkey",
        }:
            return
        if source == "premain/abfontconfig" and leaf == "respath":
            # AbFontResourceRegistry loads fonts by path, not serialized pointers.
            emit("asset", str(PurePosixPath(value).with_suffix("")), reason)
        elif value.lower().startswith(tuple(ROUTES.values())):
            emit("asset", value.removesuffix(".prefab"), reason)
        elif leaf == "_cardbuffeffectplugin":
            # CreateCardBuffToAllCardWithEffect98786 / ToMaxCost100208 bind
            # through Deck66905/66751 -> ArtCollection65078 -> ResourceUrls27549.
            emit("card_effect_plugin", value, reason)
        elif (
            source == ROUTES["environment"] + "env_act44side_level_ctrl"
            and leaf == "_cardbuffeffectpluginkey"
        ):
            # Act44SideBattleManager._CreateDeployCardBuff69328 binds this
            # key to a card. ArtCollection uses GetBattleCardEffectPluginPath27549.
            emit("card_effect_plugin", value, reason)
        elif (
            source == ROUTES["environment"] + "env_037_act46side"
            and leaf == "_avalanchefxkeys"
        ):
            # Act46SideBattleManager.GatherEffects and _PlayAvalancheFx consume
            # every entry as a ResourceRouter effect key.
            emit("effect", value, reason)
        elif leaf == "_defaultskin" and source.startswith(ROUTES["token"]):
            emit("asset", "battle/prefabs/skins/trap/" + value, reason)
        elif (
            "effect" in leaf or (leaf == "key" and ".mapeffects[" in field.lower())
        ) and not any(x in leaf for x in ("duration", "scale", "time", "bone", "anim")):
            emit("effect", value, reason)
        elif leaf in {"_projectilekey", "projectilekey", "_projectile", "projectile"}:
            emit("projectile", value, reason)
        elif leaf in {"_tokenkey", "tokenkey", "token_key"}:
            emit("token", value, reason)
        elif leaf in {"_enemykey", "enemykey", "enemy_key"}:
            emit("enemy", value, reason)

    def run(self, *, defer_official=False):
        if self.snapshot["schema"] != BATTLE_INPUT_SCHEMA:
            raise ValueError("不支持的冻结配置schema")
        if (
            self.snapshot["material_version"]
            != self.materials.manifest["hot_update_version"]
            or self.catalog["material_version"]
            != self.materials.manifest["hot_update_version"]
        ):
            raise ValueError("配置、内容目录与适配版本不一致")
        if self.snapshot["source_manifest_sha256"] != self.materials.manifest_sha256:
            raise ValueError("冻结配置的材料清单身份不符")
        if not self.require_tables():
            return self.result()
        battle_features = self.battle_features()
        self.progress("正在扫描单位与关卡引用")
        if self.topic_resources is None:
            raise ValueError("单场资源规划缺少主题资源定义")
        mode_roots = self.topic_resources.battle_roots(
            self.snapshot["stage"]["node_type"]
        )
        self.add_common_roots("original common battle/service resource")
        for name in mode_roots:
            self.add(name, "original common battle/service resource")
        for key in COMMON_EFFECTS:
            self.route("effect", key, "original common effect preload")
        for stem in SERVICE_TABLE_STEMS:
            try:
                self.add(self.index.table_name(stem), "original required service/table")
            except ValueError as error:
                self.issue(stem, error)
        self.level()
        for index, operator in enumerate(self.snapshot["operators"]):
            self.operator(operator, index)
        topic_entry = self.snapshot["roguelike"].get("topic_entry", {})
        for index, operator in enumerate(topic_entry.get("temporary_operators", ())):
            self.operator(operator, index, temporary=True)
        self.features(battle_features)
        self.runes()
        self.scan()
        self.audio()
        self.scan()
        return self.result(defer_official=True) if defer_official else self.result()

    def public_resources(self, *, defer_official=False):
        from arkrogue.assets.conversion.player_builder import BOOTSTRAP_TABLES

        for table in BOOTSTRAP_TABLES:
            if table not in {"CampaignDB", "RoguelikeTopicDB"}:
                self.service_table(TABLE_STEMS[table], "required service table")
        self.add_common_roots("required public resource")
        for stem in SERVICE_TABLE_STEMS:
            self.service_table(stem, "required public service table")
        self.scan()
        return self.result(defer_official=defer_official)

    def verified_packages(self, *, require_fixed=True, defer_official=False):
        self.progress("正在校验包来源")
        direct = {row["bundle_id"] for row in self.roots.values()}
        packages = []
        for item in self.index.closure(direct):
            bundle = self.index.bundles[item]
            row = {
                **bundle,
                "direct_root": item in direct,
                "dependencies": list(self.index.dependencies.get(item, ())),
            }
            try:
                row["source"] = (
                    self.materials.bundle(bundle["name"], defer_official=True)
                    if defer_official
                    else self.materials.bundle(bundle["name"])
                )
                row["status"] = (
                    "verified_fixed_source"
                    if row["source"]["fixed"]
                    else "available_not_fixed"
                )
                if require_fixed and not row["source"]["fixed"]:
                    self.issue(
                        bundle["name"],
                        "同版本官方来源已核对，但尚未固定",
                        code="content.source_not_fixed",
                    )
            except (ValueError, FileNotFoundError) as error:
                row.update(
                    status="missing_or_mismatched", source=None, error=str(error)
                )
                self.issue(bundle["name"], error)
            packages.append(row)
        return packages

    def result(self, *, defer_official=False):
        packages = (
            self.verified_packages(defer_official=True)
            if defer_official
            else self.verified_packages()
        )
        return {
            "schema": "arkrogue-resource-plan-v1",
            "material_version": self.materials.manifest["hot_update_version"],
            "source_manifest_sha256": self.materials.manifest_sha256,
            **(
                {"config_sha256": self.snapshot["config_sha256"]}
                if "config_sha256" in self.snapshot
                else {}
            ),
            **(
                {"request": self.snapshot["resource_request"]}
                if "resource_request" in self.snapshot
                else {}
            ),
            "catalog_sha256": self.snapshot["catalog_sha256"],
            "index": {
                **self.index.source,
                "database_sha256": self.index.database_sha256,
            },
            "roots": sorted(self.roots.values(), key=lambda row: row["logical_name"]),
            "packages": packages,
            "object_graphs": self.graphs,
            "table_sources": self.table_sources,
            "required_tables": self.required_tables,
            "public_service_roots": PUBLIC_SERVICE_ROOTS,
            "audio": self.audio_plan,
            "feature_classifications": self.feature_classifications,
            "issues": self.issues,
            "ready": not self.issues,
            "summary": {
                "roots": len(self.roots),
                "packages": len(packages),
                "missing_packages": sum(
                    row["status"] != "verified_fixed_source" for row in packages
                ),
                "unresolved": len(self.issues),
            },
        }


@contextmanager
def planning_environment(
    resources,
    materials_path,
    metadata,
    python_tools,
    codec_source,
    official_client,
    reuse,
    references,
    verifier=None,
    *,
    index_digests=None,
    cached_index_tables=None,
    keep_readers=False,
    catalog_path=None,
    progress=None,
    topic_resources=None,
):
    from arkrogue.materials.catalog.store import CatalogReader
    from arkrogue.materials.catalog.data import catalog_paths

    with ExitStack() as stack:
        materials = Materials(
            materials_path,
            official_client,
            verifier=verifier,
            official_verified_cache=reuse.setdefault("official_verified_cache", {}),
        )

        def reader_stamp():
            return tuple(
                file_stamp(path)
                for path in (
                    *catalog_paths(catalog_path),
                    resources,
                    materials.manifest_path,
                    materials.client / METADATA_PATH,
                    materials.client / "Arknights_Data/sharedassets0.assets",
                    materials.client
                    / "Arknights_Data/PersistentData/Bundles"
                    / materials.manifest["manifest_name"],
                    *((metadata,) if metadata is not None else ()),
                )
            )

        stamp = reader_stamp() if keep_readers else None
        cached = reuse.get("_readers") if keep_readers else None
        if cached is not None and cached[0] == stamp:
            _, tables, index, _ = cached
        else:
            if cached is not None:
                close_planning_cache(reuse)
                for key in ("tables", "hubs", "graphs"):
                    reuse.pop(key, None)
            with ExitStack() as readers:
                tables = CatalogReader(
                    materials_path,
                    resources,
                    python_tools,
                    codec_source,
                    metadata=metadata,
                    state=materials_path.resolve().parents[1],
                    index_digests=index_digests,
                    verifier=verifier,
                    check_same_thread=not keep_readers,
                )
                readers.callback(tables.close)
                index = ResourceIndex(
                    resources,
                    database_sha256=tables.sources["resource_index"]["sha256"],
                    cached_tables=cached_index_tables,
                    check_same_thread=not keep_readers,
                )
                readers.callback(index.connection.close)
                if keep_readers:
                    if reader_stamp() != stamp:
                        raise ValueError("打开规划读取器时材料或目录发生变化")
                    reuse["_readers"] = stamp, tables, index, readers.pop_all()
                else:
                    stack.enter_context(readers.pop_all())
        objects = ObjectReader(
            None,
            index,
            materials,
            reuse.setdefault("graphs", OrderedDict()),
            retain_bundles=True,
            reader_factory=lambda: tables.unity,
        )

        scene_table_cache = {}

        def planner(snapshot, catalog):
            value = Planner(
                snapshot,
                catalog,
                index,
                materials,
                objects,
                metadata,
                lambda: tables.public_key,
                tables,
                reuse.setdefault("tables", {}),
                reuse.setdefault("hubs", {}),
                references,
                scene_table_cache=scene_table_cache,
                progress=progress,
                topic_resources=topic_resources,
            )
            stack.callback(value.close_keyed_readers)
            stack.callback(value.flush_facts)
            return value

        try:
            yield planner
            if keep_readers and reader_stamp() != stamp:
                close_planning_cache(reuse)
                for key in ("tables", "hubs", "graphs"):
                    reuse.pop(key, None)
                raise ValueError("规划期间材料或目录发生变化")
        finally:
            # Plans recheck selected sources before using parsed tables. Release
            # UnityPy bundle buffers after each operation.
            tables.release_bundles()


def close_planning_cache(reuse):
    cached = reuse.pop("_readers", None)
    if cached is not None:
        cached[3].close()


def planning_catalog_stamp(path):
    from arkrogue.materials.catalog.data import catalog_paths

    return tuple((file, file_stamp(file)) for file in catalog_paths(path))


def load_planning_catalog(path, reuse, *, read_data=True, force=False):
    from arkrogue.materials.catalog.data import read_topic_catalog

    stamp = planning_catalog_stamp(path)
    cached = reuse.get("_catalog_entry")
    if not force and cached is not None and cached[0] == stamp:
        return cached[1], cached[2]
    if len(stamp) == 2:
        from arkrogue.materials.catalog.index_db import ensure_catalog_index

        directory = path.parent.parent
        indexed = (
            ensure_catalog_index(
                ResourceLayout(directory.parent.parent),
                directory.name,
                path.stem,
                build=False,
            )
            if directory.parent.name == "catalog" and not force
            else None
        )
        catalog, digest = indexed or read_topic_catalog(path)
    else:
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        catalog = json.loads(raw) if read_data else None
    if planning_catalog_stamp(path) != stamp:
        raise ValueError(f"读取期间内容目录发生变化：{path}")
    if read_data:
        reuse["_catalog_entry"] = (stamp, catalog, digest)
    return catalog if read_data else None, digest


def _planning_index_stamps(indexes):
    return {name: file_stamp(path) for name, path in indexes.items()}


def warm_planning_tables(args, checkpoint):
    from arkrogue.materials.catalog.audio_data import read_audio_data

    reuse = args.planning_cache
    catalog, catalog_hash = load_planning_catalog(args.catalog, reuse)
    manifest = (args.materials / "manifest.json").read_bytes()
    identity = catalog_hash, hashlib.sha256(manifest).hexdigest()
    if reuse.get("identity", identity) != identity:
        close_planning_cache(reuse)
        reuse.clear()
    reuse["identity"] = identity
    with planning_environment(
        args.resources,
        args.materials,
        args.metadata,
        args.python_tools,
        args.codec_source,
        args.client,
        reuse,
        None,
        args.verifier,
        cached_index_tables=reuse.setdefault("_index_tables_entry", {}),
        keep_readers=True,
        catalog_path=args.catalog,
    ) as make_planner:
        planner = make_planner({}, catalog)
        for stem, root_type, dictionary in (
            ("gamedata/excel/character_table", "Torappu.CharacterData", True),
            ("gamedata/excel/skill_table", "Torappu.SkillDataBundle", True),
            (
                "gamedata/levels/enemydata/enemy_database",
                "Torappu.EnemyDatabase",
                False,
            ),
            ("gamedata/excel/charword_table", "Torappu.CharWordTable", False),
        ):
            checkpoint()
            planner.table(stem, root_type, dictionary=dictionary)
        checkpoint()
        planner.table_fact(
            "audio",
            "gamedata/excel/audio_data",
            lambda: read_audio_data(planner.table_reader),
        )


def plan_snapshot(
    snapshot_path: Path,
    catalog_path: Path,
    resources: Path,
    materials_path: Path,
    metadata: Path | None,
    python_tools: Path,
    codec_source: Path,
    *,
    official_client: Path | None = None,
    reuse=None,
    reference_cache=True,
    verifier=None,
    catalog=None,
    catalog_hash=None,
    progress=None,
    topic_resources=None,
    prepare_selected=None,
) -> dict:
    from arkrogue.core.state_access import state_lease

    with (
        state_lease(materials_path.resolve().parents[1])
        if reference_cache
        else nullcontext()
    ):
        snapshot = (
            snapshot_path
            if isinstance(snapshot_path, dict)
            else json.loads(snapshot_path.read_bytes())
        )
        keep_readers = reuse is not None and reference_cache
        reuse = reuse if reuse is not None else {}
        progress = progress or (lambda _: None)
        force_verify = bool(getattr(verifier, "force", False))
        if catalog is None or catalog_hash is None or force_verify:
            catalog, catalog_hash = load_planning_catalog(
                catalog_path, reuse, read_data=True, force=force_verify
            )
        if snapshot["catalog_sha256"] != catalog_hash:
            raise ValueError("冻结配置的内容目录摘要不符")
        manifest_bytes = (materials_path / "manifest.json").read_bytes()
        manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
        identity = (catalog_hash, manifest_hash)
        if reuse.get("identity", identity) != identity:
            close_planning_cache(reuse)
            reuse.clear()
        reuse["identity"] = identity

        indexes = {"resource_index": resources}
        if metadata is not None:
            indexes["metadata"] = metadata
        stamps = _planning_index_stamps(indexes)
        cached = reuse.get("_index_digests_entry")
        if (
            cached is not None
            and cached[0] == stamps
            and not getattr(verifier, "force", False)
        ):
            index_digests = cached[1]
        else:
            index_digests = {name: sha256(path) for name, path in indexes.items()}
            if _planning_index_stamps(indexes) != stamps:
                raise ValueError("读取期间资源规划索引发生变化")
            if cached is None or cached[1] != index_digests:
                if cached is not None:
                    close_planning_cache(reuse)
                    for key in ("_index_tables_entry", "graphs", "tables", "hubs"):
                        reuse.pop(key, None)
            reuse["_index_digests_entry"] = (stamps, index_digests)

        with ExitStack() as stack:
            references = None
            if reference_cache:
                reference_key = shared_reference_identity(
                    manifest_bytes, materials_dir=materials_path
                )
                references = stack.enter_context(
                    open_reference_index(
                        ResourceLayout(materials_path.resolve().parents[1]).references,
                        reference_key,
                    )
                )
            progress("正在加载目录与数据表")
            make_planner = stack.enter_context(
                planning_environment(
                    resources,
                    materials_path,
                    metadata,
                    python_tools,
                    codec_source,
                    official_client,
                    reuse,
                    references,
                    verifier,
                    index_digests=index_digests,
                    cached_index_tables=reuse.setdefault("_index_tables_entry", {}),
                    keep_readers=keep_readers and not force_verify,
                    catalog_path=catalog_path,
                    progress=progress,
                    topic_resources=topic_resources(battle_resource_mode(snapshot))
                    if topic_resources is not None
                    else None,
                )
            )
            planner = make_planner(snapshot, catalog)
            result = (
                planner.run(defer_official=True)
                if prepare_selected is not None
                else planner.run()
            )
            if _planning_index_stamps(indexes) != stamps:
                close_planning_cache(reuse)
                for key in (
                    "_index_digests_entry",
                    "_index_tables_entry",
                    "graphs",
                    "tables",
                    "hubs",
                ):
                    reuse.pop(key, None)
                raise ValueError("规划期间资源规划索引发生变化")
            result["snapshot_sha256"] = (
                hashlib.sha256(
                    json.dumps(snapshot, sort_keys=True).encode()
                ).hexdigest()
                if isinstance(snapshot_path, dict)
                else sha256(snapshot_path)
            )
            from arkrogue.assets.planning.request import ResourceRequest, bind_plan

            resource_request = ResourceRequest(
                "battle",
                catalog_hash,
                battle_resource_mode(snapshot),
                battle_sha256=result["snapshot_sha256"],
            )
            if prepare_selected is not None:
                pending = [
                    row
                    for row in result["packages"]
                    if row["source"] is not None and row["source"]["sha256"] is None
                ]
                if pending:
                    from arkrogue.assets.planning.request import complete_plan

                    if complete_plan(result):
                        result = prepare_selected(result)
                    else:
                        for row in pending:
                            row["source"] = planner.materials.bundle(row["name"])
            return bind_plan(result, resource_request)
