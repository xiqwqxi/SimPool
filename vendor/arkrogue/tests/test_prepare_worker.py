"""Worker state isolation checks with a tiny local catalog and fixed files."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import stat
import tempfile
import unittest

from arkrogue.materials.inventory import files_digest, remove_managed_tree
from tools.prepare_worker import _catalog, _materials, prepare_worker


class PrepareWorkerTests(unittest.TestCase):
    def setUp(self):
        self.source = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(remove_managed_tree, self.source)
        self.worker = self.source / "workers/slot-2"
        self.registry = self.source / "game-versions.json"
        self.registry.write_text(
            json.dumps(
                {"active": "active", "installed": {"active": {"directory": "active"}}}
            ),
            encoding="utf-8",
        )

    def fixed_files(self):
        materials = self.source / "materials/active"
        root = materials / "client"
        root.mkdir(parents=True)
        entries = []
        for name in ("fixed", "writable", "other.sqlite"):
            path = root / name
            raw = name.encode()
            path.write_bytes(raw)
            if name != "writable":
                path.chmod(stat.S_IREAD)
            entries.append(
                dict(path=name, size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
            )
        (materials / "manifest.json").write_text(
            json.dumps(dict(files=entries, files_digest_sha256=files_digest(entries))),
            encoding="utf-8",
        )
        (root / "untracked").touch()
        return materials

    def test_only_fixed_manifest_files_can_be_linked(self):
        materials = self.fixed_files()
        dest = self.worker / "materials/active"
        _materials(materials, dest, self.source)
        self.assertFalse((dest / "manifest.json").samefile(materials / "manifest.json"))
        self.assertFalse((dest / "client/untracked").exists())
        self.assertFalse((dest / "client/fixed").stat().st_mode & stat.S_IWRITE)
        for name in ("writable", "other.sqlite"):
            self.assertFalse(
                (dest / "client" / name).samefile(materials / "client" / name)
            )
        remove_managed_tree(self.worker)
        self.assertEqual((materials / "client/fixed").read_bytes(), b"fixed")
        self.assertFalse((materials / "client/fixed").stat().st_mode & stat.S_IWRITE)

    def test_catalog_database_is_independent_and_sidecars_are_rejected(self):
        catalog = self.source / "catalog/active"
        target = self.worker / "catalog/active"
        (catalog / "topics").mkdir(parents=True)
        (catalog / "common-catalog.json").write_bytes(b"{}")
        (catalog / "topics/rogue_6.json").write_bytes(b"{}")
        original = catalog / "resources.sqlite"
        copied = target / "resources.sqlite"
        with closing(sqlite3.connect(original)) as db:
            db.execute("CREATE TABLE test(value INTEGER)")
        _catalog(catalog, target)
        self.assertFalse(copied.samefile(original))
        with closing(sqlite3.connect(copied)) as db:
            db.execute("INSERT INTO test VALUES(1)")
            db.commit()
        with closing(sqlite3.connect(original)) as db:
            self.assertEqual(db.execute("SELECT * FROM test").fetchall(), [])
        (catalog / "resources.sqlite-wal").touch()
        with self.assertRaisesRegex(ValueError, "sidecar"):
            _catalog(catalog, self.source / "other")

    def test_failed_setup_never_publishes_a_partial_worker(self):
        materials = self.fixed_files()
        (materials / "client/writable").write_bytes(b"bad file")
        with self.assertRaises(ValueError):
            prepare_worker(self.source, 2)
        self.assertEqual(list(self.worker.parent.iterdir()), [])
        self.assertEqual((materials / "client/fixed").read_bytes(), b"fixed")
        self.assertFalse((materials / "client/fixed").stat().st_mode & stat.S_IWRITE)

    def test_reserved_slot_and_existing_worker_are_untouchable(self):
        for slot in (1, 0, -1, True):
            with self.assertRaises(ValueError):
                prepare_worker(self.source, slot)
        self.worker.mkdir(parents=True)
        busy = self.worker / ".ark-player.lock"
        busy.write_bytes(b"occupied")
        with self.assertRaises(FileExistsError):
            prepare_worker(self.source, 2)
        self.assertEqual(busy.read_bytes(), b"occupied")

    def test_active_directory_cannot_escape_source(self):
        self.registry.write_text(json.dumps({"active": "../other"}), encoding="utf-8")
        with self.assertRaises(ValueError):
            prepare_worker(self.source, 2)
        self.assertFalse(self.worker.exists())
