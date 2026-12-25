from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import unittest

from arkrogue.materials.adapter_evidence import record_change_set, record_baseline
from tests.materials.catalog_fixture import common_catalog


class AdapterEvidenceTests(unittest.TestCase):
    def write_material(self, root, files):
        root.mkdir(parents=True)
        (root / "manifest.json").write_text(
            json.dumps(
                {
                    "files": [
                        {"path": key, "sha256": value} for key, value in files.items()
                    ]
                }
            ),
            encoding="utf-8",
        )

    def context(self, directory, version, manifest, catalog):
        return SimpleNamespace(
            directory=directory,
            material_version=version,
            binary_sha256="binary-" + version,
            metadata_sha256="metadata-" + version,
            manifest_sha256=manifest,
            catalog_sha256=catalog,
        )

    def test_change_set_and_verified_baseline(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            old_materials, new_materials = root / "old-m", root / "new-m"
            old_catalog, new_catalog = root / "old-c", root / "new-c"
            self.write_material(old_materials, {"a.ab": "a", "b.ab": "b"})
            self.write_material(new_materials, {"a.ab": "a2", "c.ab": "c"})
            common_catalog(
                old_catalog,
                "1",
                (old_materials / "manifest.json").read_bytes(),
                operators={"char_a": {"name": "A"}},
            )
            common_catalog(
                new_catalog,
                "2",
                (new_materials / "manifest.json").read_bytes(),
                operators={"char_a": {"name": "A2"}, "char_b": {"name": "B"}},
            )
            old = self.context("old", "1", "manifest-old", "catalog-old")
            new = self.context("new", "2", "manifest-new", "catalog-new")
            result = record_change_set(
                root, old, new, old_materials, new_materials, old_catalog, new_catalog
            )
            record = json.loads(
                (
                    root / "records/adapters" / ("change-" + result["id"] + ".json")
                ).read_bytes()
            )
            self.assertEqual(
                record["files"],
                {"added": ["c.ab"], "removed": ["b.ab"], "changed": ["a.ab"]},
            )
            self.assertEqual(record["catalog"]["operators"]["added"], ["char_b"])
            self.assertFalse(record["verification"]["player_environment_ready"])
            baseline = record_baseline(root, new, change_set=result["id"])
            saved = json.loads((root / "records/adapters/baseline.json").read_bytes())
            self.assertEqual(saved["directory"], "new")
            self.assertTrue(saved["verification"]["player_environment_ready"])
            self.assertEqual(baseline["change_set"], result["id"])


if __name__ == "__main__":
    unittest.main()
