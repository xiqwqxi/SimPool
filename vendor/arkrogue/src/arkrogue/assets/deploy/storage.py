"""Inspect and reclaim recognized derived data under the exclusive state lease."""

from arkrogue.core.files import register_temporary as register_temporary
from arkrogue.core.layout import ResourceLayout, os_path
import json
import os
import re
from pathlib import Path, PurePosixPath

from arkrogue.core.client_version import material_version_key, manifest_client_version
from arkrogue.assets.conversion.store import MUTABLE_MANIFEST, atomic_json
from arkrogue.core.state_access import process_running, state_lease


VERSION_DIR_PATTERN = re.compile(
    r"\d{2}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}-[0-9a-f]{8}(?:--[0-9a-f]{24})?"
)
STORE_DIR_PATTERN = re.compile(r"[0-9a-f]{16}")
SCENE_EXPORT_PATTERN = re.compile(r"([1-9][0-9]*)-[0-9a-f]{32}\.json(?:\.tmp)?")


def plain_directory(path):
    path = os_path(path)
    return not path.is_symlink() and not path.is_junction() and path.is_dir()


def plain_file(path):
    path = os_path(path)
    return not path.is_symlink() and not path.is_junction() and path.is_file()


def material_key(root):
    manifest = json.loads(os_path(root / "manifest.json").read_bytes())
    return material_version_key(manifest_client_version(manifest))


def distinct_targets(paths):
    unique = dict.fromkeys(paths)
    return [
        path
        for path in unique
        if not any(p.as_posix() in unique for p in PurePosixPath(path).parents)
    ]


def temporary_staging(state):
    for pattern in (
        "staging/installation-*",
        "staging/fix-*",
        "cache/battle-resources/*/*/staging/fix-*",
        "cache/services/*/*/staging/fix-*",
        "cache/services/*/mode/*/*/staging/fix-*",
    ):
        for directory in state.glob(pattern):
            if any(
                not plain_directory(path)
                for path in (directory, *directory.parents)
                if path.is_relative_to(state) and path != state
            ):
                continue
            if directory.name.startswith("installation-") and any(
                (ResourceLayout(state).staging / journal).exists()
                for journal in (
                    "installation-publication.json",
                    "game-update-publication.json",
                )
            ):
                continue
            marker = directory / ".ark-temporary.json"
            try:
                data = json.loads(marker.read_bytes())
                recognized = (
                    data["schema"] == "arkrogue-temporary-stage-v1"
                    and data["purpose"] in {"installation", "material-additions"}
                    and type(data["pid"]) is int
                    and data["pid"] > 0
                )
            except (OSError, ValueError, KeyError, TypeError):
                recognized = False
            if recognized:
                yield directory, not process_running(data["pid"])

    root = ResourceLayout(state).staging / "scene-pairs"
    if plain_directory(root.parent) and plain_directory(root):
        for path in root.iterdir():
            match = SCENE_EXPORT_PATTERN.fullmatch(path.name)
            if match and plain_file(path):
                yield path, not process_running(int(match[1]))


def measure_paths(roots):
    files = {}
    counts = {}
    logical = 0
    for root in roots:
        io_root = os_path(root)
        if io_root.is_symlink() or io_root.is_junction():
            continue
        entries = (
            [(str(io_root.parent), [], [io_root.name])]
            if io_root.is_file()
            else os.walk(io_root, followlinks=False)
        )
        for directory, folders, names in entries:
            folders[:] = [
                name
                for name in folders
                if not os_path(Path(directory, name)).is_junction()
                and not os_path(Path(directory, name)).is_symlink()
            ]
            for name in names:
                path = os_path(Path(directory, name))
                stat = path.stat(follow_symlinks=False)
                if stat.st_file_attributes & 0x400:
                    continue
                logical += stat.st_size
                key = (stat.st_dev, stat.st_ino)
                files[key] = stat
                counts[key] = counts.get(key, 0) + 1
    return {
        "logical_bytes": logical,
        "unique_bytes": sum(s.st_size for s in files.values()),
        "reclaimable_bytes": sum(
            s.st_size for k, s in files.items() if counts[k] >= s.st_nlink
        ),
        "files": len(files),
    }


def directory_size(root):
    return measure_paths([root])


