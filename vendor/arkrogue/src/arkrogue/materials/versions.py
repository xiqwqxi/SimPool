"""Own candidate versions and publication; never control a Player process."""

from dataclasses import asdict
from pathlib import Path
import copy
import hashlib
import json

from arkrogue.core.client_version import (
    ADAPTATION_FIELDS,
    BINARY_PATH,
    HOT_MANIFEST_PATH,
    METADATA_PATH,
    VersionContext,
    material_version_key,
    supports_binary,
)
from arkrogue.materials.compatibility import (
    index_name,
    inspect_client_content,
    lua_scripts_sha256,
    read_client_identity,
    read_hot_manifest,
)
from arkrogue.materials.installation import MaterialInstallation
from arkrogue.core.layout import ResourceLayout
from arkrogue.materials.context import load_context, installed_material_directory
from arkrogue.core.files import atomic_json
from arkrogue.materials.catalog.data import catalogs_ready
from arkrogue.core.runtime_paths import STATE
from arkrogue.core.state_access import state_lease
from arkrogue.materials.discovery import discover_client


def _matches_installed_version(installed, identity):
    return (
        installed is not None
        and identity["version_id"] == installed["material_version"]
        and all(identity[key] == installed.get(key) for key in ADAPTATION_FIELDS)
    )


