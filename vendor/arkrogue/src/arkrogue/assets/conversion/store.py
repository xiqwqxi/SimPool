"""Publish one reusable converted inventory and recover interrupted additions."""

from arkrogue.core.files import (
    atomic_json as atomic_json,
    atomic_output as atomic_output,
    check_space as check_space,
)
from arkrogue.core.layout import ResourceLayout, os_path
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import uuid

from arkrogue.core.client_version import manifest_client_version, material_version_key
from arkrogue.core.wire_ids import PREPARED_RESOURCES_SCHEMA, RUNTIME_PROFILE
from arkrogue.core.state_access import state_lease
from arkrogue.materials.inventory import (
    link_readonly,
    remove_managed_tree,
    unlink_managed_file,
    verify_file,
)


CONVERSION_VERSION = "standard-unity-v5"
CODEC_VERSION = "lz4ak-v1"
MUTABLE_MANIFEST = "Arknights_Data/PersistentData/Bundles/hot_update_list.json"


def _copy_with_digest(
    source: Path, target: Path, *, expected_md5=None
) -> tuple[str, int]:
    digest = hashlib.sha256()
    md5 = hashlib.md5(usedforsecurity=False) if expected_md5 is not None else None
    size = 0
    with os_path(source).open("rb") as incoming, os_path(target).open("wb") as outgoing:
        for block in iter(lambda: incoming.read(4 * 1024 * 1024), b""):
            digest.update(block)
            if md5 is not None:
                md5.update(block)
            outgoing.write(block)
            size += len(block)
    if md5 is not None and md5.hexdigest() != expected_md5.lower():
        raise ValueError(f"官方源 MD5 不符：{source}")
    return digest.hexdigest(), size


def close_conversion_session(conversion_session) -> None:
    if conversion_session is not None:
        conversion_session.clear()


def store_identity(material, conversion):
    return hashlib.sha256((material + conversion).encode()).hexdigest()


def pending_store_paths(
    materials, python_tools, codec_source, selected_paths, converter=None
) -> set[str]:
    """Return paths in selected_paths not yet materialized in the shared store."""
    if converter is None:
        from arkrogue.assets.conversion import player_builder as converter
    state = Path(materials).resolve().parents[1]
    manifest, _ = converter.load_manifest(Path(materials))
    material = material_version_key(manifest_client_version(manifest))
    recipe = conversion_recipe(python_tools, codec_source, converter)
    conversion = hashlib.sha256(json.dumps(recipe, sort_keys=True).encode()).hexdigest()
    root = ResourceLayout(state).store(store_identity(material, conversion)[:16])
    stamp = root / "prepared.json"
    previous = json.loads(stamp.read_bytes()) if stamp.exists() else None
    records = {r["path"]: r for r in previous["files"]} if previous else {}
    content_filter = getattr(converter, "content_file", None)
    pending = set()
    for relative in selected_paths:
        if relative == MUTABLE_MANIFEST:
            continue
        if content_filter is not None and not content_filter(relative):
            continue
        cached = records.get(relative)
        if cached and converter.safe_path(root, relative).is_file():
            continue
        pending.add(relative)
    return pending


def conversion_recipe(python_tools, codec_source, converter=None):
    if converter is None:
        from arkrogue.assets.conversion import player_builder as converter
    reader = converter.reader_identity(python_tools, codec_source)
    recipe = {
        "version": CONVERSION_VERSION,
        "unity": converter.UNITY_VERSION,
        "unitypy": reader["unitypy_version"],
        "types": reader["type_database_sha256"],
        "codec": CODEC_VERSION,
    }
    if version := reader.get("fast_transcode_version"):
        recipe.update(
            fast_transcode_version=version, native_sha256=reader["native_sha256"]
        )
    return recipe


def recipe_compatible(saved, current):
    if saved == current:
        return True
    if not isinstance(saved, dict) or current.get("codec") != "lz4ak-v1":
        return False
    codec = saved.get("codec")
    return (
        isinstance(codec, str)
        and re.fullmatch(r"[0-9a-fA-F]{64}", codec) is not None
        and {**saved, "codec": current["codec"]} == current
    )


