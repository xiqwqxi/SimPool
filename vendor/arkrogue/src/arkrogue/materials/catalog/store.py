"""Read version-bound original tables for catalog and resource preparation."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import struct
from functools import cached_property
from pathlib import Path, PurePosixPath

from arkrogue.core.client_version import (
    BINARY_PATH,
    METADATA_PATH,
    manifest_client_version,
)
from arkrogue.materials.formats.flat_tables import FlatTableReader, generic_parts
from arkrogue.core.layout import ResourceLayout
from arkrogue.materials.context import load_context
from arkrogue.materials.inventory import merged_manifest
from arkrogue.materials.formats.signed_assets import verify_signature
from arkrogue.materials.formats.table_schema import (
    load_table_schema_from_client,
    resolve_table_schema,
)
from arkrogue.materials.formats.unity_reader import configure_reader
from arkrogue.core.runtime_paths import STATE

PUBLIC_KEY_ASSET = "Arknights_Data/sharedassets0.assets"


class TableReader(FlatTableReader):
    """Extend the table reader for the original keyframe collections."""

    def __init__(self, payload, schema_or_metadata_sha256, projection=None):
        super().__init__(payload, schema_or_metadata_sha256)
        self.projection = projection or {}

    def fields(self, name):
        fields = super().fields(name)
        if (
            name == "Torappu.AttributesData"
            and self.metadata_sha256
            == "b441c2bcee7b8fd309894239156ebff019d36cf76180901f45a8a231e99b0084"
        ):
            # AttributesData and AttributesDeltaData serialize these fields in slot order.
            names = (
                "maxHp",
                "atk",
                "def",
                "magicResistance",
                "cost",
                "blockCnt",
                "moveSpeed",
                "attackSpeed",
                "baseAttackTime",
                "respawnTime",
                "hpRecoveryPerSec",
                "spRecoveryPerSec",
                "maxDeployCount",
                "maxDeckStackCnt",
                "tauntLevel",
                "massLevel",
                "baseForceLevel",
                "blockVolume",
                "stunImmune",
                "silenceImmune",
                "sleepImmune",
                "frozenImmune",
                "levitateImmune",
                "disarmedCombatImmune",
                "fearedImmune",
                "palsyImmune",
                "attractImmune",
                "teleportImmune",
                "groundBoundImmune",
                "isolateImmune",
            )
            by_name = {field["name"]: field for field in fields}
            return [by_name[field] for field in names]
        return fields

    def object(self, table, name, path, include=None):
        if include is None:
            include = self.projection.get(name)
        self.visited_types.add(name)
        self.objects += 1
        result = {}
        # A derived original field can hide a base field with the same name.
        # Preserve its first slot instead of overwriting it with the absent base slot.
        for index, field in enumerate(self.fields(name)):
            if field["name"] not in result and (
                include is None or field["name"] in include
            ):
                result[field["name"]] = self.value(
                    self.field(table, index), field["type"], path + "." + field["name"]
                )
        return result

    def value(self, position, name, path):
        # Original converter 40090 unpacks the scalar, then applies op_Implicit.
        obscured_scalars = {
            "CodeStage.AntiCheat.ObscuredTypes.ObscuredInt": "System.Int32",
            "CodeStage.AntiCheat.ObscuredTypes.ObscuredFloat": "System.Single",
        }
        if name in obscured_scalars:
            if position is None:
                self.absent_fields += 1
                return None
            return super().value(position, obscured_scalars[name], path)
        generic = generic_parts(name)
        if generic and generic[0] in ("Torappu.KeyFrames`1", "Torappu.KeyFrames`2"):
            if position is None:
                return None
            vector = self.indirect(position)
            count = self.unpack("I", vector)
            if vector + 4 + count * 4 > len(self.data):
                raise ValueError(f"Keyframe vector exceeds bounds at {path}")
            data_type = generic[1][0]
            result = []
            for index in range(count):
                table = self.indirect(vector + 4 + index * 4)
                result.append(
                    {
                        "level": self.value(
                            self.field(table, 0), "System.Int32", path + ".level"
                        ),
                        "data": self.value(
                            self.field(table, 1), data_type, path + ".data"
                        ),
                    }
                )
            return result
        try:
            return super().value(position, name, path)
        except ValueError as error:
            if str(error).startswith("原版字段读取失败"):
                raise
            raise ValueError(f"原版字段读取失败：{path} ({name})：{error}") from error


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def catalog_reference(expected_sha256, *, state=STATE):
    """Load the exact catalog selected by a caller, without configuration dependencies."""
    root = ResourceLayout(state).catalog_root
    from .data import Catalog, available_topics, combined_digest, read_common_catalog

    for path in sorted(root.glob("*/common-catalog.json")):
        common = read_common_catalog(path)
        for topic_id in available_topics(path.parent):
            topic_path = path.parent / "topics" / f"{topic_id}.json"
            if (
                combined_digest(common[1], sha256(topic_path.read_bytes()))
                == expected_sha256
            ):
                catalog = Catalog.load(
                    state=state,
                    version=load_context(state, path.parent.name),
                    topic_id=topic_id,
                )
                if catalog.sha256 == expected_sha256:
                    return catalog
    raise ValueError("内容目录身份已经改变，请重新加载")


class CatalogReader:
    """Own read-only indices and verify each original file before consuming it."""

    def __init__(
        self,
        materials: Path,
        resource_index: Path,
        python_tools: Path,
        codec_source: Path,
        *,
        metadata: Path | None = None,
        state: Path = STATE,
        check_same_thread=True,
        index_digests=None,
        verifier=None,
        persist_schema=True,
    ):
        self.materials = materials.resolve(strict=True)
        manifest_path = self.materials / "manifest.json"
        self.manifest_bytes = manifest_path.read_bytes()
        self.manifest = merged_manifest(self.materials, self.manifest_bytes)
        records = self.manifest["files"]
        encoded = json.dumps(
            records, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
        if sha256(encoded) != self.manifest["files_digest_sha256"]:
            raise ValueError("目录准备失败：固定材料清单摘要不符")
        self.files = {row["path"]: row for row in records}
        if len(self.files) != len(records):
            raise ValueError("目录准备失败：固定材料清单有重复路径")
        self._verified = {}
        self._bundles = {}
        self.metadata_path = self.materials / "client" / METADATA_PATH
        self.metadata_sha256 = self._source_digest(METADATA_PATH, verifier)
        if metadata is not None:
            self.schema = resolve_table_schema(metadata)
        else:
            if BINARY_PATH not in self.files:
                raise FileNotFoundError(f"目录所需原版材料未固定：{BINARY_PATH}")
            identity = manifest_client_version(
                self.manifest, materials_dir=self.materials
            )
            self.schema = load_table_schema_from_client(
                self.materials / self.manifest.get("client", "client"),
                binary_pe_sha256=identity["binary_pe_sha256"],
                metadata_sha256=self.metadata_sha256,
                state=state,
                persist=persist_schema,
            )
        if self.schema.metadata_sha256 != self.metadata_sha256:
            raise ValueError("目录准备失败：开发声明索引与固定元数据身份不符")

        self.resource_index = resource_index.resolve(strict=True)
        original_index = (
            "Arknights_Data/PersistentData/Bundles/" + self.manifest["manifest_name"]
        )
        original_index_hash = self._source_digest(original_index, verifier)
        self._unity = None
        self._unity_options = python_tools, codec_source
        self._public_key = None
        self._verifier = verifier
        self.index = sqlite3.connect(
            self.resource_index.as_uri() + "?mode=ro",
            uri=True,
            check_same_thread=check_same_thread,
        )
        self.index.row_factory = sqlite3.Row
        try:
            source = self.index.execute("SELECT sha256 FROM source").fetchone()
            if source is None or source["sha256"] != original_index_hash:
                raise ValueError("目录准备失败：资源索引与固定原版索引身份不符")
            self.sources = {
                "manifest": {
                    "path": str(manifest_path),
                    "sha256": sha256(self.manifest_bytes),
                    "files_digest_sha256": self.manifest["files_digest_sha256"],
                },
                "resource_index": {
                    "path": str(self.resource_index),
                    "sha256": (index_digests or {}).get("resource_index")
                    or sha256(self.resource_index.read_bytes()),
                    "original_relative_path": original_index,
                    "original_sha256": original_index_hash,
                },
                "metadata": {
                    "original_sha256": self.metadata_sha256,
                    "schema_sha256": self.schema.sha256,
                },
            }
        except BaseException:
            self.close()
            raise

    @property
    def unity(self):
        if self._unity is None:
            self._unity = configure_reader(*self._unity_options)
        return self._unity

    @property
    def public_key(self):
        if self._public_key is None:
            self._public_key = self._read_public_key()
        return self._public_key

    @cached_property
    def signature_source_sha256(self):
        return self._source_digest(PUBLIC_KEY_ASSET, self._verifier)

    def close(self):
        self.index.close()
        self.release_bundles()

    def release_bundles(self):
        self._bundles.clear()

    def _source_digest(self, relative, verifier):
        if verifier is None:
            self.read_file(relative)
            return self.files[relative]["sha256"]
        from arkrogue.core.layout import safe_path

        if relative not in self.files:
            raise FileNotFoundError(f"目录所需原版材料未固定：{relative}")
        row = self.files[relative]
        path = safe_path(self.materials / "client", relative)
        verifier.verify(path, row["size"], row["sha256"])
        return row["sha256"]

    def read_file(self, relative: str) -> bytes:
        parts = PurePosixPath(relative)
        if (
            parts.is_absolute()
            or ".." in parts.parts
            or "\\" in relative
            or ":" in relative
        ):
            raise ValueError(f"固定材料路径无效：{relative}")
        if relative not in self.files:
            raise FileNotFoundError(f"目录所需原版材料未固定：{relative}")
        data = (self.materials / "client").joinpath(*parts.parts).read_bytes()
        row = self.files[relative]
        if len(data) != row["size"] or sha256(data) != row["sha256"]:
            raise ValueError(f"固定材料身份校验失败：{relative}")
        self._verified[relative] = row
        return data

    def _serialized_files(self, data: bytes, name: str):
        environment = self.unity.Environment()
        environment.load_file(data, name=name)
        files = []
        for file in environment.files.values():
            if hasattr(file, "objects"):
                files.append(file)
            else:
                files.extend(
                    item for item in file.files.values() if hasattr(item, "objects")
                )
        return environment, files

    def _read_public_key(self) -> str:
        relative = PUBLIC_KEY_ASSET
        data = self.read_file(relative)
        _environment, files = self._serialized_files(data, "sharedassets0.assets")
        serialized = next(file for file in files if 27 in file.objects)
        options = serialized.objects[27].get_raw_data()
        # This build's GlobalOptions.cryptoPubKey follows three serialized strings.
        if struct.unpack_from("<iq", options, 76) != (0, 16):
            raise ValueError("目录准备失败：原版 GlobalOptions.cryptoPubKey 绑定变化")
        key = serialized.objects[16].read_typetree()
        if key["m_Name"] != "arknights_key":
            raise ValueError("目录准备失败：原版签名公钥对象身份变化")
        value = key["m_Script"]
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        self.sources["public_key"] = {
            "relative_path": relative,
            "file_sha256": sha256(data),
            "owner_path_id": 27,
            "owner_field": "cryptoPubKey",
            "path_id": 16,
            "sha256": sha256(value.encode()),
            "xml": value,
        }
        return value

    def resolve(self, prefix: str) -> dict:
        # Hashed table names use lowercase hex suffixes.
        rows = self.index.execute(
            "SELECT a.*, b.name AS bundle_name FROM assets a "
            "JOIN bundles b ON b.id=a.bundle_id "
            "WHERE a.logical_name >= ? AND a.logical_name < ? ORDER BY a.id",
            (prefix, prefix + "g"),
        ).fetchall()
        rows = [
            dict(row)
            for row in rows
            if row["logical_name"] == prefix
            or re.fullmatch(re.escape(prefix) + r"[0-9a-f]{6}", row["logical_name"])
        ]
        if len(rows) != 1:
            raise ValueError(f"原版表资源不能唯一定位：{prefix}，匹配 {len(rows)} 项")
        return rows[0]

    def text_source(self, logical_name: str):
        asset = self.resolve(logical_name)
        bundle = asset["bundle_name"]
        relative = next(
            (
                prefix + bundle
                for prefix in (
                    "Arknights_Data/PersistentData/Bundles/",
                    "Arknights_Data/StreamingAssets/AB/Windows/",
                )
                if prefix + bundle in self.files
            ),
            None,
        )
        if relative is None:
            raise FileNotFoundError(f"原版表资源包未固定：{bundle}")
        return asset, relative

    def extract_text(self, logical_name: str) -> tuple[bytes, dict]:
        asset, relative = self.text_source(logical_name)
        bundle = asset["bundle_name"]
        if relative not in self._bundles:
            self._bundles[relative] = self._serialized_files(
                self.read_file(relative), Path(bundle).name
            )
        for serialized in self._bundles[relative][1]:
            for obj in list(serialized.objects.values()):
                if obj.class_id != 142:
                    continue
                for path, entry in obj.read_typetree()["m_Container"]:
                    if path != asset["original_path"]:
                        continue
                    pointer = entry["asset"]
                    if pointer["m_FileID"] != 0:
                        raise ValueError(
                            f"表对象需要未支持的外部容器引用：{logical_name}"
                        )
                    text = serialized.objects[pointer["m_PathID"]]
                    if text.class_id != 49:
                        raise ValueError(f"原版表不是 TextAsset：{logical_name}")
                    value = text.read_typetree()
                    if value["m_Name"].casefold() != asset["object_name"].casefold():
                        raise ValueError(f"原版表对象名称不匹配：{logical_name}")
                    raw = value["m_Script"]
                    if isinstance(raw, str):
                        raw = raw.encode("utf-8", "surrogateescape")
                    return raw, {
                        "logical_name": asset["logical_name"],
                        "original_path": path,
                        "bundle_id": asset["bundle_id"],
                        "relative_path": relative,
                        "bundle_sha256": self.files[relative]["sha256"],
                        "path_id": text.path_id,
                        "bytes": len(raw),
                        "sha256": sha256(raw),
                    }
        raise ValueError(f"原版包缺少目录指定对象：{asset['original_path']}")

    def read_table(
        self, prefix: str, root_type: str, *, dictionary=False, projection=None
    ):
        raw, source = self.extract_text(prefix)
        verify_signature(raw, self.public_key)
        reader = TableReader(raw[128:], self.schema, projection=projection)
        try:
            root = reader.indirect(0)
            if dictionary:
                value = reader.dictionary(
                    reader.field(root, 0), ["System.String", root_type], prefix
                )
            else:
                value = reader.object(root, root_type, prefix)
            source.update(
                signature_verified=True,
                encoding="RSA-MD5/FlatBuffer",
                payload_sha256=sha256(raw[128:]),
                root_type=root_type,
                dictionary=dictionary,
                parsed_objects=reader.objects,
                absent_fields=reader.absent_fields,
                defaulted_scalars=reader.defaulted_scalars,
                absent_obscured_scalars="null preserves the absent serialized slot; no runtime attribute default is inferred",
            )
            return value, source
        finally:
            reader.close()

    def keyed_table(self, prefix, *, projection=None):
        raw, source = self.extract_text(prefix)
        verify_signature(raw, self.public_key)
        source.update(signature_verified=True, encoding="RSA-MD5/FlatBuffer")
        return TableReader(
            memoryview(raw)[128:], self.schema, projection=projection
        ), source
