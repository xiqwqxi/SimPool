"""Prepare and reuse the public Player environment."""

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import time

from arkrogue.core.runtime_paths import STATE
from arkrogue.core.wire_ids import PREPARED_RESOURCES_SCHEMA
from arkrogue.core.layout import ResourceLayout
from arkrogue.materials.context import material_directory
from arkrogue.assets.planning.mode_spec import SELECTION_VERSION
from arkrogue.assets.planning.request import ResourceRequest, bind_plan
from arkrogue.assets.conversion.store import recipe_compatible


def _service_identity(args):
    from arkrogue.assets.planning.planner import load_planning_catalog, sha256
    from arkrogue.assets.conversion.store import conversion_recipe

    return {
        "schema": "arkrogue-service-identity-v1",
        "scope": "public",
        "catalog_sha256": load_planning_catalog(args.catalog, {}, read_data=False)[1],
        "source_manifest_sha256": sha256(args.materials / "manifest.json"),
        "selection_version": SELECTION_VERSION,
        "conversion": conversion_recipe(args.python_tools, args.codec_source),
    }


def _recover_inventory_migration(directory):
    """Finish a checked envelope/record pair without accepting unrelated changes."""
    from arkrogue.assets.conversion.store import atomic_json

    journal = directory / "inventory-migration.json"
    if not journal.is_file():
        return
    transaction = json.loads(journal.read_bytes())
    for filename, key in (
        ("prepared-resources.json", "inventory"),
        ("prepared.json", "record"),
    ):
        target = directory / filename
        current_hash = hashlib.sha256(target.read_bytes()).hexdigest()
        if current_hash not in {
            transaction["old_" + key + "_sha256"],
            _inventory_digest(transaction[key]),
        }:
            raise ValueError("资源清单迁移期间文件发生其他变化：" + filename)
        atomic_json(target, transaction[key])
    journal.unlink()


def _inventory_digest(data):
    raw = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").replace(
        "\n", os.linesep
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _reuse_services(directory, args, identity, progress, started, loading_seconds):
    from arkrogue.materials.inventory import verify_file
    from arkrogue.assets.conversion.player_builder import (
        prepare as convert,
        selection_digest,
        safe_path,
    )
    from arkrogue.assets.conversion.store import atomic_json, inventory_record
    from arkrogue.core.errors import DomainError

    _recover_inventory_migration(directory)
    record = directory / "prepared.json"
    if not record.is_file():
        return None
    data = json.loads(record.read_bytes())
    if data.get("ready") is not True or any(
        data.get(key) != identity[key]
        for key in ("scope", "catalog_sha256", "source_manifest_sha256")
    ):
        return None
    saved = data.get("identity", {})
    if (
        not recipe_compatible(saved.get("conversion"), identity["conversion"])
        or {**saved, "conversion": identity["conversion"]} != identity
    ):
        return None
    inventory_path = directory / "prepared-resources.json"
    if Path(data["prepared_resources"]).resolve() != inventory_path.resolve():
        raise DomainError(
            "准备清单不属于当前资源范围", code="content.prepared_inventory_invalid"
        )
    if not inventory_path.is_file():
        return None
    raw = inventory_path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if data.get("prepared_resources_sha256", digest) != digest:
        raise DomainError(
            "已完成的资源清单发生变化", code="content.prepared_inventory_changed"
        )
    inventory = json.loads(raw)
    state = args.materials.resolve().parents[1]
    resource = Path(inventory["resource_root"]).resolve()
    if (
        inventory.get("schema") != PREPARED_RESOURCES_SCHEMA
        or Path(inventory["state_root"]).resolve() != state
        or not resource.is_relative_to(ResourceLayout(state).stores)
        or inventory.get("store_id") != data["store_id"]
        or any(
            inventory.get(key) != identity[key]
            for key in ("source_manifest_sha256", "catalog_sha256")
        )
        or selection_digest(set(inventory["selected_paths"]))
        != data["selected_paths_sha256"]
    ):
        raise DomainError(
            "资源清单与当前材料或准备范围不符",
            code="content.prepared_inventory_invalid",
        )
    stamp_path = resource.parent / "prepared.json"
    if not stamp_path.is_file():
        return None
    stamp = json.loads(stamp_path.read_bytes())
    saved_recipe = stamp["identity"].get("conversion")
    if (
        stamp.get("store_id") != data["store_id"]
        or not recipe_compatible(saved_recipe, identity["conversion"])
        or stamp["identity"].get("material_manifest_sha256")
        != identity["source_manifest_sha256"]
    ):
        return None
    progress("正在复用已准备资源")
    missing = []
    for row in inventory["files"]:
        args.checkpoint()
        try:
            verify_file(
                safe_path(resource.parent, row["path"]),
                row["bytes"],
                row["sha256"],
                verifier=args.verifier,
            )
        except FileNotFoundError:
            missing.append(row)
    timings = {"conversion": 0, "new_files": 0, "new_bytes": 0, "converted_files": 0}
    recipe_changed = saved_recipe != identity["conversion"]
    if missing or recipe_changed:
        selected_paths = (
            set(inventory["selected_paths"])
            if recipe_changed
            else {row["path"] for row in missing}
        )
        direct_sources = {
            row["path"]
            for row in stamp.get("files", [])
            if row.get("source_origin") == "official"
        }
        if selected_paths & direct_sources:
            return None
        progress(
            "正在迁移共享资源库存"
            if recipe_changed
            else "正在补齐已准备清单中的缺失文件"
        )
        begin = time.monotonic()
        converted = convert(
            args.materials,
            args.python_tools,
            args.codec_source,
            selected_paths=selected_paths,
            progress=progress,
            verifier=args.verifier,
            checkpoint=args.checkpoint,
        )
        timings.update(
            json.loads((converted / "prepared.json").read_bytes())["last_preparation"]
        )
        timings["conversion"] = time.monotonic() - begin
        if recipe_changed:
            inventory = inventory_record(
                converted,
                set(inventory["selected_paths"]),
                inventory,
                inventory["initial_snapshots"],
            )
            digest = _inventory_digest(inventory)
            data["store_id"] = inventory["store_id"]
        for row in missing:
            args.checkpoint()
            verify_file(
                safe_path(converted, row["path"]),
                row["bytes"],
                row["sha256"],
                verifier=args.verifier,
            )
    live_timings = {
        **timings,
        **args.verifier.metrics(),
        "preparation_reused": True,
    }
    if loading_seconds is not None:
        loading_seconds.update(live_timings)
    original = data.copy()
    data.update(
        identity=identity,
        prepared_resources_sha256=digest,
        reused=True,
        seconds=time.monotonic() - started,
        planning_seconds=0,
        conversion_seconds=timings["conversion"],
        loading_seconds=live_timings,
    )
    if recipe_changed:
        transaction = {
            "old_inventory_sha256": hashlib.sha256(raw).hexdigest(),
            "old_record_sha256": hashlib.sha256(record.read_bytes()).hexdigest(),
            "inventory": inventory,
            "record": data,
        }
        atomic_json(directory / "inventory-migration.json", transaction)
        _recover_inventory_migration(directory)
    elif missing or any(
        data.get(key) != original.get(key)
        for key in (
            "identity",
            "prepared_resources_sha256",
        )
    ):
        atomic_json(record, data)
    return record


