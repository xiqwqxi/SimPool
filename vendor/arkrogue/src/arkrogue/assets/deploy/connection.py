"""Validate prepared inventories, deploy startup files and describe resource deltas."""

from arkrogue.core.layout import ResourceLayout, os_path
import hashlib
import json
import os
from pathlib import Path

from arkrogue.core.runtime_paths import PYTHON_TOOLS, CODEC_SOURCE
from arkrogue.materials.context import material_directory
from arkrogue.materials.catalog.data import combined_digest, only_topic
from arkrogue.core.wire_ids import PREPARED_RESOURCES_SCHEMA


def resource_context(
    state,
    identity_cache,
    version=None,
    *,
    python_tools=PYTHON_TOOLS,
    codec_source=CODEC_SOURCE,
    topic_id=None,
):
    """Identify current materials and explicit preparation rules without rescanning resources."""
    from arkrogue.materials.verification import file_identity
    from arkrogue.assets.planning.mode_spec import SELECTION_VERSION
    from arkrogue.assets.conversion.store import conversion_recipe

    def checksum(path):
        stamp = file_identity(path.stat())
        previous = identity_cache.get(path)
        if previous is not None and previous[0] == stamp:
            return previous[1]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if file_identity(path.stat()) != stamp:
            raise ValueError("读取准备身份期间文件发生变化：" + str(path))
        identity_cache[path] = (stamp, digest)
        return digest

    key = material_directory(state=state, version=version)
    layout = ResourceLayout(state)
    topic_id = topic_id or only_topic(layout.catalog(key))
    return (
        json.loads(
            (ResourceLayout(state).materials(key) / "manifest.json").read_bytes()
        )["hot_update_version"],
        combined_digest(
            checksum(layout.common_catalog(key)),
            checksum(layout.topic_catalog(key, topic_id)),
        ),
        checksum(ResourceLayout(state).materials(key) / "manifest.json"),
        SELECTION_VERSION,
        json.dumps(conversion_recipe(python_tools, codec_source), sort_keys=True),
    )


def preparation_details(record_path, *, state, context):
    """Check the prepared record and store identities before Player publication."""
    from arkrogue.assets.conversion.store import recipe_compatible

    raw = record_path.read_bytes()
    record = json.loads(raw)
    inventory_path = Path(record["prepared_resources"])
    inventory_raw = inventory_path.read_bytes()
    inventory = json.loads(inventory_raw)
    resource = Path(inventory["resource_root"]).resolve(strict=True)
    if (
        inventory.get("schema") != PREPARED_RESOURCES_SCHEMA
        or Path(inventory["state_root"]).resolve() != state.resolve()
        or not resource.is_relative_to(ResourceLayout(state).stores)
        or record["store_id"] != inventory["store_id"]
        or any(
            record[key] != inventory[key] or record[key] != expected
            for key, expected in (
                ("catalog_sha256", context[1]),
                ("source_manifest_sha256", context[2]),
            )
        )
    ):
        raise ValueError("准备记录、共享库存与当前材料或目录身份不同")
    if (
        record.get(
            "prepared_resources_sha256", hashlib.sha256(inventory_raw).hexdigest()
        )
        != hashlib.sha256(inventory_raw).hexdigest()
    ):
        raise ValueError("已准备资源清单发生变化")
    stamp = json.loads((resource.parent / "prepared.json").read_bytes())
    if (
        stamp["store_id"] != record["store_id"]
        or stamp["identity"]["material_manifest_sha256"] != context[2]
        or not recipe_compatible(
            stamp["identity"]["conversion"], json.loads(context[4])
        )
    ):
        raise ValueError("准备记录的转换规格已变化，请重新准备")
    if record.get("identity") is not None:
        selection = record["identity"]["selection_version"]
    else:
        selection = json.loads(Path(record["plan"]).read_bytes())["selection_version"]
    if selection != context[3]:
        raise ValueError("准备记录的选材规则已变化，请重新准备")
    return record, inventory, hashlib.sha256(raw).hexdigest()


def _publish_component(source, target, size, digest, *, state, verifier):
    from arkrogue.materials.inventory import (
        link_or_copy_verified,
        unlink_managed_file,
        verify_file,
    )

    if os_path(target).is_file():
        try:
            verify_file(target, size, digest, verifier=verifier)
        except ValueError:
            pass
        else:
            return 0
    temporary = target.with_name(target.name + ".installing")
    if os_path(temporary).exists():
        unlink_managed_file(temporary)
    try:
        link_or_copy_verified(
            source, temporary, size, digest, state=state, verifier=verifier
        )
        copied = 0 if os.path.samefile(os_path(source), os_path(temporary)) else size
        if os_path(target).exists():
            unlink_managed_file(target)
        os.replace(os_path(temporary), os_path(target))
        return copied
    finally:
        if os_path(temporary).exists():
            unlink_managed_file(temporary)