def known_stores(state):
    stores_root = ResourceLayout(state).stores
    result = []
    if not plain_directory(stores_root.parent) or not plain_directory(stores_root):
        return result
    for stamp, legacy in (
        *((p, False) for p in stores_root.glob("*/prepared.json")),
        *((p, True) for p in stores_root.glob("*/*/prepared.json")),
    ):
        if (
            (legacy and not plain_directory(stamp.parent.parent))
            or not plain_directory(stamp.parent)
            or os_path(stamp).is_symlink()
        ):
            continue
        try:
            data = json.loads(stamp.read_bytes())
            directory_ok = (
                data["material_key"] == stamp.parent.parent.name
                if legacy
                else stamp.parent.name == data["store_id"][:16]
            )
            valid = (
                data["schema"] == "arkrogue-shared-resources-v1"
                and re.fullmatch(r"[0-9a-f]{64}", data["store_id"])
                and isinstance(data["material_key"], str)
                and isinstance(data["files"], list)
                and all(isinstance(row["path"], str) for row in data["files"])
                and directory_ok
                and Path(data["state_root"]).resolve() == state.resolve()
                and Path(data["resource_root"]).resolve()
                == stamp.parent / "Arknights_Data"
            )
        except (OSError, ValueError, KeyError, TypeError):
            valid = False
        if valid:
            result.append((stamp.parent, data))
    return result


def unlisted_files(root, records):
    expected = {r["path"] for r in records} | {"prepared.json", MUTABLE_MANIFEST}
    return [
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_symlink()
        or p.is_junction()
        or (p.is_file() and p.relative_to(root).as_posix() not in expected)
    ]


def storage_status(state, *, active_store=None, active_run=None):
    rows = []
    for label, directory in (
        ("固定材料", "materials"),
        ("目录与索引", "catalog"),
        ("目录查询索引", "cache/catalog-index"),
        ("共享资源库存", "cache/player-resources"),
        ("准备记录", "cache/battle-resources"),
        ("资源选材计划", "cache/resource-plans"),
        ("文件核验记录", "cache/file-verification.sqlite"),
        ("资源对象引用", "cache/resource-references.sqlite"),
        ("公共准备记录", "cache/services"),
        ("准备输入", "cache/launcher-inputs"),
        ("界面图片", "cache/launcher-images"),
        ("读取元数据", "cache/game-import"),
        ("表字段声明", "cache/table-schemas"),
        ("场景复用映射", "cache/scene-pairs"),
        ("Player 运行环境", "runtime/player"),
        ("启动临时环境", "runtime/launcher"),
        ("暂存文件", "staging"),
        ("干员档案与方案", "profiles"),
        ("战斗方案", "presets"),
        ("战斗记录", "records"),
    ):
        root = state / directory
        rows.append({"name": label, "path": directory, **directory_size(root)})
    known_cache = {
        "player-resources",
        "battle-resources",
        "resource-plans",
        "file-verification.sqlite",
        "resource-references.sqlite",
        "services",
        "launcher-inputs",
        "launcher-images",
        "game-import",
        "table-schemas",
        "scene-pairs",
        "catalog-index",
    }
    other_cache = [p for p in (state / "cache").glob("*") if p.name not in known_cache]
    if other_cache:
        rows.append(
            {"name": "未分类缓存", "path": "cache", **measure_paths(other_cache)}
        )
    candidates, unknown = cleanup_candidates(
        state, active_store=active_store, active_run=active_run
    )
    return {
        "state_root": str(state),
        "rows": rows,
        "cleanup_paths": candidates,
        "unknown_paths": [p.relative_to(state).as_posix() for p in other_cache]
        + unknown,
        "materials": [
            {"key": p.name, **directory_size(p)}
            for p in ResourceLayout(state).materials_root.glob("*")
            if p.is_dir()
        ],
    }


def _incomplete_store(entry):
    if not STORE_DIR_PATTERN.fullmatch(entry.name) or not plain_directory(entry):
        return False
    children = list(entry.iterdir())
    if not children:
        return True
    has_staging = False
    for child in children:
        if child.is_symlink() or child.is_junction():
            return False
        if child.is_file() and child.name == "transaction.json":
            has_staging = True
        elif child.is_dir() and child.name.startswith((".p-", ".pending-")):
            has_staging = True
        else:
            return False
    return has_staging


