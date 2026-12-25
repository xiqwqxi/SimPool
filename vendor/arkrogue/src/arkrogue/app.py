"""Orchestrate local materials, scoped resource preparation and the Player."""

from contextlib import contextmanager
import copy
import hashlib
import time
from pathlib import Path

from arkrogue.core.errors import DomainError, RemoteError
from arkrogue.core.runtime_paths import resolve_runtime_paths
from arkrogue.core.wire_ids import BATTLE_INPUT_SCHEMA


submit = None


def discover_resident_pid(state):
    from arkrogue.player.resident import discover_resident_pid as discover

    return discover(state)


class ArkRogue:
    """Public application interface for local catalogs, battle inputs and Player sessions."""

    def __init__(self, state=None, progress=None):
        self.paths = resolve_runtime_paths(state=state)
        self.state = self.paths.state
        self.progress = progress or (lambda *args, **kwargs: None)
        self._catalogs = self._resources()
        self._version_cache = None

    def close(self):
        self._catalogs.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _resources(self, unity=None):
        from arkrogue.assets.manager import AssetManager
        from arkrogue.spec.topics.registry import get_topic

        paths = resolve_runtime_paths(
            state=self.state,
            dependencies=self.paths.dependencies,
            unity_runtime=unity,
        )
        return AssetManager(
            state=self.state,
            runtime_paths=paths,
            topic_resources=lambda topic_id: get_topic(topic_id).resources,
            python_tools=paths.dependencies / "python-tools",
            codec_source=paths.dependencies / "ark-unpacker-lz4ak/src",
        )

    def _version(self):
        from arkrogue.materials.context import (
            installed_material_directory,
            load_context,
        )
        from arkrogue.materials.verification import file_identity

        directory = installed_material_directory(state=self.state, validate=False)
        if directory is None:
            raise FileNotFoundError(
                "当前数据目录没有已启用的材料，请执行 arkrogue setup"
            )
        layout = self._catalogs.layout
        stamp = (
            directory,
            *(
                file_identity(path.stat())
                for path in (
                    layout.common_catalog(directory),
                    layout.materials(directory) / "manifest.json",
                )
            ),
        )
        if self._version_cache is None or self._version_cache[0] != stamp:
            self._version_cache = stamp, load_context(self.state, directory)
        return self._version_cache[1]

    @contextmanager
    def _host(
        self,
        resources,
        version,
        *,
        topic_id,
        control=False,
        diagnostics=False,
        review=False,
        on_launched=None,
    ):
        from arkrogue.player.host import PlayerHost

        host = PlayerHost(
            state=self.state,
            resources=resources,
            resource_context=lambda: resources.context(version, topic_id=topic_id),
            version=version,
            review_result=review,
            enable_battle_commands=control,
            enable_diagnostics=diagnostics,
            authenticate_host=False,
        )
        try:
            request = resources.scope_request(version, "public", topic_id=topic_id)
            record = resources.prepare(
                version, request, progress=self.progress, topic_id=topic_id
            )
            launch = {} if on_launched is None else {"on_launched": on_launched}
            host.initialize(record, self.progress, **launch)
            yield host
        finally:
            host.close()

    def status(self):
        from arkrogue.assets.deploy.unity_runtime import resolve_unity_runtime
        from arkrogue.materials.catalog.data import Catalog
        from arkrogue.player.resident import _resident_sessions

        version = None
        material_issue = None
        try:
            version = self._version()
        except (OSError, ValueError) as error:
            material_issue = str(error)
        try:
            unity = resolve_unity_runtime(self.state, allow_download=False)
        except FileNotFoundError:
            unity = None
        return {
            "state": str(self.state),
            "material_version": version.material_version if version else None,
            "material_directory": version.directory if version else None,
            "material_issue": material_issue,
            "unity_ready": unity is not None,
            "unity_runtime": str(unity) if unity else None,
            "registered_topics": self.list_topics(),
            "built_topics": list(
                Catalog.available_topics(state=self.state, version=version)
            )
            if version
            else [],
            "sessions": [
                {
                    "pid": pid,
                    "topic_id": session.get("topic_id"),
                    "state": session["state"],
                }
                for pid, session in sorted(_resident_sessions(self.state, prune=False))
            ],
        }

    def setup(self, client=None, unity_runtime=None, allow_download=True):
        from arkrogue.assets.deploy.unity_runtime import resolve_unity_runtime
        from arkrogue.core.state_access import state_lease
        from arkrogue.materials.catalog.data import Catalog
        from arkrogue.materials.discovery import discover_client
        from arkrogue.materials.installation import MaterialInstallation
        from arkrogue.materials.versions import GameVersions
        from arkrogue.spec.topics.registry import get_topic, list_topics

        with state_lease(self.state):
            client = discover_client(self.state, explicit_client=client)
            if client is None:
                raise FileNotFoundError(
                    "未找到本机官方客户端，请使用 arkrogue setup --client <目录>"
                )
            unity = resolve_unity_runtime(
                self.state,
                explicit_source=unity_runtime,
                allow_download=allow_download,
                progress=self.progress,
            )
            resources = self._resources(unity)
            try:
                versions = GameVersions(
                    self.progress,
                    state=self.state,
                    topic_ids=tuple(topic.ID for topic in list_topics()),
                    installation=MaterialInstallation(
                        self.state,
                        reclaim=resources.reclaim_for_space,
                        dependencies=self.paths.dependencies,
                    ),
                )
                old_directory = versions.active_directory()
                assessment = versions.inspect(client)
                if not assessment["compatible"]:
                    raise ValueError(
                        "客户端版本不兼容：" + "；".join(assessment["issues"])
                    )
                version = versions.prepare(assessment["id"])
                topics = Catalog.available_topics(state=self.state, version=version)
                for topic_id in topics:
                    topic = get_topic(topic_id)
                    if getattr(topic, "supports_stage_preview", False):
                        self.progress("正在建立关卡摘要与规划表索引")
                        resources.warm_catalog_index(version, topic_id, self.progress)
                with self._host(
                    resources,
                    version,
                    topic_id=topics[0],
                ):
                    if resources.needs_scene_pairs(version):
                        raise RuntimeError("公共环境未发布当前版本的场景映射")
                versions.commit_activation(version.directory, old_directory)
                return {
                    "material_version": version.directory,
                    "unity_runtime": str(unity),
                }
            finally:
                resources.close()

    def list_topics(self):
        from arkrogue.spec.topics.registry import list_topics

        return [{"id": topic.ID, "name": topic.NAME} for topic in list_topics()]

    def _topic(self, topic_id, *, version=None):
        from arkrogue.materials.catalog.data import Catalog
        from arkrogue.spec.topics.registry import get_topic, list_topics

        if topic_id is not None:
            return get_topic(topic_id)
        if version is None:
            try:
                version = self._version()
            except FileNotFoundError:
                pass
        available = (
            Catalog.available_topics(state=self.state, version=version)
            if version is not None
            else ()
        )
        choices = [
            topic for topic in list_topics() if not available or topic.ID in available
        ]
        if len(choices) != 1:
            raise DomainError(
                "请指定主题", code="configuration.topic_required", path="/topic_id"
            )
        return choices[0]

    def describe_topic(self, topic_id=None):
        return copy.deepcopy(self._topic(topic_id).describe())

    def query_catalog(
        self,
        kind,
        identifier=None,
        *,
        topic_id=None,
        query=None,
        limit=None,
        full=False,
    ):
        from arkrogue.materials.catalog.index_db import IndexedCatalogView
        from arkrogue.spec.catalog_views import operator_rows
        from arkrogue.spec.compiler import resolve_stage
        from arkrogue.spec.stage_selection import resolve_stage_selection

        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError("目录条数上限必须为非负整数")
        if kind == "topic":
            return self.describe_topic(topic_id or identifier)
        if kind == "topics":
            return _filter_rows(self.list_topics(), query, limit)
        version = self._version()
        if kind == "operators" and topic_id is None:
            data = self._catalogs.catalog_common(version).data
            rows = _filter_rows(operator_rows(data), query, limit)
            return rows if isinstance(data, IndexedCatalogView) else copy.deepcopy(rows)
        topic = self._topic(topic_id, version=version)
        catalog = self._catalogs.catalog(version, topic_id=topic.ID, read_only=True)
        data = catalog.data
        if kind == "stage":
            if identifier is None:
                raise ValueError("请填写关卡编号或名称")
            selection = resolve_stage(identifier, data)
            stage = resolve_stage_selection(data, selection)["stage_id"]
            if (
                not full
                and isinstance(data, IndexedCatalogView)
                and getattr(topic, "supports_stage_preview", False)
            ):
                details = self._catalogs.stage_preview(version, catalog, stage)
            else:
                details = self._catalogs.stage_details(
                    version, catalog, stage, read_only=True
                )
            result = {
                "stage": data["stage_selection"]["entries"][stage],
                "hints": topic.stage_hints(data, selection, details),
            }
            response = (
                {**result, "details": details}
                if full
                else {**result, **topic.stage_summary(details)}
            )
            return (
                response
                if isinstance(data, IndexedCatalogView)
                else copy.deepcopy(response)
            )
        rows = topic.catalog_rows(kind, catalog)
        if isinstance(rows, dict):
            if query is not None or limit is not None:
                rows = {
                    key: _filter_rows(value, query, limit)
                    if isinstance(value, list)
                    else value
                    for key, value in rows.items()
                }
        else:
            rows = _filter_rows(rows, query, limit)
        return rows if isinstance(data, IndexedCatalogView) else copy.deepcopy(rows)

    def preview_operator_attributes(self, operators, *, topic_id=None, defaults=None):
        """Return display attributes for each operator independently of stage validation."""
        if not isinstance(operators, list):
            raise ValueError("operators 必须为列表")
        if defaults is not None and not isinstance(defaults, dict):
            raise ValueError("defaults 必须为对象")
        if not operators:
            return {"operators": []}
        version = self._version()
        topic = self._topic(topic_id, version=version)
        catalog = self._catalogs.catalog(version, topic_id=topic.ID, read_only=True)
        return {
            "operators": [
                _preview_single_operator(row, defaults or {}, catalog)
                for row in operators
            ]
        }

    def draft_spec(
        self,
        topic_id=None,
        *,
        stage,
        operators,
        defaults=None,
        squad=None,
        relics=None,
        seed=None,
        topic_options=None,
    ):
        from arkrogue.spec.compiler import draft_spec

        version = self._version()
        topic = self._topic(topic_id, version=version)
        catalog = self._catalogs.catalog(version, topic_id=topic.ID, read_only=True)
        return draft_spec(
            catalog,
            topic.ID,
            stage=stage,
            operators=operators,
            defaults=defaults,
            squad=squad,
            relics=relics,
            seed=seed,
            topic_options=topic_options,
        )

    def validate(self, spec, *, overrides=None):
        from arkrogue.materials.catalog.index_db import IndexedCatalogView
        from arkrogue.core.contracts import validator
        from arkrogue.spec.compiler import SPEC_SCHEMA, inspect_spec
        from arkrogue.spec.diagnostics import issue, schema_issues, validation_result
        from arkrogue.spec.topics.registry import get_topic

        errors = schema_issues(validator(SPEC_SCHEMA), spec, "cli.spec_invalid")
        if not isinstance(spec, dict) or any(
            row["path"] in {"/", "/topic_id"} for row in errors
        ):
            return validation_result(errors)
        try:
            topic = get_topic(spec["topic_id"])
        except DomainError as error:
            return validation_result(
                [*errors, issue("/topic_id", error.code, str(error))]
            )
        version = self._version()
        catalog = self._catalogs.catalog(version, topic_id=topic.ID, read_only=True)
        box_layout = spec.get("box_layout")
        use_preview = (
            isinstance(catalog.data, IndexedCatalogView)
            and getattr(topic, "supports_stage_preview", False)
            and not (isinstance(box_layout, dict) and box_layout.get("boxes"))
        )

        def details(stage):
            if use_preview:
                return self._catalogs.stage_preview(version, catalog, stage)
            return self._catalogs.stage_details(version, catalog, stage, read_only=True)

        return inspect_spec(
            spec,
            catalog,
            overrides=overrides,
            stage_details=details,
        )

    def validate_request(self, request):
        from arkrogue.core.battle_wire import encode_battle_input
        from arkrogue.spec.configuration_summary import summarize_frozen_input
        from arkrogue.spec.diagnostics import issue, validation_result
        from arkrogue.spec.resolution import ValidatedConfiguration
        from arkrogue.spec.topics.registry import get_topic

        if request["kind"] == "spec":
            return self.validate(request["value"], overrides=request.get("overrides"))
        snapshot = request["value"]
        try:
            _check_frozen_schema(snapshot)
            ValidatedConfiguration.from_frozen(snapshot)
            encode_battle_input(snapshot)
        except DomainError as error:
            return validation_result([issue(error.path or "/", error.code, str(error))])
        version = self._version()
        topic_id = snapshot["roguelike"]["topic_id"]
        try:
            catalog = self._catalogs.catalog(
                version, topic_id=get_topic(topic_id).ID, read_only=True
            )
        except (FileNotFoundError, DomainError) as error:
            return validation_result(
                [
                    issue(
                        "/roguelike/topic_id",
                        "configuration.topic_unavailable",
                        str(error),
                    )
                ]
            )
        mismatches = []
        for field, expected in (
            ("material_version", version.material_version),
            ("catalog_sha256", catalog.sha256),
            ("source_manifest_sha256", version.manifest_sha256),
        ):
            if snapshot[field] != expected:
                mismatches.append(
                    issue(
                        "/" + field,
                        "cli.frozen_material_mismatch",
                        "冻结输入与当前启用的材料目录身份不一致",
                    )
                )
        if mismatches:
            return validation_result(mismatches)
        return validation_result(
            summary=summarize_frozen_input(snapshot), battle_input=snapshot
        )

    def _frozen(self, request):
        result = self.validate_request(request)
        if not result["valid"]:
            first = result["errors"][0]
            raise DomainError(first["message"], code=first["code"], path=first["path"])
        return result["battle_input"]

    def _start(
        self,
        host,
        resources,
        version,
        request,
        topic_id,
        *,
        axis=None,
        preloaded=None,
        **caches,
    ):
        from arkrogue.core.battle_wire import encode_battle_input

        idle = host.require_idle()
        frozen = self._frozen(request)
        if frozen["roguelike"]["topic_id"] != topic_id:
            raise DomainError(
                f"常驻 Player 使用主题 {topic_id}，请启动对应主题的会话",
                code="player.topic_mismatch",
                path="/roguelike/topic_id",
            )
        input_key = hashlib.sha256(encode_battle_input(frozen)).hexdigest()
        pending = preloaded.pop(input_key, None) if preloaded is not None else None
        if pending is not None:
            record, digest = pending
            if (
                not record.is_file()
                or hashlib.sha256(record.read_bytes()).digest() != digest
            ):
                pending = None
        ready = None if pending is not None else host.find_ready(input_key)
        if ready is not None:
            record = Path(ready["prepared"])
        else:
            if pending is None:
                record = prepare_battle_input(
                    resources, version, frozen, progress=self.progress, **caches
                )
            host.forget_preparations([record])
            host.connect(record, self.progress, input_key=input_key)
        if axis is None:
            return host.start(record)
        from arkrogue.core.wire_ids import INPUT_FILE_LIMIT
        from arkrogue.player.axis import load_axis_json

        data, _ = load_axis_json(record, INPUT_FILE_LIMIT)
        digest = data["snapshot_sha256"]
        axis["identity"]["prepared_input_sha256"] = digest
        try:
            accepted = host.start(record, axis=axis["request"])
        except (OSError, RuntimeError, ValueError):
            # A rejected reply can still identify a new session that failed after
            # binding. Preserve only a matching Player status, not a guess.
            status = host.snapshot()
            session = status.get("session")
            if (
                type(session) is int
                and session > idle["session"]
                and status.get("pid") == axis["identity"]["pid"]
                and status.get("snapshot_sha256") == digest
            ):
                axis["identity"]["session"] = session
            raise
        axis["identity"]["session"] = accepted["session"]
        return accepted

    def replay_axis(self, frozen, context, *, publish, timeout):
        self._run(
            _battle_request(None, frozen),
            publish=publish,
            resident=False,
            axis=context,
            battle_timeout=timeout,
            control=False,
        )

    def run(self, spec=None, *, frozen=None, publish=None, pause=False, **flags):
        if pause and not flags.get("control"):
            raise ValueError("--pause-on-start 需要 --enable-control")
        self._run(
            _battle_request(spec, frozen),
            publish=publish,
            resident=False,
            pause=pause,
            **flags,
        )

    def serve(self, spec=None, *, frozen=None, topic_id=None, publish=None, **flags):
        from arkrogue.player.resident import ensure_no_resident_session

        ensure_no_resident_session(self.state)
        request = (
            _battle_request(spec, frozen)
            if spec is not None or frozen is not None
            else None
        )
        self._run(request, publish=publish, resident=True, topic_id=topic_id, **flags)

    def start(self, spec=None, *, frozen=None, pid=None):
        snapshot = self._frozen(_battle_request(spec, frozen))
        return self.session("start", pid=pid, kind="frozen", value=snapshot)

    def session(self, action="status", *, pid=None, **data):
        if action not in {"status", "start", "end", "restart", "quit"}:
            raise ValueError("未知会话操作")
        pid = pid if pid is not None else discover_resident_pid(self.state)
        send = submit
        if send is None:
            from arkrogue.player.resident import submit as send

        return send(self.state, pid, {"operation": action, **data})

    def observe(self, action="snapshot", *args, pid=None, **options):
        if action not in {"snapshot", "units", "waves", "events"}:
            raise ValueError("未知观察操作")
        return self._session_client(pid, action, args, options)

    def control(self, action, *args, pid=None, **options):
        if action not in {
            "map",
            "state",
            "pause",
            "resume",
            "speed",
            "step",
            "deploy",
            "skill",
            "withdraw",
            "wait_until",
            "diagnostics",
        }:
            raise ValueError("未知战斗控制操作")
        return self._session_client(pid, action, args, options)

    def _session_client(self, pid, action, args, options):
        from arkrogue.player.session_client import BattleSessionClient

        pid = pid if pid is not None else discover_resident_pid(self.state)
        return getattr(BattleSessionClient(pid), action)(*args, **options)

    def _run(
        self,
        request,
        *,
        publish,
        resident,
        pause=False,
        topic_id=None,
        axis=None,
        battle_timeout=None,
        **flags,
    ):
        from arkrogue.assets.conversion.store import close_conversion_session
        from arkrogue.assets.deploy.unity_runtime import resolve_unity_runtime
        from arkrogue.assets.planning.planner import close_planning_cache
        from arkrogue.core.state_access import state_lease
        from arkrogue.materials.verification import FileVerifier
        from arkrogue.player.resident import ResidentEndpoint

        publish = publish or (lambda value: None)
        with state_lease(self.state):
            version = self._version()
            if request is not None:
                frozen = self._frozen(request)
                actual_topic = frozen["roguelike"]["topic_id"]
                if topic_id is not None and topic_id != actual_topic:
                    raise ValueError("指定主题与战斗输入的主题不一致")
                topic_id = actual_topic
                request = {"kind": "frozen", "value": frozen}
            topic_id = self._topic(topic_id, version=version).ID
            with FileVerifier(self.state) as verifier:
                unity = resolve_unity_runtime(
                    self.state, allow_download=False, verifier=verifier
                )
            resources = self._resources(unity)
            caches = (
                {"planning_cache": {}, "conversion_session": {}} if resident else {}
            )
            try:
                with self._host(resources, version, topic_id=topic_id, **flags) as host:
                    if axis is not None:
                        player = self.state / "runtime/player/ArkRoguePlayer.exe"
                        with player.open("rb") as stream:
                            axis["identity"]["player_build_sha256"] = (
                                hashlib.file_digest(stream, "sha256").hexdigest()
                            )
                        axis["identity"]["pid"] = host.snapshot()["pid"]

                    def start(value):
                        return self._start(
                            host,
                            resources,
                            version,
                            value,
                            topic_id,
                            axis=axis,
                            **caches,
                        )

                    accepted = start(request) if request is not None else None
                    pid = host.snapshot()["pid"]
                    with ResidentEndpoint(
                        self.state,
                        pid,
                        host,
                        start if resident else None,
                        topic_id=topic_id,
                    ) as endpoint:
                        try:
                            self._wait(
                                host,
                                endpoint,
                                accepted,
                                resident,
                                publish,
                                pause=pause,
                                review=flags.get("review", False),
                                battle_timeout=battle_timeout,
                            )
                        except BaseException:
                            if axis is not None:
                                status = host.snapshot()
                                session = axis["identity"].get("session")
                                if (
                                    session is not None
                                    and status.get("last_record_session") == session
                                    and status.get("last_record")
                                ):
                                    publish(
                                        {
                                            "event": "finished",
                                            "session": session,
                                            "record": status["last_record"],
                                        }
                                    )
                            raise
            finally:
                try:
                    if resident:
                        try:
                            close_conversion_session(caches["conversion_session"])
                        finally:
                            close_planning_cache(caches["planning_cache"])
                finally:
                    resources.close()

    def _wait(
        self,
        host,
        endpoint,
        accepted,
        resident,
        publish,
        *,
        pause,
        review,
        battle_timeout=None,
    ):
        from arkrogue.player.protocol import PlayerState
        from arkrogue.player.session_client import BattleSessionClient

        pid = endpoint.pid
        session = accepted["session"] if accepted else None
        announced = False
        deadline = time.monotonic() + 180
        battle_deadline = time.monotonic() + battle_timeout if battle_timeout else None
        if resident:
            publish(
                {"event": "listening", "pid": pid, "state": host.snapshot()["state"]}
            )
        while not endpoint.closing:
            status = host.refresh(confirm_failure=not review)
            current = status["state"]
            if current == PlayerState.Failed or (current == "stopped" and not resident):
                raise host.failure(
                    status.get("request_error") or "Player 在归档前停止",
                    code="player.battle_failed",
                    phase="battle",
                )
            if current == "stopped":
                return
            if not resident and not announced and current == PlayerState.Running:
                if pause:
                    client = BattleSessionClient(pid)
                    if not client.state().get("is_playing"):
                        endpoint.poll()
                        if time.monotonic() > deadline:
                            raise TimeoutError("等待原版战斗进入可操作状态超时")
                        continue
                    client.pause()
                publish({"event": "ready", "pid": pid, "session": session})
                announced = True
            if (
                not resident
                and current == PlayerState.EnvironmentReady
                and status.get("last_record_session") == session
            ):
                publish(
                    {
                        "event": "finished",
                        "pid": pid,
                        "session": session,
                        "record": status["last_record"],
                    }
                )
                return
            if not resident and not announced and time.monotonic() > deadline:
                raise TimeoutError("等待本场战斗开始超时")
            if battle_deadline is not None and time.monotonic() > battle_deadline:
                raise TimeoutError("等待作战轴回放归档超时")
            endpoint.poll()