def install_player_program(runtime, paths, *, verifier=None):
    """Deploy the native host and the separately verified Unity components."""
    from arkrogue.assets.deploy.unity_runtime import (
        runtime_profile,
        sha256,
        verify_components,
    )

    unity = paths.unity_runtime
    if unity is None:
        raise FileNotFoundError("缺少已校验的 Unity 运行时，请运行 arkrogue setup")
    expected = runtime_profile()["unity_runtime_archive"]["files"]
    verify_components(unity, expected, verifier=verifier)
    player = paths.dependencies / "player" / "ArkRoguePlayer.exe"
    if not player.is_file():
        raise FileNotFoundError(f"缺少原生 Player：{player}。请先构建或使用便携包。")
    runtime.mkdir(parents=True, exist_ok=True)
    for source, digest in [
        (player, sha256(player)),
        *((unity / name, digest) for name, digest in expected.items()),
    ]:
        if source != player and source.resolve().is_relative_to(
            ResourceLayout(paths.state).unity_runtime_root.resolve()
        ):
            import stat

            if source.stat().st_mode & stat.S_IWRITE:
                source.chmod(stat.S_IREAD)
        _publish_component(
            source,
            runtime / source.name,
            source.stat().st_size,
            digest,
            state=paths.state,
            verifier=verifier,
        )


def install_runtime_materials(runtime, *, state, verifier=None, version=None):
    """Publish matching game binaries and metadata before the first launch."""
    from arkrogue.materials.inventory import merged_manifest, verify_file

    materials = ResourceLayout(state).materials(
        material_directory(state=state, version=version)
    )
    manifest = merged_manifest(materials)
    rows = {row["path"]: row for row in manifest["files"]}
    names = [
        "GameAssembly.dll",
        "ArknightsBase.dll",
        "Arknights_Data/il2cpp_data/Metadata/global-metadata.dat",
    ]
    names.extend(
        name
        for name in rows
        if name.startswith("Arknights_Data/Plugins/x86_64/") and name.endswith(".dll")
    )
    publications = []
    for name in names:
        row = rows[name]
        source = materials / "client" / name
        verify_file(source, row["size"], row["sha256"], verifier=verifier)
        relative = Path(name)
        target = runtime / (
            Path("ArkRoguePlayer_Data", *relative.parts[1:])
            if relative.parts[0] == "Arknights_Data"
            else relative
        )
        publications.append((source, target, row))
    for source, target, row in publications:
        _publish_component(
            source, target, row["size"], row["sha256"], state=state, verifier=verifier
        )


def _publish_unity_resource_link(layout, resource):
    """Give Unity a shorter route to the verified shared store."""
    if os.name != "nt" or resource.drive.startswith("\\\\"):
        return

    from _winapi import CreateJunction
    from tempfile import TemporaryDirectory

    link = layout.runtime / "resources"
    replace = link.is_junction()
    if replace:
        target = link.resolve()
        if target == resource:
            return
        if not target.is_relative_to(layout.stores):
            raise ValueError(f"Player 资源链接指向共享库存之外：{link}")
    elif link.exists() or link.is_symlink():
        raise ValueError(f"Player 资源链接位置已被其他文件占用：{link}")

    link.parent.mkdir(parents=True, exist_ok=True)
    # The pending directory also contains any partial result of a failed junction call.
    with TemporaryDirectory(prefix="resource-link-", dir=layout.runtime) as staging:
        pending = Path(staging) / link.name
        try:
            CreateJunction(str(resource), str(pending))
        except OSError as error:
            if error.winerror in (1, 50):  # ERROR_INVALID_FUNCTION, ERROR_NOT_SUPPORTED
                return
            raise OSError(f"创建 Player 资源链接失败：{link}：{error}") from error
        if replace:
            link.rmdir()
        pending.rename(link)


def _experiment_boot(source, row, runtime, incremental):
    """Build a private Player boot configuration after validating the original."""
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != row["sha256"]:
        raise ValueError("Experiment boot source changed")
    data = b"".join(
        line
        for line in raw.splitlines(keepends=True)
        if line.partition(b"=")[0].strip() != b"single-instance"
    )
    if raw == data:
        return source
    digest = hashlib.sha256(data).hexdigest()
    row.update(bytes=len(data), sha256=digest)
    path = runtime / ("experiment-boot-" + digest + ".config")
    if not incremental and not path.exists():
        with path.open("xb") as sink:
            sink.write(data)
    return path


