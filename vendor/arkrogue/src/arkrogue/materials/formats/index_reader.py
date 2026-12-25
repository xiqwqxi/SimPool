"""Resource index, fixed material archive access, and Unity object reader."""

from __future__ import annotations

from arkrogue.core.layout import logical_path, os_path
from arkrogue.materials.inventory import inventory_lock, merged_manifest, verify_file

import hashlib
import json
import re
import sqlite3
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from arkrogue.materials.verification import file_identity


def sha256(path: Path) -> str:
    with os_path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@lru_cache(maxsize=12)
def _hot_entries(path, stamp):
    data = {row["name"]: row for row in json.loads(path.read_bytes())["abInfos"]}
    if file_identity(path.stat()) != stamp:
        raise ValueError("读取期间热更新清单发生变化")
    return _freeze(data)


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(map(_freeze, value))
    return value


def normalized(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or ".." in path.parts
        or ":" in value
        or "\\" in value
    ):
        raise ValueError(f"资源相对路径无效：{value!r}")
    return value.lower()


def pointers(value):
    if isinstance(value, dict):
        if set(value) == {"m_FileID", "m_PathID"}:
            yield value
        else:
            for item in value.values():
                yield from pointers(item)
    elif isinstance(value, list):
        for item in value:
            yield from pointers(item)


class ResourceIndex:
    def __init__(
        self,
        path: Path,
        *,
        check_same_thread=True,
        database_sha256=None,
        cached_tables=None,
    ):
        self.path = path.resolve(strict=True)
        self.connection = sqlite3.connect(
            f"{self.path.as_uri()}?mode=ro",
            uri=True,
            check_same_thread=check_same_thread,
        )
        self.connection.row_factory = sqlite3.Row
        self._database_sha256 = database_sha256
        self._asset_cache = {}
        identity = (str(self.path), database_sha256)
        if (
            database_sha256 is not None
            and cached_tables is not None
            and cached_tables.get("identity") == identity
        ):
            self.source = cached_tables["source"]
            self.bundles = cached_tables["bundles"]
            self.dependencies = cached_tables["dependencies"]
            return
        try:
            self.source = dict(
                self.connection.execute("SELECT * FROM source").fetchone()
            )
            self.bundles = {
                row["id"]: dict(row)
                for row in self.connection.execute("SELECT * FROM bundles")
            }
            self.dependencies: dict[int, list[int]] = {}
            for row in self.connection.execute(
                "SELECT * FROM dependencies ORDER BY ordinal"
            ):
                self.dependencies.setdefault(row["bundle_id"], []).append(
                    row["dependency_id"]
                )
        except BaseException:
            self.connection.close()
            raise
        if database_sha256 is not None and cached_tables is not None:
            self.source = _freeze(self.source)
            self.bundles = _freeze(self.bundles)
            self.dependencies = _freeze(self.dependencies)
            cached_tables.update(
                identity=identity,
                source=self.source,
                bundles=self.bundles,
                dependencies=self.dependencies,
            )

    @property
    def database_sha256(self):
        if self._database_sha256 is None:
            self._database_sha256 = sha256(self.path)
        return self._database_sha256

    def asset(self, name: str, *, allow_missing=False) -> dict | None:
        name = normalized(name)
        if name not in self._asset_cache:
            self.assets_many((name,))
        rows = self._asset_cache[name]
        if len(rows) != 1 and not (allow_missing and not rows):
            raise ValueError(f"原版目录资源应唯一，实际为{len(rows)}项：{name}")
        asset = dict(rows[0]) if rows else None
        return asset

    def assets_many(self, names):
        keys = tuple(dict.fromkeys(normalized(name) for name in names))
        pending = [key for key in keys if key not in self._asset_cache]
        for offset in range(0, len(pending), 900):
            batch = pending[offset : offset + 900]
            values = {name: [] for name in batch}
            query = ",".join("?" for _ in batch)
            for row in self.connection.execute(
                f"SELECT * FROM assets WHERE logical_name IN ({query})", batch
            ):
                values[row["logical_name"]].append(row)
            self._asset_cache.update(values)
        return {
            key: dict(rows[0])
            for key in keys
            if len(rows := self._asset_cache[key]) == 1
        }

    def lua_scripts(self) -> list[str]:
        prefix = "gamedata/[uc]lua/"
        rows = self.connection.execute(
            "SELECT logical_name FROM assets WHERE logical_name >= ? AND logical_name < ? ORDER BY logical_name",
            (prefix, prefix[:-1] + "0"),
        )
        scripts = [row[0] for row in rows]
        return scripts

    def table_name(self, stem: str) -> str:
        # Valid suffixes contain lowercase hex digits, so the name index can bound the scan.
        rows = self.connection.execute(
            "SELECT logical_name FROM assets WHERE logical_name >= ? AND logical_name < ?",
            (stem, stem + "g"),
        ).fetchall()
        names = [
            r[0] for r in rows if re.fullmatch(re.escape(stem) + r"[0-9a-f]{0,6}", r[0])
        ]
        if len(names) != 1:
            raise ValueError(f"原版表路径不能唯一确定：{stem}，候选{names}")
        return names[0]

    def closure(self, roots: set[int]) -> list[int]:
        pending, visited = list(roots), set()
        while pending:
            item = pending.pop()
            if item in visited:
                continue
            if item not in self.bundles:
                raise ValueError(f"原版依赖指向不存在的包：{item}")
            visited.add(item)
            pending.extend(self.dependencies.get(item, []))
        return sorted(visited)