def prepare_public(
    progress,
    *,
    state=STATE,
    client=None,
    verifier,
    checkpoint=None,
    version=None,
    manager,
    loading_seconds=None,
    topic_id=None,
):
    from arkrogue.assets.planning.planner import planning_environment, sha256
    from arkrogue.assets.planning.references import (
        open_reference_index,
        shared_reference_identity,
    )
    from arkrogue.assets.conversion.selection import (
        bind_converted_sources,
        prepare_selection,
        recover_material_additions,
    )
    from arkrogue.assets.conversion.store import atomic_json, inventory_record

    started = time.monotonic()
    args = manager._request(
        None, version=version, client=client, progress=progress, topic_id=topic_id
    )
    directory = (
        manager.layout.services(material_directory(state=state, version=version))
        / args.topic_id
    )
    directory.mkdir(parents=True, exist_ok=True)
    args.verifier = verifier
    args.checkpoint = checkpoint or (lambda: None)
    recover_material_additions(args.materials)
    identity = _service_identity(args)
    reused = _reuse_services(
        directory, args, identity, progress, started, loading_seconds
    )
    if reused is not None:
        return reused
    request = ResourceRequest("public", identity["catalog_sha256"])
    snapshot = {"catalog_sha256": request.catalog_sha256}
    timings = {}
    progress("正在规划公共环境资源")
    with ExitStack() as stack:
        references = stack.enter_context(
            open_reference_index(
                manager.layout.references,
                shared_reference_identity(
                    (args.materials / "manifest.json").read_bytes(),
                    materials_dir=args.materials,
                ),
            )
        )
        make_planner = stack.enter_context(
            planning_environment(
                args.resources,
                args.materials,
                args.metadata,
                args.python_tools,
                args.codec_source,
                client,
                {},
                references,
                verifier,
            )
        )
        plan = make_planner(snapshot, {}).public_resources(defer_official=True)
        result, paths, digest, converted = prepare_selection(
            plan,
            args,
            snapshot_sha256=request.catalog_sha256,
            staging=manager.layout.staging,
            timings=timings,
        )
        receipt = json.loads((converted / "prepared.json").read_bytes())
        result = bind_plan(bind_converted_sources(result, receipt), request)
        timings.update(receipt["last_preparation"])
    inventory = directory / "prepared-resources.json"
    inventory_data = inventory_record(converted, paths, result, [])
    args.checkpoint()
    record = directory / "prepared.json"
    record_data = {
        "identity": identity,
        "reused": False,
        "prepared_resources_sha256": _inventory_digest(inventory_data),
        "scope": "public",
        "ready": True,
        "source_manifest_sha256": result["source_manifest_sha256"],
        "catalog_sha256": result["catalog_sha256"],
        "selected_paths_sha256": digest,
        "store_id": inventory_data["store_id"],
        "prepared_resources": str(inventory),
        "seconds": time.monotonic() - started,
        "planning_seconds": time.monotonic() - started - timings["conversion"],
        "conversion_seconds": timings["conversion"],
        "loading_seconds": {**timings, **verifier.metrics()},
    }
    if inventory.is_file() and record.is_file():
        atomic_json(
            directory / "inventory-migration.json",
            {
                "old_inventory_sha256": sha256(inventory),
                "old_record_sha256": sha256(record),
                "inventory": inventory_data,
                "record": record_data,
            },
        )
        _recover_inventory_migration(directory)
    else:
        atomic_json(inventory, inventory_data)
        atomic_json(record, record_data)
    return record
