"""Prepare selected official resources for the stock Unity 2021.3.39f1 Player.

Uses this project's independent reader setup and upstream UnityPy writer. Builds
the host's standard PlayerSettings and battle bootstrap scene, and converts
observed custom Camera fields. Battle script data stays raw.
"""

from __future__ import annotations

from arkrogue.core.client_version import manifest_client_version, supports_binary
from arkrogue.core.layout import safe_path as safe_path, os_path
from arkrogue.materials.inventory import merged_manifest, verify_file

from arkrogue.materials.catalog.audio_data import (
    BOOTSTRAP_AUDIO_SCRIPT_ID as BOOTSTRAP_AUDIO_SCRIPT_ID,
)
import copy
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath

UNITY_VERSION = "2021.3.39f1"
CAMERA_FIELDS = {"m_ScalableRT", "m_TargetResolusion", "m_DepthCopy"}
CAMERA_SCHEMA_BUNDLE = re.compile(r"battle/\[pack\]common(?:\.[0-9a-f]{6})?\.ab")
# Standard 2021.3.39f1 class-layout fact, checked against a Unity-generated file.
PLAYER_SETTINGS_TYPE_HASH = "9b749ec6e2e694a221b238fcedff52fd"
HOST_PRODUCT_GUID = bytes.fromhex("9e4c3a787d5a4e7b944fd871ca1daeee")
BOOTSTRAP_SCENE = "Assets/ArkRoguePlayer/Scenes/bootstrap.unity"
BOOTSTRAP_DRIVER = "ArkRoguePlayerBootstrapDriver"
BOOTSTRAP_OPTIONS_ROOT = "ArkRoguePlayerBootstrapOptions"
BOOTSTRAP_DRIVER_SCRIPT_ID = 4530
BOOTSTRAP_OPTIONS_SCRIPT_ID = 12940
BATTLE_FONT_SELECT_SHA256 = (
    "4f865fec693c6e28b8afc46521c7b0ed11fbf61ea537bd18ca425471db982b04"
)
# Direct references from the original battle_loader GlobalOptionsHolder.
BOOTSTRAP_OPTIONS = (
    (
        "sharedassets1.assets",
        3546,
        "Torappu.Resource",
        "ResourceOptions",
        8877,
        "_resourceOptions",
    ),
    ("sharedassets0.assets", 27, "Torappu", "GlobalOptions", 1202, "_globalOptions"),
    ("sharedassets1.assets", 3541, "Torappu.DB", "DBOptions", 16740, "_dbOptions"),
    (
        "sharedassets1.assets",
        3539,
        "Torappu.Audio",
        "AudioOptions",
        16889,
        "_audioOptions",
    ),
    (
        "sharedassets1.assets",
        3540,
        "Torappu.UI",
        "BasicUIOptions",
        9117,
        "_basicUIOptions",
    ),
    (
        "sharedassets1.assets",
        3543,
        "Torappu.Grading",
        "GradingOptions",
        9508,
        "_gradingOptions",
    ),
    ("sharedassets1.assets", 3544, "Torappu.Lua", "LuaOptions", 8456, "_luaOptions"),
)
BOOTSTRAP_TABLES = {
    "CharacterDB": 3567,
    "CharMetaDB": 3565,
    "CharMasterDB": 3564,
    "CharPatchDB": 3566,
    "FavorDB": 3581,
    "BattleUniEquipDB": 3556,
    "SkillDB": 3601,
    "RangeDB": 3595,
    "SkinDB": 3602,
    "EnemyDB": 3577,
    "EnemyHandBookDB": 3578,
    "TokenDB": 3609,
    "RoguelikeTopicDB": 3598,
    "BuffDB": 3558,
    "BuffTemplateDB": 3559,
    "EPBreakBuffDB": 3579,
    "InitTextDB": 3551,
    "MainTextDB": 3552,
    "DisplayMetaDB": 3576,
    "GameDataConstsDB": 3584,
    "UniEquipDB": 3610,
    "BattleMiscDB": 3557,
    "LevelScriptDB": 3590,
    "StageDB": 3604,
    "CampaignDB": 3562,
    "CharWordDB": 3569,
    "HandbookInfoDB": 3585,
    "TorappuAudioDB": 3555,
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path) -> str:
    with os_path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def content_file(relative: str) -> bool:
    return relative.startswith("Arknights_Data/") and not relative.startswith(
        ("Arknights_Data/Plugins/", "Arknights_Data/il2cpp_data/")
    )


def serialized_core(relative: str) -> bool:
    name = PurePosixPath(relative).name
    return (
        relative.startswith("Arknights_Data/Resources/")
        or name
        in {"globalgamemanagers", "globalgamemanagers.assets", "resources.assets"}
        or name.endswith(".assets")
        or (name.startswith("level") and name[5:].isdigit())
    )


def node_shape(node) -> tuple:
    return tuple(
        (n.m_Level, n.m_Type, n.m_Name, n.m_ByteSize, n.m_MetaFlag)
        for n in node.traverse()
    )


def load_unity(reader, path: Path):
    # Memory-backed readers release no filesystem handles during cache cleanup.
    environment = reader.Environment()
    environment.load_file(os_path(path).read_bytes(), name=path.name)
    return environment


def load_manifest(materials: Path) -> tuple[dict, bytes]:
    path = materials / "manifest.json"
    raw = path.read_bytes()
    manifest = merged_manifest(materials, raw)
    if not supports_binary(manifest_client_version(manifest, materials_dir=materials)):
        raise ValueError("准备阶段失败：固定材料版本不受当前适配支持")
    rows = manifest["files"]
    if len({r["path"] for r in rows}) != len(rows):
        raise ValueError("准备阶段失败：固定清单存在重复路径")
    return manifest, raw


def reader_identity(python_tools: Path, codec_source: Path | None) -> dict:
    from arkrogue.materials.verification import file_identity
    from arkrogue.materials.formats import unity_reader

    location = str(python_tools.resolve(strict=True))
    if location not in sys.path:
        sys.path.insert(0, location)
    reader_setup = Path(unity_reader.__file__).resolve(strict=True)
    block_py = codec_source / "lz4ak/Block.py" if codec_source is not None else None
    if block_py is not None and block_py.is_file():
        codec_file = block_py.resolve(strict=True)
        codec_declaration = str((codec_source.parent / "source.json").resolve())
        codec_license = "BSD-3-Clause; upstream source decoder"
    else:
        native_dll = unity_reader.locate_native_lz4ak(codec_source)
        if native_dll is None:
            raise FileNotFoundError(
                "缺少 LZ4AK 解码组件：未找到 lz4ak_native.dll 或 lz4ak/Block.py"
            )
        codec_file = native_dll.resolve(strict=True)
        codec_declaration = "dependencies/lz4ak-native/lz4ak_native.dll"
        codec_license = "BSD-3-Clause; native decoder"
    paths = (
        python_tools / "UnityPy/resources/lzma.tpk",
        reader_setup,
        codec_file,
        next(python_tools.glob("unitypy-*.dist-info/METADATA")),
    )
    identity = _reader_identity(
        python_tools,
        codec_file,
        codec_declaration,
        codec_license,
        reader_setup,
        tuple(file_identity(path.stat()) for path in paths),
    )
    native = unity_reader.locate_native_lz4ak(codec_source)
    if native is not None and unity_reader._transcoder(native) is not None:
        return {
            **identity,
            "fast_transcode_version": unity_reader.FAST_TRANSCODE_VERSION,
            "native_sha256": _native_digest(native, file_identity(native.stat())),
        }
    return identity


@lru_cache(maxsize=8)
def _native_digest(path, stamp):
    return file_digest(path)


@lru_cache(maxsize=8)
def _reader_identity(
    python_tools,
    codec_file,
    codec_declaration,
    codec_license,
    reader_setup,
    file_stamps,
):
    from importlib.metadata import version

    return {
        "unitypy_version": version("UnityPy"),
        "type_database_sha256": file_digest(
            python_tools / "UnityPy/resources/lzma.tpk"
        ),
        "reader_setup_sha256": file_digest(reader_setup),
        "codec_source_sha256": file_digest(codec_file),
        "codec_declaration": codec_declaration,
        "unitypy_license": "MIT; independent installed package",
        "codec_license": codec_license,
    }


