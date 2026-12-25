"""Prepare a fresh version-bound installation from read-only official files."""

from arkrogue.core.layout import ResourceLayout, os_path
import json
import hashlib
import os
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from arkrogue.core.client_version import (
    BINARY_PATH,
    manifest_client_version,
    material_version_key,
)
from arkrogue.core.runtime_paths import PROGRAM, DEPENDENCIES
from arkrogue.core.state_access import inherited_lease, state_lease
from arkrogue.materials.context import load_context
from arkrogue.materials.catalog.data import catalogs_ready
from arkrogue.materials.catalog.topics import registered_catalog_topic_ids
from arkrogue.materials.inventory import (
    FixedFileSources,
    copy_verified,
    managed_temporary_directory,
)
from arkrogue.core.pe_identity import pe_image_sha256
from arkrogue.materials.formats.resource_index import build_resource_index_db
from arkrogue.core.files import atomic_json, check_space, register_temporary


def import_profile():
    return json.loads(Path(__file__).with_name("import-profile.json").read_bytes())


def core_paths(client, profile):
    """Both original catalogs and manifests are required by offline conversion."""
    names = set(profile["files"])
    for directory in ("PersistentData/Bundles", "StreamingAssets/AB/Windows"):
        prefix = "Arknights_Data/" + directory + "/"
        manifest = json.loads((client / (prefix + "hot_update_list.json")).read_bytes())
        index = manifest["manifestName"]
        if (
            not isinstance(index, str)
            or Path(index).name != index
            or any(c in index for c in "\\/:\r\n")
        ):
            raise ValueError("原版资源索引名称无效")
        names.update((prefix + "hot_update_list.json", prefix + index))
    return names


