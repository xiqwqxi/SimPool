"""Derived, versioned index for the published catalog JSON files."""

from collections.abc import Mapping
from contextlib import closing
from functools import lru_cache
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import zlib

from arkrogue.core.layout import os_path
from arkrogue.materials.verification import file_identity


_SCHEMA_VERSION = 4
_COLLECTIONS = frozenset(
    ("operators", "skills", "modules", "templates", "stages", "relics", "squads")
)
_OPERATOR_FIELDS = (
    "name",
    "max_levels",
    "max_potential",
    "skill_limits",
    "skills",
    "module_ids",
    "template_ids",
)
_MODULE_FIELDS = (
    "id",
    "name",
    "unlock_phase",
    "unlock_level",
    "max_level",
    "selectable",
)


def _connect(path, mode="ro"):
    # Preserve an extended Win32 prefix for the database and its journal.
    uri = os_path(path).absolute().as_uri()
    if os.name == "nt" and not uri.startswith("file:///"):
        uri = "file:////" + uri.removeprefix("file://")
    return sqlite3.connect(f"{uri}?mode={mode}", uri=True)


def _pack(value):
    return zlib.compress(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(), 1
    )


def _unpack(value):
    return json.loads(zlib.decompress(value))


_PLANNER_PAYLOAD = b"AP1"
_ENCODED_PAIRS = "$pairs"


def _encode_pairs(value):
    if isinstance(value, dict):
        if _ENCODED_PAIRS in value or any(not isinstance(key, str) for key in value):
            return {
                _ENCODED_PAIRS: [
                    [key, _encode_pairs(item)] for key, item in value.items()
                ]
            }
        return {key: _encode_pairs(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_encode_pairs(item) for item in value]
    return value


def _decode_pairs(value):
    if isinstance(value, dict):
        if _ENCODED_PAIRS in value:
            return {key: _decode_pairs(item) for key, item in value[_ENCODED_PAIRS]}
        return {key: _decode_pairs(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode_pairs(item) for item in value]
    return value


def _stat(path):
    return list(file_identity(os_path(path).stat()))


def _metadata(connection, topic=""):
    row = connection.execute(
        "SELECT value FROM meta WHERE topic=?", (topic,)
    ).fetchone()
    if not row or not isinstance(row[0], str):
        return {}
    value = json.loads(row[0])
    return value if isinstance(value, dict) else {}


def _has_digest(meta):
    digest = meta.get("sha256")
    return (
        isinstance(digest, str)
        and len(digest) == 64
        and all(character in "0123456789abcdef" for character in digest)
    )


def common_metadata(layout, directory, manifest_sha256):
    path = layout.catalog_index_dir(directory) / "catalog.sqlite"
    try:
        with closing(_connect(path)) as db:
            meta = _metadata(db)
        if (
            _has_digest(meta)
            and meta["schema_version"] == _SCHEMA_VERSION
            and isinstance(meta.get("material_version"), str)
            and meta["manifest_sha256"] == manifest_sha256
            and meta["stat"] == _stat(layout.common_catalog(directory))
        ):
            return meta
    except (OSError, sqlite3.Error, ValueError, KeyError):
        pass
    return None


def _summary(field, row):
    if field in ("operators", "templates"):
        return {key: row[key] for key in _OPERATOR_FIELDS if key in row}
    if field == "skills":
        levels = row.get("levels")
        return {"levels": [{"name": levels[0]["name"]}]} if levels else row
    if field == "modules":
        return {key: row[key] for key in _MODULE_FIELDS if key in row}
    return None


def _write_scope(db, topic, data, meta):
    db.execute("INSERT INTO meta VALUES (?, ?)", (topic, json.dumps(meta)))
    for order, (field, value) in enumerate(data.items()):
        split = field in _COLLECTIONS and isinstance(value, dict)
        db.execute(
            "INSERT INTO fields VALUES (?, ?, ?, ?, ?)",
            (topic, field, order, split, None if split else _pack(value)),
        )
        if split:
            db.executemany(
                "INSERT INTO entries VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    (
                        topic,
                        field,
                        key,
                        index,
                        _pack(row),
                        json.dumps(_summary(field, row)),
                        row.get("name") if isinstance(row, dict) else None,
                    )
                    for index, (key, row) in enumerate(value.items())
                ),
            )


