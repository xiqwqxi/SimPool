"""Check resource identities, topic isolation and resumable preparation boundaries."""

import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from arkrogue.materials.verification import FileVerifier
from arkrogue.assets.planning.requirements import requirements_identity
from arkrogue.materials.inventory import files_digest
from arkrogue.core.runtime_paths import PROGRAM
from tests.long_paths import deep_directory


def _staging_tempdir():
    staging = PROGRAM / ".local/staging"
    staging.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=staging)


class FixedSourceReuseTests(unittest.TestCase):
    def test_fixed_bundle_is_linked_only_after_current_official_source_is_verified(
        self,
    ):
        from arkrogue.assets.conversion.selection import fix_selected_sources
        from arkrogue.assets.deploy.storage import remove_managed

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state"
            relative = "Arknights_Data/PersistentData/Bundles/battle/resource.ab"
            original = root / "official" / relative
            original.parent.mkdir(parents=True)
            original.write_bytes(b"same resource")
            digest = hashlib.sha256(original.read_bytes()).hexdigest()
            row = {"path": relative, "size": original.stat().st_size, "sha256": digest}

            def material(version, rows):
                materials = state / "materials" / version
                (materials / "client").mkdir(parents=True)
                (materials / "manifest.json").write_text(
                    json.dumps(
                        {"files": rows, "files_digest_sha256": files_digest(rows)}
                    ),
                    encoding="utf-8",
                )
                return materials

            old = material("old", [row])
            previous = old / "client" / relative
            previous.parent.mkdir(parents=True)
            previous.write_bytes(original.read_bytes())
            previous.chmod(0o400)
            new = material("new", [])
            modified = original.stat().st_mtime_ns
            source = {
                "path": str(original),
                "relative_path": relative,
                "sha256": digest,
                "bytes": row["size"],
                "source_mtime_ns": modified,
            }
            plan = {
                "source_manifest_sha256": hashlib.sha256(
                    (new / "manifest.json").read_bytes()
                ).hexdigest(),
                "packages": [{"status": "available_not_fixed", "source": source}],
            }
            original.write_bytes(b"bad! resource")
            os.utime(original, ns=(modified, modified))
            with self.assertRaisesRegex(ValueError, "身份"):
                fix_selected_sources(new, plan, "snapshot", state / "staging")
            original.write_bytes(b"same resource")
            os.utime(original, ns=(modified, modified))
            fix_selected_sources(new, plan, "snapshot", state / "staging")
            fixed = new / "client" / relative
            self.assertTrue(os.path.samefile(fixed, previous))
            self.assertFalse(os.path.samefile(fixed, original))
            remove_managed(state, old.relative_to(state))
            self.assertEqual(fixed.read_bytes(), b"same resource")
            self.assertFalse(fixed.stat().st_mode & 0o200)


class FileVerificationTests(unittest.TestCase):
    def setUp(self):
        self.directory = _staging_tempdir()
        self.addCleanup(self.directory.cleanup)
        self.state = Path(self.directory.name)
        self.path = self.state / "materials/version/client/a.ab"
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"original")
        self.digest = hashlib.sha256(b"original").hexdigest()

    def test_reopen_reuses_check_and_force_reads_contents(self):
        with FileVerifier(self.state) as verifier:
            verifier.verify(self.path, 8, self.digest)
            self.assertEqual(verifier.checked_bytes, 8)
        with (
            FileVerifier(self.state) as verifier,
            patch(
                "arkrogue.materials.verification.hashlib.file_digest",
                side_effect=AssertionError("unexpected read"),
            ),
        ):
            verifier.verify(self.path, 8, self.digest)
            self.assertEqual(verifier.cache_hits, 1)
        with FileVerifier(self.state, force=True) as verifier:
            verifier.verify(self.path, 8, self.digest)
            self.assertEqual(verifier.checked_bytes, 8)

    def test_replaced_file_with_same_size_and_mtime_is_checked(self):
        with FileVerifier(self.state) as verifier:
            verifier.verify(self.path, 8, self.digest)
        before = self.path.stat()
        replacement = self.path.with_suffix(".new")
        replacement.write_bytes(b"modified")
        os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
        os.replace(replacement, self.path)
        with FileVerifier(self.state) as verifier:
            with self.assertRaisesRegex(ValueError, "身份不符"):
                verifier.verify(self.path, 8, self.digest)

    def test_verify_many_matches_individual_results(self):
        wrong = self.path.with_name("wrong.ab")
        wrong.write_bytes(b"modified")
        missing = self.path.with_name("missing.ab")
        checks = [(path, 8, self.digest) for path in (self.path, wrong, missing)]
        with FileVerifier(self.state) as verifier:
            self.assertEqual(
                verifier.verify_many(checks),
                {self.path: True, wrong: False, missing: False},
            )
            self.assertEqual(verifier.verify_many(checks)[self.path], True)
            self.assertEqual(verifier.cache_hits, 1)

    def test_external_client_is_never_a_quick_hit(self):
        path = self.state / "external.ab"
        path.write_bytes(b"original")
        with FileVerifier(self.state) as verifier:
            verifier.verify(path, 8, self.digest)
            verifier.verify(path, 8, self.digest)
            self.assertEqual(verifier.checked_bytes, 16)
            self.assertEqual(verifier.cache_hits, 0)

    def test_in_task_cache_rechecks_a_replaced_output(self):
        with FileVerifier(self.state, force=True) as verifier:
            verifier.verify(self.path, 8, self.digest)
            verifier.verify(self.path, 8, self.digest)
            self.assertEqual(verifier.checked_bytes, 8)
            before = self.path.stat()
            replacement = self.path.with_suffix(".new")
            replacement.write_bytes(b"modified")
            os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
            os.replace(replacement, self.path)
            with self.assertRaisesRegex(ValueError, "身份不符"):
                verifier.verify(self.path, 8, self.digest)
            self.assertEqual(verifier.checked_bytes, 16)


