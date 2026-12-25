"""Atomic writes and free-space checks shared across engines."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import stat
import uuid

from arkrogue.core.layout import os_path


@contextmanager
def atomic_output(path, *, binary=False, readonly=False):
    path = Path(path)
    io_path = os_path(path)
    io_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    io_temp = os_path(temporary)
    try:
        with io_temp.open(
            "wb" if binary else "w", encoding=None if binary else "utf-8"
        ) as stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        if readonly and io_path.exists():
            io_path.chmod(stat.S_IREAD | stat.S_IWRITE)
        os.replace(io_temp, io_path)
    finally:
        if readonly and io_path.exists():
            io_path.chmod(stat.S_IREAD)
        io_temp.unlink(missing_ok=True)


def atomic_json(path, value, *, readonly=False):
    with atomic_output(path, readonly=readonly) as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def check_space(root, required, *, reclaim=None):
    free = shutil.disk_usage(root).free
    minimum = required + 1024**3
    summary = None
    if free < minimum and reclaim is not None:
        summary = reclaim()
        free = shutil.disk_usage(root).free
    if free < minimum:
        categories = ""
        if summary:
            categories = "；目录占用：" + "，".join(
                f"{r['name']} {r['unique_bytes'] / 1024**3:.2f} GiB"
                for r in summary["rows"]
                if r["unique_bytes"]
            )
        raise OSError(
            f"资源准备空间不足：本次预计新增及暂存 {required / 1024**3:.2f} GiB，"
            f"含预留需要 {minimum / 1024**3:.2f} GiB，当前可用 {free / 1024**3:.2f} GiB"
            + categories
        )


def register_temporary(directory, purpose):
    atomic_json(
        directory / ".ark-temporary.json",
        {
            "schema": "arkrogue-temporary-stage-v1",
            "purpose": purpose,
            "pid": os.getpid(),
        },
    )
