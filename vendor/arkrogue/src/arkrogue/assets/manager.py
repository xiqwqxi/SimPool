"""Own resource preparation, publication and storage for one user-data root."""

from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
import copy
import hashlib
import json
import threading
import uuid

from arkrogue.core.runtime_paths import STATE, PYTHON_TOOLS, CODEC_SOURCE
from arkrogue.core.state_access import state_lease
from arkrogue.core.layout import ResourceLayout
from arkrogue.materials.context import material_directory, client_source
from arkrogue.materials.catalog.data import Catalog, catalog_paths, only_topic
from arkrogue.materials.verification import file_identity
from arkrogue.core.battle_wire import encode_battle_input
from arkrogue.assets.conversion.store import atomic_output


@dataclass(frozen=True)
class CleanupPlan:
    state: Path
    targets: tuple[str, ...]
    identities: tuple
    active_store: str | None
    active_run: Path | None
    current: bool
    material: str | None
    include_obsolete: bool


class ResourceUse:
    def __init__(self, manager, token):
        self._manager = manager
        self._token = token

    def close(self):
        with self._manager._uses_lock:
            self._manager._uses.pop(self._token, None)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class AssetManager:
    def __init__(
        self,
        *,
        state=STATE,
        python_tools=PYTHON_TOOLS,
        codec_source=CODEC_SOURCE,
        runtime_paths=None,
        topic_resources=None,
    ):
        self.runtime_paths = runtime_paths
        self.topic_resources = topic_resources
        self.layout = ResourceLayout(state)
        self.state = self.layout.state
        self.python_tools = Path(python_tools)
        self.codec_source = Path(codec_source)
        self._write_lock = threading.RLock()
        # Reference checks and deletion share this lock. Readers release it before decoding.
        self._uses_lock = threading.RLock()
        self._details_lock = threading.Lock()
        self._uses = {}
        self._identities = {}
        self._catalog_cache = {}
        self._details = {}
        self._stage_details_cache = {}

    @contextmanager
    def _writing(self):
        with self._write_lock, state_lease(self.state):
            yield

    def retain(self, owner, references):
        paths = tuple(Path(path).resolve() for path in references)
        for path in paths:
            self.layout.relative(path)
        token = uuid.uuid4().hex
        with self._uses_lock:
            self._uses[token] = (owner, paths)
        return ResourceUse(self, token)

    def _protected(self, path, *, ignore_owner=None):
        path = Path(path).resolve()
        return any(
            path.is_relative_to(used) or used.is_relative_to(path)
            for owner, paths in self._uses.values()
            if owner != ignore_owner
            for used in paths
        )

    def _prune_preparations(self, protected):
        from arkrogue.assets.deploy.storage import prune_preparations

        with self._uses_lock:
            records = [
                path
                for _, paths in self._uses.values()
                for path in paths
                if path.name == "prepared.json"
            ]
            return prune_preparations(self.state, [*protected, *records])

    def version_paths(self, version=None):
        directory = material_directory(state=self.state, version=version)
        return self.layout.materials(directory), self.layout.catalog(directory)

    def catalog(self, version=None, *, topic_id=None, read_only=False):
        _, directory = self.version_paths(version)
        return self._catalog(version, topic_id=topic_id or only_topic(directory))

    def catalog_common(self, version=None):
        return self._catalog(version, topic_id=None)

    def _catalog(self, version, *, topic_id):
        layout = self.layout
        directory = material_directory(state=self.state, version=version)
        path = (
            layout.common_catalog(directory)
            if topic_id is None
            else layout.topic_catalog(directory, topic_id)
        )
        paths = catalog_paths(path)
        with self._details_lock:
            stamp = tuple(file_identity(file.stat()) for file in paths)
            key = (directory, topic_id)
            cached = self._catalog_cache.get(key)
            if (
                cached is not None
                and cached[0] == stamp
                and cached[1].version == version
            ):
                return cached[1]
            loader = Catalog.load_common if topic_id is None else Catalog.load
            options = {"topic_id": topic_id} if topic_id is not None else {}
            catalog = loader(state=self.state, version=version, **options)
            if stamp != tuple(file_identity(file.stat()) for file in paths):
                raise ValueError("读取期间内容目录发生变化")
            self._catalog_cache[key] = stamp, catalog
            return catalog

    def _request(
        self,
        snapshot,
        *,
        version=None,
        client=None,
        progress=None,
        planning_cache=None,
        topic_id=None,
    ):
        materials, catalog = self.version_paths(version)
        if isinstance(snapshot, dict):
            topic_id = snapshot["roguelike"]["topic_id"]
        topic_id = topic_id or only_topic(catalog)
        return SimpleNamespace(
            snapshot=snapshot,
            also=[],
            catalog=self.layout.topic_catalog(catalog.name, topic_id),
            topic_id=topic_id,
            resources=catalog / "resources.sqlite",
            materials=materials,
            metadata=None,
            python_tools=self.python_tools,
            codec_source=self.codec_source,
            cache_root=self.layout.battles,
            client=client
            if client is not None
            else client_source(state=self.state, version=version),
            no_convert=False,
            progress=progress,
            planning_cache=planning_cache,
            topic_resources=self.topic_resources,
            reclaim=self.reclaim_for_space,
        )

    def plan_battle(
        self,
        version,
        frozen_input,
        *,
        progress=None,
        planning_cache=None,
        preparation_timings=None,
        conversion_session=None,
    ):
        from arkrogue.assets.conversion.selection import (
            bind_converted_sources,
            prepare_selection,
            recover_material_additions,
        )
        from arkrogue.assets.planning.session import BattlePlanningSession
        from arkrogue.materials.verification import FileVerifier

        with self._writing(), FileVerifier(self.state) as verifier:
            args = self._request(
                frozen_input,
                version=version,
                progress=progress,
                planning_cache=planning_cache,
            )
            args.verifier = verifier

            def prepare_selected(plan):
                recover_material_additions(args.materials)
                metrics = {}
                prepared_plan, _, _, root = prepare_selection(
                    plan,
                    args,
                    snapshot_sha256=plan["snapshot_sha256"],
                    staging=self.layout.staging,
                    timings=preparation_timings,
                    preparation_metrics=metrics,
                    conversion_session=conversion_session,
                )
                receipt = json.loads((root / "prepared.json").read_bytes())
                preparation_timings.update(metrics)
                return bind_converted_sources(prepared_plan, receipt)

            return BattlePlanningSession(
                args,
                prepare_selected=prepare_selected
                if preparation_timings is not None
                else None,
            )(frozen_input)

    def warm_planning(self, version, planning_cache, checkpoint):
        from arkrogue.materials.verification import FileVerifier
        from arkrogue.assets.planning.planner import warm_planning_tables

        with (
            state_lease(self.state),
            self.retain("planning", self.version_paths(version)),
            FileVerifier(self.state) as verifier,
        ):
            checkpoint()
            args = self._request(None, version=version, planning_cache=planning_cache)
            args.verifier = verifier
            warm_planning_tables(args, checkpoint)

    def prepare(
        self,
        version,
        target,
        *,
        progress=lambda *a, **k: None,
        checkpoint=lambda: None,
        client=None,
        verify_all=False,
        protected=(),
        verifier=None,
        loading_seconds=None,
        conversion_session=None,
        topic_id=None,
    ):
        from arkrogue.assets.conversion.battle_prep import _assemble as assemble
        from arkrogue.assets.conversion.public_service import prepare_public
        from arkrogue.materials.verification import FileVerifier

        with self._writing():
            checkpoint()
            from arkrogue.assets.planning.request import ResourceRequest

            if isinstance(target, ResourceRequest):
                target.to_dict()
                if target.kind != "public":
                    raise ValueError("单场装配必须提供已验证的战斗计划")
                if (
                    target.catalog_sha256
                    != self.scope_request(
                        version, target.kind, topic_id=topic_id
                    ).catalog_sha256
                ):
                    raise ValueError("资源请求不属于所选内容目录")
                with (
                    nullcontext(verifier)
                    if verifier is not None
                    else FileVerifier(self.state, force=verify_all)
                ) as checks:
                    return prepare_public(
                        progress,
                        state=self.state,
                        client=client
                        if client is not None
                        else client_source(state=self.state, version=version),
                        verifier=checks,
                        checkpoint=checkpoint,
                        version=version,
                        manager=self,
                        loading_seconds=loading_seconds,
                        topic_id=topic_id,
                    )
            from arkrogue.assets.planning.resolution import ResolvedBattle

            if not isinstance(target, ResolvedBattle):
                raise TypeError("资源准备需要范围请求或已解析战斗")
            frozen = target.to_dict()["battle_input"]
            raw = encode_battle_input(frozen)
            identity = hashlib.sha256(
                json.dumps(frozen, sort_keys=True).encode()
            ).hexdigest()
            snapshot = self.layout.input(identity)
            with atomic_output(snapshot, binary=True) as stream:
                stream.write(raw)
            args = self._request(
                snapshot,
                version=version,
                client=client,
                progress=progress,
                topic_id=frozen["roguelike"]["topic_id"],
            )
            args.verify_all = verify_all
            args.checkpoint = checkpoint
            args.conversion_session = conversion_session
            args.resolved_battles = {hashlib.sha256(raw).hexdigest(): target}
            result = assemble(args, timings=loading_seconds)
            checkpoint()
            result["removed_preparations"] = self._prune_preparations(
                [*protected, *result.get("battles", [])]
            )
            return result

    def scope_request(self, version, kind, *, topic_id=None):
        from arkrogue.assets.planning.request import ResourceRequest

        if kind != "public":
            raise ValueError("资源准备范围无效")

        _, catalog = self.version_paths(version)
        topic_id = topic_id or only_topic(catalog)
        digest = self.catalog(version, topic_id=topic_id).sha256
        return ResourceRequest(kind, digest)

    def convert(self, materials):
        from arkrogue.assets.conversion.player_builder import prepare

        with self._writing():
            if Path(materials).resolve().parents[1] != self.state:
                raise ValueError("转换材料不属于当前用户数据目录")
            return prepare(
                materials,
                self.python_tools,
                self.codec_source,
                reclaim=self.reclaim_for_space,
            )

    def stage_details(
        self,
        version,
        catalog,
        key,
        *,
        read_only=False,
        preview=False,
    ):
        from arkrogue.materials.catalog.battle_details import BattleDetails
        from arkrogue.materials.catalog.store import catalog_reference

        lease = nullcontext() if read_only else state_lease(self.state)
        with self._details_lock, lease:
            with self._uses_lock:
                if version is None:
                    version = getattr(catalog, "version", None)
                    if version is None:
                        version = catalog_reference(
                            catalog.sha256, state=self.state
                        ).version
                directory = version.directory
                identity = (
                    directory,
                    catalog.sha256,
                    catalog.data.get("theme", {}).get("id"),
                )
                entry = self._details.get(identity)
                if entry is None:
                    use = self.retain(
                        "stage-details",
                        [
                            self.layout.materials(directory),
                            self.layout.catalog(directory),
                        ],
                    )
            if entry is None:
                try:
                    # Preview and configuration threads use the reader under _details_lock.
                    details = BattleDetails(
                        catalog,
                        state=self.state,
                        version=version,
                        python_tools=self.python_tools,
                        codec_source=self.codec_source,
                        check_same_thread=False,
                        persist_schema=not read_only,
                    )
                except BaseException:
                    use.close()
                    raise
                self._details[identity] = (details, use)
            else:
                details, _ = entry
            cache_key = (identity, key, preview)
            cached = self._stage_details_cache.get(cache_key)
            if cached is not None:
                return copy.deepcopy(cached)
            result = details.stage(key, preview=True) if preview else details.stage(key)
            save = getattr(catalog.data, "save_stage_preview", None)
            if save is not None:
                summary = {
                    field: result[field]
                    for field in ("box_candidates", "events", "hidden_groups")
                }
                summary["enemies"] = [
                    {
                        field: row[field]
                        for field in (
                            "id",
                            "name",
                            "level",
                            "condition",
                            "hidden_groups",
                        )
                    }
                    for row in result["enemies"]
                ]
                try:
                    stamps = details.source_stamps(key)
                except OSError:
                    pass
                else:
                    save(key, summary, stamps)
            if len(self._stage_details_cache) >= 64:
                self._stage_details_cache.pop(next(iter(self._stage_details_cache)))
            self._stage_details_cache[cache_key] = copy.deepcopy(result)
            return result

    def stage_preview(self, version, catalog, key):
        load = getattr(catalog.data, "stage_preview", None)
        preview = load(key) if load is not None else None
        if preview is not None:
            return preview
        return self.stage_details(version, catalog, key, read_only=True, preview=True)

    def warm_catalog_index(self, version, topic_id, progress):
        from arkrogue.assets.planning.planner import Planner
        from arkrogue.materials.catalog.battle_details import BattleDetails

        catalog = self.catalog(version, topic_id=topic_id)
        if not hasattr(catalog.data, "stage_preview"):
            return
        unavailable = []
        rows = []
        with closing(
            BattleDetails(
                catalog,
                state=self.state,
                version=version,
                python_tools=self.python_tools,
                codec_source=self.codec_source,
            )
        ) as details:
            for key in details.stages:
                try:
                    if catalog.data.stage_preview(key) is None:
                        rows.append(
                            (
                                key,
                                details.stage(key, preview=True),
                                details.source_stamps(key),
                            )
                        )
                except (OSError, ValueError) as error:
                    unavailable.append((key, str(error)))
            if rows:
                catalog.data.save_stage_previews(rows)
            planner = Planner(
                {},
                catalog.data,
                details.index,
                details.objects.materials,
                details.objects,
                None,
                lambda: details.reader.public_key,
                details.reader,
            )
            self._warm_planning_index(planner, progress)
        if unavailable:
            progress(
                f"{len(unavailable)} 个关卡摘要未建立，查询时将重新读取原版关卡",
                issues=unavailable,
            )

    @staticmethod
    def _warm_planning_index(planner, progress):
        errors = []
        for stem, root, section in (
            (
                "gamedata/levels/enemydata/enemy_database",
                "Torappu.EnemyDatabase",
                "enemies",
            ),
            ("gamedata/excel/character_table", "Torappu.CharacterData", ""),
            ("gamedata/excel/skill_table", "Torappu.SkillDataBundle", ""),
            ("gamedata/excel/token_table", "Torappu.CharacterData", ""),
            ("gamedata/excel/skin_table", "Torappu.SkinTable", "buildinEvolveMap"),
            ("gamedata/excel/skin_table", "Torappu.SkinTable", "charSkins"),
            ("gamedata/buff_table", "Torappu.BuffData", ""),
        ):
            try:
                planner.warm_keyed_rows(stem, root, section)
            except (OSError, KeyError, ValueError) as error:
                errors.append((stem, str(error)))
            finally:
                planner.close_keyed_readers()
        for stem, read in (
            (
                "gamedata/excel/audio_data",
                lambda: planner.audio_bank_index(*planner.audio_tables()[0]),
            ),
            (
                "gamedata/excel/charword_table",
                lambda: planner.table(
                    "gamedata/excel/charword_table", "Torappu.CharWordTable"
                ),
            ),
        ):
            try:
                read()
            except (OSError, KeyError, ValueError) as error:
                errors.append((stem, str(error)))
        planner.flush_facts()
        if errors:
            progress("部分规划表未建立索引，首次使用时重新读取", issues=errors)

    def close_details(self):
        with self._details_lock:
            self._stage_details_cache.clear()
            for identity, (details, use) in tuple(self._details.items()):
                details.close()
                del self._details[identity]
                use.close()

    def context(self, version=None, *, topic_id=None):
        from arkrogue.assets.deploy.connection import resource_context

        with self._write_lock:
            return resource_context(
                self.state,
                self._identities,
                version,
                python_tools=self.python_tools,
                codec_source=self.codec_source,
                topic_id=topic_id,
            )

    def preparation_details(self, record, context):
        from arkrogue.assets.deploy.connection import preparation_details

        with self._write_lock:
            return preparation_details(record, state=self.state, context=context)

    def retain_preparation(self, owner, record, *, runtime=False, records=True):
        with self._write_lock:
            data = json.loads(Path(record).read_bytes())
            inventory = json.loads(Path(data["prepared_resources"]).read_bytes())
            paths = [Path(inventory["resource_root"]).parent]
            if records:
                paths.append(Path(record))
            if runtime:
                paths.append(self.layout.runtime)
            return self.retain(owner, paths)

    @contextmanager
    def _scene_pairs_source(self, version):
        from arkrogue.materials.catalog.store import CatalogReader
        from arkrogue.materials.verification import FileVerifier
        from arkrogue.assets.deploy.scene_pairs import TABLE_NAME

        materials, catalog = self.version_paths(version)
        with self._writing(), FileVerifier(self.state) as verifier:
            reader = CatalogReader(
                materials,
                catalog / "resources.sqlite",
                self.python_tools,
                self.codec_source,
                state=self.state,
                verifier=verifier,
            )
            try:
                if reader.sources["manifest"]["sha256"] != version.manifest_sha256:
                    raise ValueError("场景复用映射的固定材料清单已变化")
                raw, source = reader.extract_text(TABLE_NAME)
                yield raw, source, reader.public_key
            finally:
                reader.close()

    def needs_scene_pairs(self, version):
        from arkrogue.assets.deploy.scene_pairs import has_valid_scene_pairs

        with self._scene_pairs_source(version) as (raw, _, key):
            return not has_valid_scene_pairs(self.layout, version, raw, key)

    def publish_scene_pairs(self, version, exported_path):
        from arkrogue.assets.deploy.scene_pairs import publish_scene_pairs

        with self._scene_pairs_source(version) as (raw, source, key):
            return publish_scene_pairs(
                self.layout, version, source, raw, key, exported_path
            )

    def deploy(
        self,
        version,
        record,
        *,
        deployed_files,
        incremental,
        scene_pairs_output=None,
        verifier=None,
    ):
        from arkrogue.assets.deploy.connection import (
            deploy_resources,
            install_runtime_materials,
            install_player_program,
        )
        from arkrogue.materials.verification import FileVerifier

        with (
            self._writing(),
            (
                nullcontext(verifier)
                if verifier is not None
                else FileVerifier(self.state)
            ) as checks,
        ):

            def install_runtime(runtime):
                if self.runtime_paths is not None:
                    install_player_program(runtime, self.runtime_paths, verifier=checks)
                install_runtime_materials(
                    runtime, state=self.state, verifier=checks, version=version
                )

            before = checks.metrics()
            result = deploy_resources(
                record,
                state=self.state,
                deployed_files=deployed_files,
                incremental=incremental,
                version=version,
                scene_pairs_output=scene_pairs_output,
                verifier=checks,
                install_runtime=install_runtime,
            )
            return result, {
                **result["metrics"],
                **{key: value - before[key] for key, value in checks.metrics().items()},
            }

    def mark_verified(self, root):
        from arkrogue.assets.deploy.storage import mark_verified

        with self._writing():
            mark_verified(root)

    def inventory(self):
        with self._write_lock:
            path = self.layout.runtime / "prepared-resources.json"
            return json.loads(path.read_bytes()) if path.is_file() else {}

    def storage_status(self, *, active_store=None, active_run=None):
        from arkrogue.assets.deploy.storage import storage_status, measure_paths

        with self._write_lock:
            status = storage_status(
                self.state, active_store=active_store, active_run=active_run
            )
            with self._uses_lock:
                status["cleanup_paths"] = [
                    p
                    for p in status["cleanup_paths"]
                    if not self._protected(self.state / p)
                ]
                status["protected"] = [
                    {"owner": owner, "paths": [self.layout.relative(p) for p in paths]}
                    for owner, paths in self._uses.values()
                ]
            status["reclaimable_bytes"] = measure_paths(
                [self.state / p for p in status["cleanup_paths"]]
            )["reclaimable_bytes"]
            return status

    def _cleanup_identity(self, relative):
        from arkrogue.materials.verification import file_identity

        root = self.state / relative
        paths = [root, *sorted(root.rglob("*"))] if root.is_dir() else [root]
        for path in paths:
            if path.is_symlink() or path.is_junction():
                raise ValueError(f"清理目录包含重解析链接，请人工检查：{path}")
        return tuple((self.layout.relative(p), file_identity(p.stat())) for p in paths)

    def plan_cleanup(
        self,
        *,
        active_store=None,
        active_run=None,
        current=False,
        material=None,
        include_obsolete=True,
        releasing_player=False,
    ):
        from arkrogue.assets.deploy.storage import cleanup_targets

        with self._writing():
            targets = tuple(
                cleanup_targets(
                    self.state,
                    active_store=active_store,
                    active_run=active_run,
                    current=current,
                    material=material,
                    include_obsolete=include_obsolete,
                )
            )
            with self._uses_lock:
                ignore_owner = "player" if current and releasing_player else None
                blocked = [
                    p
                    for p in targets
                    if self._protected(self.state / p, ignore_owner=ignore_owner)
                ]
            requested = (
                set(
                    cleanup_targets(
                        self.state,
                        active_store=active_store,
                        active_run=active_run,
                        current=current,
                        material=material,
                        include_obsolete=False,
                    )
                )
                if current or material
                else set()
            )
            blocked_requested = [p for p in blocked if p in requested]
            if blocked_requested:
                raise ValueError(
                    "资源仍被使用，不能清理：" + "，".join(blocked_requested)
                )
            targets = tuple(
                sorted(
                    p for p in targets if p not in blocked and (self.state / p).exists()
                )
            )
            return CleanupPlan(
                self.state,
                targets,
                tuple(self._cleanup_identity(p) for p in targets),
                active_store,
                active_run,
                current,
                material,
                include_obsolete,
            )

    def cleanup_reclaimable_bytes(self, plan):
        from arkrogue.assets.deploy.storage import measure_paths

        return measure_paths([self.state / path for path in plan.targets])[
            "reclaimable_bytes"
        ]

    def material_reclaimable_bytes(self, material, *, active_store):
        from arkrogue.assets.deploy.storage import cleanup_targets, measure_paths

        with self._write_lock:
            targets = cleanup_targets(
                self.state,
                active_store=active_store,
                material=material,
                include_obsolete=False,
            )
            return measure_paths([self.state / path for path in targets])[
                "reclaimable_bytes"
            ]

    def cleanup(self, plan, *, before_delete=None):
        from arkrogue.assets.deploy.storage import cleanup_targets, remove_managed

        with self._writing():
            if plan.state != self.state:
                raise ValueError("清理计划不属于当前用户数据目录")
            allowed = set(
                cleanup_targets(
                    self.state,
                    active_store=plan.active_store,
                    active_run=plan.active_run,
                    current=plan.current,
                    material=plan.material,
                    include_obsolete=plan.include_obsolete,
                )
            )
            with self._uses_lock:
                for relative, identity in zip(plan.targets, plan.identities):
                    self.layout.relative(self.state / relative)
                    if (
                        relative not in allowed
                        or self._protected(self.state / relative)
                        or self._cleanup_identity(relative) != identity
                    ):
                        raise ValueError("资源清理条件已变化，请重新查看本地存储")
                if plan.targets and before_delete is not None:
                    before_delete()
                for relative in plan.targets:
                    remove_managed(self.state, relative)
            return {
                "deleted": list(plan.targets),
                **self.storage_status(
                    active_store=plan.active_store, active_run=plan.active_run
                ),
            }

    def reclaim_for_space(self, *, protect=()):
        with self.retain("resource-staging", protect):
            return self._reclaim_unused_caches()

    def _reclaim_unused_caches(self):
        inventory = self.inventory()
        plan = self.plan_cleanup(active_store=inventory.get("store_id"))
        selected = [
            (p, i)
            for p, i in zip(plan.targets, plan.identities)
            if p.startswith(("cache/", "staging/"))
        ]
        plan = replace(
            plan,
            targets=tuple(p for p, _ in selected),
            identities=tuple(i for _, i in selected),
        )
        return self.cleanup(plan)

    def close(self):
        self.close_details()
