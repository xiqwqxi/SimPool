import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import jsonschema

from arkrogue.cli.app import main
from arkrogue.player.axis import (
    ATTEMPT_SCHEMA,
    compare_attempts,
    load_axis_json,
    read_receipts,
    validate_axis,
    verdict,
)


ROOT = Path(__file__).resolve().parents[2]
FROZEN = json.loads((ROOT / "schemas/player/examples.json").read_bytes())[
    "battle-input"
]


def authored():
    a = {
        "action_id": "A",
        "frame": 15,
        "phase": "queue",
        "seq": 0,
        "kind": "deploy",
        "slot": 0,
        "x": 2,
        "y": 3,
        "direction": "right",
    }
    b = {**a, "action_id": "B", "x": 3, "seq": 1}
    native = {
        "schema": "arkrogue-native-auto-v1",
        "source_manifest_sha256": FROZEN["source_manifest_sha256"],
        "random_seed": FROZEN["roguelike"]["seed"],
        "journal_metadata": {
            "standardPlayTime": 30,
            "gameResult": 1,
            "remainingLifePoint": 8,
        },
        "timestamps": [0.8, 0.8],
    }
    return {"schema": "arkrogue-axis-v1", "actions": [a, b], "native_auto": native}


def applied(key, frame=15):
    return {
        "action_id": key,
        "status": "applied",
        "requested_frame": 15,
        "consumed_frame": frame,
        "effect_frame": frame,
    }


def done():
    return {"status": "finished", "effective_seed": FROZEN["roguelike"]["seed"]}


