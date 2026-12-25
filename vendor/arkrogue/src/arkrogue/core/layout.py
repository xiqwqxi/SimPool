"""Canonical locations for versioned content and its derived resources."""

from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath


def os_path(path: Path | str, *, tree=False) -> Path:
    """Use extended paths near MAX_PATH or for a tree with unknown child lengths."""
    candidate = Path(path)
    if os.name != "nt":
        return candidate
    raw = os.fspath(candidate)
    if raw.startswith("\\\\?\\"):
        return candidate
    normalized = os.path.abspath(raw)
    if not tree and len(normalized) < 240:
        return Path(normalized) if raw != normalized else candidate
    if normalized.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + normalized[2:])
    return Path("\\\\?\\" + normalized)


def logical_path(path: Path | str) -> Path:
    """Strip the Win32 extended-length prefix for persisted keys and comparisons."""
    raw = os.fspath(path)
    if os.name == "nt":
        if raw.startswith("\\\\?\\UNC\\"):
            return Path("\\\\" + raw[8:])
        if raw.startswith("\\\\?\\"):
            return Path(raw[4:])
    return Path(raw)


def directory_name(value):
    if (
        not isinstance(value, str)
        or value in {"", ".", ".."}
        or any(char in value for char in "\\/:\r\n")
    ):
        raise ValueError("资源目录身份无效")
    return value


@dataclass(frozen=True)
class ResourceLayout:
    state: Path

    def __post_init__(self):
        object.__setattr__(self, "state", Path(self.state).resolve())

    @property
    def custom_assets(self):
        return self.state / "custom-assets"

    @property
    def materials_root(self):
        return self.state / "materials"

    def materials(self, directory):
        return self.materials_root / directory_name(directory)

    @property
    def catalog_root(self):
        return self.state / "catalog"

    def catalog(self, directory):
        return self.catalog_root / directory_name(directory)

    def common_catalog(self, directory):
        return self.catalog(directory) / "common-catalog.json"

    def topic_catalog(self, directory, topic_id):
        return self.catalog(directory) / "topics" / f"{directory_name(topic_id)}.json"

    @property
    def stores(self):
        return self.state / "cache/player-resources"

    @property
    def unity_runtime_root(self):
        return self.state / "cache/unity-runtime"

    def catalog_index_dir(self, directory):
        return self.state / "cache/catalog-index" / directory_name(directory)

    def store(self, store_key):
        return self.stores / directory_name(store_key)

    @property
    def battles(self):
        return self.state / "cache/battle-resources"

    @property
    def plans(self):
        return self.state / "cache/resource-plans"

    def plan(self, directory, identity):
        return (
            self.plans
            / directory_name(directory)
            / directory_name(identity)
            / "plan.json"
        )

    @property
    def services_root(self):
        return self.state / "cache/services"

    def services(self, directory):
        return self.services_root / directory_name(directory) / "public"

    @property
    def images_root(self):
        return self.state / "cache/launcher-images"

    def images(self, directory):
        return self.images_root / directory_name(directory)

    @property
    def scene_pairs_root(self):
        return self.state / "cache/scene-pairs"

    def scene_pairs(self, directory):
        return self.scene_pairs_root / (directory_name(directory) + ".json")

    @property
    def versioned_cache_roots(self):
        return (
            self.services_root,
            self.battles,
            self.plans,
            self.images_root,
            self.scene_pairs_root,
            self.state / "cache/catalog-index",
        )

    def input(self, identity):
        return self.inputs / (directory_name(identity) + ".json")

    @property
    def verification(self):
        return self.state / "cache/file-verification.sqlite"

    @property
    def references(self):
        return self.state / "cache/resource-references.sqlite"

    @property
    def table_schemas(self):
        return self.state / "cache/table-schemas"

    def table_schema(self, binary_pe_sha256: str, metadata_sha256: str):
        return (
            self.table_schemas / f"{binary_pe_sha256[:16]}-{metadata_sha256[:16]}.json"
        )

    @property
    def runtime(self):
        return self.state / "runtime/player"

    @property
    def launches(self):
        return self.state / "runtime/launcher"

    @property
    def inputs(self):
        return self.state / "cache/launcher-inputs"

    @property
    def staging(self):
        return self.state / "staging"

    @property
    def publication(self):
        return self.staging / "game-update-publication.json"

    def relative(self, path):
        path = Path(path).resolve()
        if path == self.state or not path.is_relative_to(self.state):
            raise ValueError("资源路径越出用户数据目录")
        return path.relative_to(self.state).as_posix()


def safe_path(root: Path, relative: str) -> Path:
    parts = PurePosixPath(relative)
    if (
        parts.is_absolute()
        or ".." in parts.parts
        or "\\" in relative
        or ":" in relative
    ):
        raise ValueError(f"材料相对路径无效：{relative!r}")
    resolved_root = logical_path(os_path(root).resolve())
    target = logical_path(os_path(resolved_root.joinpath(*parts.parts)).resolve())
    if not target.is_relative_to(resolved_root):
        raise ValueError(f"材料路径越出指定目录：{relative}")
    return target
