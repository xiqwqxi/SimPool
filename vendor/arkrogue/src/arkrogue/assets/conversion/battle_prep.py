"""Fix and prepare selected local official resources for frozen battles.

Missing files are copied from the fixed manifest's original local installation.
Additional files are recorded separately from the immutable version manifest.
The same snapshot remains valid after importing matching packages.
"""

from __future__ import annotations

from arkrogue.core.state_access import state_lease
from arkrogue.assets.conversion.store import atomic_json, inventory_record
from arkrogue.core.layout import ResourceLayout
from arkrogue.core.battle_wire import check_input_file_size
from arkrogue.core.contracts import validate

import datetime
import json
import time
from pathlib import Path

from arkrogue.assets.planning.planner import plan_snapshot, sha256
from arkrogue.materials.verification import FileVerifier


from arkrogue.core.errors import DomainError, RemoteError

from arkrogue.assets.conversion.selection import (
    prepare_selection,
    recover_material_additions,
    select_fixed_paths,
    fixed_plan,
)


class PreparationError(DomainError):
    def __init__(self, phase, reason):
        super().__init__(
            str(reason),
            code=getattr(reason, "code", "content.preparation_failed"),
            path=getattr(reason, "path", None),
            phase=phase,
        )


def in_phase(name, action):
    try:
        return action()
    except (OSError, ValueError, KeyError) as error:
        if isinstance(error, RemoteError):
            raise
        raise PreparationError(name, error) from error


def merge_plans(plans: list[dict]) -> dict:
    """Prepare a resource union without combining any battle's gameplay input."""
    first = plans[0]
    if len(plans) == 1:
        return first
    packages = {}
    issues = {}
    roots = {}
    for plan in plans:
        for key in ("material_version", "source_manifest_sha256", "catalog_sha256"):
            if plan[key] != first[key]:
                raise ValueError(f"多场准备的身份不一致：{key}")
        for row in plan["packages"]:
            old = packages.get(row["name"])
            if old is not None and (old["status"], old["source"]) != (
                row["status"],
                row["source"],
            ):
                raise ValueError(f"同名资源包的来源不一致：{row['name']}")
            packages[row["name"]] = row
        for row in plan["issues"]:
            issues[json.dumps(row, sort_keys=True)] = row
        for row in plan["roots"]:
            roots[json.dumps(row, sort_keys=True)] = row
    return {
        "schema": "arkrogue-resource-set-plan-v1",
        "ready": not issues
        and all(row["status"] == "verified_fixed_source" for row in packages.values()),
        "material_version": first["material_version"],
        "source_manifest_sha256": first["source_manifest_sha256"],
        "catalog_sha256": first["catalog_sha256"],
        "packages": [packages[name] for name in sorted(packages)],
        "issues": list(issues.values()),
        "roots": list(roots.values()),
        "snapshot_sha256s": [plan["snapshot_sha256"] for plan in plans],
        "summary": {
            "snapshots": len(plans),
            "packages": len(packages),
            "roots": len(roots),
            "issues": len(issues),
        },
    }


def _assemble(args, *, timings=None):
    with (
        state_lease(args.materials.resolve().parents[1]),
        FileVerifier(
            args.materials.resolve().parents[1],
            force=getattr(args, "verify_all", False),
        ) as verifier,
    ):
        args.verifier = verifier
        result = _prepare(args, timings=timings)
        result.setdefault("loading_seconds", {}).update(verifier.metrics())
        atomic_json(Path(result["prepared_record"]), result)
        return result


