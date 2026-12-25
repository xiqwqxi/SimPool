"""Append-only local package inventory bound to an immutable version manifest."""

from contextlib import contextmanager
from arkrogue.core.layout import ResourceLayout, logical_path, os_path
import hashlib
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path, PurePosixPath
from threading import Lock


# Windows cannot replace the inventory while a reader has it open.
inventory_lock = Lock()


def files_digest(rows):
    return hashlib.sha256(
        json.dumps(
            rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def _verify_file(path, size, expected, modified, created, algorithm):
    source = os_path(path)
    with source.open("rb") as stream:
        actual = hashlib.file_digest(stream, algorithm).hexdigest()
    after = source.stat()
    if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
        size,
        modified,
        created,
    ) or actual != expected:
        raise ValueError("本地材料或缓存身份不符：" + str(logical_path(path)))


def verify_file(path, size, expected, *, algorithm="sha256", verifier=None):
    if verifier is not None:
        return verifier.verify(path, size, expected, algorithm=algorithm)
    io_path = os_path(path)
    stat = io_path.stat()
    if stat.st_size != size:
        raise ValueError("本地材料或缓存尺寸不符：" + str(logical_path(path)))
    _verify_file(
        str(logical_path(io_path.resolve())),
        size,
        expected,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
        algorithm,
    )


def merged_manifest(materials: Path, raw: bytes | None = None):
    raw = raw if raw is not None else (materials / "manifest.json").read_bytes()
    base = json.loads(raw)
    if files_digest(base["files"]) != base["files_digest_sha256"]:
        raise ValueError("固定版本基础清单摘要不符")
    rows = {row["path"]: row for row in base["files"]}
    if len(rows) != len(base["files"]):
        raise ValueError("基础清单有重复路径")
    inventory_path = materials / "resource-inventory.json"
    with inventory_lock:
        if not inventory_path.exists():
            return base
        inventory_bytes = inventory_path.read_bytes()
    inventory = json.loads(inventory_bytes)
    if (
        inventory.get("schema") != "arkrogue-material-inventory-v1"
        or inventory.get("base_manifest_sha256") != hashlib.sha256(raw).hexdigest()
        or inventory.get("files_digest_sha256") != files_digest(inventory["files"])
    ):
        raise ValueError("追加资源库存不属于当前固定版本，或清单摘要不符")
    for row in inventory["files"]:
        path = PurePosixPath(row["path"])
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in row["path"]
            or ":" in row["path"]
        ):
            raise ValueError("追加资源路径无效")
        if row["path"] in rows:
            raise ValueError("追加资源不得覆盖基础文件或包含重复路径")
        rows[row["path"]] = row
    ordered = sorted(rows.values(), key=lambda row: row["path"])
    return {
        **base,
        "files": ordered,
        "files_digest_sha256": files_digest(ordered),
        "file_count": len(ordered),
        "total_bytes": sum(row["size"] for row in ordered),
    }


def link_readonly(source, target, *, state):
    """Link an already verified, immutable file within the data root."""
    incoming, outgoing = os_path(source), os_path(target)
    root = os_path(state).resolve()
    if (
        incoming.is_symlink()
        or not incoming.resolve().is_relative_to(root)
        or not outgoing.parent.resolve().is_relative_to(root)
        or incoming.stat().st_mode & stat.S_IWRITE
    ):
        return False
    try:
        os.link(incoming, outgoing)
    except FileExistsError:
        raise
    except OSError:
        return False
    return True


def link_or_copy_verified(source, target, size, digest, *, state, verifier=None):
    io_target = os_path(target)
    io_target.parent.mkdir(parents=True, exist_ok=True)
    verify_file(source, size, digest, verifier=verifier)
    if not link_readonly(source, target, state=state):
        actual = hashlib.sha256()
        with os_path(source).open("rb") as incoming, io_target.open("xb") as outgoing:
            for block in iter(lambda: incoming.read(4 * 1024 * 1024), b""):
                outgoing.write(block)
                actual.update(block)
        if io_target.stat().st_size != size or actual.hexdigest() != digest:
            raise ValueError("固定副本与已核对来源不同：" + str(target))
        io_target.chmod(stat.S_IREAD)


