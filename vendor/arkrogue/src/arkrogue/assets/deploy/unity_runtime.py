"""Verify and install the separate standard Unity runtime."""

import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import urlopen
from zipfile import ZipFile

from arkrogue.assets.conversion.store import atomic_json
from arkrogue.core.layout import ResourceLayout
from arkrogue.materials.inventory import unlink_managed_file


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _copy_components(source, destination, expected):
    if source.is_dir():
        for name in expected:
            shutil.copyfile(source / name, destination / name)
        return
    with ZipFile(source) as archive:
        names = {}
        for info in archive.infolist():
            path = PurePosixPath(info.filename)
            if path.name not in expected or info.is_dir():
                continue
            if path.name in names or info.file_size > 128 * 1024 * 1024:
                raise ValueError(f"Unity 归档中的组件重复或尺寸无效：{path.name}")
            names[path.name] = info
        if (
            set(names) != expected.keys()
            or len({PurePosixPath(info.filename).parent for info in names.values()})
            != 1
        ):
            raise ValueError("Unity 归档应包含位于同一目录的运行组件")
        for name, info in names.items():
            with archive.open(info) as stream, (destination / name).open("wb") as out:
                shutil.copyfileobj(stream, out)


def verify_components(directory, expected, *, verifier=None):
    for name, digest in expected.items():
        if verifier is not None:
            verifier.verify(directory / name, None, digest)
        elif sha256(directory / name) != digest:
            raise ValueError(f"Unity 组件 SHA-256 与锁定版本不一致：{name}")


def runtime_profile():
    return json.loads(
        (Path(__file__).resolve().parents[2] / "release/profile.json").read_bytes()
    )


def resolve_unity_runtime(
    state, *, explicit_source=None, allow_download=True, progress=None, verifier=None
):
    """Return a verified component directory in the writable data root."""
    profile = runtime_profile()
    spec = profile["unity_runtime_archive"]
    expected = spec["files"]
    root = ResourceLayout(state).unity_runtime_root / profile["unity_version"]
    pointer = root / "verified.json"
    # The install is content-addressed. Publishing the pointer follows verification.
    fingerprint = hashlib.sha256(
        json.dumps(expected, sort_keys=True).encode()
    ).hexdigest()
    cached = root / fingerprint
    if explicit_source is None:
        try:
            if json.loads(pointer.read_bytes())["components"] == fingerprint:
                verify_components(cached, expected, verifier=verifier)
                return cached
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if not allow_download or not spec["url"]:
            raise FileNotFoundError(
                "缺少已校验的 Unity 运行时。请运行 arkrogue setup --unity-runtime <目录或 ZIP>，"
                "也可通过 unity_player_template 自行构建。"
            )
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="import-", dir=root) as work:
        temporary = Path(work)
        source = (
            Path(explicit_source).resolve(strict=True)
            if explicit_source is not None
            else temporary / "runtime.zip"
        )
        if explicit_source is None:
            url, digest = spec["url"], spec["sha256"]
            if urlsplit(url).scheme != "https" or not re.fullmatch(
                r"[0-9a-f]{64}", digest or ""
            ):
                raise ValueError("Unity 运行时下载必须锁定 HTTPS 地址与 SHA-256")
            if progress:
                progress(f"正在下载 Unity {profile['unity_version']} 运行包")
            with urlopen(url, timeout=30) as response, source.open("wb") as out:
                if urlsplit(response.geturl()).scheme != "https":
                    raise ValueError("Unity 下载重定向必须使用 HTTPS")
                shutil.copyfileobj(response, out)
            if sha256(source) != digest:
                raise ValueError("Unity 运行包 SHA-256 与发行声明不一致")
        staged = temporary / "components"
        staged.mkdir()
        _copy_components(source, staged, expected)
        verify_components(staged, expected)
        for name in expected:
            (staged / name).chmod(stat.S_IREAD)
        if not cached.exists():
            staged.rename(cached)
        else:
            for name in expected:
                if (cached / name).exists():
                    unlink_managed_file(cached / name)
                (staged / name).replace(cached / name)
        atomic_json(pointer, {"components": fingerprint})
    return cached
