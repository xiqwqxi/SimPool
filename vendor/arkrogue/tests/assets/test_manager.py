"""Verify concurrency, cleanup ownership and layout through the public manager."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tests.materials.catalog_fixture import common_catalog, topic_catalog
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from arkrogue.core.client_version import LEGACY_BINARY_SHA256, SUPPORTED_CLIENT
from arkrogue.core.layout import ResourceLayout
from arkrogue.assets.manager import AssetManager
from arkrogue.assets.conversion.store import atomic_json
from arkrogue.core.runtime_paths import PROGRAM


class AssetManagerTests(unittest.TestCase):
    def setUp(self):
        staging = PROGRAM / ".local/staging"
        staging.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=staging)
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve()
        self.resources = AssetManager(state=self.state)
        self.addCleanup(self.resources.close)
        self.run = self.state / "runtime/launcher" / ("a" * 32)
        self.run.mkdir(parents=True)
        (self.run / "input.json").write_text("original", encoding="utf-8")

    def test_new_use_invalidates_an_existing_cleanup_plan(self):
        plan = self.resources.plan_cleanup()
        use = self.resources.retain("pending-start", [self.run / "input.json"])
        with self.assertRaisesRegex(ValueError, "清理条件已变化"):
            self.resources.cleanup(plan)
        self.assertTrue(self.run.is_dir())
        self.assertEqual(self.resources.storage_status()["cleanup_paths"], [])
        use.close()
        result = self.resources.cleanup(self.resources.plan_cleanup())
        self.assertEqual(
            result["deleted"], [self.run.relative_to(self.state).as_posix()]
        )

    def test_changed_files_invalidate_cleanup_before_any_deletion(self):
        plan = self.resources.plan_cleanup()
        (self.run / "new.json").write_text("new", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "清理条件已变化"):
            self.resources.cleanup(plan)
        self.assertTrue((self.run / "new.json").exists())

    def test_plan_cannot_be_executed_in_another_data_root(self):
        other = AssetManager(state=self.state / "other")
        with self.assertRaisesRegex(ValueError, "不属于"):
            other.cleanup(self.resources.plan_cleanup())
        self.assertTrue(self.run.exists())

    def test_automatic_reclamation_preserves_runtime_and_unknown_files(self):
        unknown = self.state / "cache/manual.txt"
        unknown.parent.mkdir()
        unknown.write_text("keep", encoding="utf-8")
        self.resources.reclaim_for_space()
        self.assertTrue(self.run.exists())
        self.assertIn(
            "cache/manual.txt", self.resources.storage_status()["unknown_paths"]
        )
        self.assertEqual(unknown.read_text(encoding="utf-8"), "keep")

    def create_old_materials(self):
        version = SimpleNamespace(directory="old")
        root, catalog = self.resources.version_paths(version)
        atomic_json(
            root / "manifest.json",
            {
                "hot_update_version": SUPPORTED_CLIENT["version_id"],
                "binary_pe_sha256": SUPPORTED_CLIENT["binary_pe_sha256"],
                "files": [
                    {
                        "path": "GameAssembly.dll",
                        "sha256": LEGACY_BINARY_SHA256,
                    },
                    {
                        "path": "Arknights_Data/il2cpp_data/Metadata/global-metadata.dat",
                        "sha256": SUPPORTED_CLIENT["metadata_sha256"],
                    },
                ],
            },
        )
        atomic_json(catalog / "battle-catalog.json", {})
        return version, root, catalog

    def test_old_material_cleanup_obeys_version_use(self):
        _, root, _ = self.create_old_materials()
        with patch(
            "arkrogue.materials.context.material_directory",
            return_value="current",
        ):
            use = self.resources.retain("candidate-version", [root])
            with self.assertRaisesRegex(ValueError, "仍被使用"):
                self.resources.plan_cleanup(material="old")
            use.close()
            with self.resources.retain("unrelated-player", [self.run]):
                self.resources.cleanup(self.resources.plan_cleanup(material="old"))
            self.assertFalse(root.exists())
            self.assertTrue(self.run.exists())

    def test_reader_uses_invalidate_old_cleanup_plan_before_opening_files(self):
        version, materials, catalog_root = self.create_old_materials()
        catalog = SimpleNamespace(sha256="digest", data={})
        opening = Event()
        finish_opening = Event()

        with (
            patch(
                "arkrogue.materials.context.material_directory",
                return_value="current",
            ),
            patch("arkrogue.materials.catalog.battle_details.BattleDetails") as details,
            ThreadPoolExecutor(max_workers=1) as executor,
        ):
            plan = self.resources.plan_cleanup(material=version.directory)

            def open_details(*args, **kwargs):
                opening.set()
                self.assertTrue(finish_opening.wait(5))
                return details.return_value

            details.side_effect = open_details
            detail = executor.submit(
                self.resources.stage_details, version, catalog, "stage"
            )
            try:
                self.assertTrue(opening.wait(5))
                with self.assertRaisesRegex(ValueError, "清理条件已变化"):
                    self.resources.cleanup(plan)
                self.assertTrue(materials.is_dir())
                self.assertTrue(catalog_root.is_dir())
                self.assertTrue(self.run.is_dir())
            finally:
                finish_opening.set()
            detail.result(timeout=5)

            with self.assertRaisesRegex(ValueError, "资源仍被使用"):
                self.resources.plan_cleanup(material=version.directory)
            self.resources.close_details()
            self.resources.cleanup(
                self.resources.plan_cleanup(material=version.directory)
            )
            self.assertFalse(materials.exists())
            self.assertFalse(catalog_root.exists())

    def test_directory_identifiers_cannot_change_the_layout(self):
        layout = ResourceLayout(self.state)
        self.assertEqual(
            layout.store("storekey"),
            self.state / "cache/player-resources/storekey",
        )
        for value in ("..", "../other", "a/b", "C:other", "a\\b"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                layout.materials(value)

    def test_catalog_references_use_the_explicit_data_root(self):
        import hashlib
        from arkrogue.materials.catalog.store import catalog_reference

        material = self.resources.layout.materials("version") / "manifest.json"
        atomic_json(
            material,
            {
                "hot_update_version": SUPPORTED_CLIENT["version_id"],
                "binary_pe_sha256": SUPPORTED_CLIENT["binary_pe_sha256"],
                "files": [
                    {
                        "path": "GameAssembly.dll",
                        "sha256": LEGACY_BINARY_SHA256,
                    },
                    {
                        "path": "Arknights_Data/il2cpp_data/Metadata/global-metadata.dat",
                        "sha256": SUPPORTED_CLIENT["metadata_sha256"],
                    },
                ],
            },
        )
        from arkrogue.materials.catalog.data import combined_digest

        directory = self.resources.layout.catalog("version")
        raw = material.read_bytes()
        version = SUPPORTED_CLIENT["version_id"]
        common = common_catalog(directory, version, raw)
        topic = topic_catalog(directory, "rogue_6", version, raw)
        reference = catalog_reference(
            combined_digest(
                hashlib.sha256(common.read_bytes()).hexdigest(),
                hashlib.sha256(topic.read_bytes()).hexdigest(),
            ),
            state=self.state,
        )
        self.assertEqual(reference.state, self.state)
        self.assertEqual(reference.version.directory, "version")

    def test_battle_planning_session_reuses_and_invalidates_catalog_entry(self):
        from arkrogue.assets.planning.session import BattlePlanningSession

        _, root, catalog_dir = self.create_old_materials()
        catalog_path = catalog_dir / "battle-catalog.json"
        atomic_json(catalog_path, {"material_version": "v1", "marker": 1})
        cache = {}
        args = SimpleNamespace(
            catalog=catalog_path, materials=root, planning_cache=cache
        )
        first = BattlePlanningSession(args)
        self.assertEqual(first.catalog["marker"], 1)
        self.assertIn("_catalog_entry", cache)

        with patch("arkrogue.assets.planning.session.json.loads") as loads:
            second = BattlePlanningSession(args)
            loads.assert_not_called()
        self.assertIs(second.catalog, first.catalog)
        self.assertEqual(second.catalog_hash, first.catalog_hash)

        atomic_json(catalog_path, {"material_version": "v1", "marker": 22})
        third = BattlePlanningSession(args)
        self.assertEqual(third.catalog["marker"], 22)
        self.assertNotEqual(third.catalog_hash, first.catalog_hash)


if __name__ == "__main__":
    unittest.main()