class FixedFileSources:
    """Find matching files published by other versions in this data root."""

    def __init__(self, state, *, exclude=None):
        self.paths = {}
        self.root = ResourceLayout(state).materials_root.resolve()
        for manifest in sorted(self.root.glob("*/manifest.json")):
            directory = manifest.parent
            if directory == exclude or directory.resolve().parent != self.root:
                continue
            try:
                rows = merged_manifest(directory)["files"]
            except (FileNotFoundError, KeyError, TypeError, ValueError):
                continue
            for row in rows:
                self.paths.setdefault(row["path"], {}).setdefault(
                    row["size"], {}
                ).setdefault(row["sha256"], []).append(
                    directory / "client" / row["path"]
                )

    def matching(self, relative, size, digest):
        paths = self.paths.get(relative, {}).get(size, {}).get(digest, ())
        for path in paths:
            io_path = os_path(path)
            try:
                if (
                    io_path.is_symlink()
                    or not logical_path(io_path.resolve()).is_relative_to(self.root)
                    or io_path.stat().st_mode & stat.S_IWRITE
                ):
                    continue
                verify_file(path, size, digest)
            except (FileNotFoundError, ValueError):
                continue
            return path
        return None


def unlink_managed_file(path):
    """Remove a managed link without making the shared file writable."""
    target = os_path(path)
    try:
        target.unlink()
    except PermissionError:
        if os.name != "nt":
            raise
        if target.stat().st_nlink > 1:
            _unlink_readonly_link_windows(target)
        else:
            target.chmod(stat.S_IREAD | stat.S_IWRITE)
            target.unlink()


def _unlink_readonly_link_windows(path):
    import ctypes
    from ctypes import wintypes

    # Delete this directory entry with POSIX semantics and ignore the shared
    # read-only attribute. The handle is opened for deletion and closed here.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create.restype = wintypes.HANDLE
    delete_access = 0x10000
    share_read_write_delete = 7
    open_existing = 3
    handle = create(
        str(path), delete_access, share_read_write_delete, None, open_existing, 0, None
    )
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    try:
        disposition = kernel.SetFileInformationByHandle
        disposition.argtypes = (
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        )
        disposition.restype = wintypes.BOOL
        file_disposition_info_ex = 21
        delete, posix_semantics, ignore_readonly = 0x01, 0x02, 0x10
        flags = wintypes.DWORD(delete | posix_semantics | ignore_readonly)
        if not disposition(
            handle, file_disposition_info_ex, ctypes.byref(flags), ctypes.sizeof(flags)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        close(handle)


def remove_managed_tree(path):
    def retry(function, filename, error):
        if not isinstance(error, PermissionError):
            raise error
        target = os_path(filename)
        if function is os.unlink:
            unlink_managed_file(target)
        else:
            target.chmod(stat.S_IREAD | stat.S_IWRITE)
            function(target)

    shutil.rmtree(os_path(path, tree=True), onexc=retry)


@contextmanager
def managed_temporary_directory(*, prefix, dir):
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=os_path(dir)))
    try:
        yield path
    finally:
        remove_managed_tree(path)


def copy_verified(path, source, destination, *, fixed=None, state=None):
    io_path = os_path(path)
    if io_path.is_symlink():
        raise ValueError(f"材料包含符号链接，未复制：{path}")
    relative = logical_path(path).relative_to(logical_path(source))
    resolved_source = logical_path(os_path(source).resolve())
    if not logical_path(io_path.resolve()).is_relative_to(resolved_source):
        raise ValueError(f"材料路径越出来源目录：{path}")
    target = destination / relative
    io_target = os_path(target)
    io_target.parent.mkdir(parents=True, exist_ok=True)
    before = io_path.stat()
    if fixed is not None and before.st_size in fixed.paths.get(relative.as_posix(), {}):
        with io_path.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        previous = fixed.matching(relative.as_posix(), before.st_size, actual)
        if previous is not None:
            after = io_path.stat()
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ):
                raise RuntimeError(f"固定期间官方材料发生变化：{path}")
            link_or_copy_verified(previous, target, before.st_size, actual, state=state)
            return {
                "path": relative.as_posix(),
                "size": before.st_size,
                "source_mtime_ns": before.st_mtime_ns,
                "sha256": actual,
            }
    digest = hashlib.sha256()
    written = 0
    with io_path.open("rb") as incoming, io_target.open("xb") as outgoing:
        for block in iter(lambda: incoming.read(4 * 1024 * 1024), b""):
            digest.update(block)
            outgoing.write(block)
            written += len(block)
    after = io_path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError(f"复制期间来源发生变化，材料固定未完成：{path}")
    if written != after.st_size or io_target.stat().st_size != after.st_size:
        raise RuntimeError(f"材料副本校验失败：{relative}")
    actual = digest.hexdigest()
    shutil.copystat(io_path, io_target)
    io_target.chmod(stat.S_IREAD)
    return {
        "path": relative.as_posix(),
        "size": after.st_size,
        "source_mtime_ns": after.st_mtime_ns,
        "sha256": actual,
    }
