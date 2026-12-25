"""Extract selected original TextAssets using a decoded resource index.

Requires independent UnityPy and the compiled lz4ak_native codec library
(or the BSD-3-Clause source decoder in development).
No game code is loaded; stored bytes retain the original table/script encoding.
"""

import ctypes
from functools import lru_cache
import importlib
import os
import sys
import types
from pathlib import Path
from threading import Lock
from arkrogue.core.layout import os_path


_reader_configuration_lock = Lock()
_native_lz4ak_cache = {}

FAST_TRANSCODE_VERSION = "unityfs-lz4ak-v1"


class _TranscodeJob(ctypes.Structure):
    _fields_ = [
        ("source", ctypes.c_char_p),
        ("source_length", ctypes.c_size_t),
        ("target", ctypes.c_char_p),
        ("target_length", ctypes.c_size_t),
        ("expected_md5", ctypes.c_char_p),
        ("expected_size", ctypes.c_uint64),
        ("source_sha", ctypes.c_char * 64),
        ("output_size", ctypes.c_uint64),
        ("output_sha", ctypes.c_char * 64),
        ("has_camera", ctypes.c_ubyte),
        ("status", ctypes.c_int),
    ]


@lru_cache(maxsize=8)
def _transcoder(path):
    if path is None:
        return None
    try:
        lib = ctypes.CDLL(str(path))
        inspect = lib.unityfs_inspect_camera_file
        batch = lib.unityfs_transcode_batch
    except (AttributeError, OSError):
        return None
    byte_pointer = ctypes.POINTER(ctypes.c_ubyte)
    inspect.argtypes = [ctypes.c_char_p, ctypes.c_size_t, byte_pointer, byte_pointer]
    inspect.restype = ctypes.c_int
    batch.argtypes = [ctypes.POINTER(_TranscodeJob), ctypes.c_size_t, ctypes.c_size_t]
    batch.restype = ctypes.c_int
    return inspect, batch


def inspect_unityfs_camera(path, codec_source=None):
    functions = _transcoder(locate_native_lz4ak(codec_source))
    if functions is None:
        return None
    path = str(os_path(path)).encode("utf-8")
    camera, supported = ctypes.c_ubyte(), ctypes.c_ubyte()
    status = functions[0](
        path, len(path), ctypes.byref(camera), ctypes.byref(supported)
    )
    if status == 1:
        return False, False
    if status:
        raise ValueError(f"UnityFS 头部读取失败（{status}）")
    return bool(camera.value), bool(supported.value)


def transcode_unityfs_batch(jobs, codec_source=None):
    """Return converted digests or None per job requiring the compatibility reader."""
    if not jobs:
        return []
    functions = _transcoder(locate_native_lz4ak(codec_source))
    if functions is None:
        return [None] * len(jobs)
    native = (_TranscodeJob * len(jobs))()
    for entry, (source, target, size, md5) in zip(native, jobs, strict=True):
        entry.source = str(os_path(source)).encode("utf-8")
        entry.source_length = len(entry.source)
        entry.target = str(os_path(target)).encode("utf-8")
        entry.target_length = len(entry.target)
        if md5 and (
            len(md5) != 32 or any(char not in "0123456789abcdefABCDEF" for char in md5)
        ):
            raise ValueError("UnityFS 来源 MD5 格式无效")
        entry.expected_md5 = md5.encode("ascii") if md5 else None
        entry.expected_size = 0 if size is None else size
    if functions[1](native, len(native), os.cpu_count() or 1):
        raise ValueError("UnityFS 批量转换启动失败")
    results = []
    for entry, job in zip(native, jobs, strict=True):
        if entry.status == 1:
            results.append(None)
        elif entry.status < 0:
            reason = (
                "来源的尺寸或 MD5 不符" if entry.status == -4 else "容器读取或写入失败"
            )
            raise ValueError(f"UnityFS 转换失败，{reason}（{entry.status}）：{job[0]}")
        else:
            results.append(
                {
                    "kind": "unchanged" if entry.status == 2 else "unityfs",
                    "source_sha256": entry.source_sha.decode("ascii"),
                    "output_sha256": entry.output_sha.decode("ascii"),
                    "output_bytes": entry.output_size,
                }
            )
    return results


def locate_native_lz4ak(codec_source: Path | None = None) -> Path | None:
    """Locate compiled lz4ak_native.dll adjacent to dependency root."""
    candidates = []
    if codec_source is not None and len(codec_source.parents) >= 2:
        candidates.append(codec_source.parents[1] / "lz4ak-native/lz4ak_native.dll")
    try:
        from arkrogue.core.runtime_paths import DEPENDENCIES, PROGRAM

        candidates.append(DEPENDENCIES / "lz4ak-native/lz4ak_native.dll")
        candidates.append(PROGRAM / "dependencies/lz4ak-native/lz4ak_native.dll")
        candidates.append(PROGRAM / ".local/installation/lz4ak-native/lz4ak_native.dll")
    except Exception:
        pass
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved.is_file():
            return resolved
    return None


def _load_native_lz4ak(codec_source: Path | None):
    """Load compiled lz4ak_native.dll if present."""
    resolved = locate_native_lz4ak(codec_source)
    if resolved is None:
        return None
    if resolved in _native_lz4ak_cache:
        return _native_lz4ak_cache[resolved]
    try:
        lib = ctypes.CDLL(str(resolved))
        fn = lib.lz4ak_fix_inplace
        fn.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
        fn.restype = ctypes.c_int
        _native_lz4ak_cache[resolved] = fn
        return fn
    except OSError:
        _native_lz4ak_cache[resolved] = None
        return None


def _make_native_decompress(native_fn, fallback=None):
    import lz4.block

    def decompress_lz4ak_native(compressed_data, uncompressed_size):
        buf = bytearray(compressed_data)
        size = len(buf)
        if size > 0 and uncompressed_size > 0:
            raw = (ctypes.c_uint8 * size).from_buffer(buf)
            rc = native_fn(ctypes.addressof(raw), size, uncompressed_size)
            if rc != 0:
                if fallback is not None:
                    return fallback(compressed_data, uncompressed_size)
                raise ValueError("LZ4AK 原生解码失败")
        return lz4.block.decompress(buf, uncompressed_size)

    return decompress_lz4ak_native


def configure_reader(python_tools, codec_source: Path | None = None):
    with _reader_configuration_lock:
        tools_path = str(python_tools.resolve())
        if python_tools.is_dir() and tools_path not in sys.path:
            sys.path.insert(0, tools_path)
        import UnityPy
        from UnityPy.enums.BundleFile import CompressionFlags
        from UnityPy.helpers import CompressionHelper

        native_fn = _load_native_lz4ak(codec_source)
        if native_fn is not None:
            CompressionHelper.DECOMPRESSION_MAP[CompressionFlags.LZHAM] = (
                _make_native_decompress(native_fn)
            )
            return UnityPy

        if codec_source is None:
            raise FileNotFoundError(
                "缺少 LZ4AK 解码组件：未找到 lz4ak_native.dll 且未提供源码目录"
            )
        resolved_codec = codec_source.resolve(strict=True)
        package = types.ModuleType("_ark_unpacker_source")
        package.__path__ = [str(resolved_codec)]
        sys.modules[package.__name__] = package
        codec = importlib.import_module("_ark_unpacker_source.lz4ak.Block")
        CompressionHelper.DECOMPRESSION_MAP[CompressionFlags.LZHAM] = (
            codec.decompress_lz4ak
        )
        return UnityPy