class ResourceRequirementsTests(unittest.TestCase):
    def setUp(self):
        def candidate(level):
            return {"unlockCondition": {"phase": 1, "level": level}}

        self.catalog = {
            "operators": {
                "char": {"talents": [{"candidates": [candidate(1), candidate(50)]}]}
            },
            "templates": {},
            "modules": {
                "module": {
                    "battle_data": {
                        "phases": [
                            {
                                "equipLevel": 1,
                                "parts": [
                                    {
                                        "addOrOverrideTalentDataBundle": {
                                            "candidates": [candidate(45)]
                                        }
                                    }
                                ],
                            }
                        ]
                    }
                }
            },
        }
        self.snapshot = {
            "config_sha256": "one",
            "roguelike": {"topic_id": "rogue_6", "hp": 8},
            "operators": [{"id": "char", "phase": 1, "level": 40, "module": None}],
        }

    def identity(self, snapshot):
        return requirements_identity(snapshot, self.catalog)

    def test_numeric_edit_reuses_requirements_but_talent_threshold_does_not(self):
        other = copy.deepcopy(self.snapshot)
        other["config_sha256"] = "two"
        other["roguelike"]["hp"] = 4
        other["operators"][0]["level"] = 49
        self.assertEqual(self.identity(self.snapshot), self.identity(other))
        other["operators"][0]["level"] = 50
        self.assertNotEqual(self.identity(self.snapshot), self.identity(other))

    def test_module_talent_threshold_and_skill_selection_are_preserved(self):
        self.snapshot["operators"][0]["module"] = {"id": "module", "level": 1}
        other = copy.deepcopy(self.snapshot)
        other["operators"][0]["level"] = 45
        self.assertNotEqual(self.identity(self.snapshot), self.identity(other))
        other = copy.deepcopy(self.snapshot)
        other["operators"][0]["skill_id"] = "another"
        self.assertNotEqual(self.identity(self.snapshot), self.identity(other))


class PlannedAssemblyTests(unittest.TestCase):
    def test_only_new_paths_are_prepared_and_the_full_selection_is_returned(self):
        from arkrogue.assets.conversion.selection import prepare_selection

        request = SimpleNamespace(
            materials=Path("materials"),
            python_tools=Path("tools"),
            codec_source=Path("codec"),
        )
        plan = {"ready": True, "packages": [], "issues": []}
        paths = {"shared.ab", "new.ab"}
        with (
            patch(
                "arkrogue.assets.conversion.selection.select_fixed_paths",
                return_value=(paths, "digest"),
            ),
            patch("arkrogue.assets.conversion.player_builder.prepare") as convert,
        ):
            result = prepare_selection(
                plan,
                request,
                snapshot_sha256="identity",
                staging=Path("staging"),
                prepared_paths={"shared.ab"},
            )
            self.assertEqual(result[1:3], (paths, "digest"))
            self.assertEqual(convert.call_args.kwargs["selected_paths"], {"new.ab"})
            result = prepare_selection(
                plan,
                request,
                snapshot_sha256="identity",
                staging=Path("staging"),
                prepared_paths=paths,
            )
            self.assertIsNone(result[3])
            convert.assert_called_once()

    def test_fixing_a_selected_source_does_not_replan_dependencies(self):
        from arkrogue.assets.conversion.selection import prepare_selection

        selected = {
            "packages": [
                {"name": "a.ab", "status": "available_not_fixed", "source": {}}
            ],
            "issues": [
                {
                    "subject": "a.ab",
                    "reason": "尚未固定",
                    "code": "content.source_not_fixed",
                }
            ],
            "ready": False,
        }
        fixed = copy.deepcopy(selected)
        fixed["packages"][0]["status"] = "verified_fixed_source"
        fixed.update(ready=True, issues=[])
        request = SimpleNamespace(materials=Path("materials"), no_convert=True)
        with (
            patch(
                "arkrogue.assets.conversion.selection.fix_selected_sources"
            ) as copy_source,
            patch(
                "arkrogue.assets.conversion.selection.fixed_plan", return_value=fixed
            ),
            patch(
                "arkrogue.assets.conversion.selection.select_fixed_paths",
                return_value=({"a.ab"}, "digest"),
            ),
            patch(
                "arkrogue.assets.planning.planner.plan_snapshot",
                side_effect=AssertionError("装配不能重新规划"),
            ),
        ):
            result = prepare_selection(
                selected,
                request,
                snapshot_sha256="identity",
                staging=Path("staging"),
                fix_missing=True,
            )
        copy_source.assert_called_once()
        self.assertIs(result[0], fixed)
        self.assertIsNone(result[3])

    def test_source_changed_after_planning_is_rejected_before_copy(self):
        from arkrogue.assets.conversion.selection import copy_verified

        with _staging_tempdir() as temporary:
            root = Path(temporary)
            source = root / "original.ab"
            source.write_bytes(b"planned")
            record = {
                "path": str(source),
                "bytes": 7,
                "source_mtime_ns": source.stat().st_mtime_ns,
                "sha256": hashlib.sha256(b"planned").hexdigest(),
            }
            source.write_bytes(b"changed-size")
            with self.assertRaisesRegex(ValueError, "规划后发生变化"):
                copy_verified(record, root / "fixed.ab")
            self.assertFalse((root / "fixed.ab").exists())