def _retain_derived(path, db, common_sha, topic_digests):
    try:
        with closing(_connect(path)) as previous:
            common = _metadata(previous)
            if (
                common.get("schema_version") != _SCHEMA_VERSION
                or common.get("sha256") != common_sha
            ):
                return
            db.executemany(
                "INSERT INTO planner_tables VALUES (?, ?, ?)",
                previous.execute(
                    "SELECT table_stem, entry_key, payload FROM planner_tables"
                ),
            )
            for topic, digest in topic_digests.items():
                if digest == _metadata(previous, topic).get("sha256"):
                    db.executemany(
                        "INSERT INTO stage_hints VALUES (?, ?, ?, ?, ?)",
                        previous.execute(
                            "SELECT topic, stage_id, catalog_sha256, sources, payload "
                            "FROM stage_hints WHERE topic=? AND catalog_sha256=?",
                            (topic, digest),
                        ),
                    )
    except (OSError, ValueError, sqlite3.Error):
        pass


def _build(layout, directory, path):
    from .data import available_topics, read_common_catalog, read_catalog, merge_topic

    common_path = layout.common_catalog(directory)
    common_stat = _stat(common_path)
    common, digest = read_common_catalog(common_path)
    common_meta = {
        "schema_version": _SCHEMA_VERSION,
        "stat": common_stat,
        "sha256": digest,
        "material_version": common["material_version"],
        "manifest_sha256": common["sources"]["manifest"]["sha256"],
    }
    sources = {common_path: common_stat}
    os_path(path.parent).mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=os_path(path.parent), suffix=".tmp")
    os.close(fd)
    temporary = Path(name)
    try:
        with closing(_connect(temporary, "rw")) as db, db:
            db.executescript("""
                CREATE TABLE meta(topic TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID;
                CREATE TABLE fields(
                    topic TEXT, field TEXT, ordinal INTEGER, split INTEGER, payload BLOB,
                    PRIMARY KEY(topic, field)
                ) WITHOUT ROWID;
                CREATE TABLE entries(
                    topic TEXT, field TEXT, id TEXT, ordinal INTEGER,
                    payload BLOB, summary TEXT, name TEXT, PRIMARY KEY(topic, field, id)
                ) WITHOUT ROWID;
                CREATE INDEX entry_name ON entries(topic, field, name, ordinal);
                CREATE TABLE stage_hints(
                    topic TEXT, stage_id TEXT, catalog_sha256 TEXT, sources TEXT, payload BLOB,
                    PRIMARY KEY(topic, stage_id)
                ) WITHOUT ROWID;
                CREATE TABLE planner_tables(
                    table_stem TEXT, entry_key TEXT, payload BLOB,
                    PRIMARY KEY(table_stem, entry_key)
                ) WITHOUT ROWID;
            """)
            _write_scope(db, "", common, common_meta)
            topic_digests = {}
            for topic in available_topics(layout.catalog(directory)):
                topic_path = layout.topic_catalog(directory, topic)
                sources[topic_path] = _stat(topic_path)
                data, sha256 = read_catalog(topic_path)
                topic_digests[topic] = sha256
                merged = merge_topic(topic, common, data)
                fields = {key: merged[key] for key in (*data, "sources")}
                _write_scope(
                    db, topic, fields, {"stat": sources[topic_path], "sha256": sha256}
                )
            _retain_derived(path, db, digest, topic_digests)
        if any(_stat(source) != stamp for source, stamp in sources.items()):
            raise ValueError("建立索引期间内容目录发生变化")
        os.replace(temporary, os_path(path))
    finally:
        temporary.unlink(missing_ok=True)