class MaterialPreparation:
    def __init__(
        self,
        progress,
        *,
        state,
        identity,
        checkpoint,
        publish,
        topic_ids=None,
        reclaim=None,
        dependencies=DEPENDENCIES,
    ):
        self.progress = progress
        self.state = Path(state)
        self.identity = identity
        self.checkpoint = checkpoint
        self.dependencies = dependencies
        self.reclaim = reclaim
        self.publish = publish
        self.topic_ids = (
            registered_catalog_topic_ids() if topic_ids is None else topic_ids
        )

    def build_catalog(self, arguments):
        self.checkpoint()
        environment = {
            **os.environ,
            "ARKROGUE_STATE_ROOT": str(self.state),
            "ARKROGUE_DEPENDENCIES": str(self.dependencies),
            "PYTHONPATH": os.pathsep.join(
                filter(None, (str(PROGRAM / "src"), os.environ.get("PYTHONPATH")))
            ),
        }
        with tempfile.TemporaryFile(dir=ResourceLayout(self.state).staging) as output:
            with inherited_lease(self.state) as (startup, lease_environment):
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-u",
                        "-B",
                        "-m",
                        "arkrogue.materials.catalog._worker",
                        *map(str, arguments),
                    ],
                    cwd=PROGRAM,
                    env={**environment, **lease_environment},
                    startupinfo=startup,
                    close_fds=True,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=output,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            try:
                while True:
                    try:
                        code = process.wait(timeout=0.2)
                        break
                    except subprocess.TimeoutExpired:
                        self.checkpoint()
                if code:
                    output.seek(0)
                    raise RuntimeError(
                        "生成材料目录失败："
                        + output.read().decode("utf-8", "replace")[-4000:]
                    )
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()

    def prepare(self, client):
        client = Path(client).resolve(strict=True)
        if (
            self.state == PROGRAM
            or self.state.is_relative_to(client)
            or client.is_relative_to(self.state)
        ):
            raise ValueError("用户数据目录不能覆盖程序目录或与官方客户端目录相互包含")
        self.checkpoint()
        checked = self.identity
        key = material_version_key(checked)
        materials = ResourceLayout(self.state).materials(key)
        catalog = ResourceLayout(self.state).catalog(key)
        if materials.exists() or catalog.exists():
            raise FileExistsError(
                "该版本已经存在，请使用重新定位；未完成目录请检查后处理"
            )
        staging = ResourceLayout(self.state).staging
        staging.mkdir(parents=True, exist_ok=True)
        with managed_temporary_directory(
            prefix="installation-", dir=staging
        ) as temporary:
            work = Path(temporary)
            register_temporary(work, "installation")
            fixed, indexes = work / "materials", work / "catalog"
            destination = fixed / "client"
            destination.mkdir(parents=True)
            indexes.mkdir(parents=True)
            hot_path = (
                client / "Arknights_Data/PersistentData/Bundles/hot_update_list.json"
            )
            hot_bytes = hot_path.read_bytes()
            hot = json.loads(hot_bytes)
            if hot["versionId"] != checked["version_id"]:
                raise RuntimeError("导入期间客户端热更新身份变化，未发布材料")
            rule = import_profile()
            names = core_paths(client, rule)
            records = []
            previous_files = FixedFileSources(self.state)

            def copy_names(selected):
                check_space(
                    staging,
                    sum(os_path(client / name).stat().st_size for name in selected) * 2,
                    reclaim=self.reclaim,
                )
                for name in sorted(selected):
                    self.checkpoint()
                    self.progress("正在固定材料：" + name)
                    records.append(
                        copy_verified(
                            client / name,
                            client,
                            destination,
                            fixed=previous_files,
                            state=self.state,
                        )
                    )

            copy_names(names)
            version = manifest_client_version(
                {
                    "hot_update_version": hot["versionId"],
                    "files": records,
                    "binary_pe_sha256": pe_image_sha256(destination / BINARY_PATH),
                }
            )
            if any(checked[name] != value for name, value in version.items()):
                raise RuntimeError("导入期间客户端本体身份变化，未发布材料")
            resources = indexes / "resources.sqlite"
            index_path = "Arknights_Data/PersistentData/Bundles/" + hot["manifestName"]
            self.checkpoint()
            self.progress("正在生成完整资源名称索引")
            build_resource_index_db(destination / index_path, resources)
            with closing(sqlite3.connect(resources)) as connection:
                import re

                bundles = set()
                for stem in rule["table_stems"]:
                    candidates = connection.execute(
                        "SELECT a.logical_name,b.name FROM assets a JOIN bundles b ON b.id=a.bundle_id WHERE a.logical_name LIKE ?",
                        (stem + "%",),
                    ).fetchall()
                    matches = [
                        name
                        for logical, name in candidates
                        if re.fullmatch(re.escape(stem) + r"[0-9a-f]{0,6}", logical)
                    ]
                    if len(matches) != 1:
                        raise ValueError("基础表不能唯一定位：" + stem)
                    bundles.add(matches[0])
            additions = set()
            for name in bundles:
                candidates = [
                    "Arknights_Data/PersistentData/Bundles/" + name,
                    "Arknights_Data/StreamingAssets/AB/Windows/" + name,
                ]
                selected = next(
                    (value for value in candidates if (client / value).is_file()), None
                )
                if selected is None:
                    raise FileNotFoundError("生成目录所需原表资源缺失：" + name)
                additions.add(selected)
            copy_names(additions - names)
            from arkrogue.materials.inventory import files_digest

            manifest = {
                "schema": "arkrogue-materials-v1",
                "source": str(client),
                "client": "client",
                "hot_update_version": version["version_id"],
                "binary_pe_sha256": version["binary_pe_sha256"],
                "manifest_name": hot["manifestName"],
                "files": sorted(records, key=lambda row: row["path"]),
                "file_count": len(records),
                "total_bytes": sum(row["size"] for row in records),
            }
            manifest["files_digest_sha256"] = files_digest(manifest["files"])
            atomic_json(fixed / "manifest.json", manifest)
            self.progress("正在生成主题内容目录")
            self.build_catalog(
                [
                    "--materials",
                    fixed,
                    "--resource-index",
                    resources,
                    "--output",
                    indexes,
                    "--topics",
                    *self.topic_ids,
                ],
            )
            self.checkpoint()
            if hot_path.read_bytes() != hot_bytes:
                raise RuntimeError("导入期间客户端热更新身份变化，未发布材料")
            for row in records:
                source = os_path(client / row["path"])
                stat_info = source.stat()
                if (stat_info.st_size, stat_info.st_mtime_ns) != (
                    row["size"],
                    row["source_mtime_ns"],
                ) and hashlib.sha256(source.read_bytes()).hexdigest() != row["sha256"]:
                    raise RuntimeError("导入期间客户端材料变化：" + row["path"])
            materials.parent.mkdir(parents=True, exist_ok=True)
            catalog.parent.mkdir(parents=True, exist_ok=True)
            # Catalog readiness is published last. Its paths must refer to final files.
            value = json.loads((indexes / "common-catalog.json").read_bytes())
            from arkrogue.materials.formats.signed_assets import verify_signature

            verify_signature(
                (
                    destination
                    / ("Arknights_Data/PersistentData/Bundles/" + hot["manifestName"])
                ).read_bytes(),
                value["sources"]["public_key"]["xml"],
            )
            for path in (
                indexes / "common-catalog.json",
                *(indexes / "topics").glob("*.json"),
            ):
                raw = path.read_text(encoding="utf-8")
                for old, new in ((fixed, materials), (indexes, catalog)):
                    raw = raw.replace(
                        json.dumps(str(old))[1:-1], json.dumps(str(new))[1:-1]
                    )
                    raw = raw.replace(
                        json.dumps(str(old), ensure_ascii=False)[1:-1],
                        json.dumps(str(new), ensure_ascii=False)[1:-1],
                    )
                path.write_text(raw, encoding="utf-8", newline="\n")
            self.checkpoint()
            self.publish(work, fixed, indexes, materials, catalog)
        return {"directory": key, "materials": str(materials), "catalog": str(catalog)}