def camera_schema_source(files):
    sources = {}
    for layer in ("StreamingAssets/AB/Windows", "PersistentData/Bundles"):
        prefix = f"Arknights_Data/{layer}/"
        for name in files:
            if name.startswith(prefix + "battle/[pack]common"):
                bundle = name.removeprefix(prefix)
                if CAMERA_SCHEMA_BUNDLE.fullmatch(bundle):
                    sources[bundle] = name
    if len(sources) > 1:
        raise ValueError("Camera 转换所需原版公共包不唯一")
    return next(iter(sources.values()), None)


def camera_schema(reader, client: Path, *, verifier=None, source_resolver=None):
    manifest = merged_manifest(client.parent)
    files = {row["path"]: row for row in manifest["files"]}
    source = camera_schema_source(files)
    if source is None:
        if source_resolver is None:
            raise ValueError("Camera转换所需原版公共包未固定")
        official = source_resolver()
        raw = os_path(official.path).read_bytes()
        if (
            len(raw) != official.expected_size
            or digest(raw) != official.expected_sha256
        ):
            raise ValueError("Camera 转换所需官方公共包身份不符")
        environment = reader.Environment()
        environment.load_file(raw, name=official.path.name)
    else:
        row = files[source]
        verify_file(client / source, row["size"], row["sha256"], verifier=verifier)
        environment = load_unity(reader, client / source)
    schemas = {
        (t.old_type_hash, node_shape(t.node)): t
        for obj in environment.objects
        for t in obj.assets_file.types
        if t.class_id == 20 and t.node is not None
    }
    if len(schemas) != 1:
        raise ValueError("Camera 转换失败：原版完整字段定义不唯一")
    original = next(iter(schemas.values()))
    from UnityPy.helpers.Tpk import get_typetree, get_typetree_node
    from UnityPy.helpers.UnityVersion import UnityVersion

    version = UnityVersion.from_str(UNITY_VERSION)
    stock = get_typetree_node(20, version)
    database = get_typetree()
    class_info = database.ClassInformation[20].getVersionedClass(version)
    pending = [class_info.ReleaseRootNode]
    # UnityPy's TPK adapter omits these blob-only fields. Restore TypeFlags from
    # that same independent database before using its nodes in a serialized file.
    for node in stock.traverse():
        raw = database.NodeBuffer[pending.pop(0)]
        node.m_TypeFlags = raw.TypeFlags
        node.m_RefTypeHash = 0
        pending = list(raw.SubNodes) + pending
    removed = {n.m_Name for n in original.node.m_Children} - {
        n.m_Name for n in stock.m_Children
    }
    if removed != CAMERA_FIELDS:
        raise ValueError(f"Camera 转换失败：本版本扩展字段不符：{sorted(removed)}")
    return original, stock


def camera_schema_digest(original, stock):
    def shape(node):
        return [
            (*fields, item.m_Version, item.m_TypeFlags, item.m_RefTypeHash)
            for fields, item in zip(node_shape(node), node.traverse(), strict=True)
        ]

    return digest(
        json.dumps(
            [original.old_type_hash.hex(), shape(original.node), shape(stock)],
            separators=(",", ":"),
        ).encode()
    )


def object_fingerprints(serialized) -> dict[int, tuple[int, str]]:
    return {
        obj.path_id: (
            obj.class_id,
            digest(obj.data if obj.data is not None else obj.get_raw_data()),
        )
        for obj in serialized.objects.values()
    }


def standard_zero(node):
    """Construct values from the fixed standard schema before applying defaults."""
    if node.m_Type == "string":
        return ""
    if node.m_Type == "bool":
        return False
    if node.m_Type in {"float", "double"}:
        return 0.0
    if node.m_Children:
        if node.m_Children[0].m_Type == "Array":
            return []
        return {child.m_Name: standard_zero(child) for child in node.m_Children}
    return 0


def clone_node(node):
    from UnityPy.helpers.TypeTreeHelper import TypeTreeNode

    # from_list reconstructs children; supplying both forms duplicates them.
    return TypeTreeNode.from_list(
        [
            {key: value for key, value in row.items() if key != "m_Children"}
            for row in node.to_dict_list()
        ]
    )


def bootstrap_driver_schema(version):
    """Describe the existing dispatcher class with all visual references nullable."""
    from UnityPy.helpers.Tpk import get_typetree_node

    base = clone_node(get_typetree_node(114, version))
    player = get_typetree_node(129, version)
    fields = {node.m_Name: node for node in player.m_Children}
    pointer = next(node for node in base.m_Children if node.m_Name == "m_GameObject")
    children = list(base.m_Children)

    def add_pointer(name: str, target: str):
        node = clone_node(pointer)
        node.m_Name, node.m_Type = name, f"PPtr<{target}>"
        children.append(node)

    add_pointer("_globalOptions", "GlobalOptions")
    for name in ("_initialFadeTime", "_regularFadeTime", "_showTime"):
        node = clone_node(fields["m_SplashScreenOverlayOpacity"])
        node.m_Name = name
        children.append(node)
    add_pointer("_blackCoverImage", "Image")
    images = clone_node(fields["preloadedAssets"])
    images.m_Name = "_gameObjectSplashImages"
    images.m_Children[0].m_Children[1].m_Type = "PPtr<GameObject>"
    children.append(images)
    for name, target in (
        ("_performanceTest", "PerformanceTest"),
        ("_warningDialog", "GameObject"),
        ("_textResourceLoading", "Text"),
        ("_textConnectUs", "Text"),
        ("_textConfirm", "Text"),
    ):
        add_pointer(name, target)
    base.m_Children = children
    return base


def bootstrap_options_schema(version):
    from UnityPy.helpers.Tpk import get_typetree_node

    base = clone_node(get_typetree_node(114, version))
    pointer = next(node for node in base.m_Children if node.m_Name == "m_GameObject")
    children = list(base.m_Children)
    for name, target in (
        ("_globalOptions", "GlobalOptions"),
        ("_logOptions", "DLogOptions"),
        ("_resourceOptions", "ResourceOptions"),
        ("_dbOptions", "DBOptions"),
        ("_audioOptions", "AudioOptions"),
        ("_networkOptions", "NetworkOptions"),
        ("_sdkOptions", "SDKOptions"),
        ("_luaOptions", "LuaOptions"),
        ("_basicUIOptions", "BasicUIOptions"),
        ("_gradingOptions", "GradingOptions"),
    ):
        node = clone_node(pointer)
        node.m_Name, node.m_Type = name, f"PPtr<{target}>"
        children.append(node)
    base.m_Children = children
    return base


def bootstrap_font_schema(version):
    from UnityPy.helpers.Tpk import get_typetree_node

    base = clone_node(get_typetree_node(114, version))
    pointer = clone_node(next(n for n in base.m_Children if n.m_Name == "m_GameObject"))
    pointer.m_Name, pointer.m_Type = "_fontSel", "PPtr<FontSelect>"
    base.m_Children = [*base.m_Children, pointer]
    return base


def font_select_schema(version):
    from UnityPy.helpers.Tpk import get_typetree_node

    base = clone_node(get_typetree_node(114, version))
    player = {node.m_Name: node for node in get_typetree_node(129, version).m_Children}
    language = clone_node(player["m_SplashScreenAnimation"])
    language.m_Name = "_lan"
    fonts = clone_node(player["qualitySettingsNames"])
    fonts.m_Name = "_fonts"
    entry = fonts.m_Children[0].m_Children[1]
    name = clone_node(entry)
    name.m_Name = "name"
    pointer = clone_node(
        next(node for node in base.m_Children if node.m_Name == "m_GameObject")
    )
    pointer.m_Name, pointer.m_Type = "font", "PPtr<Font>"
    entry.m_Type, entry.m_MetaFlag = "TheFont", 0
    entry.m_Children = [name, pointer]
    base.m_Children = [*base.m_Children, language, fonts]

    def set_levels(node, level):
        node.m_Level = level
        for child in node.m_Children:
            set_levels(child, level + 1)

    set_levels(base, 0)
    return clone_node(base)