def cleanup_candidates(state, *, active_store, active_run):
    candidates = []
    running_stages = set()
    for stage, abandoned in temporary_staging(state):
        if abandoned:
            candidates.append(stage.relative_to(state).as_posix())
        else:
            running_stages.update(stage.parents)
    unknown = []
    layout = ResourceLayout(state)
    for path in layout.table_schemas.glob("*"):
        if path.is_file() and re.fullmatch(
            r"[0-9a-f]{16}-[0-9a-f]{16}\.json", path.name
        ):
            candidates.append(path.relative_to(state).as_posix())
        else:
            unknown.append(path.relative_to(state).as_posix())
    runtime = state / "runtime/player/ArkRoguePlayer_Data"
    for directory in (runtime / "StreamingAssets", runtime / "PersistentData"):
        unknown.extend(
            p.relative_to(state).as_posix() for p in directory.rglob("*") if p.is_file()
        )
    materials = {p.name: p for p in layout.materials_root.glob("*") if p.is_dir()}
    existing_keys = set(materials)
    # An unreadable manifest can conceal the canonical key of a legacy directory.
    materials_readable = True
    for root in materials.values():
        try:
            if plain_directory(root):
                existing_keys.add(material_key(root))
            else:
                materials_readable = False
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            materials_readable = False

    if plain_directory(layout.stores.parent):
        for cache_root in layout.versioned_cache_roots:
            if not plain_directory(cache_root):
                if (
                    cache_root.is_symlink()
                    or cache_root.is_junction()
                    or cache_root.exists()
                ):
                    unknown.append(cache_root.relative_to(state).as_posix())
                continue
            for entry in cache_root.iterdir():
                relative = entry.relative_to(state).as_posix()
                if cache_root == layout.scene_pairs_root:
                    version = entry.stem
                    recognized = entry.suffix == ".json" and plain_file(entry)
                else:
                    version = entry.name
                    recognized = plain_directory(entry)
                if not recognized or not VERSION_DIR_PATTERN.fullmatch(version):
                    unknown.append(relative)
                elif version not in materials and entry not in running_stages:
                    candidates.append(relative)

    stores_root = layout.stores
    stores = known_stores(state)
    recognized_roots = {root for root, _ in stores}
    legacy_parents = {
        root.parent for root in recognized_roots if root.parent != stores_root
    }
    if plain_directory(stores_root.parent) and plain_directory(stores_root):
        for entry in stores_root.iterdir():
            if entry in recognized_roots:
                continue
            if entry in legacy_parents:
                for child in entry.iterdir():
                    if child not in recognized_roots:
                        unknown.append(child.relative_to(state).as_posix())
            elif (
                VERSION_DIR_PATTERN.fullmatch(entry.name)
                and plain_directory(entry)
                and next(entry.iterdir(), None) is None
            ) or _incomplete_store(entry):
                candidates.append(entry.relative_to(state).as_posix())
            else:
                unknown.append(entry.relative_to(state).as_posix())
    current = next((d for _, d in stores if d["store_id"] == active_store), None)
    for root, data in stores:
        if data["store_id"] == active_store:
            continue
        obsolete = (
            current
            and current.get("runtime_verified")
            and data["material_key"] == current["material_key"]
        )
        orphaned = materials_readable and data["material_key"] not in existing_keys
        if obsolete or orphaned:
            relative = root.relative_to(state).as_posix()
            if unlisted_files(root, data["files"]):
                unknown.append(relative)
            else:
                candidates.append(relative)
    for root in layout.launches.glob("*"):
        if (
            root.is_dir()
            and re.fullmatch(r"[0-9a-f]{32}", root.name)
            and (active_run is None or root.resolve() != Path(active_run).resolve())
        ):
            candidates.append(root.relative_to(state).as_posix())
        elif active_run is None or root.resolve() != Path(active_run).resolve():
            unknown.append(root.relative_to(state).as_posix())
    return distinct_targets(candidates), unknown


def remove_managed(state, relative):
    from arkrogue.core.layout import logical_path

    root = logical_path(os_path(state).resolve(strict=True))
    candidate = root / relative
    io_candidate = os_path(candidate)
    if io_candidate.is_symlink() or io_candidate.is_junction():
        raise ValueError("清理路径是重解析链接")
    io_path = io_candidate.resolve(strict=True)

    logical = logical_path(io_path)
    if not logical.is_relative_to(root) or logical == root:
        raise ValueError("清理路径越出用户数据目录")
    # Junctions and symlinks are never followed during recursive deletion.
    for directory, folders, files in os.walk(io_path, followlinks=False):
        for name in [*folders, *files]:
            child = os_path(Path(directory, name))
            if child.is_symlink() or child.is_junction():
                raise ValueError(
                    "清理目录包含重解析链接，请人工检查：" + str(logical_path(child))
                )
    from arkrogue.materials.inventory import remove_managed_tree, unlink_managed_file

    if io_path.is_dir():
        remove_managed_tree(io_path)
    else:
        unlink_managed_file(io_path)