class LongPathAndStagingTests(unittest.TestCase):
    def test_file_verifier_and_fix_selected_sources_handle_deep_paths(self):
        from arkrogue.core.layout import logical_path, os_path
        from arkrogue.assets.conversion.selection import fix_selected_sources
        from arkrogue.assets.conversion.store import atomic_json
        from arkrogue.core.errors import diagnostic

        with deep_directory() as temporary:
            root = temporary.resolve()
            deep_base = root / ("segment_" * 14)
            deep_materials = deep_base / "materials/version"
            os_path(deep_materials / "client").mkdir(parents=True, exist_ok=True)
            staging = root / "staging"
            source_file = (
                deep_base
                / "source/Arknights_Data/StreamingAssets/AB/Windows/arts/maps/common/trap/s_lakegarden_turngear/mt_trap_081_turngear.ab"
            )
            payload = b"ab-deep-bytes"
            digest = hashlib.sha256(payload).hexdigest()
            io_source = os_path(source_file)
            io_source.parent.mkdir(parents=True, exist_ok=True)
            io_source.write_bytes(payload)
            mtime = io_source.stat().st_mtime_ns

            from arkrogue.assets.planning.planner import sha256 as file_sha256

            atomic_json(
                deep_materials / "manifest.json",
                {
                    "schema": "arkrogue-material-manifest-v1",
                    "files": [],
                    "files_digest_sha256": files_digest([]),
                },
            )
            relative = "Arknights_Data/StreamingAssets/AB/Windows/arts/maps/common/trap/s_lakegarden_turngear/mt_trap_081_turngear.ab"
            selected = {
                "source_manifest_sha256": file_sha256(deep_materials / "manifest.json"),
                "packages": [
                    {
                        "status": "available_not_fixed",
                        "source": {
                            "relative_path": relative,
                            "path": str(source_file),
                            "bytes": len(payload),
                            "source_mtime_ns": mtime,
                            "sha256": digest,
                            "fixed": False,
                        },
                    }
                ],
            }
            fixed = fix_selected_sources(deep_materials, selected, "view-sha", staging)
            fixed_target = deep_materials / "client" / relative
            self.assertGreater(len(str(fixed_target)), 260)
            self.assertTrue(os_path(fixed_target).is_file())
            self.assertEqual(
                fixed["added_files"],
                [
                    {
                        "path": relative,
                        "size": len(payload),
                        "source_mtime_ns": mtime,
                        "sha256": digest,
                    }
                ],
            )
            self.assertFalse(fixed["inventory"].startswith("\\\\?\\"))

            with FileVerifier(deep_base) as verifier:
                verifier.verify(fixed_target, len(payload), digest)
                rows = verifier.connection.execute(
                    "SELECT path FROM verified"
                ).fetchall()
            self.assertEqual(
                [row[0] for row in rows], [str(logical_path(fixed_target))]
            )

            if os.name == "nt":
                err = FileNotFoundError(
                    2, "No such file or directory", str(fixed_target)
                )
                diag = diagnostic(err, domain="content", phase="prepare_mode")
                self.assertIn("260 字符", diag.recovery)