def include_finish_font(reader, data_root, battle_fonts):
    """Add the original result label font to the offline scene font selector."""
    finish_fonts = next(
        iter(load_unity(reader, data_root / "sharedassets5.assets").files.values())
    )
    finish_selector = finish_fonts.objects[36]
    source_digest = digest(finish_selector.get_raw_data())
    if (
        source_digest
        != "101612efdf3f473dabd783b7bf58cb0dbabd01f881b7824d822c5a65f016f9d3"
    ):
        raise ValueError("战斗字体准备失败：原版 BattleFinishFont 身份改变")
    schema = font_select_schema(finish_fonts.version)
    finish = finish_selector.read_typetree(nodes=schema)
    matches = [entry for entry in finish["_fonts"] if entry["name"] == "AEwide"]
    if len(matches) != 1:
        raise ValueError("战斗字体准备失败：原版结算字体 AEwide 无法唯一定位")
    pointer = matches[0]["font"]
    filename = finish_fonts.externals[pointer["m_FileID"] - 1].path
    if filename != "sharedassets1.assets" or pointer["m_PathID"] != 363:
        raise ValueError("战斗字体准备失败：原版结算字体引用改变")

    selector = battle_fonts.objects[6]
    raw = selector.get_raw_data()
    if digest(raw) != BATTLE_FONT_SELECT_SHA256:
        raise ValueError("战斗字体准备失败：原版 BattleFont 身份改变")
    schema = font_select_schema(battle_fonts.version)
    battle = selector.read_typetree(nodes=schema)
    externals = [entry.path for entry in battle_fonts.externals]
    if battle["_lan"] != finish["_lan"] or externals.count(filename) != 1:
        raise ValueError("战斗字体准备失败：结算字体与战斗字体的语言或外部文件不符")
    battle["_fonts"].append(
        {
            "name": "AEwide",
            "font": {
                "m_FileID": externals.index(filename) + 1,
                "m_PathID": pointer["m_PathID"],
            },
        }
    )
    output = selector.save_typetree(battle, nodes=schema)
    return {
        "operation": "include-original-battle-finish-font",
        "path_id": selector.path_id,
        "type": "FontSelect",
        "font": "AEwide",
        "font_asset": filename,
        "font_path_id": pointer["m_PathID"],
        "source_selector": "sharedassets5.assets/36",
        "source_selector_sha256": source_digest,
        "source_sha256": digest(raw),
        "output_sha256": digest(output),
    }


def battle_collector_schema(version):
    from UnityPy.helpers.Tpk import get_typetree_node

    base = clone_node(get_typetree_node(114, version))
    player = get_typetree_node(129, version)
    array = clone_node(
        next(n for n in player.m_Children if n.m_Name == "qualitySettingsNames")
    )
    array.m_Name = "_extraEffects"
    pointer = clone_node(next(n for n in base.m_Children if n.m_Name == "m_GameObject"))
    pointer.m_Name, pointer.m_Type = "_audioLoader", "PPtr<BattleAudioLoader>"
    base.m_Children = [*base.m_Children, array, pointer]
    return base


def battle_audio_schema(version):
    from UnityPy.helpers.Tpk import get_typetree_node

    base = clone_node(get_typetree_node(114, version))
    player = get_typetree_node(129, version)
    array = clone_node(
        next(n for n in player.m_Children if n.m_Name == "qualitySettingsNames")
    )
    array.m_Name = "_extraUISignals"
    base.m_Children = [*base.m_Children, array]
    return base


def battle_atlas_schema(version):
    from UnityPy.helpers.Tpk import get_typetree_node

    base = clone_node(get_typetree_node(114, version))
    player = get_typetree_node(129, version)
    flag = clone_node(
        next(n for n in player.m_Children if n.m_Name == "runInBackground")
    )
    flag.m_Name = "_enableRuntimeAtlas"
    flag.m_MetaFlag |= 0x4000
    base.m_Children = [*base.m_Children, flag]
    return clone_node(base)


def battle_avg_schema(version):
    base = bootstrap_font_schema(version)
    base.m_Children[-1].m_Name = "_prefab"
    base.m_Children[-1].m_Type = "PPtr<GameObject>"
    return base


def battle_popup_schema(version):
    from UnityPy.helpers.Tpk import get_typetree_node

    base = clone_node(get_typetree_node(114, version))
    pointer = next(n for n in base.m_Children if n.m_Name == "m_GameObject")
    children = list(base.m_Children)
    names = (
        ("_uiCamera", "Camera"),
        ("_blackMask", "UIBlackLoadingPanel"),
        ("_blurShader", "Shader"),
        ("_blurMask", "Image"),
        ("_guidebookPanel", "UIGuidebookPanel"),
        ("_guidebookTextPanel", "UIGuidebookTextPanel"),
        ("_guidebookTextBlurPanel", "UIFadeFloatPanel"),
        ("_panelDialog", "CanvasGroup"),
        ("_transloadingMask", "UITransloadingMask"),
        ("_invisLoadingMask", "UIInvisLoadingMask"),
    )
    for name, target in names:
        node = clone_node(pointer)
        node.m_Name, node.m_Type = name, f"PPtr<{target}>"
        children.append(node)
    player = get_typetree_node(129, version)
    array = clone_node(
        next(n for n in player.m_Children if n.m_Name == "preloadedAssets")
    )
    array.m_Name = "_dialogPrefabs"
    array.m_Children[0].m_Children[1].m_Type = "PPtr<CommonDialog>"
    children.append(array)
    for name, target in (
        ("_dialogContainer", "SafeParentComponent"),
        ("_toast", "UIToast"),
        ("_raycastBlocker", "UIReentrantFloatPanel"),
        ("_reentrantLoadingMask", "UIReentrantFloatPanel"),
        ("_sceneLoadingMask", "CommonLoadingController"),
    ):
        node = clone_node(pointer)
        node.m_Name, node.m_Type = name, f"PPtr<{target}>"
        children.append(node)
    base.m_Children = children
    return base


def scene_hierarchy_objects(scene, gameobject_id):
    """Keep a configured original root, its components, and every child."""
    result = set()
    pending = [gameobject_id]
    while pending:
        identifier = pending.pop()
        if identifier in result:
            raise ValueError("原版界面层级包含重复节点")
        result.add(identifier)
        gameobject = scene.objects[identifier].read_typetree()
        components = [item["component"] for item in gameobject["m_Component"]]
        if any(item["m_FileID"] != 0 for item in components):
            raise ValueError("原版界面组件不属于当前场景")
        result.update(item["m_PathID"] for item in components)
        transform = scene.objects[components[0]["m_PathID"]].read_typetree()
        for child in transform["m_Children"]:
            if child["m_FileID"] != 0:
                raise ValueError("原版界面子节点不属于当前场景")
            child_transform = scene.objects[child["m_PathID"]].read_typetree()
            pending.append(child_transform["m_GameObject"]["m_PathID"])
    return result


