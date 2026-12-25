"""Workspace and receipt checks for a resident screening process."""

import json
import os
from pathlib import Path
import re


def publish(path, data):
    temp = path.with_suffix(".tmp")
    with temp.open("x", encoding="utf8") as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(path)


def bind_output(args, directory, identity):
    """Bind the process to a fresh worker directory inside its original pool."""
    target = Path(directory)
    if (
        args.pool_root is None
        or not target.is_absolute()
        or target.resolve(strict=True) != target
        or not target.is_relative_to(args.pool_root)
        or target.parent.name != "workers"
        or not re.fullmatch(r"[0-9a-f]{32}", target.name)
        or not target.is_dir()
        or not (target.parent.parent / "screen.sqlite3").is_file()
        or (target / "execution.json").exists()
    ):
        raise ValueError("Invalid pool worker directory")
    publish(target / "execution.json", identity)
    args.out = target
