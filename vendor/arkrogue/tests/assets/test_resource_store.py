"""Exercise shared reuse, interrupted publication and process-tree ownership."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from arkrogue.assets.conversion import player_builder as prepare_player
from arkrogue.assets.conversion.store import (
    MUTABLE_MANIFEST,
    atomic_json,
    prepare_shared,
)
from arkrogue.core.runtime_paths import PROGRAM
from tests.long_paths import deep_directory
from arkrogue.core.state_access import inherited_lease, state_lease


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _staging_tempdir():
    staging = PROGRAM / ".local/staging"
    staging.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=staging)


class SharedStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = _staging_tempdir()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve()
        self.materials = self.state / "materials/version"
        self.materials.mkdir(parents=True)
        self.rows = []
        for relative in (
            "GameAssembly.dll",
            "Arknights_Data/il2cpp_data/Metadata/global-metadata.dat",
            MUTABLE_MANIFEST,
            "Arknights_Data/StreamingAssets/AB/Windows/a.ab",
            "Arknights_Data/StreamingAssets/AB/Windows/b.ab",
        ):
            data = ("UnityFS\0" + relative).encode()
            target = self.materials / "client" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            self.rows.append(
                {"path": relative, "size": len(data), "sha256": digest(data)}
            )
        self.manifest = {"hot_update_version": "test", "files": self.rows}
        raw = json.dumps(self.manifest).encode()
        (self.materials / "manifest.json").write_bytes(raw)
        source = self.state / "converter.py"
        source.write_text("# converter revision one", encoding="utf-8")
        self.converted = []

        def convert(reader, incoming, outgoing, schemas):
            self.converted.append(incoming.name)
            shutil.copyfile(incoming, outgoing)
            return {"kind": "test-package"}

        self.converter = SimpleNamespace(
            __file__=str(source),
            UNITY_VERSION="2021.3.39f1",
            digest=digest,
            load_manifest=lambda _: (self.manifest, raw),
            select_content_rows=lambda manifest, selected: [
                r for r in self.rows if r["path"] in selected
            ],
            reader_identity=lambda *args: {
                "unitypy_version": "test",
                "type_database_sha256": "types",
                "codec_source_sha256": "codec",
            },
            file_digest=lambda p: digest(p.read_bytes()),
            safe_path=prepare_player.safe_path,
            configure_shared_reader=lambda *args: None,
            validate_bootstrap_options=lambda *args: None,
            camera_schema=lambda *args, **kwargs: None,
            serialized_core=lambda _: False,
            prepare_unity_file=convert,
            prepare_offline_hot_update_list=lambda materials, root, files: (
                root / MUTABLE_MANIFEST
            ).write_bytes(b"{}"),
        )
        self.a, self.b = [r["path"] for r in self.rows[-2:]]

    def prepare(self, paths, **options):
        return prepare_shared(
            self.materials,
            Path("unused"),
            Path("unused"),
            set(paths),
            None,
            self.converter,
            **options,
        )

    def test_theme_batches_share_converter_setup(self):
        session = {}
        with patch.object(self.converter, "camera_schema") as schema:
            self.prepare([self.a], conversion_session=session)
            self.prepare([self.b], conversion_session=session)
        schema.assert_called_once()
        self.assertEqual(self.converted, ["a.ab", "b.ab"])

    def test_combinations_and_source_comment_changes_reuse_one_inventory(self):
        root = self.prepare([self.a])
        self.assertEqual(self.prepare([self.a, self.b]), root)
        self.assertEqual(self.prepare([self.a]), root)
        Path(self.converter.__file__).write_text("# comment changed", encoding="utf-8")
        self.assertEqual(self.prepare([self.a, self.b]), root)
        self.assertEqual(self.converted, ["a.ab", "b.ab"])
        self.assertEqual(len(list(root.parent.iterdir())), 1)
        data = json.loads((root / "prepared.json").read_bytes())
        self.assertEqual(len(data["files"]), 2)
        self.assertEqual(data["last_preparation"]["new_bytes"], 0)

    def test_codec_binary_change_and_legacy_recipe_reuse_selected_outputs(self):
        from arkrogue.assets.conversion import store as resource_store
        from arkrogue.assets.deploy.storage import cleanup_candidates, remove_managed

        with patch.object(resource_store, "CODEC_VERSION", "1" * 64):
            old = self.prepare([self.a, self.b])
        new = self.prepare([self.a])
        self.assertNotEqual(old, new)
        self.assertEqual(self.converted, ["a.ab", "b.ab"])
        self.assertTrue(os.path.samefile(old / self.a, new / self.a))
        self.assertFalse((new / self.b).exists())
        stamp = new / "prepared.json"
        before = json.loads(stamp.read_bytes())
        self.assertEqual(before["last_preparation"]["converted_files"], 0)
        self.assertEqual(before["last_preparation"]["reused_files"], 1)
        reader = self.converter.reader_identity()
        reader["codec_source_sha256"] = "3" * 64
        with patch.object(self.converter, "reader_identity", return_value=reader):
            self.assertEqual(self.prepare([self.a]), new)
        self.assertNotIn(
            old.relative_to(self.state).as_posix(),
            cleanup_candidates(
                self.state, active_store=before["store_id"], active_run=None
            )[0],
        )
        before["runtime_verified"] = True
        atomic_json(stamp, before)
        self.assertIn(
            old.relative_to(self.state).as_posix(),
            cleanup_candidates(
                self.state, active_store=before["store_id"], active_run=None
            )[0],
        )
        remove_managed(self.state, old.relative_to(self.state))
        self.assertEqual(
            (new / self.a).read_bytes(),
            (self.materials / "client" / self.a).read_bytes(),
        )
        self.assertFalse((new / self.a).stat().st_mode & 0o200)

    def test_reused_output_falls_back_to_verified_copy(self):
        old = self.prepare([self.a])
        self.manifest["hot_update_version"] = "updated"
        with patch(
            "arkrogue.materials.inventory.os.link",
            side_effect=OSError("unsupported"),
        ):
            new = self.prepare([self.a])
        self.assertFalse(os.path.samefile(old / self.a, new / self.a))
        self.assertEqual((new / self.a).read_bytes(), (old / self.a).read_bytes())
        self.assertEqual(self.converted, ["a.ab"])

    def test_camera_changes_only_invalidate_outputs_depending_on_its_structure(self):
        camera = "Arknights_Data/StreamingAssets/AB/Windows/battle/[pack]common.ab"
        source = self.materials / "client" / camera
        source.parent.mkdir(parents=True)
        source.write_bytes(b"first")
        camera_row = {"path": camera, "size": 5, "sha256": digest(b"first")}
        self.rows.append(camera_row)
        self.converter.CAMERA_SCHEMA_BUNDLE = prepare_player.CAMERA_SCHEMA_BUNDLE
        self.converter.camera_schema_source = prepare_player.camera_schema_source
        self.converter.conversion_inputs = prepare_player.conversion_inputs
        self.converter.camera_schema_digest = lambda original, _: original
        self.converter.camera_schema = unittest.mock.Mock(return_value=("schema", None))
        convert = self.converter.prepare_unity_file

        def convert_with_camera(reader, incoming, outgoing, schemas):
            details = convert(reader, incoming, outgoing, schemas)
            details["object_conversions"] = (
                [{"type": "Camera"}] if incoming.name == "a.ab" else []
            )
            return details

        self.converter.prepare_unity_file = convert_with_camera
        old = self.prepare([self.a, self.b])
        stamp = old / "prepared.json"
        legacy = json.loads(stamp.read_bytes())
        for row in legacy["files"]:
            if row["path"] == self.b:
                row["conversion_inputs"] = {camera: digest(b"first")}
        atomic_json(stamp, legacy)

        self.manifest["hot_update_version"] = "updated"
        source.write_bytes(b"other")
        camera_row["sha256"] = digest(b"other")
        self.converter.camera_schema.reset_mock()
        new = self.prepare([self.b])
        self.converter.camera_schema.assert_not_called()
        self.assertTrue(os.path.samefile(old / self.b, new / self.b))
        self.assertEqual(self.prepare([self.a]), new)
        self.assertTrue(os.path.samefile(old / self.a, new / self.a))
        self.assertEqual(self.converted, ["a.ab", "b.ab"])

        self.manifest["hot_update_version"] = "another update"
        source.write_bytes(b"third")
        camera_row["sha256"] = digest(b"third")
        self.converter.camera_schema.return_value = ("different schema", None)
        final = self.prepare([self.a, self.b])
        self.assertTrue(os.path.samefile(old / self.b, final / self.b))
        self.assertFalse(os.path.samefile(old / self.a, final / self.a))
        self.assertEqual(self.converted, ["a.ab", "b.ab", "a.ab"])

    def test_camera_reuse_resolves_unfixed_public_bundle(self):
        from arkrogue.assets.conversion.selection import SourceDescriptor

        relative = "Arknights_Data/StreamingAssets/AB/Windows/battle/[pack]common.ab"
        source = self.state / "official-common.ab"
        source.write_bytes(b"camera")
        descriptor = SourceDescriptor("official", source, None, 6, digest(b"camera"))
        self.converter.CAMERA_SCHEMA_BUNDLE = prepare_player.CAMERA_SCHEMA_BUNDLE
        self.converter.camera_schema_source = prepare_player.camera_schema_source
        self.converter.conversion_inputs = prepare_player.conversion_inputs
        self.converter.camera_schema_digest = lambda original, _: original
        convert = self.converter.prepare_unity_file

        def read_schema(_reader, _client, *, verifier, source_resolver):
            self.assertEqual(source_resolver(), descriptor)
            return ("camera-schema", None)

        def convert_camera(*args):
            return {**convert(*args), "object_conversions": [{"type": "Camera"}]}

        self.converter.camera_schema = read_schema
        self.converter.prepare_unity_file = convert_camera
        old = self.prepare([self.a], source_map={relative: descriptor})
        self.manifest["hot_update_version"] = "other version"
        new = self.prepare([self.a], source_map={relative: descriptor})
        self.assertNotEqual(old, new)
        self.assertTrue(os.path.samefile(old / self.a, new / self.a))
        self.assertEqual(self.converted, ["a.ab"])

    def test_hot_update_adopts_matching_file_but_reconverts_changed_file(self):
        self.prepare([self.a, self.b])
        original = self.materials
        self.materials = original.with_name("updated")
        shutil.copytree(original, self.materials)
        path = self.materials / "client" / self.b
        data = b"UnityFS\0updated"
        path.write_bytes(data)
        self.rows[-1].update(size=len(data), sha256=digest(data))
        self.manifest["hot_update_version"] = "updated"
        self.converter.load_manifest = lambda _: (
            self.manifest,
            json.dumps(self.manifest).encode(),
        )
        root = self.prepare([self.a, self.b])
        self.assertEqual(self.converted, ["a.ab", "b.ab", "b.ab"])
        indexed = json.loads((root / "prepared.json").read_bytes())
        self.assertEqual(indexed["last_preparation"]["reused_files"], 1)
        self.assertEqual(
            (root / self.a).read_bytes(), (original / "client" / self.a).read_bytes()
        )
        self.assertEqual((root / self.b).read_bytes(), data)

    def test_conversion_rule_change_reuses_files_that_never_need_conversion(self):
        source = self.materials / "client" / self.a
        source.write_bytes(b"plain")
        self.rows[-2].update(size=5, sha256=digest(b"plain"))
        root = self.prepare([self.a, self.b])
        with patch("arkrogue.assets.conversion.store.CONVERSION_VERSION", "new-recipe"):
            updated = self.prepare([self.a, self.b])
        self.assertNotEqual(root, updated)
        self.assertEqual(self.converted, ["b.ab", "b.ab"])
        indexed = json.loads((updated / "prepared.json").read_bytes())
        self.assertEqual(indexed["last_preparation"]["reused_files"], 1)

    def test_matching_bundle_is_reusable_after_moving_to_the_hot_update_layer(self):
        self.prepare([self.a])
        relative = self.a.replace(
            "StreamingAssets/AB/Windows", "PersistentData/Bundles"
        )
        target = self.materials / "client" / relative
        shutil.copyfile(self.materials / "client" / self.a, target)
        self.rows[-2]["path"] = relative
        root = self.prepare([relative])
        self.assertEqual(self.converted, ["a.ab"])
        self.assertEqual((root / relative).read_bytes(), target.read_bytes())

    def test_incomplete_publication_is_recovered_on_next_prepare(self):
        root = self.prepare([self.a])
        source = self.materials / "client" / self.b
        target = root / self.b
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        atomic_json(
            root / "transaction.json",
            {
                "staging": ".pending-interrupted",
                "files": [
                    {
                        "path": self.b,
                        "output_bytes": source.stat().st_size,
                        "output_sha256": digest(source.read_bytes()),
                    }
                ],
            },
        )
        self.prepare([self.a, self.b])
        self.assertFalse((root / "transaction.json").exists())
        self.assertEqual(self.converted, ["a.ab", "b.ab"])

    def test_missing_output_is_recreated_with_its_published_digest(self):
        root = self.prepare([self.a, self.b])
        original = (root / self.a).read_bytes()
        (root / self.a).unlink()
        self.prepare([self.a, self.b])
        self.assertEqual((root / self.a).read_bytes(), original)
        self.assertEqual(self.converted, ["a.ab", "b.ab", "a.ab"])

    def test_missing_mutable_manifest_is_restored_on_a_cache_hit(self):
        root = self.prepare([self.a])
        (root / MUTABLE_MANIFEST).unlink()
        self.prepare([self.a])
        self.assertEqual((root / MUTABLE_MANIFEST).read_bytes(), b"{}")
        self.assertEqual(self.converted, ["a.ab"])

    def test_corrupted_published_output_is_reported_without_overwriting(self):
        root = self.prepare([self.a])
        (root / self.a).write_bytes(b"corrupted")
        with self.assertRaises(ValueError):
            self.prepare([self.a])
        self.assertEqual((root / self.a).read_bytes(), b"corrupted")

    def test_insufficient_space_preserves_existing_inventory(self):
        root = self.prepare([self.a])
        original = (root / "prepared.json").read_bytes()
        with patch(
            "arkrogue.core.files.shutil.disk_usage",
            return_value=SimpleNamespace(free=0),
        ):
            with self.assertRaisesRegex(OSError, "空间不足"):
                self.prepare([self.a, self.b])
        self.assertEqual((root / "prepared.json").read_bytes(), original)
        self.assertFalse((root / self.b).exists())

    def test_short_store_and_staging_layout_reuses_legacy_two_level_store(self):
        from arkrogue.assets.conversion import store as resource_store

        legacy = self.state / "cache/player-resources/legacy-material/legacy-conversion"
        legacy_file = legacy / self.a
        legacy_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.materials / "client" / self.a, legacy_file)
        recipe = resource_store.conversion_recipe(
            Path("unused"), Path("unused"), self.converter
        )
        atomic_json(
            legacy / "prepared.json",
            {
                "schema": "arkrogue-shared-resources-v1",
                "store_id": "b" * 64,
                "state_root": str(self.state),
                "resource_root": str(legacy / "Arknights_Data"),
                "material_key": "legacy-material",
                "identity": {"conversion": recipe},
                "files": [
                    {
                        "path": self.a,
                        "source_sha256": self.rows[-2]["sha256"],
                        "output_sha256": self.rows[-2]["sha256"],
                        "output_bytes": self.rows[-2]["size"],
                        "storage": "resource",
                        "kind": "test-package",
                        "conversion_inputs": {},
                    }
                ],
            },
        )
        seen_staging = []
        original_atomic_json = resource_store.atomic_json

        def capture_staging(path, value, **kwargs):
            if path.name == "transaction.json" and "staging" in value:
                seen_staging.append(value["staging"])
            return original_atomic_json(path, value, **kwargs)

        with patch.object(resource_store, "atomic_json", side_effect=capture_staging):
            root = self.prepare([self.a])
        self.assertEqual(root.parent, self.state / "cache/player-resources")
        self.assertEqual(len(root.name), 16)
        self.assertEqual(self.converted, [])
        self.assertTrue(seen_staging)
        self.assertTrue(
            all(name.startswith(".p-") and len(name) == 11 for name in seen_staging)
        )


class LeaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = _staging_tempdir()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.code = (
            "import sys; from arkrogue.core.state_access import state_lease; "
            "lease=state_lease(sys.argv[1]); lease.__enter__(); "
            "print('ready',flush=True); sys.stdin.readline()"
        )

    def contender(self):
        environment = {
            k: v for k, v in os.environ.items() if k != "ARKROGUE_STATE_LEASE_HANDLE"
        }
        return subprocess.run(
            [sys.executable, "-B", "-c", self.code, str(self.root)],
            input="\n",
            capture_output=True,
            text=True,
            env=environment,
            timeout=10,
        )

    def test_only_one_process_tree_can_write(self):
        with state_lease(self.root):
            self.assertNotEqual(self.contender().returncode, 0)
        self.assertEqual(self.contender().returncode, 0)

    def test_inherited_handle_keeps_the_directory_owned_until_child_exits(self):
        with inherited_lease(self.root) as (startup, environment):
            child = subprocess.Popen(
                [sys.executable, "-B", "-c", self.code, str(self.root)],
                startupinfo=startup,
                close_fds=True,
                env={**os.environ, **environment},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        try:
            self.assertEqual(child.stdout.readline().strip(), "ready")
            self.assertNotEqual(self.contender().returncode, 0)
        finally:
            child.communicate("\n", timeout=10)
        self.assertEqual(self.contender().returncode, 0)

    def test_hardlinked_lock_file_cannot_create_a_second_writer(self):
        alias = self.root / "alias"
        alias.mkdir()
        (self.root / ".ark-player.lock").touch()
        os.link(self.root / ".ark-player.lock", alias / ".ark-player.lock")
        with state_lease(self.root):
            with self.assertRaises(OSError):
                with state_lease(alias):
                    self.fail("a second owner acquired the same physical lock")

    def test_directory_junction_uses_the_same_writer_lease(self):
        actual = self.root / "actual"
        alias = self.root / "alias"
        actual.mkdir()
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(alias), str(actual)],
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        try:
            with state_lease(actual):
                self.root = alias
                self.assertNotEqual(self.contender().returncode, 0)
            self.assertEqual(self.contender().returncode, 0)
        finally:
            # Remove the junction itself; its target stays inside the fixture.
            alias.rmdir()


class UnityResourceLinkTests(unittest.TestCase):
    def setUp(self):
        from arkrogue.core.layout import ResourceLayout

        temporary = _staging_tempdir()
        self.addCleanup(temporary.cleanup)
        self.layout = ResourceLayout(Path(temporary.name))
        self.layout.runtime.mkdir(parents=True)
        self.link = self.layout.runtime / "resources"

    def test_deploy_reuses_link_and_replaces_missing_store(self):
        from arkrogue.assets.deploy.connection import _publish_unity_resource_link

        first = self.layout.stores / "first/Arknights_Data"
        second = self.layout.stores / "second/Arknights_Data"
        for store in (first, second):
            store.mkdir(parents=True)

        _publish_unity_resource_link(self.layout, first)
        self.assertTrue(self.link.is_junction())
        self.assertEqual(self.link.resolve(strict=True), first)
        previous = self.link.lstat()
        _publish_unity_resource_link(self.layout, first)
        self.assertEqual(self.link.lstat(), previous)

        first.rmdir()
        self.assertFalse(self.link.exists())
        _publish_unity_resource_link(self.layout, second)
        self.assertTrue(self.link.is_junction())
        self.assertEqual(self.link.resolve(strict=True), second)

    def test_deploy_preserves_unmanaged_link_target(self):
        from _winapi import CreateJunction

        from arkrogue.assets.deploy.connection import _publish_unity_resource_link

        unmanaged = self.layout.state / "unmanaged"
        unmanaged.mkdir()
        store = self.layout.stores / "known/Arknights_Data"
        store.mkdir(parents=True)
        CreateJunction(str(unmanaged), str(self.link))

        with self.assertRaisesRegex(ValueError, "共享库存之外"):
            _publish_unity_resource_link(self.layout, store)
        self.assertEqual(self.link.resolve(strict=True), unmanaged)


class InterruptedImportTests(unittest.TestCase):
    def test_process_exit_at_each_commit_boundary_is_recoverable(self):
        from arkrogue.materials.inventory import files_digest, merged_manifest
        from arkrogue.assets.conversion.selection import (
            fix_selected_sources,
            recover_material_additions,
        )

        child_code = """