class AxisTests(unittest.TestCase):
    def test_two_executors_and_literal_timestamps(self):
        plan = authored()
        auto = validate_axis(plan, FROZEN, "native-auto")
        manual = validate_axis(plan, FROZEN, "native-manual")
        self.assertEqual(auto["payload"]["actions"], manual["payload"]["actions"])
        self.assertNotIn("native_auto", manual["payload"])
        self.assertEqual(auto["payload"]["native_auto"]["timestamps"], [0.8, 0.8])

    def test_public_and_player_schema_agree_for_both_modes(self):
        schemas = ROOT / "schemas"
        cli = json.loads((schemas / "cli/axis.schema.json").read_bytes())
        player = json.loads(
            (schemas / "player/axis-session-start.schema.json").read_bytes()
        )
        jsonschema.Draft202012Validator.check_schema(cli)
        jsonschema.Draft202012Validator.check_schema(player)
        jsonschema.validate(authored(), cli)
        for mode in ("native-manual", "native-auto"):
            payload = validate_axis(authored(), FROZEN, mode)["payload"]
            wrapper = {
                "schema": "arkrogue-session-start-v2",
                "prepared": "C:/prepared/example.json",
                "axis": {
                    **payload,
                    "attempt_id": "1" * 32,
                    "axis_sha256": "2" * 64,
                    "input_sha256": "3" * 64,
                },
            }
            jsonschema.validate(wrapper, player)
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate({**wrapper, "use_record": True}, player)

    def test_preflight_refusal_is_an_attempt_not_a_player_start(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            plan, frozen = directory / "axis.json", directory / "frozen.json"
            case = authored()
            del case["native_auto"]
            plan.write_text(json.dumps(case), encoding="utf-8")
            frozen.write_text(json.dumps(FROZEN), encoding="utf-8")
            with contextlib.redirect_stdout(buf := io.StringIO()):
                rc = main(
                    [
                        "--state",
                        temp,
                        "axis",
                        "replay",
                        str(plan),
                        "--frozen",
                        str(frozen),
                        "--executor",
                        "native-auto",
                    ]
                )
            self.assertEqual(rc, 1)
            report = json.loads(buf.getvalue())
            self.assertEqual(report["attempt_status"], "preflight_rejected")
            self.assertEqual(report["axis_verdict"], "unknown")
            self.assertTrue(Path(report["report"]).is_file())
            self.assertFalse(Path(report["report"]).with_name("native.jsonl").exists())

    def test_phase_seed_and_non_finite_fail_closed(self):
        plan = authored()
        for action in plan["actions"]:
            action["phase"] = "paused_ui"
        self.assertTrue(validate_axis(plan, FROZEN, "native-manual")["valid"])
        self.assertFalse(validate_axis(plan, FROZEN, "native-auto")["valid"])
        plan = authored()
        plan["native_auto"]["random_seed"] += 1
        self.assertFalse(validate_axis(plan, FROZEN, "native-auto")["valid"])
        plan = authored()
        plan["native_auto"]["timestamps"][0] = float("inf")
        with self.assertRaises(ValueError):
            validate_axis(plan, FROZEN, "native-auto")
        plan = authored()
        del plan["native_auto"]
        self.assertFalse(validate_axis(plan, FROZEN, "native-auto")["valid"])

    def test_wrong_order_unknown_slot_and_mixed_phase_fail_preflight(self):
        for changes in (
            {"seq": 0},
            {"slot": True},
            {"phase": "paused_ui"},
            {"action_id": "A"},
        ):
            plan = authored()
            plan["actions"][1].update(changes)
            with self.assertRaises(ValueError):
                validate_axis(plan, FROZEN, "native-manual")

    def test_raw_sha_and_duplicate_key(self):
        with tempfile.TemporaryDirectory() as temp:
            a, b = Path(temp) / "a.json", Path(temp) / "b.json"
            a.write_bytes(b'{"x":1}\r\n')
            b.write_bytes(b'{ "x":1 }\n')
            aa, ah = load_axis_json(a)
            ba, bh = load_axis_json(b)
            self.assertEqual(aa, ba)
            self.assertNotEqual(ah, bh)
            b.write_bytes(b'{"x":1,"x":2}')
            with self.assertRaises(ValueError):
                load_axis_json(b)

    def test_verdict_requires_win_observed_order_and_exact_frames(self):
        actions = authored()["actions"]
        seed = FROZEN["roguelike"]["seed"]
        self.assertEqual(
            verdict(
                actions, [applied("A"), applied("B"), done()], "win", expected_seed=seed
            )["axis_verdict"],
            "pass",
        )
        for receipts, expected, reason in (
            (
                [applied("A"), {"status": "queued", "action_id": "B"}, done()],
                "unknown",
                None,
            ),
            ([applied("A"), applied("B", 16), done()], "fail", "wrong_frame"),
            ([applied("B"), applied("A"), done()], "fail", "wrong_order"),
            (
                [applied("A"), {"status": "not_executed", "action_id": "B"}, done()],
                "fail",
                "not_executed",
            ),
            ([applied("A"), applied("B")], "unknown", None),
            ([applied("A"), applied("A"), applied("B"), done()], "unknown", None),
        ):
            with self.subTest(receipts=receipts):
                v = verdict(actions, receipts, "win", expected_seed=seed)
                self.assertEqual(v["axis_verdict"], expected)
                self.assertEqual(v["battle_outcome"], "win")
                self.assertEqual(
                    (v["first_known_divergence"] or {}).get("reason"), reason
                )

    def test_unknown_or_post_terminal_receipt_is_not_proof_of_success_or_divergence(
        self,
    ):
        actions = authored()["actions"]
        seed = FROZEN["roguelike"]["seed"]
        tail = verdict(
            actions,
            [applied("A"), done(), {"status": "late", "action_id": "B"}],
            "win",
            expected_seed=seed,
        )
        self.assertEqual(tail["axis_verdict"], "unknown")
        self.assertEqual(tail["evidence_gap"], "receipt_after_terminal")
        self.assertIsNone(tail["first_known_divergence"])
        unknown = verdict(
            actions,
            [
                applied("A"),
                applied("B"),
                {"status": "unknown_new_type", "action_id": "B"},
                done(),
            ],
            "win",
            expected_seed=seed,
        )
        self.assertEqual(unknown["axis_verdict"], "unknown")
        self.assertEqual(unknown["evidence_gap"], "unknown_receipt_status")

    def test_receipt_stream_returns_valid_prefix_on_partial_write(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "out.jsonl"
            event = {"attempt_id": "a", "executor": "native-auto", "status": "queued"}
            path.write_bytes(json.dumps(event).encode() + b'\n{"step":')
            self.assertEqual(
                read_receipts(path, attempt_id="a", executor="native-auto"),
                ([event], "receipt_stream_incomplete"),
            )
            self.assertEqual(
                read_receipts(path, attempt_id="different", executor="native-auto"),
                ([], "receipt_stream_incomplete"),
            )

    def test_compare_refuses_unmatched_runtime_and_locates_known_frame_difference(self):
        seed = FROZEN["roguelike"]["seed"]
        actions = authored()["actions"]
        a = {
            **dict.fromkeys(
                (
                    "axis_sha256",
                    "frozen_file_sha256",
                    "prepared_input_sha256",
                    "source_manifest_sha256",
                    "player_build_sha256",
                ),
                "a" * 64,
            ),
            "schema": ATTEMPT_SCHEMA,
            "attempt_id": "a",
            "executor": "native-manual",
            "material_version": "example",
            "stage_id": "example",
            **verdict(
                actions, [applied("A"), applied("B"), done()], "win", expected_seed=seed
            ),
        }
        b = {
            **a,
            "attempt_id": "b",
            "executor": "native-auto",
            **verdict(
                actions,
                [applied("A"), applied("B", 16), done()],
                "win",
                expected_seed=seed,
            ),
        }
        self.assertEqual(
            compare_attempts(a, b)["first_known_action_difference"]["action_id"], "B"
        )
        self.assertFalse(
            compare_attempts(a, {**b, "effective_seed": None})["comparable"]
        )
        self.assertFalse(
            compare_attempts(a, {**b, "player_build_sha256": "b" * 64})["comparable"]
        )

    def test_cli_preflight_for_both_modes_does_not_start_player(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            plan, frozen = directory / "plan.json", directory / "frozen.json"
            plan.write_text(json.dumps(authored()), encoding="utf-8")
            frozen.write_text(json.dumps(FROZEN), encoding="utf-8")
            for executor in ("native-auto", "native-manual"):
                with (
                    self.subTest(executor=executor),
                    contextlib.redirect_stdout(buf := io.StringIO()),
                ):
                    rc = main(
                        [
                            "axis",
                            "validate",
                            str(plan),
                            "--frozen",
                            str(frozen),
                            "--executor",
                            executor,
                        ]
                    )
                    self.assertEqual(rc, 0)
                    self.assertEqual(
                        json.loads(buf.getvalue())["preflight"], "syntax_only"
                    )
            self.assertFalse((directory / "records").exists())

    def test_cli_does_not_report_a_win_as_pass_when_actions_are_only_bound(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            plan = directory / "plan.json"
            frozen = directory / "frozen.json"
            plan.write_text(json.dumps(authored()), encoding="utf-8")
            frozen.write_text(json.dumps(FROZEN), encoding="utf-8")

            class FakeArkRogue:
                def __init__(self, **options):
                    pass

                def close(self):
                    pass

                def replay_axis(self, snapshot, context, *, publish, timeout):
                    identity = context["identity"]
                    identity.update(pid=7, session=3, prepared_input_sha256="a" * 64)
                    records = directory / "records"
                    sub = records / "axis" / identity["attempt_id"]
                    fixed = {
                        "pid": 7,
                        "session": 3,
                        "attempt_id": identity["attempt_id"],
                        "executor": "native-auto",
                        "axis_sha256": identity["axis_sha256"],
                        "input_sha256": "a" * 64,
                    }
                    rows = [
                        {**fixed, "status": "journal_bound", "action_id": "A"},
                        {**fixed, "status": "finished"},
                    ]
                    (sub / "native.jsonl").write_text(
                        "".join(json.dumps(row) + "\n" for row in rows),
                        encoding="utf-8",
                    )
                    archive = records / "original.json"
                    archive.write_text(
                        json.dumps(
                            {
                                "schema": "arkrogue-session-result-v1",
                                "pid": 7,
                                "session": 3,
                                "snapshot_sha256": "a" * 64,
                                "outcome": "win",
                                "presentation_complete": True,
                            }
                        ),
                        encoding="utf-8",
                    )
                    publish({"event": "finished", "session": 3, "record": str(archive)})

            with (
                patch("arkrogue.cli.app.ArkRogue", FakeArkRogue),
                patch("arkrogue.cli.axis_cmd.sys.platform", "win32"),
                contextlib.redirect_stdout(buf := io.StringIO()),
            ):
                rc = main(
                    [
                        "--state",
                        temp,
                        "axis",
                        "replay",
                        str(plan),
                        "--frozen",
                        str(frozen),
                        "--executor",
                        "native-auto",
                    ]
                )
            self.assertEqual(rc, 1)
            report = json.loads(buf.getvalue())
            self.assertEqual(report["battle_outcome"], "win")
            self.assertEqual(report["axis_verdict"], "unknown")
            self.assertEqual(report["receipt_count"], 2)

    @unittest.skipIf(sys.platform == "win32", "Checks non-Windows runtime gate")
    def test_replay_archives_missing_runtime_but_does_not_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            plan, frozen = directory / "axis.json", directory / "frozen.json"
            case = copy.deepcopy(authored())
            plan.write_text(json.dumps(case), encoding="utf-8")
            frozen.write_text(json.dumps(FROZEN), encoding="utf-8")
            with contextlib.redirect_stdout(buf := io.StringIO()):
                rc = main(
                    [
                        "--state",
                        temp,
                        "axis",
                        "replay",
                        str(plan),
                        "--frozen",
                        str(frozen),
                        "--executor",
                        "native-manual",
                    ]
                )
            self.assertEqual(rc, 1)
            v = json.loads(buf.getvalue())
            self.assertEqual(v["axis_verdict"], "unknown")
            self.assertEqual(v["attempt_status"], "runtime_error")
            self.assertTrue(Path(v["report"]).is_file())
            self.assertTrue(Path(v["report"]).with_name("plan.json").is_file())
