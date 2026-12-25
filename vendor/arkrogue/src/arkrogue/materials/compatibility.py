"""Inspect local official files without importing them or loading game code."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import re
from pathlib import Path

from arkrogue.core.client_version import BINARY_PATH, HOT_MANIFEST_PATH, METADATA_PATH
from arkrogue.core.pe_identity import pe_image_sha256
from arkrogue.core.runtime_paths import PYTHON_TOOLS, CODEC_SOURCE
from arkrogue.core.layout import os_path
from arkrogue.materials.formats.unity_reader import configure_reader
from arkrogue.materials.formats.resource_index import ResourceIndex


def lua_scripts_sha256(scripts):
    return hashlib.sha256(json.dumps(scripts, sort_keys=True).encode()).hexdigest()


def read_hot_manifest(client: Path):
    try:
        return (client / HOT_MANIFEST_PATH).read_bytes()
    except FileNotFoundError as error:
        raise FileNotFoundError(
            "客户端尚未完成首次热更新（缺少 PersistentData/Bundles/hot_update_list.json），"
            "请先启动游戏更新资源后再选择目录"
        ) from error


def index_name(manifest):
    name = manifest["manifestName"]
    if (
        not isinstance(name, str)
        or name in {"", ".", ".."}
        or any(c in name for c in "\\/:")
    ):
        raise ValueError("官方资源索引名称无效")
    return name


def read_client_identity(client):
    client = Path(client).resolve(strict=True)
    manifest_path = client / HOT_MANIFEST_PATH
    before = read_hot_manifest(client)
    manifest = json.loads(before)
    name = index_name(manifest)
    identity = {"version_id": manifest["versionId"]}
    for relative, field in (
        (BINARY_PATH, "binary_sha256"),
        (METADATA_PATH, "metadata_sha256"),
    ):
        with (client / relative).open("rb") as stream:
            identity[field] = hashlib.file_digest(stream, "sha256").hexdigest()
    identity["binary_pe_sha256"] = pe_image_sha256(client / BINARY_PATH)
    identity["resource_index_sha256"] = hashlib.sha256(
        (manifest_path.parent / name).read_bytes()
    ).hexdigest()
    identity["hot_manifest_sha256"] = hashlib.sha256(before).hexdigest()
    if manifest_path.read_bytes() != before:
        raise ValueError("官方客户端正在更新，请完成更新后重新检查")
    return identity


def _identity_stamp(client: Path):
    manifest_path = client / HOT_MANIFEST_PATH
    raw = read_hot_manifest(client)
    manifest = json.loads(raw)
    name = index_name(manifest)
    entries = []
    for path in (
        manifest_path,
        manifest_path.parent / name,
        client / BINARY_PATH,
        client / METADATA_PATH,
    ):
        info = path.stat()
        entries.append((str(path), info.st_size, info.st_mtime_ns))
    return tuple(entries), raw


def inspect_client_content(
    client,
    core_names,
    checkpoint=lambda: None,
    *,
    identity=None,
    state=None,
    pe_core_names=(),
):
    """Return source-bound core and Lua facts; compatibility policy is a caller concern."""
    from arkrogue.materials.catalog.store import TableReader
    from arkrogue.materials.formats.signed_assets import verify_signature
    from arkrogue.materials.formats.table_schema import load_table_schema_from_client

    client = Path(client).resolve(strict=True)
    before_stamp, before_manifest = _identity_stamp(client)
    if identity is None:
        identity = read_client_identity(client)

    def _hash_core(task):
        name, is_pe = task
        checkpoint()
        if name == BINARY_PATH:
            return (
                name,
                is_pe,
                identity["binary_pe_sha256" if is_pe else "binary_sha256"],
            )
        if name == METADATA_PATH and not is_pe:
            return name, is_pe, identity["metadata_sha256"]
        path = os_path(client / name)
        before = path.stat()
        if is_pe:
            digest = pe_image_sha256(path)
        else:
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("检查期间官方文件变化：" + name)
        return name, is_pe, digest

    tasks = [(name, False) for name in core_names]
    tasks.extend((name, True) for name in pe_core_names)
    core, pe_core = {}, {}
    if len(tasks) >= 4:
        workers = min(os.cpu_count() or 4, 8, len(tasks))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for name, is_pe, digest in pool.map(_hash_core, tasks):
                (pe_core if is_pe else core)[name] = digest
    else:
        for name, is_pe, digest in map(_hash_core, tasks):
            (pe_core if is_pe else core)[name] = digest
    reader = configure_reader(PYTHON_TOOLS, CODEC_SOURCE)
    environment = reader.Environment()
    environment.load_file((client / "Arknights_Data/sharedassets0.assets").read_bytes())
    key = next(
        obj for obj in environment.objects if obj.path_id == 16 and obj.class_id == 49
    ).read_typetree()
    if key["m_Name"] != "arknights_key":
        raise ValueError("官方资源验签公钥对象不匹配")
    public_key = key["m_Script"]
    if isinstance(public_key, bytes):
        public_key = public_key.decode("utf-8")
    hot = client / "Arknights_Data/PersistentData/Bundles"
    manifest = json.loads((hot / "hot_update_list.json").read_bytes())
    index = ResourceIndex(hot / manifest["manifestName"])
    verify_signature(index.data, public_key)
    bundles = {i: index.string(t, 0) for i, t in index.table_vector(index.root, 1)}
    entries = {row["name"]: row for row in manifest["abInfos"]}
    base = client / "Arknights_Data/StreamingAssets/AB/Windows"
    base_entries = {
        row["name"]: row
        for row in json.loads((base / "hot_update_list.json").read_bytes())["abInfos"]
    }
    loaded, scripts = {}, {}

    def load_bundle(bundle):
        if (
            Path(bundle).is_absolute()
            or ".." in Path(bundle).parts
            or "\\" in bundle
            or ":" in bundle
        ):
            raise ValueError("官方资源包路径无效：" + bundle)
        active = entries[bundle]
        for layer in (hot, base):
            path = os_path(layer / bundle)
            if not path.is_file():
                continue
            record = active
            if layer == base:
                record = base_entries.get(bundle)
                if record is None or record.get("hash") != active.get("hash"):
                    continue
            raw = path.read_bytes()
            digest = record.get("md5", "")
            if len(raw) != record["abSize"] or (
                re.fullmatch(r"[0-9a-fA-F]{32}", digest)
                and hashlib.md5(raw).hexdigest() != digest.lower()
            ):
                continue
            environment = reader.Environment()
            environment.load_file(raw, name=Path(bundle).name)
            return environment
        raise ValueError("官方资源包尚未更新完整：" + bundle)

    character_asset = None
    for _, table in index.table_vector(index.root, 2):
        logical = index.string(table, 0)
        if re.fullmatch(r"gamedata/excel/character_table[0-9a-f]{0,6}", logical):
            character_asset = (bundles[index.integer(table, 1)], index.string(table, 3))
        if not logical.startswith("gamedata/[uc]lua/"):
            continue
        checkpoint()
        bundle = bundles[index.integer(table, 1)]
        if bundle not in loaded:
            loaded[bundle] = load_bundle(bundle)
        value = loaded[bundle].container[index.string(table, 3)].read().m_Script
        raw = (
            value.encode("utf-8", "surrogateescape")
            if isinstance(value, str)
            else value
        )
        verify_signature(raw, public_key)
        scripts[logical] = hashlib.sha256(raw).hexdigest()
    if not scripts:
        raise ValueError("官方资源索引缺少 Lua 脚本")
    operators = None
    if character_asset is not None:
        bundle, object_path = character_asset
        table_environment = load_bundle(bundle)
        raw = table_environment.container[object_path].read().m_Script
        raw = raw.encode("utf-8", "surrogateescape") if isinstance(raw, str) else raw
        verify_signature(raw, public_key)
        table = TableReader(
            raw[128:],
            load_table_schema_from_client(
                client,
                binary_pe_sha256=identity["binary_pe_sha256"],
                metadata_sha256=identity["metadata_sha256"],
                state=state,
            ),
            projection={"Torappu.CharacterData": {"name", "profession"}},
        )
        try:
            values = table.dictionary(
                table.field(table.indirect(0), 0),
                ["System.String", "Torappu.CharacterData"],
                "characters",
            )
            operators = {
                key: row["name"]
                for key, row in values.items()
                if row["profession"] in {1, 2, 4, 8, 16, 32, 64, 512}
            }
        finally:
            table.close()
    after_stamp, after_manifest = _identity_stamp(client)
    if after_manifest != before_manifest or after_stamp != before_stamp:
        raise ValueError("检查期间官方客户端发生更新，请重新检查")
    return {
        "identity": identity,
        "core_files": core,
        "pe_core_files": pe_core,
        "scripts": scripts,
        "operators": operators,
        "bundle_count": len(entries),
        "public_key_sha256": hashlib.sha256(public_key.encode()).hexdigest(),
    }
