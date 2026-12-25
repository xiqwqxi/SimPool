"""Execute resource plans without interpreting battle configuration or replanning."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from arkrogue.core.state_access import state_lease
from arkrogue.core.layout import logical_path, os_path
from arkrogue.assets.conversion.store import atomic_json, MUTABLE_MANIFEST
from arkrogue.assets.planning.planner import normalized, sha256


@dataclass(frozen=True)
class SourceDescriptor:
    origin: str
    path: Path
    expected_md5: str | None
    expected_size: int
    expected_sha256: str | None


def bind_converted_sources(plan, receipt):
    by_path = {row["path"]: row["source_sha256"] for row in receipt["files"]}
    for package in plan["packages"]:
        source = package["source"]
        if source is not None and source["sha256"] is None:
            source["sha256"] = by_path[source["relative_path"]]
    return plan


def fixed_plan(plan, materials):
    """Bind the existing selection to matching fixed files without tracing dependencies."""
    from arkrogue.materials.inventory import merged_manifest

    result = copy.deepcopy(plan)
    records = {row["path"]: row for row in merged_manifest(materials)["files"]}
    fixed_names = set()
    for package in result["packages"]:
        source = package["source"]
        if source is None:
            raise ValueError("资源计划缺少确定来源：" + package["name"])
        row = records.get(source["relative_path"])
        if row is None or (row["size"], row["sha256"]) != (
            source["bytes"],
            source["sha256"],
        ):
            raise ValueError("固定资源与计划身份不符：" + package["name"])
        source.update(path=str(materials / "client" / row["path"]), fixed=True)
        package["status"] = "verified_fixed_source"
        fixed_names.add(package["name"])
    result["issues"] = [
        row
        for row in result["issues"]
        if row.get("code") != "content.source_not_fixed"
        or row["subject"] not in fixed_names
    ]
    result["ready"] = not result["issues"]
    result["complete"] = result["ready"]
    if "summary" in result:
        result["summary"].update(missing_packages=0, unresolved=len(result["issues"]))
    from arkrogue.assets.planning.request import seal_plan

    return seal_plan(result)


def encoded(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def copy_verified(source: dict, destination: Path):
    path = Path(source["path"])
    io_path = os_path(path)
    io_destination = os_path(destination)
    before = io_path.stat()
    if (before.st_size, before.st_mtime_ns) != (
        source["bytes"],
        source["source_mtime_ns"],
    ):
        raise ValueError(f"官方源在规划后发生变化：{path}")
    io_destination.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    written = 0
    with io_path.open("rb") as incoming, io_destination.open("wb") as outgoing:
        for block in iter(lambda: incoming.read(4 * 1024 * 1024), b""):
            digest.update(block)
            outgoing.write(block)
            written += len(block)
    after = io_path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError(f"官方源在复制期间发生变化：{path}")
    if (
        written != source["bytes"]
        or io_destination.stat().st_size != source["bytes"]
        or digest.hexdigest() != source["sha256"]
    ):
        raise ValueError(f"固定副本与已核对官方源不同：{path}")


def recover_material_additions(materials):
    from arkrogue.materials.inventory import (
        merged_manifest,
        unlink_managed_file,
        verify_file,
    )

    io_journal = os_path(materials / "resource-inventory.transaction.json")
    if not io_journal.exists():
        return
    client = logical_path(os_path(materials / "client").resolve(strict=True))
    transaction = json.loads(io_journal.read_bytes())
    known = {row["path"] for row in merged_manifest(materials)["files"]}
    for row in transaction["files"]:
        normalized(row["path"])
        io_target = os_path(client / row["path"]).resolve()
        if not logical_path(io_target).is_relative_to(client):
            raise ValueError("追加材料恢复路径越界")
        if io_target.exists() and row["path"] not in known:
            verify_file(io_target, row["size"], row["sha256"])
            unlink_managed_file(io_target)
    io_journal.unlink()


def fix_selected_sources(
    materials, plan, snapshot_sha256, staging_root, *, reclaim=None
):
    from arkrogue.assets.conversion.store import check_space
    from arkrogue.assets.manager import AssetManager
    from arkrogue.materials.inventory import (
        FixedFileSources,
        link_or_copy_verified,
        managed_temporary_directory,
        merged_manifest,
        files_digest,
        inventory_lock,
        verify_file,
    )

    materials = logical_path(os_path(materials).resolve(strict=True))
    with state_lease(materials.parents[1]):
        manifest_path = materials / "manifest.json"
        if sha256(manifest_path) != plan["source_manifest_sha256"]:
            raise ValueError("固定版本基础清单在规划后变化")
        client = logical_path(os_path(materials / "client").resolve(strict=True))
        inventory_path = materials / "resource-inventory.json"
        journal = materials / "resource-inventory.transaction.json"
        recover_material_additions(materials)
        merged = merged_manifest(materials)
        known = {row["path"]: row for row in merged["files"]}
        previous = (
            json.loads(os_path(inventory_path).read_bytes())
            if os_path(inventory_path).exists()
            else {
                "schema": "arkrogue-material-inventory-v1",
                "base_manifest_sha256": sha256(manifest_path),
                "files": [],
            }
        )
        sources = {
            r["source"]["relative_path"]: r["source"]
            for r in plan["packages"]
            if r["status"] == "available_not_fixed"
        }
        check_space(
            materials,
            sum(r["bytes"] for r in sources.values()) * 2,
            reclaim=reclaim
            or AssetManager(state=materials.parents[1]).reclaim_for_space,
        )
        os_path(staging_root).mkdir(parents=True, exist_ok=True)
        additions = []
        previous_files = FixedFileSources(materials.parents[1], exclude=materials)
        with managed_temporary_directory(
            prefix="fix-", dir=os_path(staging_root)
        ) as directory:
            staged = logical_path(directory)
            from arkrogue.assets.deploy.storage import register_temporary

            register_temporary(staged, "material-additions")
            for relative, source in sorted(sources.items()):
                normalized(relative)
                io_target = os_path(client / relative).resolve()
                if (
                    not logical_path(io_target).is_relative_to(client)
                    or relative in known
                ):
                    raise ValueError("追加材料不得覆盖现有文件：" + relative)
                if io_target.exists():
                    # Adopt only an exact matching orphan from an older interrupted importer.
                    verify_file(io_target, source["bytes"], source["sha256"])
                else:
                    previous_source = previous_files.matching(
                        relative, source["bytes"], source["sha256"]
                    )
                    if previous_source is None:
                        copy_verified(source, staged / relative)
                    else:
                        official = os_path(source["path"])
                        if official.stat().st_mtime_ns != source["source_mtime_ns"]:
                            raise ValueError(f"官方源在规划后发生变化：{official}")
                        verify_file(official, source["bytes"], source["sha256"])
                        link_or_copy_verified(
                            previous_source,
                            staged / relative,
                            source["bytes"],
                            source["sha256"],
                            state=materials.parents[1],
                        )
                additions.append(
                    {
                        "path": relative,
                        "size": source["bytes"],
                        "source_mtime_ns": source["source_mtime_ns"],
                        "sha256": source["sha256"],
                    }
                )
            atomic_json(
                journal, {"snapshot_sha256": snapshot_sha256, "files": additions}
            )
            try:
                for row in additions:
                    io_target = os_path(client / row["path"])
                    io_target.parent.mkdir(parents=True, exist_ok=True)
                    if not io_target.exists():
                        os.replace(os_path(staged / row["path"]), io_target)
                    io_target.chmod(stat.S_IREAD)
                files = sorted(
                    previous["files"] + additions, key=lambda row: row["path"]
                )
                inventory = {
                    **previous,
                    "files": files,
                    "files_digest_sha256": files_digest(files),
                }
                with inventory_lock:
                    atomic_json(inventory_path, inventory, readonly=True)
                os_path(journal).unlink()
                os_path(materials / ".battle-import.lock").unlink(missing_ok=True)
            except BaseException:
                recover_material_additions(materials)
                raise
        return {
            "added_files": additions,
            "inventory": str(inventory_path),
            "source_manifest_sha256": sha256(manifest_path),
        }


def service_file_paths(records):
    from arkrogue.assets.conversion.player_builder import content_file

    selected = set()
    for relative in records:
        bundled = (
            "/PersistentData/Bundles/" in relative
            or "/StreamingAssets/AB/Windows/" in relative
        )
        if bundled:
            if relative.endswith(
                (".idx", "/hot_update_list.json", "/persistent_res_list.json")
            ):
                selected.add(relative)
        elif (
            content_file(relative)
            or relative == "GameAssembly.dll"
            or relative.startswith(
                ("Arknights_Data/Plugins/", "Arknights_Data/il2cpp_data/Metadata/")
            )
        ):
            selected.add(relative)
    return selected


def selected_file_records(manifest: dict, plan: dict) -> list[dict]:
    records = {row["path"]: row for row in manifest["files"]}
    selected = service_file_paths(records)
    for package in plan["packages"]:
        source = package["source"]
        relative = source["relative_path"]
        normalized(relative)
        if package["status"] == "available_not_fixed":
            records.setdefault(
                relative,
                {"path": relative, "size": source["bytes"], "sha256": source["sha256"]},
            )
        elif package["status"] != "verified_fixed_source":
            raise ValueError("转换集合缺少已核对的资源包来源")
        selected.add(relative)
    return [records[name] for name in sorted(selected)]


def select_fixed_paths(materials: Path, plan: dict) -> tuple[set[str], str]:
    from arkrogue.assets.conversion.player_builder import selection_digest

    materials = materials.resolve(strict=True)
    manifest_path = materials / "manifest.json"
    if sha256(manifest_path) != plan["source_manifest_sha256"]:
        raise ValueError("固定材料清单在选择转换文件前发生变化")
    from arkrogue.materials.inventory import merged_manifest

    manifest = merged_manifest(materials)
    paths = {row["path"] for row in selected_file_records(manifest, plan)}
    paths.discard(MUTABLE_MANIFEST)
    return paths, selection_digest(paths)


def prepare_selection(
    plan,
    request,
    *,
    snapshot_sha256,
    staging,
    timings=None,
    prepared_paths=None,
    preparation_metrics=None,
    conversion_session=None,
    fix_missing=False,
):
    from arkrogue.core.errors import DomainError

    missing = {
        r["name"] for r in plan["packages"] if r["status"] != "verified_fixed_source"
    }
    if any(
        row["source"] is None
        or row["status"] not in ("verified_fixed_source", "available_not_fixed")
        for row in plan["packages"]
    ) or any(
        row.get("code") != "content.source_not_fixed" or row["subject"] not in missing
        for row in plan["issues"]
    ):
        raise DomainError(
            "资源计划不完整，不能执行装配："
            + json.dumps(plan["issues"], ensure_ascii=False),
            code="content.plan_incomplete",
            phase="assembly",
        )
    if missing and fix_missing:
        fix_selected_sources(
            request.materials,
            plan,
            snapshot_sha256,
            staging,
            reclaim=getattr(request, "reclaim", None),
        )
        plan = fixed_plan(plan, request.materials)
    from arkrogue.assets.conversion.player_builder import prepare as convert

    paths, digest = select_fixed_paths(request.materials, plan)
    pending = paths if prepared_paths is None else paths.difference(prepared_paths)
    if getattr(request, "no_convert", False) or (
        prepared_paths is not None and not pending
    ):
        return plan, paths, digest, None
    source_map = {}
    for row in plan["packages"]:
        if row["status"] != "available_not_fixed":
            continue
        source = row["source"]
        relative = source["relative_path"]
        normalized(relative)
        if not relative.endswith((".ab", ".bin")) or not relative.startswith(
            (
                "Arknights_Data/PersistentData/Bundles/",
                "Arknights_Data/StreamingAssets/AB/Windows/",
            )
        ):
            raise ValueError("官方直转资源路径无效：" + relative)
        source_map[relative] = SourceDescriptor(
            "official",
            Path(source["path"]),
            source.get("official_md5")
            if source.get("official_digest_format") == "md5"
            else None,
            source["bytes"],
            source["sha256"],
        )
    conversion_started = time.monotonic()
    root = convert(
        request.materials,
        request.python_tools,
        request.codec_source,
        selected_paths=pending,
        progress=getattr(request, "progress", None),
        verifier=getattr(request, "verifier", None),
        reclaim=getattr(request, "reclaim", None),
        checkpoint=getattr(request, "checkpoint", None),
        **({"source_map": source_map} if source_map else {}),
        **(
            {"preparation_metrics": preparation_metrics}
            if preparation_metrics is not None
            else {}
        ),
        **(
            {"conversion_session": conversion_session}
            if conversion_session is not None
            else {}
        ),
    )
    if timings is not None:
        timings["conversion"] = time.monotonic() - conversion_started
    return plan, paths, digest, root
