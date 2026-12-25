"""Create a fresh isolated replay state from a published local installation.

Run once per extra slot, then set ARKROGUE_STATE_ROOT in that worker's
environment before starting Python. No Player is started by this command.
"""

import argparse
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile

from arkrogue.assets.deploy.unity_runtime import resolve_unity_runtime, runtime_profile
from arkrogue.core.layout import ResourceLayout, directory_name, os_path, safe_path
from arkrogue.materials.context import load_context
from arkrogue.materials.inventory import (
    link_or_copy_verified,
    merged_manifest,
    remove_managed_tree,
)


def _json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


def _private(source, destination):
    """Copy a published catalog file, never its live cache or SQLite sidecars."""
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"Expected a regular source file: {source}")
    before = source.stat()
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(os_path(source), os_path(destination))
    after = source.stat()
    if (before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        raise ValueError(f"Source changed during worker preparation: {source}")


def _catalog(source, destination):
    # The installed resources database is a published, read-only index. Its
    # consumers use mode=ro. Other SQLite databases are rebuilt in each worker.
    def check_published():
        if any(source.glob("resources.sqlite-*")):
            raise ValueError(f"Unpublished SQLite sidecar in {source}")

    check_published()
    for name in ("common-catalog.json", "topics/rogue_6.json", "resources.sqlite"):
        _private(source / name, destination / name)
    check_published()
    db = sqlite3.connect(
        (destination / "resources.sqlite").as_uri() + "?mode=ro", uri=True
    )
    try:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("Invalid worker resource index")
    finally:
        db.close()


def _materials(source, destination, state):
    manifest = merged_manifest(source)
    for name in ("manifest.json", "resource-inventory.json"):
        path = source / name
        if path.exists():
            _private(path, destination / name)
    if merged_manifest(destination) != manifest:
        raise ValueError("Material inventory changed during worker preparation")
    for row in manifest["files"]:
        relative = row["path"]
        # Only fixed client files can be linked. Never share a database,
        # even if a future material manifest happens to include one.
        src = safe_path(source / "client", relative)
        dst = safe_path(destination / "client", relative)
        if src.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
            from arkrogue.materials.inventory import verify_file

            _private(src, dst)
            verify_file(dst, row["size"], row["sha256"])
            continue
        link_or_copy_verified(
            src,
            dst,
            row["size"],
            row["sha256"],
            state=state,
        )


def _unity(source, destination):
    components = resolve_unity_runtime(source, allow_download=False)
    target = destination / components.relative_to(source)
    for name, digest in runtime_profile()["unity_runtime_archive"]["files"].items():
        path = components / name
        link_or_copy_verified(
            path, target / name, path.stat().st_size, digest, state=source
        )
    _private(components.parent / "verified.json", target.parent / "verified.json")
    resolve_unity_runtime(destination, allow_download=False)


def _populate(source, destination):
    path = source / "game-versions.json"
    original = path.read_bytes()
    registry = json.loads(original)
    active = directory_name(registry["active"])
    version = registry["installed"][active]
    if version["directory"] != active:
        raise ValueError("Ambiguous active material directory")
    registry["installed"] = {active: version}
    _json(destination / path.name, registry)
    sources = source / "sources.json"
    if sources.exists():
        mapping = json.loads(sources.read_bytes())
        if active in mapping:
            _json(destination / sources.name, {active: mapping[active]})
    base, worker = ResourceLayout(source), ResourceLayout(destination)
    _materials(base.materials(active), worker.materials(active), source)
    _catalog(base.catalog(active), worker.catalog(active))
    _unity(source, destination)
    context = load_context(destination, active)
    for key in (
        "material_version",
        "catalog_sha256",
        "manifest_sha256",
        "binary_sha256",
        "metadata_sha256",
    ):
        if getattr(context, key) != version[key]:
            raise ValueError(f"Worker material identity mismatch: {key}")
    if path.read_bytes() != original:
        raise ValueError("Active installation changed during worker preparation")
    return active


def warm_public(state):
    """Build the public preparation in the final state, after directory publication."""
    from arkrogue import ArkRogue
    from arkrogue.core.state_access import state_lease

    with ArkRogue(state) as app, state_lease(app.state):
        version = app._version()
        resources = app._resources(
            resolve_unity_runtime(app.state, allow_download=False)
        )
        try:
            request = resources.scope_request(version, "public", topic_id="rogue_6")
            return resources.prepare(
                version, request, progress=app.progress, topic_id="rogue_6"
            )
        finally:
            resources.close()


def prepare_worker(source, slot):
    """Publish a new directory atomically. Slot 1 always belongs to the source."""
    if type(slot) is not int or slot < 2:
        raise ValueError("Slot must be an integer >= 2")
    source = Path(source).resolve(strict=True)
    if not (source / "game-versions.json").is_file():
        raise ValueError("Expected an initialized state with an active game version")
    workers = source / "workers"
    if workers.is_symlink() or workers.is_junction():
        raise ValueError("Workers directory must be local to its source")
    workers.mkdir(exist_ok=True)
    if workers.resolve() != workers:
        raise ValueError("Unexpected workers directory")
    destination = workers / f"slot-{slot}"
    if destination.exists() or destination.is_symlink() or destination.is_junction():
        raise FileExistsError(
            f"Refusing to overwrite an existing worker: {destination}"
        )
    staged = Path(tempfile.mkdtemp(prefix=f".preparing-{slot}-", dir=workers))
    try:
        active = _populate(source, staged)
        shared = private = links = copies = 0
        for file in os_path(staged).rglob("*"):
            if file.is_file():
                info = file.stat()
                if info.st_nlink > 1:
                    shared += info.st_size
                    links += 1
                else:
                    private += info.st_size
                    copies += 1
        staged.rename(destination)
    except BaseException:
        if staged.resolve().parent == workers:
            remove_managed_tree(staged)
        raise
    return dict(
        state=str(destination),
        version=active,
        linked_files=links,
        linked_bytes=shared,
        private_files=copies,
        private_bytes=private,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", type=Path, default=Path(__file__).resolve().parents[1] / ".local"
    )
    parser.add_argument("--slot", type=int, default=2)
    parser.add_argument(
        "--warm-public",
        action="store_true",
        help="Also build this worker's private public resource cache",
    )
    args = parser.parse_args()
    result = prepare_worker(args.source, args.slot)
    if args.warm_public:
        result["public_preparation"] = str(warm_public(result["state"]))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