def cleanup_targets(
    state,
    *,
    active_store,
    active_run=None,
    current=False,
    material=None,
    include_obsolete=True,
):
    with state_lease(state):
        layout = ResourceLayout(state)
        targets = (
            cleanup_candidates(state, active_store=active_store, active_run=active_run)[
                0
            ]
            if include_obsolete
            else []
        )
        if current:
            targets.extend(
                relative
                for relative in (
                    "cache/file-verification.sqlite",
                    "cache/resource-plans",
                )
                if (state / relative).exists()
            )
            for root, data in known_stores(state):
                if data["store_id"] == active_store:
                    extra = unlisted_files(root, data["files"])
                    if extra:
                        raise ValueError(
                            "共享库存含未登记文件，已保留：" + "，".join(extra)
                        )
                    targets.append(root.relative_to(state).as_posix())
        if material:
            from arkrogue.materials.context import material_directory

            if material == material_directory(state=state):
                raise ValueError("所选版本仍是当前安装材料，请先切换版本")
            material_root = layout.materials(material)
            if not plain_directory(material_root):
                raise ValueError("所选材料目录不存在或为重解析链接")
            identity = material_key(material_root)
            stores = known_stores(state)
            if any(
                d["material_key"] == identity and d["store_id"] == active_store
                for _, d in stores
            ):
                raise ValueError("当前材料仍被使用，请先切换版本")
            for root, data in stores:
                if data["material_key"] == identity:
                    if unlisted_files(root, data["files"]):
                        raise ValueError("旧材料的共享库存含未登记文件，已保留")
                    targets.append(root.relative_to(state).as_posix())
            targets.extend(
                path.relative_to(state).as_posix()
                for path in (material_root, layout.catalog(material))
                if path.exists()
            )
            if plain_directory(layout.stores.parent):
                targets.extend(
                    (root / material).relative_to(state).as_posix()
                    for root in layout.versioned_cache_roots
                    if root != layout.scene_pairs_root
                    and plain_directory(root)
                    and plain_directory(root / material)
                )
                scene_pairs = layout.scene_pairs(material)
                if plain_directory(scene_pairs.parent) and plain_file(scene_pairs):
                    targets.append(scene_pairs.relative_to(state).as_posix())
        return distinct_targets(targets)


def prune_preparations(state, protected=()):
    protected = {Path(p).resolve() for p in protected}
    cache = ResourceLayout(state).battles
    records = []
    for stamp in cache.glob("*/*/prepared.json"):
        try:
            data = json.loads(stamp.read_bytes())
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if data.get("schema") == "arkrogue-prepared-battle-v1":
            records.append((stamp, data))
    records.sort(key=lambda entry: entry[0].stat().st_mtime_ns, reverse=True)
    retained = [
        entry
        for index, entry in enumerate(records)
        if index < 100 or entry[0].resolve() in protected
    ]
    retained_inputs = {
        Path(data["snapshot"]).resolve() for _, data in retained if data.get("snapshot")
    }
    targets = [entry for entry in records if entry not in retained]
    removed = []
    allowed = {
        "prepared.json",
        "plan.json",
        "prepared-resources.json",
        "resource-delta.json",
    }
    for stamp, data in targets:
        if any(
            not (
                (p.name in allowed and p.is_file())
                or (p.name == "staging" and p.is_dir() and not any(p.iterdir()))
            )
            for p in stamp.parent.iterdir()
        ):
            continue
        remove_managed(state, stamp.parent.relative_to(state))
        removed.append(str(stamp.resolve()))
        snapshot = Path(data["snapshot"]) if data.get("snapshot") else None
        input_root = ResourceLayout(state).inputs
        if (
            snapshot is not None
            and snapshot.is_file()
            and snapshot.resolve().is_relative_to(input_root)
            and snapshot.resolve() not in retained_inputs
        ):
            snapshot.unlink()
    return removed


def mark_verified(resource_root):
    stamp = Path(resource_root).parent / "prepared.json"
    data = json.loads(stamp.read_bytes())
    data["runtime_verified"] = True
    atomic_json(stamp, data)
