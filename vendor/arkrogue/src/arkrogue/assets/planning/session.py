"""Plan the resources of an already frozen battle, reusing valid selections."""

import json
from pathlib import Path
from arkrogue.core.layout import ResourceLayout
from arkrogue.core.layout import os_path
from arkrogue.assets.planning.mode_spec import SELECTION_VERSION, battle_resource_mode
from arkrogue.assets.planning.requirements import requirements_identity
from arkrogue.assets.planning.request import (
    PLAN_SCHEMA,
    ResourceRequest,
    bind_plan,
    complete_plan,
    seal_plan,
    battle_identity,
)
from arkrogue.assets.conversion.store import atomic_json
from arkrogue.assets.planning.planner import (
    load_planning_catalog,
    planning_catalog_stamp,
    plan_snapshot,
    sha256,
)


class BattlePlanningSession:
    def __init__(self, args, *, planner=plan_snapshot, prepare_selected=None):
        self.args = args
        self.plan_snapshot = planner
        self.prepare_selected = prepare_selected
        raw_cache = getattr(args, "planning_cache", None)
        cache = raw_cache if isinstance(raw_cache, dict) else {}
        self.catalog, self.catalog_hash = load_planning_catalog(
            Path(args.catalog), cache
        )
        self.catalog_stamp = cache["_catalog_entry"][0]
        self.manifest_hash = sha256(args.materials / "manifest.json")

    def __call__(self, frozen):
        args = self.args
        if planning_catalog_stamp(Path(args.catalog)) != self.catalog_stamp:
            raise ValueError("单场规划前内容目录已变化，请重新生成战斗配置")
        catalog, catalog_hash, manifest_hash = (
            self.catalog,
            self.catalog_hash,
            self.manifest_hash,
        )
        from arkrogue.materials.inventory import verify_file

        identity = battle_identity(frozen)
        if (
            frozen["catalog_sha256"] != catalog_hash
            or frozen["source_manifest_sha256"] != manifest_hash
        ):
            raise ValueError("冻结配置与当前目录或材料身份不符")
        requirement = requirements_identity(frozen, catalog)
        stored = ResourceLayout(args.materials.resolve().parents[1]).plan(
            args.materials.name, requirement
        )
        if stored.exists():
            cached = json.loads(stored.read_bytes())
            if (
                cached.get("schema") == PLAN_SCHEMA
                and cached.get("selection_version") == SELECTION_VERSION
                and cached.get("requirements_sha256") == requirement
                and cached.get("catalog_sha256") == catalog_hash
                and cached.get("source_manifest_sha256") == manifest_hash
                and complete_plan(cached)
            ):
                fixed = []
                valid = True
                official_root = os_path(args.client).resolve() if args.client else None
                if official_root is not None and not official_root.is_dir():
                    official_root = None
                for row in cached["packages"]:
                    source = row["source"]
                    path = Path(source["path"])
                    if source["fixed"]:
                        fixed.append((path, source["bytes"], source["sha256"]))
                    elif official_root is not None:
                        if not os_path(path).resolve().is_relative_to(official_root):
                            valid = False
                            break
                        try:
                            info = os_path(path).stat()
                        except FileNotFoundError:
                            # Assembly can serve an already-published output offline.
                            continue
                        if (info.st_size, info.st_mtime_ns) != (
                            source["bytes"],
                            source["source_mtime_ns"],
                        ):
                            valid = False
                            break
                if valid:
                    batch = getattr(args.verifier, "verify_many", None)
                    if batch is not None:
                        valid = all(batch(fixed).values())
                    else:
                        for path, size, digest in fixed:
                            verify_file(path, size, digest, verifier=args.verifier)
                if valid:
                    cached.update(
                        snapshot_sha256=identity, config_sha256=frozen["config_sha256"]
                    )
                    return bind_plan(
                        cached,
                        ResourceRequest(
                            "battle",
                            catalog_hash,
                            battle_resource_mode(frozen),
                            battle_sha256=identity,
                        ),
                    )
        plan = self.plan_snapshot(
            frozen,
            args.catalog,
            args.resources,
            args.materials,
            args.metadata,
            args.python_tools,
            args.codec_source,
            official_client=args.client,
            reuse=getattr(args, "planning_cache", None),
            verifier=args.verifier,
            catalog=catalog,
            catalog_hash=catalog_hash,
            progress=getattr(args, "progress", None),
            topic_resources=getattr(args, "topic_resources", None),
            **(
                {"prepare_selected": self.prepare_selected}
                if self.prepare_selected is not None
                else {}
            ),
        )
        plan = bind_plan(
            plan,
            ResourceRequest(
                "battle",
                catalog_hash,
                battle_resource_mode(frozen),
                battle_sha256=identity,
            ),
        )
        plan.update(
            selection_version=SELECTION_VERSION, requirements_sha256=requirement
        )
        seal_plan(plan)
        if plan["complete"]:
            atomic_json(stored, plan)
        return plan
