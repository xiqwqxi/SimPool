"""Verify the scene mapping cache against signed material and runtime exports."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from cryptography.exceptions import InvalidSignature

from arkrogue.core.layout import ResourceLayout
from arkrogue.assets.conversion.store import atomic_json
from arkrogue.assets.deploy.scene_pairs import (
    CACHE_SCHEMA,
    EXPORT_SCHEMA,
    TABLE_NAME,
    has_valid_scene_pairs,
    load_scene_pairs,
    publish_scene_pairs,
)
from arkrogue.assets.deploy.storage import cleanup_targets, storage_status
from tests.materials.test_signed_assets import sign, signing_key
from arkrogue.core.errors import DomainError


class ScenePairsCacheTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_key, cls.public_key = signing_key()
        cls.raw = sign(cls.private_key, b"original table")

    def setUp(self):
        work = self.enterContext(TemporaryDirectory())
        self.layout = ResourceLayout(Path(work))
        self.version = SimpleNamespace(
            directory="26-11-27-15-08-30-14016618--" + "a" * 24,
            material_version="26-11-27-15-08-30-14016618",
        )
        self.exported = self.layout.staging / "export.json"
        self.source = {
            "relative_path": "Arknights_Data/PersistentData/Bundles/battle.ab",
            "bundle_sha256": "b" * 64,
        }

    def export(self, pairs, **fields):
        atomic_json(
            self.exported,
            {
                "schema": EXPORT_SCHEMA,
                "material_version": self.version.material_version,
                "pairs": pairs,
                **fields,
            },
        )

    def publish(self, raw=None):
        return publish_scene_pairs(
            self.layout,
            self.version,
            self.source,
            self.raw if raw is None else raw,
            self.public_key,
            self.exported,
        )

    def load(self, raw=None):
        return load_scene_pairs(
            self.layout, self.version, self.raw if raw is None else raw, self.public_key
        )

    def test_publishes_sorted_normalized_mapping_bound_to_signed_table(self):
        self.export({"Z": {"sceneId": "map-z", "levelId": "Z"}, "a": "map-a"})
        path = self.publish()
        self.assertEqual(path, self.layout.scene_pairs(self.version.directory))
        data = json.loads(path.read_bytes())
        self.assertEqual(
            data,
            {
                "schema": CACHE_SCHEMA,
                "material_version": self.version.material_version,
                "table_name": TABLE_NAME,
                "table_bundle": self.source["relative_path"],
                "table_bundle_sha256": self.source["bundle_sha256"],
                "table_raw_sha256": hashlib.sha256(self.raw).hexdigest(),
                "pairs": {"a": "map-a", "z": "map-z"},
            },
        )
        self.assertEqual(list(data["pairs"]), ["a", "z"])
        self.assertEqual(self.load(), data["pairs"])
        self.assertTrue(
            has_valid_scene_pairs(self.layout, self.version, self.raw, self.public_key)
        )

    def test_missing_corrupt_or_mismatched_cache_requests_initialization(self):
        def assert_missing(raw=self.raw):
            with self.assertRaises(DomainError) as caught:
                self.load(raw)
            self.assertEqual(caught.exception.code, "content.scene_pairs_missing")
            self.assertEqual(caught.exception.phase, "resource_planning")
            self.assertIn("初始化", caught.exception.recovery)
            self.assertFalse(
                has_valid_scene_pairs(self.layout, self.version, raw, self.public_key)
            )

        assert_missing()
        self.export({})
        path = self.publish()
        self.assertEqual(self.load(), {})
        assert_missing(sign(self.private_key, b"different signed table"))
        data = json.loads(path.read_bytes())
        atomic_json(path, {**data, "material_version": "another version"})
        assert_missing()
        path.write_bytes(b"{")
        assert_missing()

    def test_signature_failure_is_not_a_cache_miss(self):
        self.export({})
        bad = self.raw + b"x"
        with self.assertRaises(InvalidSignature):
            self.publish(bad)
        with self.assertRaises(InvalidSignature):
            has_valid_scene_pairs(self.layout, self.version, bad, self.public_key)

    def test_duplicate_or_wrong_version_export_preserves_previous_cache(self):
        self.export({"a": "map-a"})
        self.publish()
        self.export({"A": "map-a", "a": "map-b"})
        with self.assertRaisesRegex(DomainError, "关卡编号重复"):
            self.publish()
        self.export({}, material_version="another version")
        with self.assertRaisesRegex(DomainError, "材料版本"):
            self.publish()
        self.assertEqual(self.load(), {"a": "map-a"})

    def test_storage_recognizes_version_files_and_abandoned_exports(self):
        state = self.layout.state
        self.layout.materials(self.version.directory).mkdir(parents=True)
        self.export({})
        active = self.publish()
        old_version = "26-11-13-06-34-18-84612175"
        old = self.layout.scene_pairs(old_version)
        old.write_bytes(active.read_bytes())
        stage_root = self.layout.staging / "scene-pairs"
        abandoned = stage_root / ("123-" + "b" * 32 + ".json.tmp")
        live = stage_root / ("456-" + "a" * 32 + ".json")
        atomic_json(abandoned, {})
        atomic_json(live, {})
        with patch(
            "arkrogue.assets.deploy.storage.process_running",
            side_effect=lambda pid: pid == 456,
        ):
            status = storage_status(state)
        row = next(r for r in status["rows"] if r["path"] == "cache/scene-pairs")
        self.assertEqual(row["name"], "场景复用映射")
        self.assertCountEqual(
            status["cleanup_paths"],
            [self.layout.relative(old), self.layout.relative(abandoned)],
        )
        self.assertEqual(status["unknown_paths"], [])

        self.layout.materials(old_version).mkdir()
        with (
            patch(
                "arkrogue.materials.context.material_directory",
                return_value=self.version.directory,
            ),
            patch(
                "arkrogue.assets.deploy.storage.material_key",
                return_value=old_version,
            ),
        ):
            self.assertIn(
                self.layout.relative(old),
                cleanup_targets(
                    state,
                    active_store=None,
                    material=old_version,
                    include_obsolete=False,
                ),
            )