class GameVersions:
    def __init__(
        self,
        progress=lambda message, **kwargs: None,
        *,
        state=STATE,
        installation=None,
        checkpoint=lambda: None,
        topic_ids=None,
    ):
        self.state = Path(state)
        self.layout = ResourceLayout(self.state)
        self.progress = progress
        self.checkpoint = checkpoint
        self.catalog_options = {"topic_ids": topic_ids} if topic_ids is not None else {}
        self.installation = (
            installation
            if installation is not None
            else MaterialInstallation(self.state)
        )
        self._candidate = None
        self._stamp = None
        self.profile = json.loads(
            Path(__file__).with_name("compatibility.json").read_bytes()
        )
        self.installation.recover()
        self._register_existing()

    def _read_registry(self):
        path = self.state / "game-versions.json"
        if path.exists():
            value = json.loads(path.read_bytes())
            if value.get("schema") != "arkrogue-game-versions-v1":
                raise ValueError("游戏版本登记格式不受支持")
            return value
        return {
            "schema": "arkrogue-game-versions-v1",
            "active": None,
            "installed": {},
        }

    def _register_existing(self):
        path = self.state / "game-versions.json"
        if path.exists():
            with state_lease(self.state):
                registry = self._read_registry()
                removed = [
                    directory
                    for directory in registry["installed"]
                    if directory != registry["active"]
                    and not (
                        (self.layout.materials(directory) / "manifest.json").is_file()
                        and (
                            catalogs_ready(self.layout.catalog(directory))
                            or (
                                self.layout.catalog(directory) / "resources.sqlite"
                            ).is_file()
                        )
                    )
                ]
                changed = bool(removed)
                for directory in removed:
                    del registry["installed"][directory]
                for directory, row in registry["installed"].items():
                    if not row.get("binary_pe_sha256") and catalogs_ready(
                        self.layout.catalog(directory)
                    ):
                        context = load_context(
                            self.state, directory, registered=VersionContext(**row)
                        )
                        registry["installed"][directory] = asdict(context)
                        changed = True
                if changed:
                    atomic_json(path, registry)
            return
        directory = installed_material_directory(state=self.state)
        if directory is None:
            return
        with state_lease(self.state):
            registry = self._read_registry()
            context = load_context(self.state, directory)
            registry["installed"][directory] = asdict(context)
            registry["active"] = directory
            atomic_json(self.state / "game-versions.json", registry)

    def active_directory(self):
        return self._read_registry()["active"]

    def _ensure_catalogs(self, registry, directory):
        self.installation.ensure_catalogs(
            directory,
            progress=self.progress,
            checkpoint=self.checkpoint,
            **self.catalog_options,
        )
        row = registry["installed"][directory]
        common = self.layout.common_catalog(directory)
        legacy = common.with_name("battle-catalog.json")
        if (
            hashlib.sha256(common.read_bytes()).hexdigest() != row["catalog_sha256"]
            and legacy.is_file()
            and hashlib.sha256(legacy.read_bytes()).hexdigest() == row["catalog_sha256"]
        ):
            context = load_context(self.state, directory)
            if context.manifest_sha256 != row["manifest_sha256"]:
                raise ValueError("固定材料清单发生变化，无法更新目录身份")
            registry["installed"][directory] = asdict(context)
            atomic_json(self.state / "game-versions.json", registry)

    def active_context(self):
        registry = self._read_registry()
        directory = registry["active"]
        if directory is None:
            return None
        registered = VersionContext(**registry["installed"][directory])
        return load_context(self.state, directory, registered=registered)

    def _client_stamp(self, client):
        client = Path(client).resolve(strict=True)
        manifest = json.loads(read_hot_manifest(client))
        names = (
            self.profile["core_files"].keys()
            | self.profile["pe_core_files"].keys()
            | {
                HOT_MANIFEST_PATH,
                (Path(HOT_MANIFEST_PATH).parent / index_name(manifest)).as_posix(),
                BINARY_PATH,
                METADATA_PATH,
            }
        )
        entries = []
        for name in sorted(names):
            try:
                info = (client / name).stat()
            except FileNotFoundError:
                entries.append([name, None, None])
            else:
                entries.append([name, info.st_size, info.st_mtime_ns])
        return client, entries

    def inspect(self, client=None):
        self._candidate = None
        client = Path(client) if client else discover_client(self.state)
        if client is None:
            raise FileNotFoundError("未找到游戏客户端，请选择包含游戏主程序的安装目录")
        client, stamp = self._client_stamp(client)
        identity = read_client_identity(client)
        issues = []
        scripts_digest = scripts_changed = None
        facts = None
        if not supports_binary(identity):
            issues.append("原版二进制或元数据发生变化，当前适配不支持")
        else:
            facts = inspect_client_content(
                client,
                self.profile["core_files"],
                checkpoint=self.checkpoint,
                identity=identity,
                state=self.state,
                pe_core_names=self.profile["pe_core_files"],
            )
            if facts["identity"] != identity:
                raise ValueError("检查期间官方客户端发生更新，请重新检查")
            issues.extend(
                "核心文件变化：" + name
                for group in ("core_files", "pe_core_files")
                for name, digest in self.profile[group].items()
                if facts[group].get(name) != digest
            )
            scripts = facts["scripts"]
            scripts_digest = lua_scripts_sha256(scripts)
            scripts_changed = all(
                scripts_digest != row["scripts_sha256"]
                for row in self.profile["lua_variants"]
            )
        directory = material_version_key(identity)
        from arkrogue.core.client_version import supports_release

        if not supports_release(identity):
            issues.append("本程序未声明支持此适配身份，请更新 ArkRogue 后再导入。")
        digest = hashlib.sha256(
            json.dumps(identity, sort_keys=True).encode()
        ).hexdigest()
        registry = self._read_registry()
        active = registry["installed"].get(registry["active"])
        assessment = {
            "id": digest,
            "directory": directory,
            "client": str(client),
            "identity": identity,
            "issues": issues,
            "scripts_changed": scripts_changed,
            "scripts_sha256": scripts_digest,
            "bundle_count": facts["bundle_count"] if facts else None,
        }
        if self._client_stamp(client)[1] != stamp:
            raise ValueError("检查期间官方客户端发生更新，请重新检查")
        registry = self._read_registry()
        active = registry["installed"].get(registry["active"])
        current = _matches_installed_version(active, identity)
        installed = registry["installed"]
        matching = active if current else installed.get(directory)
        if not _matches_installed_version(matching, identity):
            matching = next(
                (
                    row
                    for row in installed.values()
                    if _matches_installed_version(row, identity)
                ),
                None,
            )
        prepared = matching is not None
        if matching is not None:
            assessment["directory"] = matching["directory"]
            issue = self._reused_index_issue(matching["directory"], identity)
            if issue:
                issues.append(issue)
                current = prepared = False
        assessment.update(compatible=not issues, current=current, prepared=prepared)
        self._candidate = assessment
        self._stamp = (client, stamp)
        return copy.deepcopy(assessment)

    def _reused_index_issue(self, directory, identity):
        manifest = self.layout.materials(directory) / "manifest.json"
        fixed = json.loads(manifest.read_bytes())
        index_path = "Arknights_Data/PersistentData/Bundles/" + (
            fixed.get("manifest_name") or ""
        )
        expected = next(
            (row.get("sha256") for row in fixed["files"] if row["path"] == index_path),
            None,
        )
        if not expected:
            return f"固定材料 {directory} 缺少资源索引摘要，请检查材料清单。"
        if expected != identity["resource_index_sha256"]:
            return (
                "相同版本号的资源索引身份不同，不能覆盖已固定的材料，请核对官方客户端。"
            )
        return None

    def prepare(self, assessment):
        candidate = self._candidate
        if candidate is None or assessment != candidate["id"]:
            raise ValueError("候选检查结果已变化，请重新检查")
        if not candidate["compatible"]:
            raise ValueError("候选版本存在不兼容项，不能准备")
        if candidate["prepared"]:
            with state_lease(self.state):
                self.checkpoint()
                registry = self._read_registry()
                directory = candidate["directory"]
                if not _matches_installed_version(
                    registry["installed"].get(directory), candidate["identity"]
                ):
                    raise ValueError("材料版本已变化，请重新检查")
                self._ensure_catalogs(registry, directory)
                self._save_source(directory, candidate["client"])
                return load_context(
                    self.state,
                    directory,
                    registered=VersionContext(**registry["installed"][directory]),
                )
        with state_lease(self.state):
            self.checkpoint()
            before_stamp = self._client_stamp(candidate["client"])
            same_as_inspected = before_stamp == self._stamp and all(
                size is not None for _, size, _ in before_stamp[1]
            )
            if not same_as_inspected:
                if read_client_identity(candidate["client"]) != candidate["identity"]:
                    raise ValueError("官方客户端在检查后发生变化，请重新检查")
                verified = inspect_client_content(
                    candidate["client"],
                    self.profile["core_files"],
                    self.checkpoint,
                    identity=candidate["identity"],
                    state=self.state,
                    pe_core_names=self.profile["pe_core_files"],
                )
                if verified["identity"] != candidate["identity"]:
                    raise ValueError("兼容性复核期间官方客户端发生变化，请重新检查")
                if (
                    verified["core_files"] != self.profile["core_files"]
                    or verified["pe_core_files"] != self.profile["pe_core_files"]
                    or lua_scripts_sha256(verified["scripts"])
                    != candidate["scripts_sha256"]
                ):
                    raise ValueError("候选核心文件或 Lua 在检查后发生变化，请重新检查")
            context = self.installation.import_version(
                candidate["client"],
                candidate["identity"],
                progress=self.progress,
                checkpoint=self.checkpoint,
                **self.catalog_options,
            )
            directory = context.directory
            self.checkpoint()
            after_stamp = self._client_stamp(candidate["client"])
            if (
                after_stamp != before_stamp
                and read_client_identity(candidate["client"]) != candidate["identity"]
            ):
                raise ValueError("准备期间官方客户端发生变化，请重新检查")
            context = load_context(self.state, directory)
            issue = self._reused_index_issue(directory, candidate["identity"])
            if issue:
                raise ValueError(issue)

            registry = self._read_registry()
            registry["installed"][directory] = asdict(context)
            atomic_json(self.state / "game-versions.json", registry)
            self._save_source(directory, candidate["client"])
            candidate["prepared"] = True
            return context

    def _save_source(self, directory, client):
        path = self.state / "sources.json"
        sources = json.loads(path.read_bytes()) if path.exists() else {}
        if sources.get(directory) == str(client):
            return
        sources[directory] = str(client)
        atomic_json(path, sources)

    def commit_activation(self, candidate, expected_active):
        """Application calls this only after the candidate Player is EnvironmentReady."""
        with state_lease(self.state):
            self.checkpoint()
            registry = self._read_registry()
            if registry["active"] != expected_active:
                raise ValueError("启用版本已经变化，请重新执行切换")
            if candidate not in registry["installed"]:
                raise ValueError("候选版本尚未完成材料准备")
            context = load_context(self.state, candidate)
            if asdict(context) != registry["installed"][candidate]:
                raise ValueError("候选材料或目录在准备后发生变化")
            registry["active"] = candidate
            atomic_json(self.state / "game-versions.json", registry)

            from arkrogue.materials.adapter_evidence import record_baseline

            try:
                record_baseline(self.state, context)
            except OSError as error:
                self.progress("适配基线记录写入失败：" + str(error))
            return context