import json, os, sys
from pathlib import Path
import arkrogue.assets.conversion.selection as prepare_battle
root = Path(sys.argv[1])
boundary = sys.argv[2]
original = prepare_battle.atomic_json
def interrupt(path, value, **kwargs):
    if boundary == 'after-files' and path.name == 'resource-inventory.json':
        os._exit(77)
    result = original(path, value, **kwargs)
    if (boundary == 'before-files' and path.name.endswith('transaction.json')) or (boundary == 'after-commit' and path.name == 'resource-inventory.json'):
        os._exit(77)
    return result
prepare_battle.atomic_json = interrupt
prepare_battle.fix_selected_sources(root/'materials/version', json.loads((root/'plan.json').read_bytes()), 'test', root/'staging')
"""
        for boundary in ("before-files", "after-files", "after-commit"):
            with (
                self.subTest(boundary=boundary),
                _staging_tempdir() as directory,
            ):
                root = Path(directory)
                materials = root / "materials/version"
                (materials / "client").mkdir(parents=True)
                source = root / "source.ab"
                source.write_bytes(b"synthetic official source")
                manifest = materials / "manifest.json"
                atomic_json(
                    manifest, {"files": [], "files_digest_sha256": files_digest([])}
                )
                relative = "Arknights_Data/PersistentData/Bundles/test.ab"
                plan = {
                    "source_manifest_sha256": digest(manifest.read_bytes()),
                    "packages": [
                        {
                            "status": "available_not_fixed",
                            "source": {
                                "path": str(source),
                                "relative_path": relative,
                                "bytes": source.stat().st_size,
                                "source_mtime_ns": source.stat().st_mtime_ns,
                                "sha256": digest(source.read_bytes()),
                            },
                        }
                    ],
                }
                atomic_json(root / "plan.json", plan)
                result = subprocess.run(
                    [sys.executable, "-B", "-c", child_code, str(root), boundary],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 77, result.stderr)
                with state_lease(root):
                    recover_material_additions(materials)
                    if boundary != "after-commit":
                        fix_selected_sources(materials, plan, "test", root / "staging")
                    rows = merged_manifest(materials)["files"]
                self.assertEqual(len(rows), 1)
                self.assertEqual(
                    (materials / "client" / relative).read_bytes(), source.read_bytes()
                )
                self.assertFalse(
                    (materials / "resource-inventory.transaction.json").exists()
                )


class InterruptedStoreTests(unittest.TestCase):
    def test_process_exit_at_each_store_commit_boundary_is_recoverable(self):
        child_code = """
