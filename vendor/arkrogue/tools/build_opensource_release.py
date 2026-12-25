"""Build the Windows x64 CLI ZIP from verified, explicitly listed inputs."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from check_opensource_hygiene import ROOT, check_tree, source_paths

if __package__ in (None, ""):
    sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from arkrogue.spec.topics.registry import list_topics
from arkrogue.core.wire_ids import RUNTIME_PROFILE

COMPATIBILITY = ROOT / "src/arkrogue/materials/compatibility.json"


PROFILE = ROOT / "src/arkrogue/release/profile.json"
DEFAULT_MINHOOK = ROOT / ".local/installation/minhook/minhook-1.3.4"
ROOT_FILES = {
    ".gitattributes",
    ".gitignore",
    "ARCHITECTURE.md",
    "LICENSE",
    "NOTICE",
    "pyproject.toml",
    "README.md",
    "README.en.md",
    "THIRD_PARTY.md",
    "arkrogue.cmd",
    "arkrogue-ui.cmd",
    "arkr.cmd",
}
SOURCE_DIRS = (
    ".github/",
    "src/arkrogue/",
    "schemas/",
    "tools/",
    "docs/",
    "examples/",
    "skills/",
    "unity_player_template/",
)
FORBIDDEN_NAMES = {
    "unityplayer.dll",
    "baselib.dll",
    "unitycrashhandler64.exe",
    "gameassembly.dll",
    "arknights.exe",
    "global-metadata.dat",
    "fmod.dll",
    "fmodl.dll",
}
DISALLOWED_PACKAGE_SUFFIXES = {".iobj", ".ipdb", ".pdb"}
MINHOOK_BUILD_SUFFIXES = DISALLOWED_PACKAGE_SUFFIXES | {
    ".obj",
    ".lib",
    ".exp",
    ".dll",
    ".exe",
    ".ilk",
    ".pch",
    ".tlog",
}
MINHOOK_REQUIRED_FILES = (
    "LICENSE.txt",
    "include/MinHook.h",
    "src/buffer.c",
    "src/hook.c",
    "src/trampoline.c",
    "src/hde/hde64.c",
)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verified(path, expected):
    if digest(path) != expected:
        raise ValueError(f"依赖 SHA-256 不匹配：{path.name}")
    return path


def _install_python(package, cache, profile):
    embedded = verified(
        cache / f"python-{profile['python_version']}-embed-amd64.zip",
        profile["python_sha256"],
    )
    with ZipFile(embedded) as archive:
        archive.extractall(package / "python")
    (package / "python/python312._pth").write_text(
        "python312.zip\n.\n../src\n../dependencies/python-tools\nimport site\n",
        encoding="ascii",
    )
    wheels = json.loads((ROOT / "src/arkrogue/release/wheels.json").read_bytes())
    paths = [
        str(verified(cache / "wheels" / name, sha)) for name, sha in wheels.items()
    ]
    dependencies = package / "dependencies/python-tools"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-index",
            "--no-deps",
            "--no-compile",
            "--target",
            str(dependencies),
            *paths,
        ],
        check=True,
    )
    for path in dependencies.rglob("*"):
        if path.is_file() and path.suffix.lower() in DISALLOWED_PACKAGE_SUFFIXES:
            path.unlink()
    # UnityPy imports its optional audio exporter during package initialization.
    converter = dependencies / "UnityPy/export/AudioClipConverter.py"
    source = converter.read_text(encoding="utf-8")
    import_line, call = "\nimport fmod_toolkit\n", "    return fmod_toolkit.raw_to_wav("
    if source.count(import_line) != 1 or source.count(call) != 1:
        raise ValueError("UnityPy 音频扩展结构与锁定版本不符")
    converter.write_text(
        source.replace(import_line, "\n").replace(
            call, "    import fmod_toolkit\n\n" + call
        ),
        encoding="utf-8",
    )


def _copy(package, source, relative):
    target = package / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def _ignore_minhook_build_files(directory, names):
    ignored = []
    for name in names:
        path = Path(directory) / name
        if (
            name.lower() in {".git", ".vs"}
            or path.suffix.lower() in MINHOOK_BUILD_SUFFIXES
        ):
            ignored.append(name)
        elif path.is_symlink() or path.is_junction():
            raise ValueError(f"MinHook 源码目录包含文件系统链接：{path}")
    return ignored


def _stage_minhook_source(package, minhook_source, profile):
    spec = profile["minhook"]
    name = f"minhook-{spec['version']}"
    relative = f"dependencies/sources/{name}"
    target = package / relative
    if minhook_source.is_file() and minhook_source.suffix.lower() == ".zip":
        # Extract only the pinned upstream archive.
        with ZipFile(
            verified(minhook_source, spec["source_archive_sha256"])
        ) as archive:
            archive.extractall(target.parent)
    elif minhook_source.is_dir():
        if minhook_source.is_symlink() or minhook_source.is_junction():
            raise ValueError(f"请指定实际的 MinHook 源码目录：{minhook_source}")
        shutil.copytree(minhook_source, target, ignore=_ignore_minhook_build_files)
    else:
        raise ValueError(f"找不到 MinHook 源码目录或 ZIP：{minhook_source}")

    for name in MINHOOK_REQUIRED_FILES:
        if not (target / name).is_file():
            raise ValueError(f"MinHook 源码缺少必需文件：{name}")
    verified(
        target / "LICENSE.txt",
        digest(ROOT / "src/arkrogue/player/native/licenses/minhook.txt"),
    )
    tree = {
        path.relative_to(target).as_posix(): digest(path)
        for path in target.rglob("*")
        if path.is_file()
    }
    # Hash the sorted path-to-file-digest map so both input forms identify the same tree.
    tree_manifest = json.dumps(tree, sort_keys=True, separators=(",", ":")).encode(
        "ascii"
    )
    if hashlib.sha256(tree_manifest).hexdigest() != spec["source_tree_sha256"]:
        raise ValueError("MinHook 源码目录与锁定的上游源码不一致，请使用上游 ZIP")
    return {
        "version": spec["version"],
        "path": relative,
        "archive_url": spec["source_archive_url"],
        "archive_sha256": spec["source_archive_sha256"],
    }


def _check_package_files(package, minhook):
    files = sorted(path for path in package.rglob("*") if path.is_file())
    prohibit = [
        path.relative_to(package).as_posix()
        for path in files
        if path.name.lower() in FORBIDDEN_NAMES
        or path.suffix.lower() in DISALLOWED_PACKAGE_SUFFIXES
        or (path.parent == package and path.name.lower() == "agents.md")
        or path.relative_to(package).parts[0] == "tests"
        or any(
            part.endswith("_Data")
            or part in {"StreamingAssets", ".local", "fmod_toolkit", "pyfmodex"}
            for part in path.relative_to(package).parts
        )
    ]
    if prohibit:
        raise ValueError("便携包包含禁止文件：" + ", ".join(prohibit))
    for component in (
        "dependencies/player/ArkRoguePlayer.exe",
        "dependencies/lz4ak-native/lz4ak_native.dll",
    ):
        if not (package / component).is_file():
            raise ValueError(f"便携包缺少原生组件：{component}")
    for name in ("LICENSE.txt", "include/MinHook.h"):
        if not (package / minhook["path"] / name).is_file():
            raise ValueError(f"便携包缺少 MinHook 对应源码文件：{name}")
    return files


def build(
    version, output, cache, player, codec, *, minhook=DEFAULT_MINHOOK, smoke=True
):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?", version):
        raise ValueError("发行版本必须是语义版本")
    check_tree()
    profile = json.loads(PROFILE.read_bytes())
    output.mkdir(parents=True, exist_ok=True)
    target = output / f"arkrogue-{version}-windows-x86_64.zip"
    with TemporaryDirectory(prefix=".arkrogue-build-", dir=output) as temporary:
        work = Path(temporary)
        package = work / "package"
        for name in source_paths():
            if (name in ROOT_FILES or name.startswith(SOURCE_DIRS)) and (
                ROOT / name
            ).is_file():
                _copy(package, ROOT / name, name)
        for path, name in (
            (player, "dependencies/player/ArkRoguePlayer.exe"),
            (codec, "dependencies/lz4ak-native/lz4ak_native.dll"),
        ):
            _copy(package, path, name)
        minhook_sources = _stage_minhook_source(package, minhook, profile)
        compatibility = json.loads(COMPATIBILITY.read_bytes())
        if (
            compatibility["pe_core_files"]["GameAssembly.dll"]
            != RUNTIME_PROFILE["binary_pe_sha256"]
            or compatibility["core_files"][
                "Arknights_Data/il2cpp_data/Metadata/global-metadata.dat"
            ]
            != RUNTIME_PROFILE["metadata_sha256"]
        ):
            raise ValueError("compatibility.json 与 RUNTIME_PROFILE 适配身份不一致")
        release = {
            "product": "arkrogue",
            "version": version,
            "target": "windows-x86_64",
            "corresponding_sources": {"minhook": minhook_sources},
            "supported_adaptations": [
                {
                    "client_profile_id": compatibility["profile_id"],
                    "binary_pe_sha256": RUNTIME_PROFILE["binary_pe_sha256"],
                    "metadata_sha256": RUNTIME_PROFILE["metadata_sha256"],
                    "adapter_profile": RUNTIME_PROFILE["profile_id"],
                    "topics": sorted(topic.ID for topic in list_topics()),
                }
            ],
        }
        if not subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=ROOT
        ).strip():
            release["source_commit"] = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
            ).strip()
        (package / "release.json").write_text(
            json.dumps(release) + "\n", encoding="utf-8"
        )
        _install_python(package, cache, profile)
        files = _check_package_files(package, minhook_sources)
        if smoke:
            subprocess.run(
                [
                    str(package / "python/python.exe"),
                    "-X",
                    "utf8",
                    "-B",
                    "-c",
                    "import ctypes, UnityPy, astc_encoder, etcpak, jsonschema; "
                    "from arkrogue.core.runtime_paths import DEPENDENCIES; "
                    "from arkrogue.core.contracts import validator; "
                    "ctypes.CDLL(str(DEPENDENCIES / 'lz4ak-native/lz4ak_native.dll')); "
                    "validator('cli/battle-spec.schema.json'); "
                    "from arkrogue.core.client_version import SUPPORTED_CLIENT, supports_release; "
                    "assert supports_release(SUPPORTED_CLIENT); "
                    "from arkrogue.cli.app import main; "
                    "raise SystemExit(main(['catalog', 'topics', '--json']))",
                ],
                cwd=work,
                check=True,
            )
        staged = work / target.name
        with ZipFile(staged, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
            for path in files:
                archive.write(path, path.relative_to(package).as_posix())
        checksum = work / (target.name + ".sha256")
        checksum.write_text(f"{digest(staged)}  {target.name}\n", encoding="ascii")
        staged.replace(target)
        checksum.replace(target.with_suffix(".zip.sha256"))
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--skip-smoke",
        action="store_true",
        help="assemble without running the packaged CLI",
    )
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--dependency-cache",
        type=Path,
        default=ROOT / ".local/cache/release-dependencies",
    )
    parser.add_argument(
        "--player",
        type=Path,
        default=ROOT / ".local/installation/player/ArkRoguePlayer.exe",
    )
    parser.add_argument(
        "--codec",
        type=Path,
        default=ROOT / ".local/installation/lz4ak-native/lz4ak_native.dll",
    )
    parser.add_argument(
        "--minhook",
        type=Path,
        default=DEFAULT_MINHOOK,
        help="MinHook 1.3.4 source directory or pinned upstream ZIP",
    )
    args = parser.parse_args()
    print(
        build(
            args.version,
            args.output.resolve(),
            args.dependency_cache,
            args.player,
            args.codec,
            minhook=args.minhook,
            smoke=not args.skip_smoke,
        )
    )


if __name__ == "__main__":
    main()
