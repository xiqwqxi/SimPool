"""Installation rollback and file verification checks with no official process."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from arkrogue.materials.installation import core_paths
from arkrogue.materials.inventory import verify_file
from arkrogue.core.pe_identity import pe_image_sha256
from tests.core.test_pe_identity import pe_fixture


class InstallationTests(unittest.TestCase):
    def test_both_original_manifests_and_indexes_are_selected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            expected = set()
            for layer, index in (
                ("PersistentData/Bundles", "current.idx"),
                ("StreamingAssets/AB/Windows", "base.idx"),
            ):
                prefix = "Arknights_Data/" + layer + "/"
                path = root / (prefix + "hot_update_list.json")
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({"manifestName": index}))
                expected.update((prefix + "hot_update_list.json", prefix + index))
            self.assertEqual(core_paths(root, {"files": []}), expected)

    def test_hotfix_import_links_unchanged_fixed_core_and_preserves_official_files(
        self,
    ):
        from unittest.mock import patch

        from arkrogue.core.client_version import manifest_client_version
        from arkrogue.materials.installation import MaterialPreparation
        from arkrogue.assets.deploy.storage import remove_managed

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state, client = root / "state", root / "official"
            names = (
                "GameAssembly.dll",
                "Arknights_Data/il2cpp_data/Metadata/global-metadata.dat",
            )
            rows = []
            for name in names:
                target = client / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(
                    pe_fixture()[0] if name == "GameAssembly.dll" else name.encode()
                )
                rows.append(
                    {
                        "path": name,
                        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                    }
                )
            for layer in ("PersistentData/Bundles", "StreamingAssets/AB/Windows"):
                path = client / "Arknights_Data" / layer
                path.mkdir(parents=True)
                (path / "index.idx").write_bytes(b"index")
            stream_manifest = (
                client
                / "Arknights_Data/StreamingAssets/AB/Windows/hot_update_list.json"
            )
            stream_manifest.write_text(json.dumps({"manifestName": "index.idx"}))
            hot = client / "Arknights_Data/PersistentData/Bundles/hot_update_list.json"

            def build_catalog(args):
                output = args[args.index("--output") + 1]
                (output / "common-catalog.json").write_text(
                    json.dumps({"sources": {"public_key": {"xml": "test"}}})
                )
                (output / "topics").mkdir()
                (output / "topics/rogue_6.json").write_text("{}")

            def publish(work, fixed, indexes, materials, catalog):
                fixed.rename(materials)
                indexes.rename(catalog)

            with (
                patch(
                    "arkrogue.materials.installation.import_profile",
                    return_value={"files": names, "table_stems": []},
                ),
                patch(
                    "arkrogue.materials.installation.build_resource_index_db",
                ),
                patch("arkrogue.materials.formats.signed_assets.verify_signature"),
                patch.object(
                    MaterialPreparation, "build_catalog", side_effect=build_catalog
                ),
            ):

                def prepare(version):
                    hot.write_text(
                        json.dumps({"versionId": version, "manifestName": "index.idx"})
                    )
                    identity = manifest_client_version(
                        {
                            "hot_update_version": version,
                            "files": rows,
                            "binary_pe_sha256": pe_image_sha256(
                                client / "GameAssembly.dll"
                            ),
                        }
                    )
                    job = MaterialPreparation(
                        lambda _: None,
                        state=state,
                        identity=identity,
                        checkpoint=lambda: None,
                        publish=publish,
                    )
                    return Path(job.prepare(client)["materials"])

                old, new = prepare("first"), prepare("second")
            for name in names:
                original, fixed = client / name, new / "client" / name
                self.assertTrue(os.path.samefile(fixed, old / "client" / name))
                self.assertFalse(os.path.samefile(fixed, original))
            remove_managed(state, old.relative_to(state))
            for row in rows:
                fixed = new / "client" / row["path"]
                verify_file(fixed, fixed.stat().st_size, row["sha256"])
                self.assertFalse(fixed.stat().st_mode & 0o200)

    def test_same_size_and_timestamps_do_not_hide_changed_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "material"
            path.write_bytes(b"first")
            stat = path.stat()
            expected = hashlib.sha256(b"first").hexdigest()
            verify_file(path, 5, expected)
            path.write_bytes(b"other")
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            with self.assertRaisesRegex(ValueError, "身份"):
                verify_file(path, 5, expected)
