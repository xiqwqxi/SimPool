"""Reuse content checks only for unchanged files in controlled local storage."""

from arkrogue.core.layout import ResourceLayout, logical_path, os_path
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat


def file_identity(stat):
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def file_stamp(path):
    path = path.resolve(strict=True)
    return str(path), file_identity(path.stat())


class FileVerifier:
    def __init__(self, state, *, force=False):
        self.state = Path(state).resolve()
        self.layout = ResourceLayout(self.state)
        self._roots = (
            self.layout.materials_root,
            self.layout.catalog_root,
            self.layout.stores,
            self.layout.runtime,
            self.layout.unity_runtime_root,
        )
        self.force = force
        self.checked_bytes = 0
        self.cache_hits = 0
        self.connection = None
        self._verified = {}
        self._cached = {}

    def __enter__(self):
        path = self.layout.verification
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path, isolation_level=None)
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS verified("
            "path TEXT, algorithm TEXT, digest TEXT, identity TEXT NOT NULL, "
            "PRIMARY KEY(path,algorithm,digest)) WITHOUT ROWID"
        )
        if not self.force:
            self._cached = {
                (file_path, algorithm, digest): identity
                for file_path, algorithm, digest, identity in self.connection.execute(
                    "SELECT path, algorithm, digest, identity FROM verified"
                )
            }
        return self

    def __exit__(self, *args):
        self.connection.close()
        self.connection = None
        self._verified.clear()
        self._cached.clear()

    def verify(
        self,
        path,
        size: int | None,
        expected,
        *,
        algorithm="sha256",
        force=False,
        within=None,
    ):
        io_path = os_path(path)
        path = logical_path(io_path)
        if within is not None and (
            ".." in path.parts or not path.is_relative_to(within)
        ):
            raise ValueError("共享资源路径越界")
        key = (str(path), algorithm, expected)
        if (
            not force
            and ".." not in path.parts
            and any(path.is_relative_to(root) for root in self._roots)
        ):
            known = self._verified.get(key)
            persisted = self._cached.get(key)
            if known is not None or persisted is not None:
                info = os.stat(io_path, follow_symlinks=False)
                identity = file_identity(info)
                # The canonical check below authenticated this exact filesystem object.
                if (
                    stat.S_ISREG(info.st_mode)
                    and not getattr(info, "st_file_attributes", 0)
                    & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    and info.st_ino
                    and (size is None or info.st_size == size)
                    and (known == identity or persisted == json.dumps(identity))
                ):
                    self._verified[key] = identity
                    self.cache_hits += 1
                    return
        io_path = io_path.resolve(strict=True)
        path = logical_path(io_path)
        if within is not None and not path.is_relative_to(within):
            raise ValueError("共享资源路径越界")
        controlled = any(path.is_relative_to(root) for root in self._roots)
        before = io_path.stat()
        if size is not None and before.st_size != size:
            raise ValueError("本地材料或缓存尺寸不符：" + str(path))
        identity = file_identity(before)
        key = (str(path), algorithm, expected)
        if controlled and not force and self._verified.get(key) == identity:
            self.cache_hits += 1
            return
        encoded = json.dumps(identity)
        if controlled and not force and self._cached.get(key) == encoded:
            self._verified[key] = identity
            self.cache_hits += 1
            return
        with io_path.open("rb") as stream:
            actual = hashlib.file_digest(stream, algorithm).hexdigest()
        self.checked_bytes += before.st_size
        if file_identity(io_path.stat()) != identity or actual != expected:
            for cache in (self._verified, self._cached):
                for cached_key in tuple(cache):
                    if cached_key[0] == str(path):
                        del cache[cached_key]
            self.connection.execute("DELETE FROM verified WHERE path=?", (str(path),))
            raise ValueError("本地材料或缓存身份不符：" + str(path))
        if controlled:
            self.connection.execute(
                "INSERT OR REPLACE INTO verified VALUES(?,?,?,?)", (*key, encoded)
            )
            self._verified[key] = identity
            self._cached[key] = encoded

    def verify_many(self, items):
        """Verify each path using the persisted identities loaded on session entry."""
        result = {}
        for path, size, expected in items:
            try:
                self.verify(path, size, expected)
            except (OSError, ValueError):
                result[path] = False
            else:
                result[path] = True
        return result

    def metrics(self):
        return {
            "checked_bytes": self.checked_bytes,
            "verification_hits": self.cache_hits,
        }