def create_bootstrap(reader, data_root: Path):
    from UnityPy.enums import ClassIDType
    from UnityPy.files.ObjectReader import ObjectReader
    from UnityPy.helpers.Tpk import get_typetree_node
    from UnityPy.streams import EndianBinaryReader

    splash_scene = next(iter(load_unity(reader, data_root / "level0").files.values()))
    scene = next(iter(load_unity(reader, data_root / "level4").files.values()))
    splash = splash_scene.objects[78]
    options = scene.objects[286]
    fonts = scene.objects[303]
    driver_schema = bootstrap_driver_schema(scene.version)
    options_schema = bootstrap_options_schema(scene.version)
    font_schema = bootstrap_font_schema(scene.version)
    if splash.read_typetree(nodes=driver_schema)["m_Script"] != {
        "m_FileID": 1,
        "m_PathID": BOOTSTRAP_DRIVER_SCRIPT_ID,
    }:
        raise ValueError("启动场景生成失败：原版调度脚本绑定改变")
    options_data = options.read_typetree(nodes=options_schema)
    if options_data["m_Script"] != {
        "m_FileID": 1,
        "m_PathID": BOOTSTRAP_OPTIONS_SCRIPT_ID,
    }:
        raise ValueError("启动场景生成失败：原版公共配置脚本绑定改变")
    for filename, target, _namespace, _name, _script_id, field in BOOTSTRAP_OPTIONS:
        if options_data[field] != {
            "m_FileID": 4 if filename == "sharedassets0.assets" else 3,
            "m_PathID": target,
        }:
            raise ValueError(f"启动场景生成失败：公共配置引用改变：{field}")
    if fonts.read_typetree(nodes=font_schema)["_fontSel"] != {
        "m_FileID": 5,
        "m_PathID": 6,
    }:
        raise ValueError("启动场景生成失败：原版字体配置引用改变")
    font_file = next(
        iter(load_unity(reader, data_root / "sharedassets4.assets").files.values())
    )
    font_sha = digest(font_file.objects[6].get_raw_data())
    if font_sha != BATTLE_FONT_SELECT_SHA256:
        raise ValueError("启动场景生成失败：原版 FontSelect 对象身份改变")

    collector = scene.objects[301].read_typetree(
        nodes=battle_collector_schema(scene.version)
    )
    audio = scene.objects[304].read_typetree(nodes=battle_audio_schema(scene.version))
    atlas = scene.objects[362].read_typetree(nodes=battle_atlas_schema(scene.version))
    avg = scene.objects[343].read_typetree(nodes=battle_avg_schema(scene.version))
    popup = scene.objects[319].read_typetree(nodes=battle_popup_schema(scene.version))
    if (
        popup["m_Script"] != {"m_FileID": 1, "m_PathID": 9693}
        or popup["_uiCamera"] != {"m_FileID": 0, "m_PathID": 131}
        or popup["_dialogPrefabs"]
        != [
            {"m_FileID": 3, "m_PathID": 4530},
            {"m_FileID": 3, "m_PathID": 4016},
        ]
    ):
        raise ValueError("战斗服务准备失败：原版通用确认框配置改变")
    popup_objects = scene_hierarchy_objects(scene, 58)
    popup_camera_objects = scene_hierarchy_objects(scene, 80)
    loading_objects = scene_hierarchy_objects(scene, 8)
    if 308 not in loading_objects or scene.objects[187].read_typetree()["m_Camera"] != {
        "m_FileID": 0,
        "m_PathID": 128,
    }:
        raise ValueError("战斗加载界面准备失败：原版界面或相机引用改变")
    if (
        avg["m_Script"] != {"m_FileID": 1, "m_PathID": 7645}
        or avg["_prefab"] != {"m_FileID": 3, "m_PathID": 1554}
        or scene.externals[2].path != "sharedassets1.assets"
    ):
        raise ValueError("战斗服务准备失败：原版 AVG 控制器配置改变")
    if collector["_extraEffects"] != [] or collector["_audioLoader"] != {
        "m_FileID": 0,
        "m_PathID": 304,
    }:
        raise ValueError("战斗服务准备失败：原版资源收集配置改变")
    if scene.objects[302].get_raw_data()[32:] != bytes.fromhex(
        "01000000010000000100000000000000"
    ):
        raise ValueError("战斗服务准备失败：原版池管理器配置改变")
    if not atlas["_enableRuntimeAtlas"]:
        raise ValueError("战斗服务准备失败：原版 Atlas 配置改变")
    imported = (
        {
            15,
            110,
            289,
            302,
            303,
            304,
            305,
            14,
            109,
            301,
            68,
            113,
            362,
            79,
            119,
            343,
        }
        | popup_objects
        | popup_camera_objects
        | loading_objects
    )
    source_objects = object_fingerprints(scene)
    originals = [
        {
            "path_id": key,
            "class_id": source_objects[key][0],
            "source_sha256": source_objects[key][1],
            "source_bytes": len(scene.objects[key].get_raw_data()),
            "source_type_id": scene.objects[key].type_id,
        }
        for key in sorted(imported)
    ]
    settings = {
        o.path_id for o in scene.objects.values() if o.class_id in {104, 157, 196}
    }
    if len(settings) != 3:
        raise ValueError("启动场景生成失败：场景设置对象不唯一")
    scene.objects = {
        key: obj for key, obj in scene.objects.items() if key in imported | settings
    }
    scene.name = "level0"
    for gameobject_id, transform_id, components, name in (
        (15, 110, (110, 302, 303, 304, 305, 289), "~PoolManager"),
        (14, 109, (109, 301), "ArkRoguePlayerBattleResources"),
        (68, 113, (113, 362), "ArkRoguePlayerBattleAtlas"),
        (79, 119, (119, 343), "ArkRoguePlayerBattleCommands"),
    ):
        obj = scene.objects[gameobject_id]
        data = obj.read_typetree()
        data.update(
            m_IsActive=False,
            m_Name=name,
            m_Component=[
                {"component": {"m_FileID": 0, "m_PathID": key}} for key in components
            ],
        )
        obj.save_typetree(data)
        obj = scene.objects[transform_id]
        data = obj.read_typetree()
        data["m_Father"] = {"m_FileID": 0, "m_PathID": 0}
        data["m_Children"] = []
        obj.save_typetree(data)

    for root_id, transform_id in ((58, 219), (80, 112)):
        obj = scene.objects[root_id]
        data = obj.read_typetree()
        data["m_IsActive"] = False
        obj.save_typetree(data)
        obj = scene.objects[transform_id]
        data = obj.read_typetree()
        data["m_Father"] = {"m_FileID": 0, "m_PathID": 0}
        obj.save_typetree(data)

    loading_root = scene.objects[8]
    data = loading_root.read_typetree()
    data["m_IsActive"] = False
    loading_root.save_typetree(data)

    driver_type = copy.copy(splash.serialized_type)
    driver_type.script_type_index = len(scene.script_types)
    script = copy.copy(
        splash_scene.script_types[splash.serialized_type.script_type_index]
    )
    script.local_serialized_file_index = 1
    scene.script_types.append(script)
    driver_type_id = len(scene.types)
    scene.types.append(driver_type)
    artificial = {}
    for group, (name, type_id, script_id, schema) in enumerate(
        (
            (
                BOOTSTRAP_DRIVER,
                driver_type_id,
                BOOTSTRAP_DRIVER_SCRIPT_ID,
                driver_schema,
            ),
            (
                BOOTSTRAP_OPTIONS_ROOT,
                options.type_id,
                BOOTSTRAP_OPTIONS_SCRIPT_ID,
                options_schema,
            ),
        )
    ):
        gameobject_id = 1000001 + 3 * group
        artificial[name] = {
            "gameobject": gameobject_id,
            "transform": gameobject_id + 1,
            "behaviour": gameobject_id + 2,
        }
        for offset, class_id, object_type in ((0, 1, 0), (1, 4, 1), (2, 114, type_id)):
            node = (
                schema
                if class_id == 114
                else get_typetree_node(class_id, scene.version)
            )
            data = standard_zero(node)
            if offset == 0:
                data.update(
                    m_Name=name,
                    m_IsActive=True,
                    m_Component=[
                        {
                            "component": {
                                "m_FileID": 0,
                                "m_PathID": gameobject_id + child,
                            }
                        }
                        for child in (1, 2)
                    ],
                )
            else:
                data["m_GameObject"] = {"m_FileID": 0, "m_PathID": gameobject_id}
                if offset == 1:
                    data["m_LocalRotation"]["w"] = 1.0
                    data["m_LocalScale"] = {"x": 1.0, "y": 1.0, "z": 1.0}
                else:
                    data["m_Enabled"] = True
                    data["m_Script"] = {"m_FileID": 1, "m_PathID": script_id}
                    if group == 1:
                        for (
                            filename,
                            target,
                            _namespace,
                            _name,
                            _script_id,
                            field,
                        ) in BOOTSTRAP_OPTIONS:
                            data[field] = {
                                "m_FileID": (
                                    4 if filename == "sharedassets0.assets" else 3
                                ),
                                "m_PathID": target,
                            }
            obj = ObjectReader(
                assets_file=scene,
                reader=EndianBinaryReader(b"", endian="<"),
                path_id=gameobject_id + offset,
                type_id=object_type,
                serialized_type=scene.types[object_type],
                class_id=class_id,
                type=ClassIDType(class_id),
                byte_start=0,
                byte_size=0,
                is_destroyed=None,
                is_stripped=None,
            )
            obj.save_typetree(data, nodes=node)
            scene.objects[obj.path_id] = obj
    unchanged = object_fingerprints(scene)
    for path_id in imported - {8, 14, 15, 58, 68, 79, 80, 109, 110, 112, 113, 119, 219}:
        if unchanged[path_id] != source_objects[path_id]:
            raise ValueError(f"公共界面提取失败：原版对象内容改变：{path_id}")
    return scene, {
        "operation": "generate-independent-battle-bootstrap",
        "type": "Scene",
        "source": "Arknights_Data/level4",
        "source_sha256": file_digest(data_root / "level4"),
        "preserved_setting_ids": sorted(settings),
        "source_object_identities": originals,
        "imported_object_count": len(imported),
        "generated_roots": artificial,
        "battle_service_root": {
            "gameobject": 15,
            "transform": 110,
            "components": {
                "PoolManager": 302,
                "SceneFontHolder": 303,
                "BattleAudioLoader": 304,
                "MaterialManager": 305,
                "BattleInitializer": 289,
            },
            "initial_active": False,
        },
        "collector_root": {
            "gameobject": 14,
            "transform": 109,
            "component": 301,
            "initial_active": False,
            "extra_effects": collector["_extraEffects"],
            "audio_loader": collector["_audioLoader"],
        },
        "atlas_root": {
            "gameobject": 68,
            "transform": 113,
            "component": 362,
            "initial_active": False,
            "enable_runtime_atlas": atlas["_enableRuntimeAtlas"],
        },
        "avg_root": {
            "gameobject": 79,
            "transform": 119,
            "component": 343,
            "initial_active": False,
            "controller_prefab": avg["_prefab"],
            "consumer": "BattlePluginExternalHost.OnGameInit registers battle command checkers",
        },
        "popup_root": {
            "gameobject": 58,
            "transform": 219,
            "component": 319,
            "initial_active": False,
            "dialog_prefabs": popup["_dialogPrefabs"],
            "hierarchy_objects": sorted(popup_objects),
            "camera_objects": sorted(popup_camera_objects),
            "consumer": "UIAutoBattlePanel.EventOnExitAutoBattle calls UIPopupWindow.ShowDialog<UIJudgeDialog>",
        },
        "loading_root": {
            "gameobject": 8,
            "component": 308,
            "camera": 128,
            "initial_active": False,
            "hierarchy_objects": sorted(loading_objects),
        },
        "original_audio_ui_signals": audio["_extraUISignals"],
        "font_select_sha256": font_sha,
        "activation_owner": "Player host: SetInParams, then battle service root, font validation, Atlas, AVG, and ResourceCollector",
        "source_type_and_script_order_preserved": True,
        "source_external_paths_preserved": [entry.path for entry in scene.externals],
        "db_options_table_references": {
            "file": "sharedassets1.assets",
            "path_id": 3541,
            "original_table_reference_count": 61,
            "required_tables": BOOTSTRAP_TABLES,
        },
        "client_loader_included": False,
        "original_common_dialogs_included": True,
        "bootstrap_event_system_included": False,
        "map_event_system_source": "Original A/B map scenes each include an active EventSystem and StandaloneInputModule",
    }


