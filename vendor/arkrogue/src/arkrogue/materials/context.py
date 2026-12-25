"""Read a published material selection; update policy belongs to versions."""

from arkrogue.core.layout import ResourceLayout
from arkrogue.materials.catalog.data import catalogs_ready
import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path

from arkrogue.core.client_version import (
    ADAPTER_PROFILE,
    VERSION,
    SUPPORTED_CLIENT,
    VersionContext,
    manifest_client_version,
    material_version_key,
    supports_binary,
)
from arkrogue.core.runtime_paths import STATE, RELEASE


def installed_material_directory(*, state=STATE, validate=True):
    state = Path(state)
    registry = state / "game-versions.json"
    if registry.exists():
        directory = json.loads(registry.read_bytes()).get("active")
        if directory is None:
            return None
        if not catalogs_ready(ResourceLayout(state).catalog(directory)):
            return None
        if validate:
            load_context(state, directory)
        return directory
    for directory in (material_version_key(SUPPORTED_CLIENT), VERSION):
        if (
            ResourceLayout(state).materials(directory) / "manifest.json"
        ).is_file() and catalogs_ready(ResourceLayout(state).catalog(directory)):
            if validate:
                load_context(state, directory)
            return directory
    layout = ResourceLayout(state)
    for manifest in sorted(
        layout.materials(VERSION).parent.glob(f"{VERSION}--*/manifest.json")
    ):
        directory = manifest.parent.name
        if not catalogs_ready(layout.catalog(directory)):
            continue
        identity = manifest_client_version(json.loads(manifest.read_bytes()))
        if material_version_key(identity) == directory:
            if validate:
                load_context(state, directory)
            return directory
    return None


def material_directory(*, state=STATE, version=None):
    if version is not None:
        return version.directory
    explicit = os.environ.get("ARKROGUE_MATERIAL_DIRECTORY")
    if explicit:
        return explicit
    return installed_material_directory(state=state) or material_version_key(
        SUPPORTED_CLIENT
    )


def load_context(state, directory=None, *, registered: VersionContext | None = None):
    """Validate runnable materials or an exact historical registry entry."""
    state = Path(state)
    directory = directory or material_directory(state=state)
    if (
        directory in {".", ".."}
        or Path(directory).name != directory
        or any(c in directory for c in "\\/:")
    ):
        raise ValueError("材料版本目录无效")
    materials = ResourceLayout(state).materials(directory)
    manifest_raw = (materials / "manifest.json").read_bytes()
    layout = ResourceLayout(state)
    if not catalogs_ready(layout.catalog(directory)):
        raise FileNotFoundError("缺少拆分后的内容目录，请执行 arkrogue setup")
    identity = manifest_client_version(
        json.loads(manifest_raw), materials_dir=materials
    )
    manifest_hash = hashlib.sha256(manifest_raw).hexdigest()
    from arkrogue.materials.catalog.index_db import common_metadata

    catalog = common_metadata(layout, directory, manifest_hash)
    if catalog is None:
        catalog_raw = layout.common_catalog(directory).read_bytes()
        common = json.loads(catalog_raw)
        catalog = {
            "material_version": common["material_version"],
            "manifest_sha256": common["sources"]["manifest"]["sha256"],
            "sha256": hashlib.sha256(catalog_raw).hexdigest(),
        }
    if catalog["material_version"] != identity["version_id"] or (
        registered is None and not supports_binary(identity)
    ):
        raise ValueError("材料目录与原版适配身份不匹配")
    if catalog["manifest_sha256"] != manifest_hash:
        raise ValueError("内容目录不属于所选材料清单")
    context = VersionContext(
        directory,
        identity["version_id"],
        identity["binary_sha256"],
        identity["metadata_sha256"],
        manifest_hash,
        catalog["sha256"],
        adapter_profile=registered.adapter_profile if registered else ADAPTER_PROFILE,
        binary_pe_sha256=identity["binary_pe_sha256"],
    )
    if registered is not None:
        if not registered.binary_pe_sha256:
            registered = replace(registered, binary_pe_sha256=context.binary_pe_sha256)
        if context != registered:
            raise ValueError("已登记的材料或内容目录发生变化")
    return context


def client_source(directory=None, *, state=STATE, version=None):
    directory = directory or material_directory(state=state, version=version)
    path = Path(state) / "sources.json"
    if path.exists():
        source = json.loads(path.read_bytes()).get(directory)
        if source:
            return Path(source)
    if not RELEASE:
        manifest = ResourceLayout(state).materials(directory) / "manifest.json"
        if manifest.exists():
            return Path(json.loads(manifest.read_bytes())["source"])
    return None