class MaterialInstallation:
    def __init__(self, state, *, reclaim=None, dependencies=DEPENDENCIES):
        self.state = Path(state)
        self.layout = ResourceLayout(self.state)
        self.reclaim = reclaim
        self.dependencies = dependencies

    def import_version(self, source, identity, *, progress, checkpoint, topic_ids=None):
        directory = material_version_key(identity)
        with state_lease(self.state):
            self._recover_publication()
            options = {"topic_ids": topic_ids} if topic_ids is not None else {}
            if (self.layout.materials(directory) / "manifest.json").is_file():
                self.ensure_catalogs(
                    directory, progress=progress, checkpoint=checkpoint, **options
                )
            else:
                MaterialPreparation(
                    progress,
                    state=self.state,
                    identity=identity,
                    checkpoint=checkpoint,
                    publish=self._publish_materials,
                    reclaim=self.reclaim,
                    dependencies=self.dependencies,
                    **options,
                ).prepare(source)
            from arkrogue.materials.catalog.index_db import ensure_catalog_index

            ensure_catalog_index(self.layout, directory)
            return load_context(self.state, directory)

    def ensure_catalogs(self, directory, *, progress, checkpoint, topic_ids=None):
        """Rebuild missing catalogs from the already fixed materials."""
        if topic_ids is None:
            topic_ids = registered_catalog_topic_ids()
        with state_lease(self.state):
            catalog = self.layout.catalog(directory)
            common = self.layout.common_catalog(directory)
            missing = [
                topic
                for topic in topic_ids
                if not self.layout.topic_catalog(directory, topic).is_file()
            ]
            if not missing and catalogs_ready(catalog):
                return
            selected = missing if common.is_file() else topic_ids
            self.layout.staging.mkdir(parents=True, exist_ok=True)
            with managed_temporary_directory(
                prefix="catalog-", dir=self.layout.staging
            ) as temporary:
                target = Path(temporary)
                register_temporary(target, "installation")
                preparation = MaterialPreparation(
                    progress,
                    state=self.state,
                    identity=None,
                    checkpoint=checkpoint,
                    publish=None,
                    dependencies=self.dependencies,
                )
                progress("正在从固定材料生成内容目录")
                preparation.build_catalog(
                    [
                        "--materials",
                        self.layout.materials(directory),
                        "--resource-index",
                        catalog / "resources.sqlite",
                        "--output",
                        target,
                        "--topics",
                        *selected,
                    ]
                )
                checkpoint()
                for topic in selected:
                    path = self.layout.topic_catalog(directory, topic)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(target / "topics" / path.name, path)
                if not common.is_file():
                    os.replace(target / common.name, common)

    def recover(self):
        with state_lease(self.state):
            self._recover_publication()

    def _publish_materials(self, work, fixed, indexes, materials, catalog):
        transaction = {"staging": str(work.relative_to(self.state)), "entries": []}
        for source, target, record in (
            (fixed, materials, "manifest.json"),
            (indexes, catalog, "common-catalog.json"),
        ):
            target.parent.mkdir(parents=True, exist_ok=True)
            transaction["entries"].append(
                {
                    "source": str(source.relative_to(self.state)),
                    "target": str(target.relative_to(self.state)),
                    "record": record,
                    "sha256": hashlib.sha256(
                        (source / record).read_bytes()
                    ).hexdigest(),
                }
            )
        atomic_json(self.layout.publication, transaction)
        try:
            self._recover_publication()
        except BaseException:
            for row in reversed(transaction["entries"]):
                source = self.state / row["source"]
                target = self.state / row["target"]
                if target.exists() and not source.exists():
                    os.replace(target, source)
            (self.layout.publication).unlink(missing_ok=True)
            raise

    def _recover_publication(self):
        path = self.layout.publication
        legacy = self.layout.staging / "installation-publication.json"
        if not path.exists() and legacy.exists():
            previous = json.loads(legacy.read_bytes())
            entries = [
                {
                    "source": previous[source],
                    "target": previous[target],
                    "record": record,
                    "sha256": previous[digest],
                }
                for source, target, record, digest in (
                    (
                        "staged_materials",
                        "materials",
                        "manifest.json",
                        "material_sha256",
                    ),
                    (
                        "staged_catalog",
                        "catalog",
                        "battle-catalog.json",
                        "catalog_sha256",
                    ),
                )
            ]
            with state_lease(self.state):
                atomic_json(path, {"staging": previous["staging"], "entries": entries})
                legacy.unlink()
        if not path.exists():
            return
        with state_lease(self.state):
            transaction = json.loads(path.read_bytes())
            for row in transaction["entries"]:
                source, target = (
                    (self.state / row[key]).resolve() for key in ("source", "target")
                )
                if not source.is_relative_to(self.layout.staging) or not (
                    target.is_relative_to(self.layout.materials_root)
                    or target.is_relative_to(self.layout.catalog_root)
                ):
                    raise ValueError("更新发布恢复路径越界")
                actual = target if target.exists() else source
                if (
                    hashlib.sha256((actual / row["record"]).read_bytes()).hexdigest()
                    != row["sha256"]
                ):
                    raise ValueError("更新发布事务内容身份不符")
                if not target.exists():
                    os.replace(source, target)
            path.unlink()