def rename_bootstrap_scene(serialized) -> dict:
    obj = next(obj for obj in serialized.objects.values() if obj.class_id == 141)
    data = obj.read_typetree()
    before = list(data["scenes"])
    data["scenes"] = [BOOTSTRAP_SCENE, *before[1:]]
    obj.save_typetree(data)
    return {
        "type": "BuildSettings",
        "path_id": obj.path_id,
        "operation": "set-independent-bootstrap-at-index-zero",
        "bootstrap_scene": BOOTSTRAP_SCENE,
        "scene_count": len(before),
        "remaining_scene_indices_unchanged": True,
    }


def db_options_schema(version):
    from UnityPy.helpers.Tpk import get_typetree_node

    base = clone_node(get_typetree_node(114, version))
    player = get_typetree_node(129, version)
    integer = next(n for n in player.m_Children if n.m_Name == "defaultScreenWidth")
    children = list(base.m_Children)
    for name in ("mode", "defaultEncryptType", "excelEncryptType"):
        node = clone_node(integer)
        node.m_Name = name
        children.append(node)
    tables = clone_node(
        next(n for n in player.m_Children if n.m_Name == "preloadedAssets")
    )
    tables.m_Name = "tableAssets"
    tables.m_Children[0].m_Children[1].m_Type = "PPtr<AbstractTable>"
    children.append(tables)
    base.m_Children = children
    return base


def validate_bootstrap_options(reader, data_root: Path) -> None:
    scripts = next(
        iter(load_unity(reader, data_root / "globalgamemanagers.assets").files.values())
    )
    for filename, path_id, namespace, name, script_id, _field in BOOTSTRAP_OPTIONS:
        assets = next(iter(load_unity(reader, data_root / filename).files.values()))
        obj = assets.objects[path_id]
        if obj.class_id != 114:
            raise ValueError(f"公共配置准备失败：{filename}/{path_id} 不是脚本对象")
        # Only the base fields are needed to verify an unmodified configuration's identity.
        data = obj.read_typetree(check_read=False)
        script_pointer = data["m_Script"]
        script_file = assets.externals[script_pointer["m_FileID"] - 1].path
        script = scripts.objects[script_id].read_typetree()
        if (
            data["m_Name"] != name
            or script_file != "globalgamemanagers.assets"
            or script_pointer["m_PathID"] != script_id
            or script["m_Namespace"] != namespace
            or script["m_ClassName"] != name
            or script["m_AssemblyName"]
            != (
                "Torappu.Common.dll"
                if name in {"ResourceOptions", "GlobalOptions"}
                else "Assembly-CSharp.dll"
            )
        ):
            raise ValueError(f"公共配置准备失败：{filename}/{path_id} 原版身份改变")
        if name == "DBOptions":
            data = obj.read_typetree(nodes=db_options_schema(assets.version))
            if len(data["tableAssets"]) != 61:
                raise ValueError("公共配置准备失败：DBOptions 原版表配置引用数量改变")
            for table, target in BOOTSTRAP_TABLES.items():
                pointer = {"m_FileID": 0, "m_PathID": target}
                if data["tableAssets"].count(pointer) != 1:
                    raise ValueError(
                        f"公共配置准备失败：DBOptions 缺少唯一 {table} 配置"
                    )
                config = assets.objects[target].read_typetree(check_read=False)
                config_script = scripts.objects[
                    config["m_Script"]["m_PathID"]
                ].read_typetree()
                if config_script["m_ClassName"] != table:
                    raise ValueError(f"公共配置准备失败：{table} 原版脚本身份改变")