def _prepare(args, *, timings=None) -> dict:
    recover_material_additions(args.materials)
    if timings is None:
        timings = {}

    def measure(name, phase, action):
        started = time.monotonic()
        result = in_phase(phase, action)
        timings[name] = timings.get(name, 0) + time.monotonic() - started
        return result

    snapshots = list(
        dict.fromkeys(
            path.resolve(strict=True)
            for path in [args.snapshot, *getattr(args, "also", [])]
        )
    )
    for path in snapshots:
        check_input_file_size(path.stat().st_size)
    identities = [sha256(path) for path in snapshots]
    snapshot_sha256 = identities[0]
    output = args.cache_root / args.materials.name / snapshot_sha256
    output.mkdir(parents=True, exist_ok=True)

    from arkrogue.assets.planning.resolution import resolve
    from arkrogue.assets.planning.session import BattlePlanningSession

    planning = None
    supplied = getattr(args, "resolved_battles", {})

    def selected_plan(snapshot):
        nonlocal planning
        frozen = json.loads(snapshot.read_bytes())
        validate(
            "player/battle-input.schema.json",
            frozen,
            code="configuration.frozen_input_invalid",
        )
        prepared = supplied.get(sha256(snapshot))
        if prepared is None:
            if planning is None:
                planning = BattlePlanningSession(args, planner=plan_snapshot)
            result = resolve(frozen, planning)
            if result.battle is None:
                from arkrogue.core.errors import RemoteError

                raise RemoteError(result.diagnostics[0].to_dict())
            prepared = result.battle
        value = prepared.to_dict()
        if value["battle_input"] != frozen:
            raise ValueError("资源装配产物与本场输入不一致")
        return value["resource_plan"]

    plans = [
        measure(
            "planning",
            "plan_selected_resources",
            lambda snapshot=snapshot: selected_plan(snapshot),
        )
        for snapshot in snapshots
    ]
    plan = in_phase("merge_selected_resources", lambda: merge_plans(plans))

    def save_plans():
        for identity, own_plan in zip(identities, plans):
            own_path = args.cache_root / args.materials.name / identity / "plan.json"
            atomic_json(own_path, own_plan)
            if own_plan.get("requirements_sha256") and own_plan.get("complete"):
                stored = ResourceLayout(args.materials.resolve().parents[1]).plan(
                    args.materials.name, own_plan["requirements_sha256"]
                )
                atomic_json(stored, own_plan)

    save_plans()
    result = {
        "schema": "arkrogue-prepared-battle-v1",
        "material_version": plan["material_version"],
        "snapshot_sha256": snapshot_sha256,
        "snapshot": str(snapshots[0]),
        "source_manifest_sha256": plan["source_manifest_sha256"],
        "catalog_sha256": plan["catalog_sha256"],
        "config_sha256": plans[0]["config_sha256"],
        "plan": str((output / "plan.json").resolve()),
        "ready": False,
        "created_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "prepared_record": str((output / "prepared.json").resolve()),
    }
    conversion_metrics = {}
    assembled_plan, selected_paths, selection_digest, prepared = measure(
        "conversion",
        "prepare_shared_resources",
        lambda: prepare_selection(
            plan,
            args,
            snapshot_sha256=snapshot_sha256,
            staging=ResourceLayout(args.materials.resolve().parents[1]).staging,
            preparation_metrics=conversion_metrics,
            conversion_session=getattr(args, "conversion_session", None),
        ),
    )
    if assembled_plan is not plan:
        plans[:] = (
            [assembled_plan]
            if len(plans) == 1
            else [fixed_plan(own, args.materials) for own in plans]
        )
        save_plans()
    if prepared is None:
        result.update(status="materials_ready_not_converted", loading_seconds=timings)
        return result
    converted_record = json.loads((prepared / "prepared.json").read_bytes())
    for key, value in (
        conversion_metrics or converted_record["last_preparation"]
    ).items():
        timings[key] = timings.get(key, 0) + value
    battles = []
    for snapshot, identity, own_plan in zip(snapshots, identities, plans):
        own_paths, own_digest = (
            (selected_paths, selection_digest)
            if len(plans) == 1
            else select_fixed_paths(args.materials, own_plan)
        )
        own_output = args.cache_root / args.materials.name / identity
        inventory_path = own_output / "prepared-resources.json"
        inventory = inventory_record(prepared, own_paths, own_plan, [identity])
        if (
            not inventory_path.is_file()
            or json.loads(inventory_path.read_bytes()) != inventory
        ):
            atomic_json(inventory_path, inventory)
        descriptor = {
            "schema": "arkrogue-prepared-battle-v1",
            "material_version": plan["material_version"],
            "snapshot": str(snapshot),
            "snapshot_sha256": identity,
            "source_manifest_sha256": own_plan["source_manifest_sha256"],
            "catalog_sha256": own_plan["catalog_sha256"],
            "config_sha256": own_plan["config_sha256"],
            "ready": True,
            "status": "ready",
            "selected_paths": sorted(own_paths),
            "selected_paths_sha256": own_digest,
            "store_id": converted_record["store_id"],
            "prepared_resources": str(inventory_path.resolve()),
            "plan": str((own_output / "plan.json").resolve()),
        }
        if not battles:
            result.update(descriptor)
        elif own_output != output:
            atomic_json(own_output / "prepared.json", descriptor)
        battles.append(str((own_output / "prepared.json").resolve()))
    result["battles"] = battles
    result["loading_seconds"] = timings
    return result