def deploy_resources(
    record_path,
    *,
    state,
    deployed_files,
    incremental,
    install_runtime,
    verifier,
    version=None,
    scene_pairs_output=None,
):
    from arkrogue.materials.inventory import verify_file
    from arkrogue.assets.conversion.store import atomic_json, storage_kind

    record = json.loads(record_path.read_bytes())
    inventory_path = Path(record["prepared_resources"])
    inventory = json.loads(inventory_path.read_bytes())
    if inventory["schema"] != PREPARED_RESOURCES_SCHEMA:
        raise ValueError("资源准备记录需要重新生成")
    inventory_state = Path(inventory["state_root"]).resolve(strict=True)
    resource = Path(inventory["resource_root"]).resolve(strict=True)
    if inventory_state != state.resolve() or not resource.is_relative_to(
        ResourceLayout(state).stores
    ):
        raise ValueError("共享库存不属于当前用户数据目录")
    materials = ResourceLayout(state).materials(
        material_directory(state=state, version=version)
    )
    if (
        inventory["source_manifest_sha256"]
        != hashlib.sha256((materials / "manifest.json").read_bytes()).hexdigest()
    ):
        raise ValueError("共享库存与当前材料身份不同")
    layout = ResourceLayout(state)
    runtime = layout.runtime
    if not incremental:
        install_runtime(runtime)
    additions = []
    copied_bytes = 0
    for row in inventory["files"]:
        relative = Path(row["path"])
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or ":" in row["path"]
            or "\\" in row["path"]
            or not relative.parts
            or relative.parts[0] != "Arknights_Data"
        ):
            raise ValueError("资源路径越出受控目录")
        if row["storage"] != storage_kind(row["path"]):
            raise ValueError("资源存储位置与路径不符：" + row["path"])
        source = resource / Path(*relative.parts[1:])
        verifier.verify(source, row["bytes"], row["sha256"], within=resource)
        if row["storage"] == "resource":
            if row["path"] not in deployed_files:
                additions.append(row)
            elif deployed_files[row["path"]] != row["sha256"]:
                raise ValueError("运行期间共享资源内容改变")
            continue
        if row["storage"] != "runtime":
            raise ValueError("未知资源存储位置")
        if (
            row["path"] == "Arknights_Data/boot.config"
            and os.environ.get("ARKROGUE_EXPERIMENT") == "1"
            and os.environ.get("ARKROGUE_HEADLESS") == "1"
        ):
            source = _experiment_boot(source, row, runtime, incremental)
        if incremental:
            if deployed_files.get(row["path"]) != row["sha256"]:
                raise ValueError("新增资源需要更换启动文件，请重新初始化 Player")
            continue
        target = runtime / "ArkRoguePlayer_Data" / Path(*relative.parts[1:])
        equal = False
        if target.is_file():
            try:
                verify_file(target, row["bytes"], row["sha256"], verifier=verifier)
                equal = True
            except ValueError:
                pass
        if not equal:
            copied_bytes += _publish_component(
                source,
                target,
                row["bytes"],
                row["sha256"],
                state=state,
                verifier=verifier,
            )
    metrics = {
        "copied_bytes": copied_bytes,
        "new_files": len(additions),
    }
    if incremental and not additions:
        return {"delta": None, "metrics": metrics, "files": deployed_files}
    if incremental:
        delta = record_path.parent / "resource-delta.json"
        atomic_json(
            delta,
            {
                "schema": "arkrogue-resource-delta-v1",
                "material_version": inventory["material_version"],
                "source_manifest_sha256": inventory["source_manifest_sha256"],
                "catalog_sha256": inventory["catalog_sha256"],
                "store_id": inventory["store_id"],
                "files": additions,
            },
        )
        return {"delta": delta, "metrics": metrics, "files": deployed_files}
    _publish_unity_resource_link(layout, resource)
    inventory.pop("scene_pairs_output", None)
    if scene_pairs_output is not None:
        inventory["scene_pairs_output"] = str(os_path(scene_pairs_output))
    atomic_json(runtime / "prepared-resources.json", inventory)
    return {
        "delta": None,
        "metrics": metrics,
        "files": {r["path"]: r["sha256"] for r in inventory["files"]},
    }