def host_player_settings(stock, quality_names: list[str]) -> dict:
    """Use standard Unity defaults and this project's identity, never a template blob."""
    if len(stock.m_Children) != 154:
        raise ValueError("独立 PlayerSettings 生成失败：目标标准字段集合改变")
    settings = standard_zero(stock)
    true_defaults = (
        "m_MTRendering "
        "iosAllowHTTPDownload allowedAutorotateToPortrait "
        "allowedAutorotateToPortraitUpsideDown allowedAutorotateToLandscapeRight "
        "allowedAutorotateToLandscapeLeft useOSAutorotation use32BitDisplayBuffer "
        "androidStartInFullscreen androidRenderOutsideSafeArea androidUseSwappy "
        "macRetinaSupport runInBackground usePlayerLog useFlipModelSwapchain "
        "visibleInBackground allowFullscreenSwitch vulkanEnableCommandBufferRecycling "
        "m_HolographicPauseOnTrackingLoss xboxOneDisableKinectGpuReservation "
        "xboxOneEnable7thCore enableOpenGLProfilerGPURecorders forceSRGBBlit"
    ).split()
    for name in true_defaults:
        settings[name] = True
    settings.update(
        {
            "defaultScreenOrientation": 4,
            "targetDevice": 2,
            "accelerometerFrequency": 60,
            "m_SplashScreenBackgroundColor": {
                "r": 31 / 255,
                "g": 31 / 255,
                "b": 32 / 255,
                "a": 1.0,
            },
            "m_SplashScreenOverlayOpacity": 1.0,
            "m_SplashScreenAnimation": 1,
            "m_SplashScreenLogoStyle": 1,
            "m_SplashScreenBackgroundAnimationZoom": 1.0,
            "m_SplashScreenLogoAnimationZoom": 1.0,
            "m_SplashScreenBackgroundLandscapeAspect": 1.0,
            "m_SplashScreenBackgroundPortraitAspect": 1.0,
            "defaultScreenWidthWeb": 960,
            "defaultScreenHeightWeb": 600,
            "m_StackTraceTypes": [1] * 6,
            "iosShowActivityIndicatorOnLoading": -1,
            "androidShowActivityIndicatorOnLoading": -1,
            "androidDefaultWindowWidth": 1920,
            "androidDefaultWindowHeight": 1080,
            "androidMinimumWindowWidth": 400,
            "androidMinimumWindowHeight": 300,
            "androidFullscreenMode": 1,
            "androidAutoRotationBehavior": 1,
            "macAppStoreCategory": "public.app-category.games",
            "xboxOneXResolution": 3,
            "xboxOneLoggingLevel": 1,
            "switchQueueCommandMemory": 1048576,
            "switchQueueControlMemory": 16384,
            "switchQueueComputeMemory": 262144,
            "switchNVNShaderPoolsGranularity": 33554432,
            "switchNVNDefaultPoolsGranularity": 16777216,
            "switchNVNOtherPoolsGranularity": 16777216,
            "switchMaxWorkerMultiple": 8,
            "vulkanNumSwapchainBuffers": 3,
            "m_ColorGamuts": [0],
            "targetPixelDensity": 30,
            "androidSupportedAspectRatio": 1,
            "androidMaxAspectRatio": 2.1,
        }
    )
    for name in (
        "m_SplashScreenBackgroundLandscapeUvs",
        "m_SplashScreenBackgroundPortraitUvs",
    ):
        settings[name].update(width=1.0, height=1.0)
    settings["m_SupportedAspectRatios"] = {
        name: True for name in settings["m_SupportedAspectRatios"]
    }
    settings.update(
        {
            "productGUID": {
                f"data[{i}]": int.from_bytes(
                    HOST_PRODUCT_GUID[i * 4 : i * 4 + 4], "little"
                )
                for i in range(4)
            },
            "AID": {f"bytes[{i}]": value for i, value in enumerate(HOST_PRODUCT_GUID)},
            "companyName": "ArkRogue",
            "productName": "ArkRogue",
            "projectName": "ArkRoguePlayer",
            "bundleVersion": "0.1.0",
            "defaultScreenWidth": 1280,
            "defaultScreenHeight": 720,
            "defaultIsNativeResolution": False,
            "fullscreenMode": 3,
            "resizableWindow": True,
            # 原版战斗指针使用旧输入接口，快捷键使用 Unity Input System。
            "activeInputHandler": 2,
            "submitAnalytics": False,
            "cloudEnabled": False,
            "m_ShowUnitySplashScreen": False,
            "m_ShowUnitySplashLogo": False,
            "qualitySettingsNames": quality_names,
        }
    )
    if set(settings) != {child.m_Name for child in stock.m_Children}:
        raise ValueError("独立 PlayerSettings 生成失败：出现标准定义外的字段")
    return settings


def generate_host_settings(serialized) -> dict:
    from UnityPy.helpers.Tpk import get_typetree_node

    players = [o for o in serialized.objects.values() if o.class_id == 129]
    qualities = [o for o in serialized.objects.values() if o.class_id == 47]
    if len(players) != 1 or len(qualities) != 1:
        raise ValueError("独立 PlayerSettings 生成失败：核心设置对象不唯一")
    obj = players[0]
    quality = qualities[0].read_typetree()
    names = [entry["name"] for entry in quality["m_QualitySettings"]]
    stock = get_typetree_node(129, serialized.version)
    original = obj.get_raw_data()
    settings = host_player_settings(stock, names)
    output = obj.save_typetree(settings, nodes=stock)
    obj.serialized_type.old_type_hash = bytes.fromhex(PLAYER_SETTINGS_TYPE_HASH)
    return {
        "path_id": obj.path_id,
        "type": "PlayerSettings",
        "operation": "generate-independent-host-settings",
        "source_bytes": len(original),
        "source_sha256": digest(original),
        "output_bytes": len(output),
        "output_sha256": digest(output),
        "product_guid": HOST_PRODUCT_GUID.hex(),
        "company_name": settings["companyName"],
        "product_name": settings["productName"],
        "window": [1280, 720],
        "unity_splash_enabled": False,
        "backend": "IL2CPP, selected by the separate Player host",
        "quality_names_from_original_quality_settings": names,
        "standard_type_hash": PLAYER_SETTINGS_TYPE_HASH,
        "standard_defaults_source": "Unity 2021.3.39f1 typed field/default facts, not a copied object or template file",
    }


def convert_serialized(serialized, original_camera, stock_camera) -> list[dict]:
    supported_version = serialized.unity_version == UNITY_VERSION or (
        serialized.name == "unity default resources"
        and serialized.unity_version == "2021.3.38f1"
        and not any(t.class_id == 20 for t in serialized.types)
    )
    if not supported_version or serialized.header.version != 22:
        raise ValueError(
            f"序列化兼容失败：{serialized.name} 不是已核对的 Unity {UNITY_VERSION}/格式22"
        )
    from UnityPy.helpers.Tpk import get_typetree_node

    for typ in serialized.types:
        if typ.class_id in {20, 114} or typ.node is None:
            continue
        stock = get_typetree_node(typ.class_id, serialized.version)
        if node_shape(typ.node) != node_shape(stock):
            raise ValueError(
                f"序列化兼容失败：{serialized.name} 的 {typ.node.m_Type} "
                "与标准类型定义不同，需要针对该实际类型补充适配"
            )
    converted = (
        [generate_host_settings(serialized), rename_bootstrap_scene(serialized)]
        if serialized.name == "globalgamemanagers"
        else []
    )
    for obj in serialized.objects.values():
        if obj.class_id != 20:
            continue
        typ = obj.serialized_type
        if typ is None or typ.old_type_hash != original_camera.old_type_hash:
            raise ValueError(
                f"Camera 转换失败：{serialized.name}/{obj.path_id} 类型身份不符"
            )
        source_node = typ.node or original_camera.node
        if node_shape(source_node) != node_shape(original_camera.node):
            raise ValueError(f"Camera 转换失败：{serialized.name} 的原版字段定义不同")
        source_data = obj.get_raw_data()
        data = obj.read_typetree(nodes=source_node)
        converted_data = obj.save_typetree(data, nodes=stock_camera)
        converted.append(
            {
                "path_id": obj.path_id,
                "type": "Camera",
                "source_bytes": len(source_data),
                "output_bytes": len(converted_data),
                "source_sha256": digest(source_data),
                "output_sha256": digest(converted_data),
                "removed_fields": sorted(CAMERA_FIELDS),
            }
        )
    if converted:
        for typ in serialized.types:
            if typ.class_id == 20:
                typ.node = stock_camera
    return converted


@dataclass
class RawBundleEntry:
    """Give the bundle writer unchanged entry bytes without reserializing them."""

    flags: int
    data: bytes

    def save(self) -> bytes:
        return self.data


def serialized_metadata_identity(scene) -> tuple:
    return (
        [
            (t.class_id, t.script_type_index, t.old_type_hash, t.script_id)
            for t in scene.types
        ],
        [
            (s.local_serialized_file_index, s.local_identifier_in_file)
            for s in scene.script_types
        ],
        [(e.path, e.guid, e.type) for e in scene.externals],
    )