class _Entries(Mapping):
    def __init__(self, view, topic, field):
        self._view = view
        self._topic = topic
        self._field = field

    def __getitem__(self, key):
        payload = self._view.entry_payload(self._topic, self._field, key)
        if payload is None:
            raise KeyError(key)
        return _unpack(payload)

    def __contains__(self, key):
        return self._view.entry_payload(self._topic, self._field, key) is not None

    def __iter__(self):
        with closing(self._view.connect()) as db:
            keys = db.execute(
                "SELECT id FROM entries WHERE topic=? AND field=? ORDER BY ordinal",
                (self._topic, self._field),
            ).fetchall()
        return (row[0] for row in keys)

    def __len__(self):
        with closing(self._view.connect()) as db:
            return db.execute(
                "SELECT count(*) FROM entries WHERE topic=? AND field=?",
                (self._topic, self._field),
            ).fetchone()[0]

    def items(self):
        with closing(self._view.connect()) as db:
            rows = db.execute(
                "SELECT id, payload FROM entries WHERE topic=? AND field=? ORDER BY ordinal",
                (self._topic, self._field),
            ).fetchall()
        return ((key, _unpack(payload)) for key, payload in rows)

    def values(self):
        return (value for _, value in self.items())

    def ids_with_name(self, name):
        with closing(self._view.connect()) as db:
            return [
                key
                for (key,) in db.execute(
                    "SELECT id FROM entries WHERE topic=? AND field=? AND name=? ORDER BY ordinal",
                    (self._topic, self._field, name),
                )
            ]


class IndexedCatalogView(Mapping):
    def __init__(self, path, topic, common, selected, fields, local_roots):
        self._path = path
        self._topic = topic
        self._common = common
        self._selected = selected
        self._fields = fields
        self._local_roots = local_roots
        self.entry_payload = lru_cache(maxsize=128)(
            lambda scope, field, key: _entry_payload(
                path, topic, common, selected, scope, field, key
            )
        )

    def connect(self, mode="ro"):
        return _connect_view(
            self._path, self._topic, self._common, self._selected, mode
        )

    def __len__(self):
        return len(self._fields)

    def __iter__(self):
        return iter(self._fields)

    def __contains__(self, field):
        return field in self._fields

    def __getitem__(self, field):
        value = self.collection(field)
        return dict(value.items()) if isinstance(value, _Entries) else value

    def collection(self, field):
        topic, split, payload = self._fields[field]
        if split:
            return _Entries(self, topic, field)
        return _unpack(payload)

    def operator_projection(self):
        projections = {}
        with closing(self.connect()) as db:
            for field in ("operators", "templates", "skills", "modules"):
                topic, _, _ = self._fields[field]
                rows = db.execute(
                    "SELECT id, summary FROM entries WHERE topic=? AND field=? ORDER BY ordinal",
                    (topic, field),
                )
                projections[field] = {key: json.loads(value) for key, value in rows}
        return projections

    def stage_preview(self, stage_id):
        try:
            with closing(self.connect()) as db:
                row = db.execute(
                    "SELECT sources, payload FROM stage_hints WHERE topic=? AND stage_id=? AND catalog_sha256=?",
                    (self._topic, stage_id, self._selected),
                ).fetchone()
            if row:
                sources = json.loads(row[0])
                stamps = (
                    sources["local"]
                    if isinstance(sources, dict)
                    else [
                        (path, stamp)
                        for path, stamp in sources
                        if any(
                            Path(path).is_relative_to(root)
                            for root in self._local_roots
                        )
                    ]
                )
                if all(_stat(os_path(path)) == stamp for path, stamp in stamps):
                    return _unpack(row[1])
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, zlib.error):
            pass
        return None

    def save_stage_preview(self, stage_id, preview, sources):
        self.save_stage_previews([(stage_id, preview, sources)])

    def save_stage_previews(self, rows):
        try:
            with closing(self.connect("rw")) as db, db:
                db.executemany(
                    "INSERT OR REPLACE INTO stage_hints VALUES (?, ?, ?, ?, ?)",
                    (
                        (
                            self._topic,
                            stage_id,
                            self._selected,
                            json.dumps(sources),
                            _pack(preview),
                        )
                        for stage_id, preview, sources in rows
                    ),
                )
        except (OSError, ValueError, sqlite3.Error):
            pass

    def planner_row(self, stem, identity):
        try:
            with closing(self.connect()) as db:
                row = db.execute(
                    "SELECT payload FROM planner_tables WHERE table_stem=? AND entry_key=?",
                    (stem, json.dumps(identity, separators=(",", ":"))),
                ).fetchone()
            if row:
                payload = row[0]
                if not isinstance(payload, bytes):
                    return None
                if payload.startswith(_PLANNER_PAYLOAD):
                    return _decode_pairs(_unpack(payload[len(_PLANNER_PAYLOAD) :]))
                return _unpack(payload)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, zlib.error):
            pass
        return None

    def save_planner_row(self, stem, identity, value):
        self.save_planner_rows([(stem, identity, value)])

    def save_planner_rows(self, rows):
        try:
            with closing(self.connect("rw")) as db, db:
                db.executemany(
                    "INSERT OR REPLACE INTO planner_tables VALUES (?, ?, ?)",
                    (
                        (
                            stem,
                            json.dumps(identity, separators=(",", ":")),
                            _PLANNER_PAYLOAD + _pack(_encode_pairs(value)),
                        )
                        for stem, identity, value in rows
                    ),
                )
        except (OSError, TypeError, ValueError, sqlite3.Error):
            pass