def _battle_request(spec, frozen):
    if (spec is None) == (frozen is None):
        raise ValueError("须提供一份战斗规格或冻结输入")
    return (
        {"kind": "frozen", "value": frozen}
        if frozen is not None
        else {"kind": "spec", "value": spec}
    )


def _filter_rows(rows, query, limit):
    terms = query.casefold().split() if query else ()
    if terms:

        def matches(row):
            label = " ".join(
                str(value) for value in row.values() if isinstance(value, (str, int))
            ).casefold()
            return all(term in label for term in terms)

        rows = [row for row in rows if matches(row)]
    return rows[:limit]


def _check_frozen_schema(value):
    if not isinstance(value, dict) or value.get("schema") != BATTLE_INPUT_SCHEMA:
        raise DomainError(
            "冻结入口需要 arkrogue-battle-input-v1",
            code="cli.frozen_schema",
            path="/schema",
        )


def _preview_single_operator(row, defaults, catalog):
    from arkrogue.spec.battle_configuration import (
        ConfigurationError,
        catalog_collection,
    )
    from arkrogue.spec.compiler import _unlocked, resolve_name
    from arkrogue.spec.descriptions import operator_details
    from arkrogue.spec.operator_profiles import default_operator, entry_for

    if isinstance(row, str):
        row = {"id": row}
    if not isinstance(row, dict):
        return {"id": None, "attributes": {"issue": "干员配置必须为对象"}}
    raw_id = row.get("id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        return {"id": raw_id, "attributes": {"issue": "请先选择干员"}}
    try:
        key = resolve_name(
            raw_id, catalog_collection(catalog.data, "operators"), "/operators/id"
        )
        template = row.get("template") if "template" in row else row.get("template_id")
        if template == "":
            template = None
        entry = entry_for(catalog, key, template)
        base = default_operator(catalog, key, template)

        raw_phase = (
            row["elite"]
            if row.get("elite") is not None
            else defaults.get("elite", "max")
        )
        if raw_phase == "max":
            phase = base["phase"]
        elif type(raw_phase) is int:
            phase = raw_phase
        else:
            raise ValueError("精英化参数无效")
        if str(phase) not in entry["max_levels"]:
            raise ValueError("该干员没有所选精英化阶段")

        raw_level = (
            row["level"]
            if row.get("level") is not None
            else defaults.get("level", "max")
        )
        if raw_level == "max":
            level = entry["max_levels"][str(phase)]
        elif type(raw_level) is int:
            level = raw_level
        else:
            raise ValueError("等级参数无效")

        potential = (
            row["potential"]
            if row.get("potential") is not None
            else defaults.get("potential", base["potential"])
        )
        if type(potential) is not int:
            raise ValueError("潜能参数无效")

        trust = (
            row["trust"]
            if row.get("trust") is not None
            else defaults.get("trust", base["trust"])
        )
        if type(trust) is not int:
            raise ValueError("信赖度参数无效")

        raw_module = row["module"] if "module" in row else defaults.get("module")
        if raw_module in (None, 0):
            module = None
        elif raw_module == "max":
            modules_map = catalog_collection(catalog.data, "modules")
            module = None
            for module_id in entry["module_ids"]:
                choice = modules_map[module_id]
                if (
                    choice["selectable"]
                    and not choice["raw"]["isSpecialEquip"]
                    and _unlocked(
                        {
                            "phase": choice["unlock_phase"],
                            "level": choice["unlock_level"],
                        },
                        {"phase": phase, "level": level},
                    )
                ):
                    module = {"id": module_id, "level": choice["max_level"]}
                    break
        elif (
            isinstance(raw_module, dict)
            and "id" in raw_module
            and "level" in raw_module
        ):
            module = {"id": raw_module["id"], "level": raw_module["level"]}
        else:
            raise ValueError("模组参数无效")

        operator = {
            "id": key,
            "template_id": template,
            "phase": phase,
            "level": level,
            "potential": potential,
            "trust": trust,
            "skill_index": 1 if entry.get("skills") else None,
            "skill_level": 1,
            "mastery": 0,
            "module": module,
        }
        return {
            "id": raw_id,
            "attributes": operator_details(operator, catalog)["attributes"],
        }
    except (ConfigurationError, ValueError) as error:
        return {"id": raw_id, "attributes": {"issue": str(error)}}


def prepare_battle_input(
    resources,
    version,
    snapshot,
    *,
    progress=lambda *a, **k: None,
    planning_cache=None,
    conversion_session=None,
):
    """Validate a frozen input and return its ready single-battle record."""
    from arkrogue.assets.planning.resolution import resolve
    from arkrogue.spec.resolution import ValidatedConfiguration

    frozen = ValidatedConfiguration.from_frozen(snapshot)
    plan_options = {} if planning_cache is None else {"planning_cache": planning_cache}
    loading_seconds = {}
    started = time.perf_counter()
    result = resolve(
        frozen.battle_input.read(),
        lambda value: resources.plan_battle(
            version,
            value,
            progress=progress,
            preparation_timings=loading_seconds,
            conversion_session=conversion_session,
            **plan_options,
        ),
    )
    if result.battle is None:
        raise RemoteError(result.diagnostics[0].to_dict())
    loading_seconds["planning"] = (
        time.perf_counter() - started - loading_seconds.get("conversion", 0)
    )
    conversion_options = (
        {} if conversion_session is None else {"conversion_session": conversion_session}
    )
    prepared = resources.prepare(
        version,
        result.battle,
        progress=progress,
        loading_seconds=loading_seconds,
        **conversion_options,
    )
    if not prepared["ready"]:
        raise DomainError(
            "本场资源未准备就绪", code="player.preparation_incomplete", phase="prepare"
        )
    return Path(prepared["battles"][0])