def verify_serialized(output, expected: dict, expected_externals: list[str]) -> None:
    if object_fingerprints(output) != expected:
        raise ValueError(f"重读校验失败：{output.name} 对象身份或内容改变")
    if [entry.path for entry in output.externals] != expected_externals:
        raise ValueError(f"重读校验失败：{output.name} 外部引用改变")
    schemas = {
        1000003: bootstrap_driver_schema,
        1000006: bootstrap_options_schema,
        301: battle_collector_schema,
        303: bootstrap_font_schema,
        304: battle_audio_schema,
        362: battle_atlas_schema,
        343: battle_avg_schema,
        319: battle_popup_schema,
    }
    for obj in output.objects.values():
        if output.name == "level0" and obj.path_id in schemas:
            data = obj.read_typetree(nodes=schemas[obj.path_id](output.version))
            if obj.path_id == 1000006:
                for (
                    filename,
                    target,
                    _namespace,
                    _name,
                    _script_id,
                    field,
                ) in BOOTSTRAP_OPTIONS:
                    if data[field] != {
                        "m_FileID": 4 if filename == "sharedassets0.assets" else 3,
                        "m_PathID": target,
                    }:
                        raise ValueError(
                            f"战斗启动场景重读失败：公共配置引用错误：{field}"
                        )
            elif obj.path_id == 301:
                if data["_extraEffects"] != [] or data["_audioLoader"] != {
                    "m_FileID": 0,
                    "m_PathID": 304,
                }:
                    raise ValueError("战斗启动场景重读失败：收集器丢失原版音频引用")
            elif obj.path_id == 303:
                if data["_fontSel"] != {"m_FileID": 5, "m_PathID": 6}:
                    raise ValueError("战斗启动场景重读失败：字体配置引用改变")
            elif obj.path_id == 362 and not data["_enableRuntimeAtlas"]:
                raise ValueError("战斗启动场景重读失败：Atlas 原版配置改变")
            elif obj.path_id == 343 and data["_prefab"] != {
                "m_FileID": 3,
                "m_PathID": 1554,
            }:
                raise ValueError("战斗启动场景重读失败：AVG 控制器引用改变")
            elif obj.path_id == 319 and (
                data["_uiCamera"] != {"m_FileID": 0, "m_PathID": 131}
                or data["_dialogPrefabs"]
                != [
                    {"m_FileID": 3, "m_PathID": 4530},
                    {"m_FileID": 3, "m_PathID": 4016},
                ]
            ):
                raise ValueError("战斗启动场景重读失败：原版确认框或相机引用改变")
            elif obj.path_id == 1000003:
                for name, value in data.items():
                    if name not in {
                        "m_GameObject",
                        "m_Enabled",
                        "m_Script",
                        "m_Name",
                    } and value not in (0, 0.0, [], {"m_FileID": 0, "m_PathID": 0}):
                        raise ValueError("战斗启动场景重读失败：驱动引用原版开场内容")
        elif (
            obj.class_id == 20
            or output.name == "globalgamemanagers"
            or (output.name == "level0" and obj.class_id != 114)
        ):
            obj.read_typetree()
    if output.name == "sharedassets4.assets":
        selector = output.objects[6].read_typetree(
            nodes=font_select_schema(output.version)
        )
        if [
            entry["font"] for entry in selector["_fonts"] if entry["name"] == "AEwide"
        ] != [{"m_FileID": 4, "m_PathID": 363}] or output.externals[
            3
        ].path != "sharedassets1.assets":
            raise ValueError("战斗字体重读失败：原版 AEwide 引用不符")
    if output.name != "level0":
        return
    popup_objects = scene_hierarchy_objects(output, 58)
    popup_camera_objects = scene_hierarchy_objects(output, 80)
    loading_objects = scene_hierarchy_objects(output, 8)
    core = {14, 15, 68, 79, 109, 110, 113, 119, 289, 301, 302, 303, 304, 305, 343, 362}
    settings = {
        o.path_id for o in output.objects.values() if o.class_id in {104, 157, 196}
    }
    generated = set(range(1000001, 1000007))
    if (
        set(output.objects)
        != core
        | settings
        | generated
        | popup_objects
        | popup_camera_objects
        | loading_objects
    ):
        raise ValueError("战斗启动场景重读失败：对象范围改变")
    for root_id, transform_id in ((58, 219), (80, 112)):
        if output.objects[root_id].read_typetree()["m_IsActive"] or output.objects[
            transform_id
        ].read_typetree()["m_Father"] != {"m_FileID": 0, "m_PathID": 0}:
            raise ValueError("战斗启动场景重读失败：原版确认框根未独立或提前激活")
    if output.objects[8].read_typetree()["m_IsActive"] or output.objects[
        106
    ].read_typetree()["m_Father"] != {"m_FileID": 0, "m_PathID": 0}:
        raise ValueError("战斗加载界面重读失败：原版界面根未独立或提前激活")
    for go_id, tr_id, components in (
        (15, 110, (110, 302, 303, 304, 305, 289)),
        (14, 109, (109, 301)),
        (68, 113, (113, 362)),
        (79, 119, (119, 343)),
    ):
        go = output.objects[go_id].read_typetree()
        tr = output.objects[tr_id].read_typetree()
        if (
            go["m_IsActive"]
            or tr["m_Father"] != {"m_FileID": 0, "m_PathID": 0}
            or tr["m_Children"] != []
            or go["m_Component"]
            != [{"component": {"m_FileID": 0, "m_PathID": key}} for key in components]
        ):
            raise ValueError(
                "战斗启动场景重读失败：原版服务根不是初始禁用的独立完整配置"
            )
    if output.objects[302].get_raw_data()[32:] != bytes.fromhex(
        "01000000010000000100000000000000"
    ):
        raise ValueError("战斗启动场景重读失败：池管理配置改变")