class Materials:
    """Select verified fixed files using the current official overlay order."""

    def __init__(
        self,
        root: Path,
        official_client: Path | None = None,
        *,
        expected_version=None,
        verifier=None,
        official_verified_cache=None,
    ):
        self.verifier = verifier
        self.root = root.resolve(strict=True)
        self.manifest_path = self.root / "manifest.json"
        self.manifest_sha256 = sha256(self.manifest_path)
        # A publication during the read must still trigger the next refresh.
        self.inventory_stamp = self._inventory_stamp()
        manifest = merged_manifest(self.root, self.manifest_path.read_bytes())
        self.manifest = manifest
        if (
            expected_version is not None
            and manifest["hot_update_version"] != expected_version
        ):
            raise ValueError("固定材料版本与planner不符")
        self.files = {row["path"]: row for row in manifest["files"]}
        if len(self.files) != len(manifest["files"]):
            raise ValueError("固定清单存在重复材料路径")
        self.client = self.root / "client"
        self.official_client = official_client.resolve() if official_client else None
        if self.official_client is not None and not self.official_client.is_dir():
            self.official_client = None
        self.official_verified_cache = (
            official_verified_cache if official_verified_cache is not None else {}
        )
        self.bundle_sources: dict[str, dict] = {}
        self.verified: dict[str, dict] = {}
        hot = self.verify("Arknights_Data/PersistentData/Bundles/hot_update_list.json")
        hot_path = os_path(hot["path"])
        self.entries = _hot_entries(hot_path, file_identity(hot_path.stat()))
        self.streaming_manifest = (
            "Arknights_Data/StreamingAssets/AB/Windows/hot_update_list.json"
        )
        self.streaming_entries = {}
        if self.streaming_manifest in self.files:
            base = self.verify(self.streaming_manifest)
            base_path = os_path(base["path"])
            self.streaming_entries = _hot_entries(
                base_path, file_identity(base_path.stat())
            )

    def _inventory_stamp(self):
        from arkrogue.materials.verification import file_identity

        path = self.root / "resource-inventory.json"
        with inventory_lock:
            return file_identity(path.stat()) if path.exists() else None

    def refresh_inventory(self):
        stamp = self._inventory_stamp()
        if stamp != self.inventory_stamp:
            manifest = merged_manifest(self.root)
            self.files = {row["path"]: row for row in manifest["files"]}
            self.bundle_sources.clear()
            self.verified.clear()
            self.inventory_stamp = stamp

    def layer_entry(self, name, active, layer):
        base = self.streaming_entries.get(name)
        # HotUpdater._CheckIfAssetDirty44538 compares the original logical hash.
        # Matching hashes can have different packaging sizes and MD5 values.
        if (
            layer == "StreamingAssets/AB/Windows"
            and base
            and active.get("hash")
            and base.get("hash") == active["hash"]
        ):
            return base
        return active

    def verify(self, relative: str) -> dict:
        result = self._verify(relative)
        return result

    def _verify(self, relative: str) -> dict:
        normalized(relative)
        if relative in self.verified:
            return self.verified[relative]
        expected = self.files.get(relative)
        if expected is None:
            raise FileNotFoundError(f"固定清单没有所需文件：{relative}")
        path = self.client.joinpath(*PurePosixPath(relative).parts)
        resolved = logical_path(os_path(path).resolve())
        if not resolved.is_relative_to(self.client):
            raise ValueError(f"材料路径越界：{relative}")
        io_path = os_path(resolved)
        if not io_path.is_file():
            raise FileNotFoundError(f"固定材料文件不存在：{relative}")
        try:
            verify_file(
                resolved, expected["size"], expected["sha256"], verifier=self.verifier
            )
        except ValueError as error:
            raise ValueError(f"材料身份不符：{relative}；{error}") from error
        actual = expected["sha256"]
        result = {
            "path": str(resolved),
            "relative_path": relative,
            "bytes": expected["size"],
            "sha256": actual,
        }
        self.verified[relative] = result
        return result

    def bundle(self, name: str, *, defer_official=False) -> dict:
        return (
            self._bundle(name, defer_official=True)
            if defer_official
            else self._bundle(name)
        )

    def _bundle(self, name: str, *, defer_official=False) -> dict:
        self.refresh_inventory()
        normalized(name)
        if name in self.bundle_sources:
            return self.bundle_sources[name]
        expected = self.entries.get(name)
        if expected is None:
            raise ValueError(f"当前官方清单没有资源包：{name}")
        failures = []
        for layer in ("PersistentData/Bundles", "StreamingAssets/AB/Windows"):
            layer_expected = self.layer_entry(name, expected, layer)
            relative = f"Arknights_Data/{layer}/{name}"
            if relative not in self.files:
                continue
            try:
                source = self._verify(relative)
            except FileNotFoundError:
                continue
            if source["bytes"] != layer_expected["abSize"]:
                failures.append(f"{layer}尺寸不匹配")
                continue
            declared = layer_expected.get("md5", "")
            if re.fullmatch(r"[0-9a-fA-F]{32}", declared):
                try:
                    verify_file(
                        Path(source["path"]),
                        source["bytes"],
                        declared.lower(),
                        algorithm="md5",
                        verifier=self.verifier,
                    )
                except ValueError:
                    failures.append(f"{layer}MD5不匹配")
                    continue
            result = {
                **source,
                "layer": layer,
                "fixed": True,
                "official_ab_size": layer_expected["abSize"],
                "official_hash": expected.get("hash"),
                "official_manifest": (
                    self.streaming_manifest
                    if layer_expected is not expected
                    else "Arknights_Data/PersistentData/Bundles/hot_update_list.json"
                ),
                "official_md5": declared,
                "official_digest_format": (
                    "md5" if len(declared) == 32 else "uninterpreted"
                ),
            }
            self.bundle_sources[name] = result
            return result
        if self.official_client is not None:
            try:
                if defer_official:
                    return self.official_bundle(name, expected, defer_digest=True)
                return self.official_bundle(name, expected)
            except FileNotFoundError:
                if not failures:
                    raise
        if failures:
            raise ValueError(f"固定资源包身份不符：{name}；{'；'.join(failures)}")
        raise FileNotFoundError(f"本机固定材料未具备当前资源包：{name}")

    def _verify_official_core(self):
        paths = (
            "GameAssembly.dll",
            "Arknights_Data/il2cpp_data/Metadata/global-metadata.dat",
            *(
                [self.streaming_manifest]
                if self.streaming_manifest in self.files
                else []
            ),
        )

        def stamps():
            return tuple(
                file_identity(os_path(self.official_client / relative).stat())
                for relative in paths
            )

        try:
            before = stamps()
            key = (self.official_client, self.manifest_sha256)
            if self.official_verified_cache.get(key) == before:
                return
            self.official_verified_cache.pop(key, None)
            for relative in paths:
                verify_file(
                    self.official_client / relative,
                    self.files[relative]["size"],
                    self.files[relative]["sha256"],
                )
            if stamps() != before:
                raise ValueError("核对官方来源期间核心文件发生变化")
        except FileNotFoundError as error:
            raise ValueError(
                f"无法核对官方客户端版本，缺少文件：{error.filename}"
            ) from error
        self.official_verified_cache[key] = before

    def official_bundle(self, name: str, expected: dict, *, defer_digest=False) -> dict:
        self._verify_official_core()
        failures = []
        candidates = []
        for layer in ("PersistentData/Bundles", "StreamingAssets/AB/Windows"):
            layer_expected = self.layer_entry(name, expected, layer)
            relative = f"Arknights_Data/{layer}/{name}"
            path = self.official_client / relative
            io_path = os_path(path)
            declared = layer_expected.get("md5", "")
            has_md5 = re.fullmatch(r"[0-9a-fA-F]{32}", declared) is not None
            if not io_path.is_file() and layer == "PersistentData/Bundles" and has_md5:
                # The updater may retain the unsuffixed filename on disk.
                physical_name = re.sub(r"\.[0-9a-f]{6}\.ab$", ".ab", name)
                path = self.official_client / f"Arknights_Data/{layer}/{physical_name}"
                io_path = os_path(path)
            if not io_path.is_file():
                continue
            before = io_path.stat()
            if before.st_size != layer_expected["abSize"]:
                failures.append(f"{layer}尺寸不匹配")
                continue
            candidates.append(
                (
                    layer,
                    layer_expected,
                    relative,
                    path,
                    io_path,
                    before,
                    declared,
                    has_md5,
                )
            )
        for (
            layer,
            layer_expected,
            relative,
            path,
            io_path,
            before,
            declared,
            has_md5,
        ) in candidates:
            # Short opaque digests cannot establish cross-update identity.
            if not has_md5:
                manifest = "Arknights_Data/PersistentData/Bundles/hot_update_list.json"
                try:
                    verify_file(
                        self.official_client / manifest,
                        self.files[manifest]["size"],
                        self.files[manifest]["sha256"],
                    )
                except FileNotFoundError as error:
                    raise ValueError(
                        f"无法核对官方客户端版本，缺少文件：{manifest}"
                    ) from error
            key = (path, file_identity(before), declared)
            actual = self.official_verified_cache.get(key)
            pending_digest = defer_digest and has_md5 and len(candidates) == 1
            if actual is None and not pending_digest:
                strong = hashlib.sha256()
                md5 = hashlib.md5(usedforsecurity=False) if has_md5 else None
                with io_path.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        strong.update(block)
                        if md5 is not None:
                            md5.update(block)
                if md5 is not None and md5.hexdigest() != declared.lower():
                    failures.append(f"{layer}MD5不匹配")
                    continue
                actual = strong.hexdigest()
            after = io_path.stat()
            if file_identity(before) != file_identity(after):
                raise ValueError(f"官方来源读取时发生变化：{relative}")
            result = {
                "path": str(path),
                "relative_path": relative,
                "bytes": before.st_size,
                "sha256": actual,
                "source_mtime_ns": before.st_mtime_ns,
                "layer": layer,
                "fixed": False,
                "official_ab_size": layer_expected["abSize"],
                "official_hash": expected.get("hash"),
                "official_manifest": (
                    self.streaming_manifest
                    if layer_expected is not expected
                    else "Arknights_Data/PersistentData/Bundles/hot_update_list.json"
                ),
                "official_md5": declared,
                "official_digest_format": ("md5" if has_md5 else "uninterpreted"),
            }
            if actual is not None:
                self.official_verified_cache[key] = actual
                self.bundle_sources[name] = result
            return result
        if failures:
            raise ValueError(f"官方本机资源包身份不符：{name}；{'；'.join(failures)}")
        raise FileNotFoundError(f"同版本官方本机来源也缺少匹配包：{name}")


