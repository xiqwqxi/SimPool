"""Verify that derived catalog lookups preserve published identities and values."""

import hashlib
import os
from pathlib import Path
import sqlite3
from contextlib import closing
import struct
import tempfile
import unittest
from unittest.mock import patch

from arkrogue.core.layout import ResourceLayout
from arkrogue.materials.catalog.data import read_topic_catalog
from arkrogue.materials.catalog.index_db import common_metadata, ensure_catalog_index
from arkrogue.materials.formats.flat_tables import FlatTableReader
from arkrogue.materials.formats.table_schema import TableSchema
from arkrogue.materials.verification import file_identity
from tests.materials.catalog_fixture import common_catalog, topic_catalog
from tests.long_paths import deep_directory


class CatalogIndexTests(unittest.TestCase):
    def setUp(self):
        self.layout = ResourceLayout(
            Path(self.enterContext(tempfile.TemporaryDirectory()))
        )
        self.directory = self.layout.catalog("version")
        self.manifest = b"manifest"
        self.common = common_catalog(
            self.directory,
            "version",
            self.manifest,
            operators={"a": {"name": "干员", "phases": [{"level": 12}]}},
        )
        self.topic = topic_catalog(
            self.directory,
            "topic",
            "version",
            self.manifest,
            stages={"stage": {"name": "地图"}},
        )

    def open_index(self):
        return ensure_catalog_index(self.layout, "version", "topic")

    def test_index_reuses_stat_and_preserves_combined_digest_and_isolation(self):
        expected, sha = read_topic_catalog(self.topic)
        view, indexed_sha = self.open_index()
        self.assertEqual(indexed_sha, sha)
        self.assertEqual(dict(view), expected)
        operator = view.collection("operators")["a"]
        operator["phases"][0]["level"] = 99
        self.assertEqual(view.collection("operators")["a"]["phases"][0]["level"], 12)
        with patch.object(
            Path, "read_bytes", side_effect=AssertionError("JSON was read")
        ):
            self.assertEqual(self.open_index()[1], sha)
            meta = common_metadata(
                self.layout, "version", hashlib.sha256(self.manifest).hexdigest()
            )
        self.assertEqual(
            meta["sha256"], hashlib.sha256(self.common.read_bytes()).hexdigest()
        )
        topic_catalog(
            self.directory,
            "topic",
            "version",
            self.manifest,
            stages={"stage": {"name": "新地图"}},
        )
        changed, changed_sha = self.open_index()
        self.assertNotEqual(changed_sha, sha)
        self.assertEqual(changed["stages"]["stage"]["name"], "新地图")

    def test_stage_preview_invalidates_when_a_source_changes(self):
        view, _ = self.open_index()
        source = self.directory / "source.txt"
        source.write_bytes(b"first")
        value = {"enemies": [{"id": "enemy"}], "events": []}
        view.save_stage_preview(
            "stage", value, [(str(source), file_identity(source.stat()))]
        )
        result = view.stage_preview("stage")
        self.assertEqual(result, value)
        result["enemies"].clear()
        self.assertEqual(view.stage_preview("stage"), value)
        source.write_bytes(b"changed source")
        self.assertIsNone(view.stage_preview("stage"))

    def test_preview_uses_local_material_identity_after_official_bundle_is_moved(self):
        view, _ = self.open_index()
        official = self.layout.state / "official.ab"
        official.write_bytes(b"original")
        local = self.directory / "resources.sqlite"
        local.write_bytes(b"local index")
        value = {"enemies": [{"id": "enemy"}]}
        view.save_stage_preview(
            "stage",
            value,
            {
                "local": [(str(local), file_identity(local.stat()))],
                "level_bundle": {
                    "path": official.name,
                    "sha256": hashlib.sha256(official.read_bytes()).hexdigest(),
                    "fixed": False,
                },
            },
        )
        official.unlink()
        self.assertEqual(self.open_index()[0].stage_preview("stage"), value)
        local.unlink()
        self.assertIsNone(view.stage_preview("stage"))

    def test_unknown_topic_and_missing_database_do_not_write_over_index(self):
        view, _ = self.open_index()
        value = {"name": "记录", "levels": {1: {"$pairs": "字段"}, "1": "字符串键"}}
        view.save_planner_rows([("table", ["digest", "key"], value)])
        self.assertIsNone(ensure_catalog_index(self.layout, "version", "absent"))
        self.assertEqual(view.planner_row("table", ["digest", "key"]), value)
        path = self.layout.catalog_index_dir("version") / "catalog.sqlite"
        path.unlink()
        view.save_planner_row("table", "new", value)
        view.save_stage_preview("stage", value, [])
        self.assertFalse(path.exists())

    def test_empty_metadata_and_corrupt_file_rebuild_from_json(self):
        view, digest = self.open_index()
        path = self.layout.catalog_index_dir("version") / "catalog.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DELETE FROM meta")
        with self.assertRaises(ValueError):
            view.connect()
        view.save_stage_preview("stage", {}, [])
        self.assertEqual(self.open_index()[1], digest)
        path.write_bytes(b"not a database")
        self.assertEqual(self.open_index()[1], digest)

    @unittest.skipUnless(os.name == "nt", "Windows extended-length path")
    def test_long_path_read_write_and_reopen(self):
        root = self.enterContext(deep_directory())
        layout = ResourceLayout(root / ("a" * 104) / ("b" * 100))
        directory = layout.catalog("version")
        common_catalog(directory, "version", self.manifest)
        topic_catalog(directory, "topic", "version", self.manifest)
        view, digest = ensure_catalog_index(layout, "version", "topic")
        view.save_planner_row("stem", "key", {"value": 12})
        reopened, current = ensure_catalog_index(layout, "version", "topic")
        self.assertEqual(current, digest)
        self.assertEqual(reopened.planner_row("stem", "key"), {"value": 12})

    def test_key_offsets_and_point_lookup_match_whole_flatbuffer_decode(self):
        schema = TableSchema(
            "fixture",
            {
                "Root": {"f": [("entries", "Entry[]", 6)]},
                "Entry": {
                    "f": [("key", "System.String", 6), ("amount", "System.Int32", 6)]
                },
            },
        )
        data = bytearray(88)
        struct.pack_into("<I", data, 0, 16)
        struct.pack_into("<HHH", data, 8, 6, 8, 4)
        struct.pack_into("<iII", data, 16, 8, 4, 2)
        struct.pack_into("<IIHHHH", data, 28, 16, 28, 8, 12, 4, 8)
        struct.pack_into("<iIi", data, 44, 8, 24, 7)
        struct.pack_into("<iIi", data, 60, 24, 16, 9)
        struct.pack_into("<Icc", data, 72, 1, b"a", b"\0")
        struct.pack_into("<Icc", data, 80, 1, b"b", b"\0")
        reader = FlatTableReader(memoryview(data), schema)
        full = reader.object(reader.indirect(0), "Root", "root")["entries"]
        self.assertEqual(
            list(reader.iter_key_offsets("Root", "entries", "key")),
            [("a", 28), ("b", 32)],
        )
        for row in full:
            for sorted_keys in (True, False):
                self.assertEqual(
                    reader.read_entry_by_key(
                        "Root", "entries", "key", row["key"], sorted_keys=sorted_keys
                    ),
                    row,
                )
        self.assertIsNone(
            reader.read_entry_by_key("Root", "entries", "key", "c", sorted_keys=True)
        )