def _copy_with_digest(source: Path, target: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with os_path(source).open("rb") as incoming, os_path(target).open("wb") as outgoing:
        for block in iter(lambda: incoming.read(4 * 1024 * 1024), b""):
            digest.update(block)
            outgoing.write(block)
            size += len(block)
    return digest.hexdigest(), size


def prepare_unity_file(
    reader,
    source: Path,
    target: Path,
    schemas,
    *,
    verify_roundtrip: bool = False,
    source_bytes: bytes | None = None,
) -> dict:
    from UnityPy.files import BundleFile, SerializedFile

    bootstrap = None
    if source.name == "level0":
        root, bootstrap = create_bootstrap(reader, source.parent)
    else:
        if source_bytes is None:
            environment = load_unity(reader, source)
        else:
            environment = reader.Environment()
            environment.load_file(source_bytes, name=source.name)
        root = next(iter(environment.files.values()))
    must_verify = (
        verify_roundtrip
        or bootstrap is not None
        or source.name == "sharedassets4.assets"
    )
    expected = {}
    converted = []
    bundle = isinstance(root, BundleFile)
    entries = root.files if bundle else {root.name: root}
    for name, entry in list(entries.items()):
        if isinstance(entry, SerializedFile):
            changes = convert_serialized(entry, *schemas)
            if not bundle and source.name == "sharedassets4.assets":
                changes.append(include_finish_font(reader, source.parent, entry))
            if bootstrap is not None:
                changes.insert(0, bootstrap)
            converted.extend({"serialized_file": name, **c} for c in changes)
            if must_verify:
                expected[name] = (
                    object_fingerprints(entry),
                    [external.path for external in entry.externals],
                )
            if bundle:
                raw = entry.save() if changes else entry.reader.bytes
                entries[name] = RawBundleEntry(entry.flags, raw)
    if bundle:
        source_flags = {
            "header": int(root.dataflags),
            "blocks": int(root._block_info_flags),
        }
        if root.signature != "UnityFS":
            raise ValueError(f"资源包兼容失败：{source} 不是已核对的 UnityFS")
        # LZ4AK uses compression ID4. Standard Player receives ordinary ID2.
        needs_repack = bool(converted) or (
            source_flags["header"] & 63 not in {0, 1, 2, 3}
            or source_flags["blocks"] & 63 not in {0, 1, 2, 3}
        )
        if needs_repack:
            saved = root.save(packer="lz4")
            os_path(target).write_bytes(saved)
            output_sha256 = hashlib.sha256(saved).hexdigest()
            output_bytes = len(saved)
        elif source_bytes is None:
            output_sha256, output_bytes = _copy_with_digest(source, target)
        else:
            os_path(target).write_bytes(source_bytes)
            output_sha256, output_bytes = digest(source_bytes), len(source_bytes)
        if must_verify:
            check = next(iter(load_unity(reader, target).files.values()))
            if check.dataflags & 63 not in {
                0,
                1,
                2,
                3,
            } or check._block_info_flags & 63 not in {0, 1, 2, 3}:
                raise ValueError(f"资源包重读失败：{target} 仍含非标准压缩标记")
            if set(check.files) != set(entries):
                raise ValueError(f"资源包重读失败：{target} 的包内文件集合改变")
            for name, (objects, externals) in expected.items():
                verify_serialized(check.files[name], objects, externals)
            for name in set(entries) - set(expected):
                if entries[name].bytes != check.files[name].bytes:
                    raise ValueError(f"资源包重读失败：{target}/{name} 辅助数据改变")
        return {
            "kind": "unityfs",
            "source_compression_flags": source_flags,
            "repacked_standard_lz4": needs_repack,
            "object_conversions": converted,
            "serialized_files_verified": len(expected) if must_verify else 0,
            "output_sha256": output_sha256,
            "output_bytes": output_bytes,
        }
    if not isinstance(root, SerializedFile):
        raise ValueError(f"序列化兼容失败：{source} 格式未识别")
    if converted:
        saved = root.save()
        os_path(target).write_bytes(saved)
        output_sha256 = hashlib.sha256(saved).hexdigest()
        output_bytes = len(saved)
    else:
        output_sha256, output_bytes = _copy_with_digest(source, target)
    if must_verify:
        check = next(iter(load_unity(reader, target).files.values()))
        verify_serialized(check, *next(iter(expected.values())))
        if bootstrap is not None and serialized_metadata_identity(
            check
        ) != serialized_metadata_identity(root):
            raise ValueError("公共界面重读失败：类型、脚本或外部引用的内容与顺序改变")
    return {
        "kind": "serialized",
        "object_conversions": converted,
        "serialized_files_verified": 1 if must_verify else 0,
        "output_sha256": output_sha256,
        "output_bytes": output_bytes,
    }


def prepare_offline_hot_update_list(
    materials: Path, staging: Path, records: list[dict]
) -> None:
    prefix = "Arknights_Data/PersistentData/Bundles/"
    relative = prefix + "hot_update_list.json"
    source = json.loads(safe_path(materials / "client", relative).read_bytes())
    if (
        source["versionId"]
        != json.loads((materials / "manifest.json").read_bytes())["hot_update_version"]
    ):
        raise ValueError("离线热更清单准备失败：来源版本与固定材料不符")
    source_entries = source["abInfos"]
    if len({entry["name"] for entry in source_entries}) != len(source_entries):
        raise ValueError("离线热更清单准备失败：来源包含重复包名")
    packages = {
        row["path"][len(prefix) :]: row
        for row in records
        if row["path"].startswith(prefix)
        and PurePosixPath(row["path"]).suffix in {".ab", ".bin", ".idx"}
    }
    selected, changes = [], []
    for ordinal, entry in enumerate(source_entries):
        package = packages.get(entry["name"])
        if package is None:
            continue
        target = safe_path(staging, package["path"])
        if os_path(target).stat().st_size != package["output_bytes"]:
            raise ValueError(f"离线热更清单准备失败：已准备包尺寸改变：{entry['name']}")
        selected.append({**entry, "abSize": package["output_bytes"]})
        changes.append(
            {
                "source_ordinal": ordinal,
                "name": entry["name"],
                "cat": entry.get("cat", 0),
                "source_ab_size": entry["abSize"],
                "output_ab_size": package["output_bytes"],
                "size_changed": entry["abSize"] != package["output_bytes"],
                "output_sha256": package["output_sha256"],
            }
        )
    selected_names = {entry["name"] for entry in selected}
    if selected_names != set(packages):
        raise ValueError("离线热更清单准备失败：已准备持久包没有对应的原始 ABInfo")
    index_entries = [
        entry for entry in selected if entry["name"] == source["manifestName"]
    ]
    if len(index_entries) != 1 or index_entries[0].get("cat") != 1:
        raise ValueError("离线热更清单准备失败：当前完整索引缺少原始 cat=1 条目")
    streaming_relative = (
        "Arknights_Data/StreamingAssets/AB/Windows/hot_update_list.json"
    )
    streaming = json.loads(safe_path(staging, streaming_relative).read_bytes())
    base_initial = {
        entry["name"] for entry in streaming["abInfos"] if entry.get("cat") == 1
    }
    original_initial = {
        entry["name"] for entry in source_entries if entry.get("cat") == 1
    } - base_initial
    selected_initial = {
        entry["name"] for entry in selected if entry.get("cat") == 1
    } - base_initial
    converted = {**source, "abInfos": selected}
    output = safe_path(staging, relative)
    from arkrogue.assets.conversion.store import atomic_json

    atomic_json(output, converted)
    reread = json.loads(os_path(output).read_bytes())
    if reread != converted or any(
        reread[key] != value for key, value in source.items() if key != "abInfos"
    ):
        raise ValueError("离线热更清单重读失败：版本或其他顶层内容改变")
    for entry, change in zip(reread["abInfos"], changes, strict=True):
        original = source_entries[change["source_ordinal"]]
        if {**entry, "abSize": original["abSize"]} != original:
            raise ValueError(f"离线热更清单重读失败：原始字段改变：{entry['name']}")
    record = next(row for row in records if row["path"] == relative)
    record.update(
        {
            "kind": "offline_selected_hot_update_manifest",
            "output_sha256": file_digest(output),
            "output_bytes": os_path(output).stat().st_size,
            "operation": "select-prepared-persistent-files-and-update-abSize",
            "scope": "prepared persistent bundles and the byte-identical complete current idx",
            "source_entry_count": len(source_entries),
            "selected_entry_count": len(selected),
            "omitted_entry_count": len(source_entries) - len(selected),
            "source_digest_fields_preserved": True,
            "source_digest_fields_describe": "Original official MD5/hash fields, not converted package digests; output SHA-256 is recorded separately.",
            "selected_entries": changes,
            "initial_package_check": {
                "rule": "Current cat=1 names minus original streaming cat=1 names; file existence and converted abSize only.",
                "original_initial_names": sorted(original_initial),
                "selected_initial_names": sorted(selected_initial),
                "omitted_unprepared_initial_names": sorted(
                    original_initial - selected_initial
                ),
                "files_exist_and_sizes_match": True,
                "runtime_invoked": False,
            },
        }
    )


def selection_digest(paths: set[str]) -> str:
    return digest(
        json.dumps(sorted(paths), ensure_ascii=False, separators=(",", ":")).encode()
    )


def select_content_rows(manifest: dict, selected_paths: set[str] | None) -> list[dict]:
    available = {row["path"] for row in manifest["files"]}
    if selected_paths is not None and selected_paths - available:
        raise ValueError(
            f"所选文件不属于固定清单：{sorted(selected_paths - available)}"
        )
    return [
        row
        for row in manifest["files"]
        if content_file(row["path"])
        and (selected_paths is None or row["path"] in selected_paths)
    ]


def conversion_inputs(
    relative, files, *, has_camera_conversion=False, camera_digest=None
):
    """Additional original inputs read by the per-file converter."""
    path = PurePosixPath(relative)
    names = ()
    if path.name == "level0":
        names = ("Arknights_Data/level4", "Arknights_Data/sharedassets4.assets")
    elif path.name == "sharedassets4.assets":
        names = ("Arknights_Data/sharedassets5.assets",)
    inputs = {name: files[name]["sha256"] for name in names}
    if has_camera_conversion:
        if not camera_digest:
            raise ValueError("缺少 Camera 转换结构摘要")
        inputs["camera_schema"] = camera_digest
    return inputs


def configure_shared_reader(python_tools, codec_source):
    from arkrogue.materials.formats.unity_reader import configure_reader

    return configure_reader(python_tools, codec_source)


def prepare(
    materials: Path,
    python_tools: Path,
    codec_source: Path,
    selected_paths: set[str] | None = None,
    progress=None,
    verifier=None,
    reclaim=None,
    *,
    checkpoint=None,
    conversion_session=None,
    preparation_metrics=None,
    source_map=None,
) -> Path:
    from arkrogue.assets.conversion.store import prepare_shared

    return prepare_shared(
        materials,
        python_tools,
        codec_source,
        selected_paths,
        progress,
        sys.modules[__name__],
        verifier=verifier,
        reclaim=reclaim,
        checkpoint=checkpoint,
        conversion_session=conversion_session,
        preparation_metrics=preparation_metrics,
        source_map=source_map,
    )
