"""Completed service inventories survive a fresh preparation call without enumeration."""

import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from arkrogue.assets.manager import AssetManager
from arkrogue.assets.planning.request import ResourceRequest
from arkrogue.assets.conversion.player_builder import selection_digest
from arkrogue.assets.conversion.store import atomic_json
from arkrogue.core.wire_ids import PREPARED_RESOURCES_SCHEMA
from arkrogue.core.runtime_paths import PROGRAM
from arkrogue.materials.catalog.data import read_topic_catalog
from tests.materials.catalog_fixture import common_catalog, topic_catalog


class ServiceReuseTests(unittest.TestCase):
    def setUp(self):
        staging = PROGRAM / ".local/staging"
        staging.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=staging)
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve()
        self.materials = self.state / "materials/version"
        catalog_root = self.state / "catalog/version"
        manifest = self.materials / "manifest.json"
        atomic_json(manifest, {})
        raw = manifest.read_bytes()
        self.manifest_digest = hashlib.sha256(raw).hexdigest()
        common_catalog(catalog_root, "v1", raw)
        self.catalog = topic_catalog(catalog_root, "rogue_6", "v1", raw)
        (catalog_root / "resources.sqlite").write_bytes(b"fixture index")
        self.digest = read_topic_catalog(self.catalog)[1]
        self.recipe = {"version": "fixture-conversion"}
        self.store = self.state / "cache/player-resources/material/conversion"
        self.relative = "Arknights_Data/StreamingAssets/AB/Windows/a.ab"
        self.asset = self.store / self.relative
        self.asset.parent.mkdir(parents=True)
        self.asset.write_bytes(b"cached")
        row = {
            "path": self.relative,
            "output_sha256": hashlib.sha256(b"cached").hexdigest(),
            "output_bytes": 6,
            "storage": "resource",
        }
        atomic_json(
            self.store / "prepared.json",
            {
                "store_id": "store",
                "files": [row],
                "identity": {
                    "conversion": self.recipe,
                    "material_manifest_sha256": self.manifest_digest,
                },
                "last_preparation": {
                    "converted_files": 0,
                    "new_files": 0,
                    "new_bytes": 0,
                },
            },
        )
        self.directory = self.state / "cache/services/version/public/rogue_6"
        self.record = self.directory / "prepared.json"
        self.inventory = self.directory / "prepared-resources.json"
        atomic_json(
            self.inventory,
            {
                "schema": PREPARED_RESOURCES_SCHEMA,
                "state_root": str(self.state),
                "resource_root": str(self.store / "Arknights_Data"),
                "store_id": "store",
                "source_manifest_sha256": self.manifest_digest,
                "catalog_sha256": self.digest,
                "selected_paths": [self.relative],
                "files": [
                    {
                        "path": self.relative,
                        "sha256": row["output_sha256"],
                        "bytes": 6,
                        "storage": "resource",
                    }
                ],
            },
        )
        from arkrogue.assets.planning.mode_spec import SELECTION_VERSION

        identity = {
            "schema": "arkrogue-service-identity-v1",
            "scope": "public",
            "catalog_sha256": self.digest,
            "source_manifest_sha256": self.manifest_digest,
            "selection_version": SELECTION_VERSION,
            "conversion": self.recipe,
        }
        atomic_json(
            self.record,
            {
                "identity": identity,
                "scope": "public",
                "ready": True,
                "prepared_resources_sha256": hashlib.sha256(
                    self.inventory.read_bytes()
                ).hexdigest(),
                "source_manifest_sha256": self.manifest_digest,
                "catalog_sha256": self.digest,
                "store_id": "store",
                "selected_paths_sha256": selection_digest({self.relative}),
                "prepared_resources": str(self.inventory),
            },
        )
        self.args = SimpleNamespace(
            catalog=self.catalog,
            topic_id="rogue_6",
            materials=self.materials,
            python_tools=self.state / "tools",
            codec_source=self.state / "codec",
        )
        self.manager = AssetManager(state=self.state)
        self.enterContext(
            patch.object(self.manager, "_request", return_value=self.args)
        )
        self.enterContext(
            patch(
                "arkrogue.assets.conversion.store.conversion_recipe",
                return_value=self.recipe,
            )
        )
        self.planner = self.enterContext(
            patch(
                "arkrogue.assets.planning.planner.planning_environment",
                side_effect=AssertionError("must not plan"),
            )
        )
        self.enterContext(
            patch(
                "arkrogue.assets.conversion.public_service.material_directory",
                return_value="version",
            )
        )

    def prepare(self):
        return self.manager.prepare(
            SimpleNamespace(
                directory="version",
                material_version="v1",
                manifest_sha256=self.manifest_digest,
            ),
            ResourceRequest("public", self.digest),
            client=self.state,
        )

    def test_public_preparation_reuses_verified_inventory(self):
        self.assertEqual(self.prepare(), self.record)
        self.planner.assert_not_called()

    def test_changed_inventory_is_reported(self):
        raw = json.loads(self.inventory.read_bytes())
        raw["selected_paths"].clear()
        atomic_json(self.inventory, raw)
        with self.assertRaisesRegex(ValueError, "已完成的资源清单发生变化"):
            self.prepare()
        self.planner.assert_not_called()

    def test_missing_output_is_repaired_from_the_existing_selection(self):
        self.asset.unlink()

        def repair(*args, selected_paths, **kwargs):
            self.assertEqual(selected_paths, {self.relative})
            self.asset.write_bytes(b"cached")
            return self.store

        with patch(
            "arkrogue.assets.conversion.player_builder.prepare", side_effect=repair
        ) as convert:
            self.assertEqual(self.prepare(), self.record)
            convert.assert_called_once()
        self.planner.assert_not_called()

    def test_recipe_change_with_official_output_returns_to_source_planning(self):
        from arkrogue.assets.conversion.public_service import (
            _reuse_services,
            _service_identity,
        )
        from arkrogue.materials.verification import FileVerifier

        stamp = self.store / "prepared.json"
        value = json.loads(stamp.read_bytes())
        value["files"][0]["source_origin"] = "official"
        atomic_json(stamp, value)
        self.recipe = {**self.recipe, "fast_transcode_version": "updated"}
        with (
            patch(
                "arkrogue.assets.conversion.store.conversion_recipe",
                return_value=self.recipe,
            ),
            patch(
                "arkrogue.assets.conversion.public_service.recipe_compatible",
                return_value=True,
            ),
            patch("arkrogue.assets.conversion.player_builder.prepare") as convert,
            FileVerifier(self.state) as verifier,
        ):
            self.args.verifier = verifier
            self.args.checkpoint = lambda: None
            self.assertIsNone(
                _reuse_services(
                    self.directory,
                    self.args,
                    _service_identity(self.args),
                    lambda *_: None,
                    0,
                    None,
                )
            )
            convert.assert_not_called()
