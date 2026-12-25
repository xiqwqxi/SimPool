"""Version publication and activation checks without a game process."""

import hashlib
import json
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from arkrogue.core.client_version import (
    SUPPORTED_CLIENT,
    BINARY_PATH,
    HOT_MANIFEST_PATH,
    LEGACY_BINARY_SHA256,
    METADATA_PATH,
    material_version_key,
)
from arkrogue.materials.context import load_context, material_directory
from arkrogue.assets.conversion.store import atomic_json
from arkrogue.materials.versions import GameVersions
from arkrogue.core.client_version import supports_release
from tests.materials.catalog_fixture import common_catalog, topic_catalog


def installation(state, directory, identity):
    manifest = {
        "hot_update_version": identity["version_id"],
        "binary_pe_sha256": identity["binary_pe_sha256"],
        "files": [
            {
                "path": BINARY_PATH,
                "sha256": identity.get("binary_sha256", LEGACY_BINARY_SHA256),
            },
            {"path": METADATA_PATH, "sha256": identity["metadata_sha256"]},
        ],
    }
    if "resource_index_sha256" in identity:
        manifest["manifest_name"] = "current.idx"
        manifest["files"].append(
            {
                "path": "Arknights_Data/PersistentData/Bundles/current.idx",
                "sha256": identity["resource_index_sha256"],
            }
        )
    atomic_json(state / "materials" / directory / "manifest.json", manifest)
    raw = (state / "materials" / directory / "manifest.json").read_bytes()
    root = state / "catalog" / directory
    common_catalog(root, identity["version_id"], raw)
    topic_catalog(root, "rogue_6", identity["version_id"], raw)


