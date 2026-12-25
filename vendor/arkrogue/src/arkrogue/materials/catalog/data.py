"""Load independent common and topic catalogs published with fixed materials."""

from dataclasses import dataclass, field
from collections.abc import Mapping
import hashlib
import json
from pathlib import Path
from types import MappingProxyType

from arkrogue.core.client_version import VersionContext
from arkrogue.core.layout import ResourceLayout, os_path
from arkrogue.core.runtime_paths import STATE


@dataclass(frozen=True)
class Catalog:
    data: Mapping
    sha256: str
    state: Path = field(default=STATE, compare=False)
    version: VersionContext | None = field(default=None, compare=False)

    @classmethod
    def load(cls, *, state=STATE, version=None, topic_id=None):
        layout, directory = _location(state, version)
        path = layout.topic_catalog(
            directory, topic_id or only_topic(layout.catalog(directory))
        )
        from .index_db import ensure_catalog_index

        indexed = ensure_catalog_index(layout, directory, path.stem)
        if indexed is not None:
            data, checksum = indexed
            _check_version(data, version)
            return cls(data, checksum, layout.state, version)
        data, checksum = read_topic_catalog(path)
        _check_version(data, version)
        return cls(MappingProxyType(data), checksum, layout.state, version)

    @classmethod
    def load_common(cls, *, state=STATE, version=None):
        layout, directory = _location(state, version)
        from .index_db import ensure_catalog_index

        indexed = ensure_catalog_index(layout, directory)
        if indexed is not None:
            data, checksum = indexed
            _check_version(data, version)
            return cls(data, checksum, layout.state, version)
        data, checksum = read_common_catalog(layout.common_catalog(directory))
        _check_version(data, version)
        return cls(MappingProxyType(data), checksum, layout.state, version)

    @classmethod
    def available_topics(cls, *, state=STATE, version=None):
        layout, directory = _location(state, version)
        return available_topics(layout.catalog(directory))

    def master_definitions(self):
        from .battle_masters import master_catalog

        return master_catalog(self.sha256, state=self.state)


def _location(state, version):
    from arkrogue.materials.context import material_directory

    layout = ResourceLayout(state)
    return layout, material_directory(state=layout.state, version=version)


def _check_version(data, version):
    if version is not None and (
        data["material_version"] != version.material_version
        or data["sources"]["manifest"]["sha256"] != version.manifest_sha256
    ):
        raise ValueError("内容目录不属于所选材料清单")


def available_topics(directory):
    return tuple(
        path.stem
        for path in sorted(os_path(directory / "topics", tree=True).glob("*.json"))
        if path.is_file()
    )


def catalogs_ready(directory):
    return os_path(directory / "common-catalog.json").is_file() and bool(
        available_topics(directory)
    )


def only_topic(directory):
    topics = available_topics(directory)
    if not topics:
        raise FileNotFoundError("缺少主题内容目录，请执行 arkrogue setup")
    if len(topics) != 1:
        raise ValueError("本地有多个主题目录，请指定主题")
    return topics[0]


def read_catalog(path):
    raw = os_path(path).read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def catalog_paths(path):
    return (
        (path.parent.parent / "common-catalog.json", path)
        if path.parent.name == "topics"
        else (path,)
    )


def combined_digest(common_sha256, topic_sha256):
    return hashlib.sha256(f"{common_sha256}:{topic_sha256}".encode("ascii")).hexdigest()


def read_common_catalog(path):
    common, digest = read_catalog(path)
    if common.get("schema") != "arkrogue-common-catalog-v1":
        raise ValueError("公共内容目录 schema 不受支持，请执行 arkrogue setup")
    for name in ("operators", "templates", "skills", "modules"):
        if not isinstance(common.get(name), dict):
            raise ValueError(f"公共内容目录缺少 {name} 字典")
    manifest = common.get("sources", {}).get("manifest", {}).get("sha256")
    if not isinstance(manifest, str) or len(manifest) != 64:
        raise ValueError("公共内容目录缺少固定材料清单摘要")
    return common, digest


def read_topic_catalog(path, *, common=None):
    if common is None:
        common = read_common_catalog(catalog_paths(path)[0])
    common_data, common_sha = common
    topic, topic_sha = read_catalog(path)
    return merge_topic(path.stem, common_data, topic), combined_digest(
        common_sha, topic_sha
    )


def merge_topic(topic_id, common_data, topic):
    if (
        topic.get("schema") != "arkrogue-topic-catalog-v1"
        or topic.get("topic_id") != topic_id
    ):
        raise ValueError(f"主题内容目录身份不匹配：{topic_id}")
    common_sources, topic_sources = common_data["sources"], topic["sources"]
    if (
        common_data["material_version"] != topic.get("material_version")
        or common_sources["manifest"]["sha256"] != topic_sources["manifest"]["sha256"]
    ):
        raise ValueError(f"主题 {topic_id} 的公共目录与主题目录使用了不同固定材料")
    for key in ("stages", "stage_selection", "relics", "squads", "extensions"):
        if not isinstance(topic.get(key), dict):
            raise ValueError(f"主题内容目录缺少 {key} 字典")
    return {
        **common_data,
        **topic,
        "sources": {
            **common_sources,
            "tables": {
                **common_sources.get("tables", {}),
                **topic_sources.get("tables", {}),
            },
        },
    }