def storage_kind(relative):
    return (
        "resource"
        if relative.startswith(
            ("Arknights_Data/StreamingAssets/", "Arknights_Data/PersistentData/")
        )
        else "runtime"
    )


def recover_store(root, converter, materials):
    journal = root / "transaction.json"
    if not journal.exists():
        return
    transaction = json.loads(journal.read_bytes())
    stamp = root / "prepared.json"
    if stamp.is_file():
        published = json.loads(stamp.read_bytes())
        committed = {r["path"]: r["output_sha256"] for r in published["files"]}
    else:
        committed = {}
    for row in transaction["files"]:
        target = converter.safe_path(root, row["path"])
        io_target = os_path(target)
        if io_target.exists() and row["path"] not in committed:
            verify_file(target, row["output_bytes"], row["output_sha256"])
            unlink_managed_file(io_target)
    stage = converter.safe_path(root, transaction["staging"])
    io_stage = os_path(stage)
    if io_stage.is_dir():
        remove_managed_tree(io_stage)
    if stamp.is_file():
        converter.prepare_offline_hot_update_list(
            materials, root, [*published["files"], {"path": MUTABLE_MANIFEST}]
        )
    journal.unlink()


def _source_name(relative):
    for prefix in (
        "Arknights_Data/StreamingAssets/AB/Windows/",
        "Arknights_Data/PersistentData/Bundles/",
    ):
        if relative.startswith(prefix) and relative.endswith(".ab"):
            return relative.removeprefix(prefix)
    return relative


def _has_camera(row):
    return any(
        change.get("type") == "Camera" for change in row.get("object_conversions", ())
    )


def reusable_outputs(
    layout, root, recipe, pending, inputs, converter, *, camera_input=None
):
    from arkrogue.materials.inventory import merged_manifest

    pending_paths = {}
    for row in pending:
        if row["sha256"] is None:
            continue
        name = _source_name(row["path"]), row["sha256"]
        pending_paths.setdefault(name, []).append(row["path"])
    candidates = {}
    if not pending_paths:
        return candidates
    old_materials = {}
    legacy_schema = getattr(converter, "CAMERA_SCHEMA_BUNDLE", None)

    def previous_material(identity):
        digest = identity.get("material_manifest_sha256")
        if not digest:
            return None
        if digest not in old_materials:
            old_materials[digest] = None
            for path in layout.materials_root.glob("*/manifest.json"):
                if not path.resolve().is_relative_to(layout.materials_root.resolve()):
                    continue
                try:
                    raw = path.read_bytes()
                    if hashlib.sha256(raw).hexdigest() == digest:
                        old_materials[digest] = (
                            path.parent,
                            {
                                row["path"]: row
                                for row in merged_manifest(path.parent, raw)["files"]
                            },
                        )
                        break
                except (FileNotFoundError, KeyError, ValueError):
                    continue
        return old_materials[digest]

    for stamp in sorted(
        (
            *layout.stores.glob("*/prepared.json"),
            *layout.stores.glob("*/*/prepared.json"),
        )
    ):
        if not stamp.resolve().is_relative_to(layout.stores):
            continue
        try:
            data = json.loads(stamp.read_bytes())
        except (FileNotFoundError, ValueError):
            continue
        identity = data.get("identity") or {}
        same_recipe = recipe_compatible(identity.get("conversion"), recipe)
        for row in data["files"]:
            old_path = row["path"]
            paths = pending_paths.get((_source_name(old_path), row["source_sha256"]))
            if not paths:
                continue
            saved_inputs = row.get("conversion_inputs")
            if saved_inputs is None:
                if row.get("kind") == "unchanged":
                    saved_inputs = {}
                elif hasattr(converter, "conversion_inputs"):
                    previous = previous_material(identity)
                    if previous is not None:
                        try:
                            saved_inputs = converter.conversion_inputs(
                                old_path, previous[1]
                            )
                        except KeyError:
                            continue
            if saved_inputs is None:
                continue
            old_camera = {
                path: digest
                for path, digest in saved_inputs.items()
                if legacy_schema is not None
                and legacy_schema.fullmatch(_source_name(path))
            }
            auxiliaries = {
                path: digest
                for path, digest in saved_inputs.items()
                if path not in old_camera and path != "camera_schema"
            }
            has_camera = _has_camera(row)
            if (
                old_camera
                and "object_conversions" not in row
                and row.get("kind") != "unchanged"
            ):
                continue
            for relative in paths:
                if relative in candidates or (
                    stamp.parent == root and old_path == relative
                ):
                    continue
                unchanged = (
                    row.get("kind") == "unchanged"
                    and row["source_sha256"] == row["output_sha256"]
                    and not inputs[relative]
                    and not converter.serialized_core(relative)
                )
                if not (same_recipe or unchanged) or auxiliaries != inputs[relative]:
                    continue
                if has_camera:
                    if camera_input is None:
                        continue
                    camera_digest = camera_input(
                        saved_inputs, old_camera, identity, previous_material
                    )
                    if camera_digest is None:
                        continue
                    row = {
                        **row,
                        "conversion_inputs": {
                            **auxiliaries,
                            "camera_schema": camera_digest,
                        },
                    }
                else:
                    row = {**row, "conversion_inputs": auxiliaries}
                candidates[relative] = stamp.parent, row
    return candidates