class UpdateTests(TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2] / ".cache/tests"
        root.mkdir(parents=True, exist_ok=True)
        temporary = TemporaryDirectory(dir=root)
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name)
        self.old = SUPPORTED_CLIENT["version_id"]
        installation(self.state, self.old, SUPPORTED_CLIENT)
        self.updates = GameVersions(state=self.state)
        from arkrogue.materials.compatibility import lua_scripts_sha256

        self.updates.profile["lua_variants"] = [
            {
                "id": "fixture",
                "scripts_sha256": lua_scripts_sha256({"fixture.lua": "c" * 64}),
            }
        ]
        self.new_identity = {
            **SUPPORTED_CLIENT,
            "version_id": "future-data-only-version",
            "resource_index_sha256": "a" * 64,
            "hot_manifest_sha256": "b" * 64,
        }
        self.directory = material_version_key(self.new_identity)
        self.client = self.state / "official"
        for relative in (
            BINARY_PATH,
            METADATA_PATH,
            "Arknights_Data/PersistentData/Bundles/current.idx",
        ):
            path = self.client / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
        atomic_json(
            self.client / "Arknights_Data/PersistentData/Bundles/hot_update_list.json",
            {
                "versionId": self.new_identity["version_id"],
                "manifestName": "current.idx",
            },
        )

    def facts(self):
        return {
            "identity": self.new_identity,
            "core_files": self.updates.profile["core_files"],
            "pe_core_files": self.updates.profile["pe_core_files"],
            "scripts": {"fixture.lua": "c" * 64},
            "bundle_count": 1,
        }

    def inspect(self, facts=None, *, client=None):
        if client is None:
            client = self.client
        with (
            patch(
                "arkrogue.materials.versions.read_client_identity",
                return_value=self.new_identity,
            ),
            patch(
                "arkrogue.materials.versions.inspect_client_content",
                return_value=facts or self.facts(),
            ),
        ):
            return self.updates.inspect(client)

    def test_legacy_registration_keeps_existing_material_identity(self):
        self.assertEqual(self.updates.active_context().directory, self.old)
        self.assertEqual(material_directory(state=self.state), self.old)

    def test_upgrade_from_retired_native_adapter(self):
        retired_identity = {
            "version_id": "retired-material-version",
            "binary_sha256": "1" * 64,
            "binary_pe_sha256": "3" * 64,
            "metadata_sha256": "2" * 64,
        }
        retired_directory = material_version_key(retired_identity)
        installation(self.state, retired_directory, retired_identity)
        manifest = self.state / "materials" / retired_directory / "manifest.json"
        catalog = self.state / "catalog" / retired_directory / "common-catalog.json"
        retired = {
            "directory": retired_directory,
            "material_version": retired_identity["version_id"],
            "binary_sha256": retired_identity["binary_sha256"],
            "binary_pe_sha256": retired_identity["binary_pe_sha256"],
            "metadata_sha256": retired_identity["metadata_sha256"],
            "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
            "catalog_sha256": hashlib.sha256(catalog.read_bytes()).hexdigest(),
            "adapter_profile": "retired-native-adapter",
        }
        registry_path = self.state / "game-versions.json"
        registry = json.loads(registry_path.read_bytes())
        registry["active"] = retired_directory
        registry["installed"][retired_directory] = retired
        atomic_json(registry_path, registry)
        atomic_json(self.state / "sources.json", {retired_directory: str(self.client)})
        (self.client / "Arknights.exe").write_bytes(b"fixture")
        before = manifest.read_bytes(), catalog.read_bytes()

        self.assertFalse(
            supports_release(
                list(self.updates._read_registry()["installed"].values())[-1]
            )
        )
        self.assertEqual(
            self.updates.active_context().adapter_profile, retired["adapter_profile"]
        )
        with self.assertRaisesRegex(ValueError, "适配身份不匹配"):
            load_context(self.state, retired_directory)
        discovered = self.inspect(client="")
        self.assertTrue(discovered["compatible"])
        self.assertFalse(discovered["current"])

        self.prepared()
        self.updates.commit_activation(self.directory, retired_directory)
        with nullcontext(GameVersions(state=self.state)) as restarted:
            self.assertEqual(restarted.active_context().directory, self.directory)
            by_directory = {
                row["directory"]: row
                for row in restarted._read_registry()["installed"].values()
            }
            self.assertFalse(supports_release(by_directory[retired_directory]))
        self.assertEqual((manifest.read_bytes(), catalog.read_bytes()), before)

    def test_new_data_version_is_accepted_without_version_allowlist(self):
        candidate = self.inspect()
        self.assertTrue(candidate["compatible"])
        self.assertFalse(candidate["current"])
        self.assertFalse(candidate["prepared"])
        self.assertEqual(self.updates.active_context().directory, self.old)

    def test_same_version_index_conflict_blocks_reuse_before_and_after_activation(self):
        self.prepared()
        self.new_identity["resource_index_sha256"] = "c" * 64
        registry = self.state / "game-versions.json"
        sources = self.state / "sources.json"
        for active in (self.old, self.directory):
            with self.subTest(active=active):
                before = registry.read_bytes(), sources.read_bytes()
                assessment = self.inspect()
                self.assertIn("资源索引身份不同", "；".join(assessment["issues"]))
                with self.assertRaisesRegex(ValueError, "候选版本存在不兼容项"):
                    self.updates.prepare(assessment["id"])
                self.assertFalse(assessment["compatible"])
                self.assertFalse(assessment["prepared"])
                self.assertFalse(assessment["current"])
                self.assertEqual((registry.read_bytes(), sources.read_bytes()), before)
            if active == self.old:
                self.updates.commit_activation(self.directory, self.old)

    def test_installed_material_without_index_digest_cannot_be_reused(self):
        self.new_identity["version_id"] = self.old
        assessment = self.inspect()
        self.assertTrue(
            any("缺少资源索引摘要" in issue for issue in assessment["issues"])
        )
        self.assertFalse(assessment["current"])
        self.assertEqual(self.updates.active_context().directory, self.old)

    def test_failed_source_save_blocks_reuse_and_preserves_old_path(self):
        self.prepared()
        moved = self.client.rename(self.state / "moved-client")
        candidate = self.inspect(client=moved)
        sources = self.state / "sources.json"
        original = sources.read_bytes()
        with patch(
            "arkrogue.materials.versions.atomic_json", side_effect=OSError("disk")
        ):
            with self.assertRaisesRegex(OSError, "disk"):
                self.updates.prepare(candidate["id"])
        self.assertEqual(sources.read_bytes(), original)
        self.assertEqual(self.updates.active_context().directory, self.old)

    def test_change_between_identity_and_content_checks_does_not_publish_candidate(
        self,
    ):
        facts = self.facts()
        facts["identity"] = {**self.new_identity, "version_id": "changed"}
        with self.assertRaisesRegex(ValueError, "发生更新"):
            self.inspect(facts)
        self.assertIsNone(self.updates._candidate)
        self.assertEqual(self.updates.active_context().directory, self.old)

    def test_changed_lua_is_accepted_with_unchanged_runtime(self):
        facts = self.facts()
        facts["scripts"]["new-unknown-script.lua"] = "changed"
        candidate = self.inspect(facts)
        self.assertTrue(candidate["compatible"])
        self.assertTrue(candidate["scripts_changed"])

    def test_release_lua_digest_detects_changes_without_file_details(self):
        from arkrogue.materials.compatibility import lua_scripts_sha256

        facts = self.facts()
        self.updates.profile["lua_variants"] = [
            {"id": "release", "scripts_sha256": lua_scripts_sha256(facts["scripts"])}
        ]
        self.assertFalse(self.inspect(facts)["scripts_changed"])
        facts["scripts"]["new-unknown-script.lua"] = "changed"
        candidate = self.inspect(facts)
        self.assertTrue(candidate["compatible"])
        self.assertTrue(candidate["scripts_changed"])

    def test_release_profile_accepts_hot_update_but_rejects_new_binary(self):
        from arkrogue.core.client_version import ADAPTER_PROFILE, supports_release

        atomic_json(
            self.state / "release.json",
            {
                "supported_adaptations": [
                    {
                        **SUPPORTED_CLIENT,
                        "adapter_profile": ADAPTER_PROFILE,
                        "topics": ["second_topic"],
                    }
                ]
            },
        )
        with (
            patch("arkrogue.core.runtime_paths.RELEASE", True),
            patch("arkrogue.core.runtime_paths.PROGRAM", self.state),
        ):
            self.assertTrue(supports_release(self.new_identity))
            self.assertTrue(
                supports_release(self.new_identity, topic_id="second_topic")
            )
            self.assertFalse(supports_release(self.new_identity, topic_id="rogue_6"))
            self.assertFalse(
                supports_release({**self.new_identity, "binary_pe_sha256": "unknown"})
            )

    def test_core_changes_name_the_blocking_files(self):
        facts = self.facts()
        facts["pe_core_files"] = {**facts["pe_core_files"], BINARY_PATH: "changed"}
        facts["scripts"]["new-unknown-script.lua"] = "changed"
        candidate = self.inspect(facts)
        self.assertFalse(candidate["compatible"])
        self.assertTrue(any(BINARY_PATH in issue for issue in candidate["issues"]))
        with self.assertRaisesRegex(ValueError, "不兼容"):
            self.updates.prepare(candidate["id"])

    def prepared(self):
        candidate = self.inspect()
        installation(self.state, self.directory, self.new_identity)
        with (
            patch(
                "arkrogue.materials.versions.read_client_identity",
                return_value=self.new_identity,
            ),
            patch("arkrogue.materials.installation.MaterialPreparation.build_catalog"),
            patch(
                "arkrogue.materials.versions.inspect_client_content",
                return_value=self.facts(),
            ),
        ):
            self.updates.prepare(candidate["id"])

    def test_prepare_publishes_candidate_without_switching_active(self):
        self.prepared()
        self.assertEqual(self.updates._candidate["prepared"], True)
        self.assertEqual(self.updates.active_context().directory, self.old)
        self.assertEqual(
            load_context(self.state, self.directory).material_version,
            "future-data-only-version",
        )

    def test_resigned_client_reuses_prepared_and_active_materials(self):
        self.prepared()
        self.new_identity["binary_sha256"] = "d" * 64
        candidate = self.inspect()
        self.assertTrue(candidate["compatible"])
        self.assertTrue(candidate["prepared"])
        self.assertFalse(candidate["current"])
        self.assertEqual(candidate["directory"], self.directory)
        with patch.object(
            self.updates.installation, "import_version"
        ) as import_version:
            self.updates.prepare(candidate["id"])
        import_version.assert_not_called()
        self.updates.commit_activation(self.directory, self.old)
        self.assertTrue(self.inspect()["current"])

    def test_source_change_after_inspection_keeps_old_selection(self):
        candidate = self.inspect()
        with patch(
            "arkrogue.materials.versions.read_client_identity",
            return_value={**self.new_identity, "version_id": "changed"},
        ):
            with self.assertRaisesRegex(ValueError, "变化"):
                self.updates.prepare(candidate["id"])
        self.assertEqual(self.updates.active_context().directory, self.old)

    def test_activation_compares_expected_active_and_candidate_digests(self):
        self.prepared()
        with self.assertRaisesRegex(ValueError, "已经变化"):
            self.updates.commit_activation(self.directory, "other")
        catalog = self.state / "catalog" / self.directory / "common-catalog.json"
        catalog.write_bytes(catalog.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "发生变化"):
            self.updates.commit_activation(self.directory, self.old)
        self.assertEqual(self.updates.active_context().directory, self.old)

    def test_legacy_registry_and_manifest_backfill_pe_identity_without_rewriting_manifest(
        self,
    ):
        from arkrogue.core.pe_identity import pe_image_sha256
        from tests.core.test_pe_identity import pe_fixture

        with TemporaryDirectory() as temporary:
            state = Path(temporary)
            materials = state / "materials" / self.old
            catalog_dir = state / "catalog" / self.old
            (materials / "client").mkdir(parents=True)
            catalog_dir.mkdir(parents=True)
            pe_bytes = bytes(pe_fixture()[0])
            binary_path = materials / "client" / BINARY_PATH
            binary_path.write_bytes(pe_bytes)
            binary_sha = hashlib.sha256(pe_bytes).hexdigest()
            expected_pe = pe_image_sha256(binary_path)
            manifest_path = materials / "manifest.json"
            atomic_json(
                manifest_path,
                {
                    "hot_update_version": SUPPORTED_CLIENT["version_id"],
                    "files": [
                        {"path": BINARY_PATH, "sha256": binary_sha},
                        {
                            "path": METADATA_PATH,
                            "sha256": SUPPORTED_CLIENT["metadata_sha256"],
                        },
                    ],
                },
            )
            manifest_bytes = manifest_path.read_bytes()
            catalog_path = catalog_dir / "common-catalog.json"
            atomic_json(
                catalog_path,
                {
                    "material_version": SUPPORTED_CLIENT["version_id"],
                    "sources": {
                        "manifest": {
                            "sha256": hashlib.sha256(manifest_bytes).hexdigest()
                        }
                    },
                },
            )
            atomic_json(
                state / "game-versions.json",
                {
                    "schema": "arkrogue-game-versions-v1",
                    "active": self.old,
                    "installed": {
                        self.old: {
                            "directory": self.old,
                            "material_version": SUPPORTED_CLIENT["version_id"],
                            "binary_sha256": binary_sha,
                            "metadata_sha256": SUPPORTED_CLIENT["metadata_sha256"],
                            "manifest_sha256": hashlib.sha256(
                                manifest_bytes
                            ).hexdigest(),
                            "catalog_sha256": hashlib.sha256(
                                catalog_path.read_bytes()
                            ).hexdigest(),
                        }
                    },
                },
            )
            topic_catalog(
                catalog_dir, "rogue_6", SUPPORTED_CLIENT["version_id"], manifest_bytes
            )
            updates = GameVersions(state=state)
            self.assertEqual(manifest_path.read_bytes(), manifest_bytes)
            registry = json.loads((state / "game-versions.json").read_bytes())
            self.assertEqual(
                registry["installed"][self.old]["binary_pe_sha256"], expected_pe
            )
            self.assertEqual(updates.active_context().binary_pe_sha256, expected_pe)

    def test_discover_client_prefers_hot_updated_and_reports_unupdated_guidance(self):
        from arkrogue.materials.compatibility import read_hot_manifest
        from arkrogue.materials.discovery import discover_client

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            state.mkdir()
            bili_unupdated = root / "Arknights"
            official_ready = root / "Arknights Game"
            for client in (bili_unupdated, official_ready):
                (client / METADATA_PATH).parent.mkdir(parents=True)
                (client / "Arknights.exe").write_bytes(b"exe")
                (client / BINARY_PATH).write_bytes(b"dll")
                (client / METADATA_PATH).write_bytes(b"dat")
            (official_ready / HOT_MANIFEST_PATH).parent.mkdir(parents=True)
            (official_ready / HOT_MANIFEST_PATH).write_text("{}", encoding="utf-8")

            with (
                patch(
                    "arkrogue.materials.discovery.registered_game_directories",
                    return_value=[bili_unupdated, official_ready],
                ),
            ):
                self.assertEqual(discover_client(state), official_ready)

            with (
                patch(
                    "arkrogue.materials.discovery.registered_game_directories",
                    return_value=[bili_unupdated],
                ),
            ):
                self.assertEqual(discover_client(state), bili_unupdated)

            with self.assertRaisesRegex(FileNotFoundError, "首次热更新"):
                read_hot_manifest(bili_unupdated)
