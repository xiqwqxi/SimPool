"""Persist material-level adapter baselines and reproducible change sets.

These records describe observed input/catalog deltas. They do not claim that
native bindings or gameplay behavior have passed end-to-end verification.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from arkrogue.core.files import atomic_json
from arkrogue.materials.catalog.data import (
    available_topics,
    read_common_catalog,
    read_topic_catalog,
)


SCHEMA = "arkrogue-adapter-change-set-v1"
BASELINE_SCHEMA = "arkrogue-adapter-baseline-v1"
CATALOG_GROUPS = (
    "operators",
    "templates",
    "skills",
    "modules",
    "enemies",
    "stages",
    "buffs",
    "relics",
    "items",
    "tokens",
)


def _json(path: Path):
    return json.loads(path.read_bytes())


def _files(materials: Path) -> dict[str, str]:
    manifest = _json(materials / "manifest.json")
    rows = manifest.get("files")
    if not isinstance(rows, list):
        raise ValueError("材料 manifest 缺少文件清单")
    result = {}
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("path"), str)
            or not isinstance(row.get("sha256"), str)
        ):
            raise ValueError("材料 manifest 文件项无效")
        result[row["path"]] = row["sha256"]
    return result


def _catalog_delta(old_catalog: Path, new_catalog: Path) -> dict:
    def records(directory):
        common = read_common_catalog(directory / "common-catalog.json")
        result = dict(common[0])
        for topic_id in available_topics(directory):
            topic, _ = read_topic_catalog(
                directory / "topics" / f"{topic_id}.json", common=common
            )
            for group in CATALOG_GROUPS:
                if group not in common[0] and group in topic:
                    result.setdefault(group, {}).update(topic[group])
        return result

    before, after = records(old_catalog), records(new_catalog)
    delta = {}
    for group in CATALOG_GROUPS:
        old_rows, new_rows = before.get(group, {}), after.get(group, {})
        if not isinstance(old_rows, dict) or not isinstance(new_rows, dict):
            continue
        old_keys, new_keys = set(old_rows), set(new_rows)
        added = sorted(new_keys - old_keys)
        removed = sorted(old_keys - new_keys)
        changed = sorted(
            key for key in old_keys & new_keys if old_rows[key] != new_rows[key]
        )
        if added or removed or changed:
            delta[group] = {"added": added, "removed": removed, "changed": changed}
    return delta


def record_change_set(
    state,
    old_context,
    new_context,
    old_materials,
    new_materials,
    old_catalog,
    new_catalog,
):
    old_files, new_files = _files(Path(old_materials)), _files(Path(new_materials))
    old_paths, new_paths = set(old_files), set(new_files)
    changed = sorted(
        path for path in old_paths & new_paths if old_files[path] != new_files[path]
    )
    added, removed = sorted(new_paths - old_paths), sorted(old_paths - new_paths)
    catalog_delta = _catalog_delta(Path(old_catalog), Path(new_catalog))
    identity = hashlib.sha256(
        (old_context.manifest_sha256 + "\n" + new_context.manifest_sha256).encode(
            "ascii"
        )
    ).hexdigest()[:24]
    value = {
        "schema": SCHEMA,
        "id": identity,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "baseline": {
            "directory": old_context.directory,
            "material_version": old_context.material_version,
            "binary_sha256": old_context.binary_sha256,
            "metadata_sha256": old_context.metadata_sha256,
            "manifest_sha256": old_context.manifest_sha256,
            "catalog_sha256": old_context.catalog_sha256,
        },
        "candidate": {
            "directory": new_context.directory,
            "material_version": new_context.material_version,
            "binary_sha256": new_context.binary_sha256,
            "metadata_sha256": new_context.metadata_sha256,
            "manifest_sha256": new_context.manifest_sha256,
            "catalog_sha256": new_context.catalog_sha256,
        },
        "files": {"added": added, "removed": removed, "changed": changed},
        "catalog": catalog_delta,
        "verification": {
            "material_identity_checked": True,
            "catalog_delta_computed": True,
            "player_environment_ready": False,
            "battle_smoke_test": False,
            "release_verified": False,
        },
    }
    path = Path(state) / "records/adapters" / ("change-" + identity + ".json")
    atomic_json(path, value)
    return {
        "id": identity,
        "files_changed": len(added) + len(removed) + len(changed),
        "catalog_groups_changed": sorted(catalog_delta),
    }


def record_baseline(state, context, *, change_set=None):
    value = {
        "schema": BASELINE_SCHEMA,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "directory": context.directory,
        "material_version": context.material_version,
        "binary_sha256": context.binary_sha256,
        "metadata_sha256": context.metadata_sha256,
        "manifest_sha256": context.manifest_sha256,
        "catalog_sha256": context.catalog_sha256,
        "change_set": change_set,
        "verification": {
            "candidate_compatibility_checked": True,
            "player_environment_ready": True,
            "battle_smoke_test": False,
            "release_verified": False,
        },
    }
    atomic_json(Path(state) / "records/adapters/baseline.json", value)
    return value