class ObjectReader:
    """Read only the selected container and its local object references."""

    BUNDLE_CACHE_BYTES = 192 * 1024 * 1024
    BUNDLE_CACHE_LIMIT = 24

    def __init__(
        self,
        reader,
        index: ResourceIndex,
        materials: Materials,
        cache=None,
        *,
        retain_bundles=False,
        scripts=None,
        reader_factory=None,
    ):
        self.reader, self.index, self.materials = reader, index, materials
        self.cache = cache if cache is not None else OrderedDict()
        self.loaded_name = None
        self.loaded = None
        self._component_owners = None
        self._bundles = OrderedDict() if retain_bundles else None
        self._bundle_bytes = 0

        self.scripts = scripts
        self.reader_factory = reader_factory

    def component_class(self, asset, path_id, data):
        self.load(asset)
        if self._component_owners is None:
            owners = {}
            for obj in self.loaded.objects:
                if obj.type.name == "MonoBehaviour":
                    owners[obj.path_id] = (
                        None if obj.path_id in owners else obj.assets_file
                    )
            self._component_owners = owners
        owner = self._component_owners.get(path_id)
        if owner is None:
            raise ValueError("资源组件的序列化文件不能唯一定位")
        script = self.scripts.resolve(owner, data["m_Script"], asset["bundle_id"])
        if script["resolved"] is None:
            raise ValueError("资源组件的MonoScript引用未解析")
        definition = script["resolved"]["data"]
        return ".".join(
            value
            for value in (definition["m_Namespace"], definition["m_ClassName"])
            if value
        )

    def load(self, asset: dict):
        name = self.index.bundles[asset["bundle_id"]]["name"]
        source = self.materials.bundle(name)
        if self.loaded_name == name:
            return
        if self._bundles is not None and name in self._bundles:
            loaded, _ = self._bundles[name]
            self._bundles.move_to_end(name)
        else:
            if self.reader is None:
                self.reader = self.reader_factory()
            loaded = self.reader.load(os_path(Path(source["path"])).read_bytes())
            if self._bundles is not None:
                self._retain_bundle(name, loaded)
        self.loaded_name, self.loaded = name, loaded
        self._component_owners = None

    def _retain_bundle(self, name, loaded):
        # UnityPy retains a decoded reader for each file inside the bundle.
        size = 0
        for bundle in loaded.files.values():
            for entry in getattr(bundle, "files", {}).values():
                length = getattr(getattr(entry, "reader", entry), "Length", None)
                if length is None:
                    return
                size += length
        if not 0 < size <= self.BUNDLE_CACHE_BYTES:
            return
        while (
            len(self._bundles) >= self.BUNDLE_CACHE_LIMIT
            or self._bundle_bytes + size > self.BUNDLE_CACHE_BYTES
        ):
            _, (_, removed_size) = self._bundles.popitem(last=False)
            self._bundle_bytes -= removed_size
        self._bundles[name] = loaded, size
        self._bundle_bytes += size

    def locate(self, asset: dict, *, expected_type=None):
        self.load(asset)
        matches = []
        for obj in self.loaded.objects:
            if obj.type.name != "AssetBundle":
                continue
            data = obj.read_typetree()
            for key, item in data["m_Container"]:
                if key.lower() == asset["original_path"].lower():
                    pointer = item["asset"]
                    if pointer["m_FileID"] != 0:
                        raise ValueError("目录根不是当前包内对象")
                    target = obj.assets_file.objects[pointer["m_PathID"]]
                    if expected_type is None or target.type.name == expected_type:
                        matches.append(target)
        if len(matches) != 1:
            raise ValueError(f"包内对象定位不唯一：{asset['logical_name']}")
        return matches[0]

    def text(self, asset: dict) -> bytes:
        obj = self.locate(asset)
        if obj.type.name != "TextAsset":
            raise ValueError(f"预期TextAsset：{asset['logical_name']}")
        raw = obj.read().m_Script
        return raw.encode("utf-8", "surrogateescape") if isinstance(raw, str) else raw

    def default_icon(self, scene_asset):
        """Verify the scene's original ArtCollection fallback, including its texture."""
        self.load(scene_asset)
        candidates = []
        for obj in self.loaded.objects:
            if obj.type.name == "MonoBehaviour":
                data = obj.read_typetree()
                if "_defaultIcon" in data and "_defaultIllust" in data:
                    candidates.append((obj, data))
        if len(candidates) != 1:
            raise ValueError("场景中的原版 ArtCollection 不能唯一定位")
        source, data = candidates[0]
        pointer = data["_defaultIcon"]
        file_id = pointer["m_FileID"]
        if not pointer["m_PathID"] or not 1 <= file_id <= len(
            source.assets_file.externals
        ):
            raise ValueError("ArtCollection 默认图引用缺失或越界")
        external = PurePosixPath(source.assets_file.externals[file_id - 1].path).name
        # This version's scene reference resolves to the original common Sprite.
        target_asset = self.index.asset("arts/[pack]common/missing")
        if target_asset["bundle_id"] not in self.index.closure(
            {scene_asset["bundle_id"]}
        ):
            raise ValueError("原版默认图资源包不在场景依赖中")
        target = self.locate(target_asset, expected_type="Sprite")
        if (
            target.path_id != pointer["m_PathID"]
            or PurePosixPath(target.assets_file.name).name != external
        ):
            raise ValueError("场景默认图与原版索引的 Sprite 引用不匹配")
        texture = target.read_typetree()["m_RD"]["texture"]
        texture_object = target.assets_file.objects.get(texture["m_PathID"])
        if (
            texture["m_FileID"] != 0
            or texture_object is None
            or texture_object.type.name != "Texture2D"
        ):
            raise ValueError("原版默认 Sprite 的纹理引用未闭合")
        return {
            "logical_name": target_asset["logical_name"],
            "scene": scene_asset["logical_name"],
            "art_collection_path_id": source.path_id,
            "sprite_path_id": target.path_id,
            "texture_path_id": texture_object.path_id,
        }

    def _graph(self, asset: dict):
        root = self.locate(asset)
        pending, seen = [root], set()
        while pending:
            obj = pending.pop()
            if obj.path_id in seen:
                continue
            seen.add(obj.path_id)
            # Package dependencies account for textures/materials/meshes. Dynamic
            # names occur in typed script data, not in their binary payloads.
            if obj.type.name not in {
                "GameObject",
                "Transform",
                "RectTransform",
                "MonoBehaviour",
            }:
                continue
            data = obj.read_typetree()
            yield obj.path_id, obj.type.name, data
            for pointer in pointers(data):
                if pointer["m_FileID"] == 0 and pointer["m_PathID"]:
                    child = obj.assets_file.objects.get(pointer["m_PathID"])
                    if child is None:
                        raise ValueError(
                            f"本地对象引用不存在：{obj.path_id}→{pointer['m_PathID']}"
                        )
                    pending.append(child)

    def _scene(self, asset: dict):
        self.load(asset)
        # A streamed scene has no AssetBundle container object root. All scene
        # MonoBehaviours belong to the one selected map; other maps stay closed.
        for obj in self.loaded.objects:
            if obj.type.name == "MonoBehaviour":
                yield obj.path_id, obj.type.name, obj.read_typetree()

    def cached_graph(self, asset, scene):
        name = self.index.bundles[asset["bundle_id"]]["name"]
        source = self.materials.bundle(name)
        key = (source["sha256"], asset["original_path"], scene)
        if key not in self.cache:
            rows = tuple(self._scene(asset) if scene else self._graph(asset))
            self.cache[key] = rows
            if len(self.cache) > 512:
                self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        return iter(self.cache[key])

    def graph(self, asset):
        return self.cached_graph(asset, False)

    def scene(self, asset):
        return self.cached_graph(asset, True)


def level_actions(data):
    for wi, wave in enumerate(data.get("waves") or []):
        for fi, fragment in enumerate(wave.get("fragments") or []):
            for ai, action in enumerate(fragment.get("actions") or []):
                yield f"LevelData.waves[{wi}].fragments[{fi}].actions[{ai}]", action
    for key, branch in (data.get("branches") or {}).items():
        for pi, phase in enumerate(branch.get("phases") or []):
            for ai, action in enumerate(phase.get("actions") or []):
                yield f"LevelData.branches[{key}].phases[{pi}].actions[{ai}]", action
