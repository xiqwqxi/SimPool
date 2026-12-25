"""Check the configuration and resource handoff through the public interfaces."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from arkrogue.spec.battle_configuration import ENTRY_SCHEMA as HUMAN_SCHEMA
from arkrogue.spec.operator_profiles import default_operator
from arkrogue.spec.resolution.compiler import compile_configuration
from arkrogue.assets.planning.resolution import resolve
from arkrogue.spec.resolution.compiler import default_topic_options
from arkrogue.spec.topics.shared import empty_entry_state
from arkrogue.assets.planning.request import battle_identity, ResourceRequest, bind_plan
from arkrogue.core.contracts import validate
from arkrogue.core.errors import (
    DomainError,
    RemoteError,
    TaskCancelled,
    diagnostic,
    failure,
    report,
)
from tests.cli.test_spec_adapter import fixture_catalog


class ResolutionTests(unittest.TestCase):
    def setUp(self):
        self.catalog = fixture_catalog()
        self.raw_document = {
            "schema": HUMAN_SCHEMA,
            "material_version": self.catalog.data["material_version"],
            "stage_id": "fixture_stage",
            "operators": [default_operator(self.catalog, "fixture_operator")],
            "roguelike": {
                "seed": 1,
                "hp": 8,
                "max_hp": 8,
                "shield": 0,
                "gold": 8,
                "remain_population": 6,
                "relics": [],
                "squad": None,
                "entry": empty_entry_state(),
                "topic_options": default_topic_options("rogue_6"),
            },
        }

    def plan(self, snapshot):
        return bind_plan(
            {
                "material_version": snapshot["material_version"],
                "catalog_sha256": snapshot["catalog_sha256"],
                "source_manifest_sha256": snapshot["source_manifest_sha256"],
                "roots": [],
                "packages": [],
                "issues": [],
                "ready": True,
            },
            ResourceRequest(
                "battle",
                snapshot["catalog_sha256"],
                "rogue_6",
                battle_sha256=battle_identity(snapshot),
            ),
        )

    def test_unresolved_reference_has_no_assembly_artifact(self):
        snapshot, _ = compile_configuration(self.raw_document, self.catalog)
        plan = self.plan(snapshot)
        plan["issues"] = [{"subject": "unknown-feature", "reason": "not supported"}]
        result = resolve(snapshot, lambda _: plan)
        self.assertEqual(result.status, "blocked")
        self.assertIsNone(result.battle)

    def test_plan_for_a_different_input_cannot_be_assembled(self):
        snapshot, _ = compile_configuration(self.raw_document, self.catalog)
        plan = self.plan(snapshot)
        snapshot["roguelike"]["hp"] += 1
        result = resolve(snapshot, lambda _: plan)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.diagnostics[0].code, "content.plan_identity_mismatch")
        self.assertIsNone(result.battle)


class DiagnosticTests(unittest.TestCase):
    def test_shared_factory_keeps_fallback_guidance_independent_of_business_phase(self):
        value = diagnostic(
            ValueError("失败原因"), domain="source", phase="read_local_game"
        )
        self.assertEqual(value.impact, "本次操作未完成。")
        self.assertNotIn("官方", value.recovery)

    def test_presentation_fields_and_original_request_survive_forwarding(self):
        original = diagnostic(
            DomainError(
                "读取失败",
                code="source.unavailable",
                impact="实战预演暂不能开战。",
                recovery="打开官方客户端并登录，再重新同步。",
                recovery_scope="official:roguelike",
            ),
            request_id=12,
        )
        forwarded = diagnostic(RemoteError(original.to_dict()), request_id=13)
        self.assertEqual(forwarded, original)
        with patch("sys.stderr"):
            forwarded_failure = failure(
                RemoteError(original.to_dict()),
                request_id=13,
                impact="后续配置失败。",
                recovery="重新检查配置。",
            )
        self.assertEqual(forwarded_failure["error"], original.to_dict())
        validate("diagnostic.schema.json", forwarded.to_dict())
        legacy = original.to_dict()
        del legacy["impact"], legacy["recovery_scope"]
        self.assertEqual(RemoteError(legacy).diagnostic.error_id, original.error_id)

    def test_forwarding_preserves_identity_and_records_one_event(self):
        value = diagnostic(
            DomainError(
                "缺少参数", code="configuration.input_required", path="operators"
            )
        )
        validate("diagnostic.schema.json", value.to_dict())
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            first = report(
                RemoteError(value.to_dict(), remote_traceback="helper: original cause"),
                state=state,
                request_id=11,
            )
            second = report(RemoteError(value.to_dict()), state=state, request_id=11)
            self.assertEqual(first, second)
            lines = (
                (state / "records/errors.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            )
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0])["error_id"], value.error_id)
            self.assertEqual(json.loads(lines[0])["request_id"], 11)
            self.assertEqual(
                json.loads(lines[0])["remote_traceback"], "helper: original cause"
            )

    def test_cancellation_is_a_normal_result(self):
        self.assertEqual(
            failure(TaskCancelled(), request_id=7),
            {"id": 7, "ok": True, "result": {"cancelled": True}},
        )

    def test_malformed_remote_error_is_rejected(self):
        with self.assertRaises(DomainError):
            RemoteError({"schema": "arkrogue-diagnostic-v1", "message": "bad"})