def _connect_view(path, topic, common, selected, mode="ro"):
    db = _connect(path, mode)
    try:
        if mode == "rw":
            db.execute("BEGIN IMMEDIATE")
        meta = _metadata(db)
        if (
            meta.get("schema_version") == _SCHEMA_VERSION
            and meta.get("sha256") == common
            and (not topic or _metadata(db, topic).get("sha256") == selected)
        ):
            return db
        raise ValueError("读取期间内容目录索引发生变化")
    except BaseException:
        db.close()
        raise


def _entry_payload(path, topic, common, selected, scope, field, key):
    with closing(_connect_view(path, topic, common, selected)) as db:
        row = db.execute(
            "SELECT payload FROM entries WHERE topic=? AND field=? AND id=?",
            (scope, field, key),
        ).fetchone()
    return row[0] if row else None


def ensure_catalog_index(layout, directory, topic="", *, build=True):
    """Open matching index data or rebuild it atomically from the published JSON."""
    from .data import combined_digest

    path = layout.catalog_index_dir(directory) / "catalog.sqlite"
    if topic and not os_path(layout.topic_catalog(directory, topic)).is_file():
        return None
    for attempt in range(2 if build else 1):
        try:
            with closing(_connect(path)) as db:
                common = _metadata(db)
                selected = _metadata(db, topic) if topic else common
                if (
                    _has_digest(common)
                    and _has_digest(selected)
                    and common["schema_version"] == _SCHEMA_VERSION
                    and common["stat"] == _stat(layout.common_catalog(directory))
                    and (
                        not topic
                        or selected["stat"]
                        == _stat(layout.topic_catalog(directory, topic))
                    )
                ):
                    fields = {
                        field: (scope, split, payload)
                        for scope, field, split, payload in db.execute(
                            "SELECT topic, field, split, payload FROM fields "
                            "WHERE topic IN ('', ?) ORDER BY topic, ordinal",
                            (topic,),
                        )
                    }
                    digest = (
                        combined_digest(common["sha256"], selected["sha256"])
                        if topic
                        else common["sha256"]
                    )
                    return IndexedCatalogView(
                        path,
                        topic,
                        common["sha256"],
                        selected["sha256"],
                        fields,
                        (layout.catalog(directory), layout.materials(directory)),
                    ), digest
        except (OSError, sqlite3.Error, ValueError, KeyError):
            pass
        if attempt == 0 and build:
            try:
                _build(layout, directory, path)
            except (OSError, sqlite3.Error, ValueError):
                break
    return None