def prepare_shared(
    materials,
    python_tools,
    codec_source,
    selected_paths,
    progress,
    converter,
    *,
    verifier=None,
    reclaim=None,
    checkpoint=None,
    conversion_session=None,
    preparation_metrics=None,
    source_map=None,
):
    from contextlib import nullcontext
    from arkrogue.materials.verification import FileVerifier

    state = materials.resolve().parents[1]
    with (
        state_lease(state),
        (
            nullcontext(verifier) if verifier is not None else FileVerifier(state)
        ) as checks,
    ):
        return _prepare(
            materials,
            python_tools,
            codec_source,
            selected_paths,
            progress,
            converter,
            state,
            checks,
            reclaim,
            checkpoint or (lambda: None),
            conversion_session,
            preparation_metrics,
            source_map or {},
        )


def _prepare(
    materials,
    python_tools,
    codec_source,
    selected_paths,
    progress,
    converter,
    state,
    verifier,
    reclaim,
    checkpoint,
    conversion_session,
    preparation_metrics,
    source_map,
):
    manifest, raw = converter.load_manifest(materials)
    files = {row["path"]: row for row in manifest["files"]}
    official = {
        path: source for path, source in source_map.items() if path not in files
    }
    for path, source in source_map.items():
        if source.expected_sha256 is None and not re.fullmatch(
            r"[0-9a-fA-F]{32}", source.expected_md5 or ""
        ):
            raise ValueError("延迟校验的官源缺少有效 MD5：" + path)
        if path in files and source.expected_sha256 is None:
            verify_file(
                materials / "client" / path,
                source.expected_size,
                source.expected_md5.lower(),
                algorithm="md5",
                verifier=verifier,
            )
            continue
        if path in files and (files[path]["size"], files[path]["sha256"]) != (
            source.expected_size,
            source.expected_sha256,
        ):
            raise ValueError("已固定资源与计划来源不符：" + path)
    sources = [
        *manifest["files"],
        *(
            {
                "path": path,
                "size": source.expected_size,
                "sha256": source.expected_sha256,
            }
            for path, source in official.items()
        ),
    ]
    selected = converter.select_content_rows(
        {**manifest, "files": sources}, selected_paths
    )
    material = material_version_key(manifest_client_version(manifest))
    reader_identity = converter.reader_identity(python_tools, codec_source)
    recipe = conversion_recipe(python_tools, codec_source, converter)
    conversion = hashlib.sha256(json.dumps(recipe, sort_keys=True).encode()).hexdigest()
    store_id = store_identity(material, conversion)
    root = ResourceLayout(state).store(store_id[:16])
    identity = {
        "material_manifest_sha256": converter.digest(raw),
        "target_unity_version": converter.UNITY_VERSION,
        "preparer_sha256": converter.file_digest(Path(converter.__file__)),
        "reader": reader_identity,
        "conversion": recipe,
    }
    recover_store(root, converter, materials)
    stamp = root / "prepared.json"
    previous = json.loads(stamp.read_bytes()) if stamp.exists() else None
    if previous and previous["store_id"] != store_id:
        raise ValueError("共享资源库存身份不符")
    records = {r["path"]: r for r in previous["files"]} if previous else {}
    manifest_row = next(r for r in manifest["files"] if r["path"] == MUTABLE_MANIFEST)
    verify_file(
        converter.safe_path(materials / "client", MUTABLE_MANIFEST),
        manifest_row["size"],
        manifest_row["sha256"],
        verifier=verifier,
    )
    pending = []
    for row in selected:
        checkpoint()
        relative = row["path"]
        if relative == MUTABLE_MANIFEST:
            continue
        if relative not in official and not relative.endswith(".ab"):
            verify_file(
                converter.safe_path(materials / "client", relative),
                row["size"],
                row["sha256"],
                verifier=verifier,
            )
        cached = records.get(relative)
        if cached:
            if row["sha256"] is None:
                verify_file(
                    official[relative].path,
                    row["size"],
                    cached["source_sha256"],
                    verifier=verifier,
                )
                row["sha256"] = cached["source_sha256"]
            if relative not in official and relative.endswith(".ab"):
                verify_file(
                    converter.safe_path(materials / "client", relative),
                    row["size"],
                    row["sha256"],
                    verifier=verifier,
                )
            if cached["source_sha256"] != row["sha256"]:
                raise ValueError("共享库存中的同名资源来源改变：" + relative)
            target = converter.safe_path(root, relative)
            if os_path(target).is_file():
                verify_file(
                    target,
                    cached["output_bytes"],
                    cached["output_sha256"],
                    verifier=verifier,
                )
            else:
                pending.append(row)
        else:
            pending.append(row)
    if not pending and previous:
        mutable = converter.safe_path(root, MUTABLE_MANIFEST)
        io_mutable = os_path(mutable)
        stamp_changed = False
        if io_mutable.is_file():
            row = previous["mutable_files"][0]
            verify_file(mutable, row["bytes"], row["sha256"], verifier=verifier)
        else:
            converter.prepare_offline_hot_update_list(
                materials, root, [*previous["files"], {"path": MUTABLE_MANIFEST}]
            )
            mutable_files = [
                {
                    "path": MUTABLE_MANIFEST,
                    "storage": "resource",
                    "bytes": io_mutable.stat().st_size,
                    "sha256": converter.file_digest(mutable),
                }
            ]
            stamp_changed = mutable_files != previous["mutable_files"]
            previous["mutable_files"] = mutable_files
        last_preparation = {
            "new_files": 0,
            "converted_files": 0,
            "new_bytes": 0,
        }
        if preparation_metrics is not None:
            preparation_metrics.update(last_preparation)
        if stamp_changed or (
            preparation_metrics is None
            and previous["last_preparation"] != last_preparation
        ):
            previous["last_preparation"] = last_preparation
            atomic_json(stamp, previous)
        return root
    for abandoned in (*root.glob(".p-*"), *root.glob(".pending-*")):
        io_abandoned = os_path(abandoned)
        if (
            io_abandoned.is_dir()
            and not io_abandoned.is_symlink()
            and not io_abandoned.is_junction()
        ):
            remove_managed_tree(io_abandoned)
    input_resolver = getattr(converter, "conversion_inputs", None)
    inputs = {
        row["path"]: input_resolver(row["path"], files) if input_resolver else {}
        for row in pending
    }
    auxiliary_paths = {name for row in inputs.values() for name in row}
    for relative in auxiliary_paths:
        dependency = files[relative]
        verify_file(
            converter.safe_path(materials / "client", relative),
            dependency["size"],
            dependency["sha256"],
            verifier=verifier,
        )
    layout = ResourceLayout(state)
    camera_source = getattr(converter, "camera_schema_source", None)
    conversion_context = (
        conversion_session.get("context") if conversion_session is not None else None
    )
    schema_digests = (
        conversion_session.setdefault("camera_digests", {})
        if conversion_session is not None
        else {}
    )

    def resolve_camera_source():
        from arkrogue.assets.conversion.selection import SourceDescriptor
        from arkrogue.materials.context import client_source
        from arkrogue.materials.formats.index_reader import Materials

        selected_camera = camera_source(official)
        if (
            selected_camera is not None
            and official[selected_camera].expected_sha256 is not None
        ):
            return official[selected_camera]
        source = client_source(materials.name, state=state)
        inputs = Materials(materials, source, verifier=verifier)
        names = [
            name
            for name in inputs.entries
            if converter.CAMERA_SCHEMA_BUNDLE.fullmatch(name)
        ]
        if len(names) != 1:
            raise ValueError("Camera 转换所需官方公共包不唯一或缺失")
        row = inputs.bundle(names[0])
        return SourceDescriptor(
            "fixed" if row["fixed"] else "official",
            Path(row["path"]),
            row["official_md5"] if row["official_digest_format"] == "md5" else None,
            row["bytes"],
            row["sha256"],
        )

    current_camera = None

    def current_camera_source():
        nonlocal current_camera
        if current_camera is None:
            current_camera = resolve_camera_source()
        return current_camera

    def get_camera_digest(candidate_materials, candidate_files, *, resolver=None):
        source = camera_source(candidate_files)
        if source is None:
            if resolver is None:
                raise ValueError("Camera转换所需原版公共包未固定")
            descriptor = resolver()
            path, size, digest = (
                descriptor.path,
                descriptor.expected_size,
                descriptor.expected_sha256,
            )
        else:
            row = candidate_files[source]
            path, size, digest = (
                candidate_materials / "client" / source,
                row["size"],
                row["sha256"],
            )
        verify_file(path, size, digest, verifier=verifier)
        if digest not in schema_digests:
            reader = converter.configure_shared_reader(python_tools, codec_source)
            schemas = converter.camera_schema(
                reader,
                candidate_materials / "client",
                verifier=verifier,
                **({"source_resolver": resolver} if source is None else {}),
            )
            schema_digests[digest] = converter.camera_schema_digest(*schemas)
        return schema_digests[digest]

    def camera_input(saved_inputs, old_camera, saved_identity, previous_material):
        try:
            current = get_camera_digest(
                materials, files, resolver=current_camera_source
            )
        except (OSError, ValueError):
            return None
        saved = saved_inputs.get("camera_schema")
        if saved is None:
            path = camera_source(files)
            camera_sha = (
                files[path]["sha256"]
                if path is not None
                else current_camera_source().expected_sha256
            )
            if old_camera and set(old_camera.values()) == {camera_sha}:
                return current
            old = previous_material(saved_identity)
            if old is not None:
                try:
                    saved = get_camera_digest(*old)
                except (OSError, ValueError):
                    return None
        return current if current == saved else None

    candidates = reusable_outputs(
        layout,
        root,
        recipe,
        pending,
        inputs,
        converter,
        camera_input=camera_input if camera_source is not None else None,
    )
    stage = root / (".p-" + uuid.uuid4().hex[:8])
    os_path(stage).mkdir(parents=True)
    additions = []
    converted_count = 0
    reused_count = 0
    fast_count = 0
    compatibility_count = 0
    try:
        atomic_json(
            root / "transaction.json",
            {
                "staging": stage.name,
                "planned_files": [
                    {"path": r["path"], "source_sha256": r["sha256"]} for r in pending
                ],
                "files": [],
            },
        )
        completed_count = 0
        unity_jobs = []
        bundle_jobs = []
        copy_jobs = []
        ready_entries = []

        def _finalize_entry(row, target, details):
            nonlocal completed_count
            relative = row["path"]
            if row["sha256"] is None:
                raise ValueError("转换完成时缺少来源摘要：" + relative)
            output_sha256 = details.get("output_sha256")
            output_bytes = details.get("output_bytes")
            if output_sha256 is None:
                output_sha256 = converter.file_digest(target)
            if output_bytes is None:
                output_bytes = os_path(target).stat().st_size
            if (
                storage_kind(relative) == "runtime"
                and os_path(target).stat().st_mode & stat.S_IWRITE
            ):
                os_path(target).chmod(stat.S_IREAD)
            conversion_inputs = details.get("conversion_inputs", inputs[relative])
            if "conversion_inputs" not in details and _has_camera(details):
                conversion_inputs = input_resolver(
                    relative,
                    files,
                    has_camera_conversion=True,
                    camera_digest=converter.camera_schema_digest(
                        *conversion_context[2]
                    ),
                )
            details.update(
                path=relative,
                source_sha256=row["sha256"],
                output_sha256=output_sha256,
                output_bytes=output_bytes,
                storage=storage_kind(relative),
                conversion_inputs=conversion_inputs,
            )
            if relative in official:
                details["source_origin"] = official[relative].origin
            else:
                details["source_origin"] = "fixed"
            expected = records.get(relative)
            if expected and any(
                details[key] != expected[key]
                for key in ("output_sha256", "output_bytes")
            ):
                raise ValueError("缺失资源重新生成后与已发布摘要不符：" + relative)
            additions.append(details)
            completed_count += 1
            if progress:
                progress(
                    "准备共享资源库存",
                    completed=completed_count,
                    total=len(pending),
                )

        for row in pending:
            checkpoint()
            relative = row["path"]
            descriptor = official.get(relative)
            source = (
                descriptor.path
                if descriptor
                else converter.safe_path(materials / "client", relative)
            )
            target = converter.safe_path(stage, relative)
            os_path(target).parent.mkdir(parents=True, exist_ok=True)
            details = None
            if relative in candidates:
                previous_root, cached = candidates[relative]
                previous_output = converter.safe_path(previous_root, cached["path"])
                try:
                    verify_file(
                        previous_output,
                        cached["output_bytes"],
                        cached["output_sha256"],
                        verifier=verifier,
                    )
                except (FileNotFoundError, ValueError):
                    cached = None
                else:
                    if cached.get("kind") == "unchanged" and not relative.endswith(
                        ".ab"
                    ):
                        with os_path(source).open("rb") as stream:
                            if stream.read(8).startswith(b"UnityFS\0"):
                                cached = None
                if cached is not None:
                    details = dict(cached)
                    # Only a verified output may become a shared, read-only file.
                    os_path(previous_output).chmod(stat.S_IREAD)
                    if link_readonly(previous_output, target, state=state):
                        ready_entries.append((row, target, details))
                    else:
                        copy_jobs.append((row, previous_output, target, details))
                    reused_count += 1
            if details is not None:
                if descriptor is None:
                    verify_file(source, row["size"], row["sha256"], verifier=verifier)
                continue
            with os_path(source).open("rb") as stream:
                prefix = stream.read(8)
            if prefix.startswith(b"UnityFS\0") or converter.serialized_core(relative):
                unity_jobs.append((row, source, target))
                if prefix.startswith(b"UnityFS\0"):
                    bundle_jobs.append((row, source, target))
            else:
                if descriptor is None:
                    verify_file(source, row["size"], row["sha256"], verifier=verifier)
                    if link_readonly(source, target, state=state):
                        ready_entries.append(
                            (
                                row,
                                target,
                                {
                                    "kind": "unchanged",
                                    "output_sha256": row["sha256"],
                                    "output_bytes": row["size"],
                                },
                            )
                        )
                        continue
                copy_jobs.append((row, source, target, None))

        if pending:
            from arkrogue.assets.manager import AssetManager

            reclaim_space = reclaim or AssetManager(state=state).reclaim_for_space
            protected_sources = [
                root,
                *(source for _, source, _, details in copy_jobs if details is not None),
            ]

            def reclaim_for_preparation():
                # Protect the staging store itself and any fallback copy sources.
                try:
                    return reclaim_space(protect=protected_sources)
                except TypeError:
                    return reclaim_space()

            # Linked files already occupy their final disk blocks.
            check_space(
                state,
                sum(row["size"] * 4 for row, _, _ in unity_jobs)
                + sum(
                    details["output_bytes"] if details is not None else row["size"]
                    for row, _, _, details in copy_jobs
                ),
                reclaim=reclaim_for_preparation,
            )
        for row, source, target, details in copy_jobs:
            checkpoint()
            if row["sha256"] is None:
                digest, size = _copy_with_digest(
                    source, target, expected_md5=official[row["path"]].expected_md5
                )
                row["sha256"] = digest
            else:
                digest, size = _copy_with_digest(source, target)
            expected = (
                (row["sha256"], row["size"])
                if details is None
                else (details["output_sha256"], details["output_bytes"])
            )
            if (digest, size) != expected:
                raise ValueError("资源文件在复制期间变化：" + row["path"])
            details = details or {
                "kind": "unchanged",
                "output_sha256": digest,
                "output_bytes": size,
            }
            ready_entries.append((row, target, details))

        for row, target, details in ready_entries:
            checkpoint()
            _finalize_entry(row, target, details)

        if unity_jobs:
            camera = camera_source(files) if camera_source is not None else None
            selected_camera = (
                camera_source(official)
                if camera_source is not None and camera is None
                else None
            )
            if (
                selected_camera is not None
                and official[selected_camera].expected_sha256 is None
            ):
                selected_camera = None
            context_identity = (
                identity["material_manifest_sha256"],
                conversion,
                (camera, files[camera]["sha256"]) if camera is not None else None,
                (selected_camera, official[selected_camera].expected_sha256)
                if selected_camera is not None
                else None,
            )

        from arkrogue.materials.formats.unity_reader import transcode_unityfs_batch

        for batch_start in range(0, len(bundle_jobs), 8):
            checkpoint()
            batch = bundle_jobs[batch_start : batch_start + 8]
            jobs = []
            for row, source, target in batch:
                descriptor = official.get(row["path"])
                jobs.append(
                    (
                        source,
                        target,
                        row["size"],
                        descriptor.expected_md5 if descriptor else None,
                    )
                )
            results = (
                transcode_unityfs_batch(jobs, codec_source)
                if recipe.get("fast_transcode_version")
                else [None] * len(batch)
            )
            for (row, _, target), details in zip(batch, results, strict=True):
                if details is None:
                    continue
                if row["sha256"] is None:
                    row["sha256"] = details["source_sha256"]
                if details["source_sha256"] != row["sha256"]:
                    raise ValueError("资源包在转换期间发生变化：" + row["path"])
                fast_count += 1
                details["conversion_engine"] = "native_unityfs"
                converted_count += details["kind"] == "unityfs"
                _finalize_entry(row, target, details)

        for row, source, target in unity_jobs:
            checkpoint()
            if os_path(target).exists():
                continue
            descriptor = official.get(row["path"])
            if camera_source is not None and camera is None and selected_camera is None:
                context_identity = (
                    *context_identity[:3],
                    current_camera_source().expected_sha256,
                )
            if (
                conversion_context is not None
                and conversion_context[0] != context_identity
            ):
                conversion_context = None
            if conversion_context is None:
                reader = converter.configure_shared_reader(python_tools, codec_source)
                converter.validate_bootstrap_options(
                    reader, materials / "client/Arknights_Data"
                )
                schema_options = {}
                if camera_source is not None and camera_source(files) is None:
                    schema_options["source_resolver"] = current_camera_source
                schemas = converter.camera_schema(
                    reader, materials / "client", verifier=verifier, **schema_options
                )
                conversion_context = context_identity, reader, schemas
                if conversion_session is not None:
                    conversion_session["context"] = conversion_context
            _, reader, schemas = conversion_context
            source_options = {}
            if descriptor is not None:
                raw_source = os_path(source).read_bytes()
                source_digest = hashlib.sha256(raw_source).hexdigest()
                if (
                    len(raw_source) != descriptor.expected_size
                    or (row["sha256"] is not None and source_digest != row["sha256"])
                    or (
                        descriptor.expected_md5
                        and hashlib.md5(raw_source, usedforsecurity=False).hexdigest()
                        != descriptor.expected_md5.lower()
                    )
                ):
                    raise ValueError("官方资源包在转换期间发生变化：" + row["path"])
                source_options["source_bytes"] = raw_source
                row["sha256"] = source_digest
            else:
                verify_file(source, row["size"], row["sha256"], verifier=verifier)
            details = converter.prepare_unity_file(
                reader, source, target, schemas, **source_options
            )
            compatibility_count += 1
            details["conversion_engine"] = "unitypy"
            converted_count += 1
            _finalize_entry(row, target, details)
        checkpoint()
        atomic_json(
            root / "transaction.json", {"staging": stage.name, "files": additions}
        )
        for row in additions:
            io_target = os_path(converter.safe_path(root, row["path"]))
            io_target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(os_path(converter.safe_path(stage, row["path"])), io_target)
            records[row["path"]] = row
        all_records = sorted(records.values(), key=lambda r: r["path"])
        # This manifest is routing metadata, outside the immutable file inventory.
        mutable = converter.safe_path(root, MUTABLE_MANIFEST)
        os_path(mutable).parent.mkdir(parents=True, exist_ok=True)
        mutable_record = {
            "path": MUTABLE_MANIFEST,
            "source_sha256": manifest_row["sha256"],
        }
        # The generator needs existing package sizes. Use the shared inventory directly.
        converter.prepare_offline_hot_update_list(
            materials, root, [*all_records, mutable_record]
        )
        result = {
            "runtime_verified": previous.get("runtime_verified", False)
            if previous
            else False,
            "schema": "arkrogue-shared-resources-v1",
            "store_id": store_id,
            "state_root": str(state),
            "resource_root": str(root / "Arknights_Data"),
            "material_key": material,
            "conversion_version": conversion,
            "identity": identity,
            "files": all_records,
            "mutable_files": [
                {
                    "path": MUTABLE_MANIFEST,
                    "sha256": converter.file_digest(mutable),
                    "bytes": os_path(mutable).stat().st_size,
                    "storage": "resource",
                }
            ],
            "last_preparation": {
                "new_files": len(additions),
                "converted_files": converted_count,
                "reused_files": reused_count,
                "native_files": fast_count,
                "compatibility_files": compatibility_count,
                "new_bytes": sum(r["output_bytes"] for r in additions),
            },
        }
        atomic_json(stamp, result)
        if preparation_metrics is not None:
            preparation_metrics.update(result["last_preparation"])
        os_path(root / "transaction.json").unlink()
    except BaseException:
        if os_path(root / "transaction.json").exists():
            recover_store(root, converter, materials)
        raise
    finally:
        io_stage = os_path(stage)
        if io_stage.exists():
            remove_managed_tree(io_stage)
    return root


def inventory_record(root, selected_paths, plan, snapshots):
    data = json.loads((root / "prepared.json").read_bytes())
    return {
        "schema": PREPARED_RESOURCES_SCHEMA,
        "runtime_profile": dict(RUNTIME_PROFILE),
        "material_version": plan["material_version"],
        "source_manifest_sha256": plan["source_manifest_sha256"],
        "catalog_sha256": plan["catalog_sha256"],
        "state_root": data["state_root"],
        "resource_root": data["resource_root"],
        "store_id": data["store_id"],
        "selected_paths": sorted(set(selected_paths) - {MUTABLE_MANIFEST}),
        "initial_snapshots": snapshots,
        "files": [
            {
                "path": r["path"],
                "sha256": r["output_sha256"],
                "bytes": r["output_bytes"],
                "storage": r["storage"],
            }
            for r in data["files"]
            if r["path"] in selected_paths
        ],
    }
