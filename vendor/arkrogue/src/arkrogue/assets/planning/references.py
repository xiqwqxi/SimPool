"""Persist verified object facts and version-bound planning coverage."""

from contextlib import contextmanager
import hashlib
import json
import sqlite3
import zlib

from arkrogue.core.client_version import manifest_client_version


def shared_reference_identity(manifest_bytes, *, materials_dir):
    version = manifest_client_version(
        json.loads(manifest_bytes), materials_dir=materials_dir
    )
    return hashlib.sha256(
        (version["binary_pe_sha256"] + version["metadata_sha256"]).encode()
    ).hexdigest()


class ReferenceIndex:
    def __init__(self, connection, identity, coverage_identity):
        self.connection = connection
        self.identity = identity
        self.coverage_identity = (
            f"{identity}:{coverage_identity}"
            if coverage_identity is not None
            else identity
        )

    def flush(self):
        if self.connection.in_transaction:
            self.connection.commit()
            self.connection.execute("BEGIN")

    def resolve(self, kind, key, load, *, complete=None):
        key = json.dumps(key, separators=(",", ":"))
        args = (self.identity, kind, key)
        row = self.connection.execute(
            "SELECT data FROM facts WHERE identity=? AND kind=? AND key=?", args
        ).fetchone()
        if row is not None:
            try:
                return json.loads(zlib.decompress(row[0]))
            except (ValueError, zlib.error, TypeError):
                self.connection.execute(
                    "DELETE FROM facts WHERE identity=? AND kind=? AND key=?", args
                )
        value = load()
        if complete is None or complete(value):
            # The parsers return JSON data. A round trip guards against silently
            # changing values such as a BSON binary field or integer map key.
            try:
                encoded = json.dumps(value, separators=(",", ":")).encode()
            except TypeError:
                return value
            if json.loads(encoded) == value:
                self.connection.execute(
                    "INSERT OR REPLACE INTO facts VALUES(?,?,?,?)",
                    (*args, zlib.compress(encoded, level=1)),
                )
        return value

    def build_result(self, subject, *, mode_id=None):
        if mode_id is not None:
            subject = mode_id + ":" + subject
        row = self.connection.execute(
            "SELECT issues FROM coverage WHERE identity=? AND subject=?",
            (self.coverage_identity, subject),
        ).fetchone()
        if row is not None:
            try:
                result = json.loads(row[0])
            except ValueError:
                return None
            if isinstance(result, list):
                return result
        return None

    def record_build(self, subject, issues, *, mode_id=None):
        if mode_id is not None:
            subject = mode_id + ":" + subject
        self.connection.execute(
            "INSERT OR REPLACE INTO coverage VALUES(?,?,?)",
            (self.coverage_identity, subject, json.dumps(issues, ensure_ascii=False)),
        )

    def finish_build(self, *, mode_id=None):
        self.record_build("complete", [], mode_id=mode_id)
        self.connection.execute(
            "DELETE FROM facts WHERE identity != ?", (self.identity,)
        )
        self.connection.execute(
            "DELETE FROM coverage WHERE identity != ? AND identity NOT LIKE ?",
            (self.identity, self.identity + ":%"),
        )


def _open(path, *, check):
    connection = sqlite3.connect(path, timeout=30, isolation_level=None)
    try:
        if check and connection.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise sqlite3.DatabaseError("资源引用表损坏")
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS facts(
                identity TEXT, kind TEXT, key TEXT, data BLOB NOT NULL,
                PRIMARY KEY(identity, kind, key)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS coverage(
                identity TEXT, subject TEXT, issues TEXT NOT NULL,
                PRIMARY KEY(identity, subject)
            ) WITHOUT ROWID;
            """
        )
        return connection
    except BaseException:
        connection.close()
        raise


@contextmanager
def open_reference_index(
    path, identity, *, coverage_identity=None, check=False, batch_writes=False
):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        connection = _open(path, check=check)
    except sqlite3.DatabaseError as error:
        code = getattr(error, "sqlite_errorcode", sqlite3.SQLITE_CORRUPT)
        if code & 255 not in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}:
            raise
        path.unlink(missing_ok=True)
        connection = _open(path, check=False)
    try:
        if batch_writes:
            connection.execute("BEGIN")
        yield ReferenceIndex(connection, identity, coverage_identity)
        if batch_writes:
            connection.commit()
    finally:
        connection.close()