import os, sys
from pathlib import Path
import tests.assets.test_resource_store as fixtures
import arkrogue.assets.conversion.store as store
base = Path(sys.argv[1])
fixtures.PROGRAM = base
(base / '.local/staging').mkdir(parents=True)
case = fixtures.SharedStoreTests()
case.setUp()
root = case.prepare([case.a])
(base / 'location.txt').write_text(str(case.state), encoding='utf-8')
boundary = sys.argv[2]
original = store.atomic_json
def interrupt(path, value):
    if boundary == 'after-files' and path.name == 'prepared.json':
        os._exit(77)
    original(path, value)
    if (boundary == 'before-files' and path.name == 'transaction.json' and not value['files']) or (boundary == 'after-commit' and path.name == 'prepared.json'):
        os._exit(77)
store.atomic_json = interrupt
case.prepare([case.a, case.b])
"""
        from arkrogue.assets.conversion.store import recover_store

        for boundary in ("before-files", "after-files", "after-commit"):
            with (
                self.subTest(boundary=boundary),
                _staging_tempdir() as directory,
            ):
                base = Path(directory)
                result = subprocess.run(
                    [sys.executable, "-B", "-c", child_code, str(base), boundary],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 77, result.stderr)
                state = Path((base / "location.txt").read_text("utf-8"))
                root = next((state / "cache/player-resources").glob("*"))
                with state_lease(state):
                    recover_store(
                        root,
                        SimpleNamespace(
                            safe_path=prepare_player.safe_path,
                            prepare_offline_hot_update_list=lambda *args: None,
                        ),
                        state / "materials/version",
                    )
                data = json.loads((root / "prepared.json").read_bytes())
                self.assertEqual(
                    len(data["files"]), 2 if boundary == "after-commit" else 1
                )
                self.assertEqual(
                    (root / "Arknights_Data/StreamingAssets/AB/Windows/b.ab").is_file(),
                    boundary == "after-commit",
                )
                self.assertFalse((root / "transaction.json").exists())
                self.assertEqual([*root.glob(".p-*"), *root.glob(".pending-*")], [])


class StorageCleanupTests(SharedStoreTests):
    def cleanup(self, **options):
        from arkrogue.assets.manager import AssetManager

        resources = AssetManager(state=self.state)
        return resources.cleanup(resources.plan_cleanup(**options))

    def test_current_cleanup_preserves_unlisted_files(self):

        root = self.prepare([self.a])
        store_id = json.loads((root / "prepared.json").read_bytes())["store_id"]
        (root / "manual-notes.txt").write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "未登记文件"):
            self.cleanup(active_store=store_id, current=True)
        self.assertTrue((root / self.a).is_file())
        self.assertTrue((root / "manual-notes.txt").is_file())

    def test_temporary_cleanup_protects_live_tasks_and_publication_journal(self):
        from arkrogue.assets.deploy.storage import register_temporary, storage_status

        directory = self.state / "staging/installation-interrupted"
        directory.mkdir(parents=True)
        register_temporary(directory, "installation")
        self.assertNotIn(
            "staging/installation-interrupted",
            storage_status(self.state)["cleanup_paths"],
        )
        with patch(
            "arkrogue.assets.deploy.storage.process_running", return_value=False
        ):
            self.assertIn(
                "staging/installation-interrupted",
                storage_status(self.state)["cleanup_paths"],
            )
            atomic_json(self.state / "staging/installation-publication.json", {})
            self.assertNotIn(
                "staging/installation-interrupted",
                storage_status(self.state)["cleanup_paths"],
            )

    def test_cleanup_preserves_current_inventory_and_user_files(self):
        from arkrogue.assets.deploy.storage import mark_verified, storage_status

        root = self.prepare([self.a])
        store_id = json.loads((root / "prepared.json").read_bytes())["store_id"]
        obsolete = root.with_name("a" * 16)
        obsolete.mkdir(parents=True)
        previous = json.loads((root / "prepared.json").read_bytes())
        atomic_json(
            obsolete / "prepared.json",
            {
                **previous,
                "store_id": "a" * 64,
                "resource_root": str(obsolete / "Arknights_Data"),
                "files": [{"path": "Arknights_Data/StreamingAssets/AB/Windows/old.ab"}],
            },
        )
        old_file = obsolete / "Arknights_Data/StreamingAssets/AB/Windows/old.ab"
        old_file.parent.mkdir(parents=True)
        old_file.write_bytes(b"old converted data")
        unknown = obsolete.parent / "manual-notes"
        unknown.mkdir()
        atomic_json(unknown / "prepared.json", {"schema": "unknown"})
        profile = self.state / "profiles/user.json"
        atomic_json(profile, {"user": "saved"})
        self.assertEqual(
            storage_status(self.state, active_store=store_id)["cleanup_paths"], []
        )
        mark_verified(root / "Arknights_Data")
        result = self.cleanup(active_store=store_id)
        self.assertEqual(
            result["deleted"], [obsolete.relative_to(self.state).as_posix()]
        )
        self.assertTrue((root / self.a).is_file())
        self.assertTrue((unknown / "prepared.json").is_file())
        self.assertEqual(json.loads(profile.read_bytes()), {"user": "saved"})

    def test_cleanup_recognizes_and_cleans_legacy_two_level_store(self):
        from arkrogue.assets.deploy.storage import mark_verified, storage_status

        root = self.prepare([self.a])
        previous = json.loads((root / "prepared.json").read_bytes())
        store_id = previous["store_id"]
        legacy = (
            self.state
            / "cache/player-resources"
            / previous["material_key"]
            / "0123456789abcdef"
        )
        legacy.mkdir(parents=True)
        atomic_json(
            legacy / "prepared.json",
            {
                **previous,
                "store_id": "c" * 64,
                "resource_root": str(legacy / "Arknights_Data"),
                "files": [{"path": "Arknights_Data/StreamingAssets/AB/Windows/old.ab"}],
            },
        )
        old_file = legacy / "Arknights_Data/StreamingAssets/AB/Windows/old.ab"
        old_file.parent.mkdir(parents=True)
        old_file.write_bytes(b"old converted data")
        mark_verified(root / "Arknights_Data")
        status = storage_status(self.state, active_store=store_id)
        legacy_rel = legacy.relative_to(self.state).as_posix()
        self.assertIn(legacy_rel, status["cleanup_paths"])
        self.assertNotIn(
            legacy.parent.relative_to(self.state).as_posix(),
            status["unknown_paths"],
        )
        result = self.cleanup(active_store=store_id)
        self.assertEqual(result["deleted"], [legacy_rel])

    def test_cleanup_removes_orphaned_version_caches_and_preserves_unknown_paths(self):
        from arkrogue.core.layout import ResourceLayout
        from arkrogue.assets.deploy.storage import register_temporary, storage_status

        layout = ResourceLayout(self.state)
        orphan = "26-11-13-06-34-18-84612175"
        version = "26-11-27-15-08-30-14016618--" + "a" * 24
        self.materials.rename(layout.materials(version))
        orphaned = []
        retained = []
        unknown = []
        for root in layout.versioned_cache_roots:
            if root == layout.scene_pairs_root:
                continue  # The scene mapping uses version files, covered by its own test.
            for entry, group in (
                (root / orphan, orphaned),
                (root / version, retained),
                (root / "manual-notes", unknown),
            ):
                atomic_json(entry / "cache.json", {})
                group.append(entry.relative_to(self.state).as_posix())
        with tempfile.TemporaryDirectory() as outside:
            link = layout.images_root / (orphan + "--" + "b" * 24)
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), outside],
                check=True,
                capture_output=True,
            )
            self.addCleanup(link.rmdir)
            unknown.append(link.relative_to(self.state).as_posix())
            stage = layout.services_root / orphan / "public/staging/fix-test"
            stage.mkdir(parents=True)
            register_temporary(stage, "material-additions")
            self.assertNotIn(orphaned[0], storage_status(self.state)["cleanup_paths"])
            with patch(
                "arkrogue.assets.deploy.storage.process_running",
                return_value=False,
            ):
                result = self.cleanup()
            self.assertCountEqual(result["deleted"], orphaned)
            self.assertCountEqual(result["unknown_paths"], unknown)
            self.assertTrue(all((self.state / path).exists() for path in retained))
            self.assertTrue(all((self.state / path).exists() for path in unknown))

    def test_cleanup_removes_orphaned_stores_and_empty_legacy_directories(self):
        from arkrogue.core.layout import ResourceLayout

        layout = ResourceLayout(self.state)
        active = self.prepare([self.a])
        previous = json.loads((active / "prepared.json").read_bytes())
        orphaned = layout.store("a" * 16)
        unknown = layout.store("b" * 16)
        for root in (orphaned, unknown):
            atomic_json(
                root / "prepared.json",
                {
                    **previous,
                    "store_id": root.name * 4,
                    "material_key": "26-11-13-06-34-18-84612175--" + "a" * 24,
                    "resource_root": str(root / "Arknights_Data"),
                    "files": [],
                },
            )
        atomic_json(unknown / "manual-notes.json", {})
        empty = [
            layout.store("c" * 16),
            layout.store("26-10-29-15-35-15-96278206"),
            layout.store("26-11-06-12-42-25-70182449--" + "b" * 24),
        ]
        for directory in empty:
            directory.mkdir()
        self.materials.rename(self.state / "former-materials")

        result = self.cleanup(active_store=previous["store_id"])

        self.assertCountEqual(
            result["deleted"],
            [p.relative_to(self.state).as_posix() for p in (orphaned, *empty)],
        )
        self.assertIn(
            unknown.relative_to(self.state).as_posix(), result["unknown_paths"]
        )
        self.assertTrue((unknown / "manual-notes.json").is_file())
        self.assertTrue((active / self.a).is_file())

    def test_first_store_preparation_can_reclaim_empty_legacy_directories(self):
        from arkrogue.core.layout import ResourceLayout

        empty = ResourceLayout(self.state).store("a" * 16)
        empty.mkdir(parents=True)
        with patch(
            "arkrogue.core.files.shutil.disk_usage",
            side_effect=[SimpleNamespace(free=0), SimpleNamespace(free=2 * 1024**3)],
        ):
            root = self.prepare([self.a])
        self.assertFalse(empty.exists())
        self.assertTrue((root / self.a).is_file())

    def test_cleanup_removes_incomplete_staged_store_without_deleting_unknown_files(
        self,
    ):
        from arkrogue.core.layout import ResourceLayout

        layout = ResourceLayout(self.state)
        root = self.prepare([self.a])
        store_id = json.loads((root / "prepared.json").read_bytes())["store_id"]
        incomplete = layout.store("b" * 16)
        (incomplete / ".p-deadbeef").mkdir(parents=True)
        atomic_json(incomplete / "transaction.json", {"staging": ".p-deadbeef"})
        mixed = layout.store("c" * 16)
        (mixed / ".p-deadbeef").mkdir(parents=True)
        atomic_json(mixed / "manual.json", {"keep": True})
        result = self.cleanup(active_store=store_id)
        self.assertEqual(
            result["deleted"], [incomplete.relative_to(self.state).as_posix()]
        )
        self.assertFalse(incomplete.exists())
        self.assertIn(mixed.relative_to(self.state).as_posix(), result["unknown_paths"])
        self.assertTrue((mixed / "manual.json").is_file())

    def test_unknown_runtime_files_are_reported_and_preserved(self):

        root = self.prepare([self.a])
        store_id = json.loads((root / "prepared.json").read_bytes())["store_id"]
        relative = "runtime/player/ArkRoguePlayer_Data/PersistentData/manual.json"
        atomic_json(self.state / relative, {"manual": "keep"})
        result = self.cleanup(active_store=store_id)
        self.assertIn(relative, result["unknown_paths"])
        self.assertTrue((self.state / relative).is_file())

    def test_recent_preparation_limit_keeps_protected_records(self):
        from arkrogue.assets.deploy.storage import prune_preparations

        stamps = []
        for index in range(103):
            stamp = (
                self.state
                / "cache/battle-resources/version"
                / str(index)
                / "prepared.json"
            )
            atomic_json(
                stamp,
                {
                    "schema": "arkrogue-prepared-battle-v1",
                    "snapshot": "unmanaged.json",
                },
            )
            os.utime(stamp, (index + 1, index + 1))
            stamps.append(stamp)
        removed = prune_preparations(self.state, [stamps[0]])
        self.assertEqual(len(removed), 2)
        self.assertTrue(stamps[0].is_file())
        self.assertTrue(stamps[-1].is_file())


class ReleaseLocationTests(unittest.TestCase):
    def test_release_uses_local_app_data_then_saved_location_then_override(self):
        from arkrogue.core import runtime_paths as runtime_layout

        with _staging_tempdir() as directory:
            program = Path(directory) / "发行 程序"
            local_app_data = Path(directory) / "LocalAppData"
            settings = local_app_data / "ArkRogue/settings.json"
            with (
                patch.object(runtime_layout, "PROGRAM", program),
                patch.object(runtime_layout, "RELEASE", True),
                patch.dict(
                    os.environ,
                    {"LOCALAPPDATA": str(local_app_data), "USERPROFILE": directory},
                    clear=True,
                ),
            ):
                self.assertEqual(runtime_layout.settings_path(), settings)
                self.assertEqual(
                    runtime_layout.state_root(), local_app_data / "ArkRogue"
                )
                old = Path(directory) / "已选 数据目录"
                atomic_json(settings, {"state_root": str(old)})
                self.assertEqual(runtime_layout.state_root(), old.resolve())
                override = Path(directory) / "override"
                os.environ["ARKROGUE_STATE_ROOT"] = str(override)
                self.assertEqual(runtime_layout.state_root(), override.resolve())


class LongPathStorageTests(unittest.TestCase):
    def test_shared_store_and_storage_cleanup_handle_deep_paths(self):
        from arkrogue.core.layout import ResourceLayout, os_path
        from arkrogue.assets.deploy.storage import measure_paths, remove_managed

        with deep_directory() as temporary:
            state = temporary.resolve()
            deep_parent = state / ("nest_" * 28)
            os_path(deep_parent).mkdir(parents=True, exist_ok=True)
            deep_state = deep_parent / "state"
            materials = deep_state / "materials/version"
            relative = "Arknights_Data/StreamingAssets/AB/Windows/arts/maps/common/trap/s_lakegarden_turngear/deep_file.ab"
            rows = []
            for rel in (
                "GameAssembly.dll",
                "Arknights_Data/il2cpp_data/Metadata/global-metadata.dat",
                MUTABLE_MANIFEST,
                relative,
            ):
                payload = ("UnityFS\0" + rel).encode()
                target = os_path(materials / "client" / rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(payload)
                rows.append(
                    {"path": rel, "size": len(payload), "sha256": digest(payload)}
                )

            manifest = {"hot_update_version": "test", "files": rows}
            raw = json.dumps(manifest).encode()
            os_path(materials / "manifest.json").write_bytes(raw)
            source = deep_state / "converter.py"
            os_path(source.parent).mkdir(parents=True, exist_ok=True)
            os_path(source).write_text("# deep converter", encoding="utf-8")

            def convert(_reader, incoming, outgoing, _schemas):
                shutil.copyfile(os_path(incoming), os_path(outgoing))
                return {"kind": "deep-test-package"}

            converter = SimpleNamespace(
                __file__=str(source),
                UNITY_VERSION="2021.3.39f1",
                digest=digest,
                load_manifest=lambda _: (manifest, raw),
                select_content_rows=lambda _m, selected: [
                    r for r in rows if r["path"] in selected
                ],
                reader_identity=lambda *args: {
                    "unitypy_version": "test",
                    "type_database_sha256": "types",
                    "codec_source_sha256": "codec",
                },
                file_digest=lambda p: digest(os_path(p).read_bytes()),
                safe_path=prepare_player.safe_path,
                configure_shared_reader=lambda *args: None,
                validate_bootstrap_options=lambda *args: None,
                camera_schema=lambda *args, **kwargs: None,
                serialized_core=lambda _: False,
                prepare_unity_file=convert,
                prepare_offline_hot_update_list=lambda _materials, root, _files: (
                    os_path(root / MUTABLE_MANIFEST).write_bytes(b"{}")
                ),
            )

            material_file = materials / "client" / relative
            self.assertGreater(len(str(material_file)), 260)

            target_root = prepare_shared(
                materials,
                Path("unused"),
                Path("unused"),
                {relative},
                None,
                converter,
            )
            out_file = (
                target_root
                / "Arknights_Data"
                / relative.removeprefix("Arknights_Data/")
            )
            self.assertGreater(len(str(out_file)), 280)
            self.assertTrue(os_path(out_file).is_file())
            total = measure_paths([deep_state])
            self.assertGreater(total["logical_bytes"], 0)

            layout = ResourceLayout(deep_state)
            self.assertTrue(str(layout.staging).endswith("staging"))
            remove_managed(deep_state, "materials/version")
            self.assertFalse(os_path(material_file).exists())
