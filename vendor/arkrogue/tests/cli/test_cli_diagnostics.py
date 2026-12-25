"""Exercise the CLI reports and preflight without launching a Player."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from arkrogue.cli.app import main
from arkrogue.player.host import PlayerHost
from arkrogue.player.resident import (
    ResidentEndpoint,
    discover_resident_pid,
    launch_detached,
)
from arkrogue import ArkRogue, DomainError, RemoteError
from tests.cli.test_spec_adapter import fixture_spec, rules_catalog


class DiagnosticsCliTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.spec_path = Path(directory) / "spec.json"
        self.catalog = rules_catalog()
        self.service = ArkRogue(state=Path(directory))
        self.enterContext(patch("arkrogue.cli.app.ArkRogue", return_value=self.service))
        self.enterContext(
            patch.object(
                self.service,
                "_version",
                return_value=SimpleNamespace(
                    directory="fixture",
                    material_version="fixture",
                    catalog_sha256="b" * 64,
                    manifest_sha256="a" * 64,
                ),
            )
        )
        resources = self.enterContext(patch.object(self.service, "_catalogs"))
        resources.catalog.return_value = self.catalog
        resources.catalog_common.return_value = self.catalog
        self.details = resources.stage_details.return_value = {
            "box_candidates": [{"type": "trap_320_shtlbx", "row": 1, "col": 5}],
            "events": [{"id": "0:0:0", "enemy_id": "enemy", "special": True}],
            "hidden_groups": {"group": True},
            "enemies": [
                {
                    "id": "enemy",
                    "name": "测试敌人",
                    "level": 0,
                    "condition": "条件出场",
                    "hidden_groups": ["group"],
                    "description": "完整资料",
                }
            ],
            "geometry": {"routes": [{}], "mapData": {"tiles": [[]]}},
            "waves": [{}],
        }
        self.run = self.enterContext(patch.object(self.service, "run"))
        self.submit = self.enterContext(
            patch("arkrogue.app.submit", return_value={"session": 17})
        )
        self.write_spec(fixture_spec())

    def write_spec(self, spec):
        self.spec_path.write_text(
            json.dumps(spec, ensure_ascii=False), encoding="utf-8"
        )

    def call(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main([str(arg) for arg in args])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_validate_prints_report_and_exportable_json(self):
        code, report, stderr = self.call("validate", self.spec_path)
        self.assertEqual(code, 0)
        self.assertIn("[生效清单]", report)
        self.assertIn("测试干员", report)
        self.assertIn("精英化 0 · 等级 30", report)
        self.assertEqual(stderr, "")
        code, output, _ = self.call("validate", self.spec_path, "--json")
        inspected = json.loads(output)
        self.assertEqual(code, 0)
        self.assertTrue(inspected["valid"])
        self.assertEqual(inspected["battle_input"]["stage"]["id"], "fixture_stage")
        self.assertIn("/box_layout", {row["path"] for row in inspected["hints"]})

    def test_invalid_and_strict_results_are_printed_in_full(self):
        spec = fixture_spec()
        spec["relics"] = ["counter"]
        self.write_spec(spec)
        code, output, _ = self.call("validate", self.spec_path, "--strict", "--json")
        self.assertEqual(code, 1)
        inspected = json.loads(output)
        self.assertTrue(inspected["valid"])
        self.assertEqual(inspected["warnings"][0]["code"], "cli.relic_counter_default")
        for command, flags in (("run", ()), ("start", ("--pid", 123))):
            code, output, report = self.call(
                command, self.spec_path, "--strict", *flags
            )
            self.assertEqual((code, output), (1, ""))
            self.assertIn("[生效警告]", report)
        self.run.assert_not_called()
        self.submit.assert_not_called()
        spec["stage"]["id"] = "missing"
        spec["operators"][0]["id"] = "missing"
        self.write_spec(spec)
        code, output, _ = self.call("validate", self.spec_path, "--json")
        inspected = json.loads(output)
        self.assertEqual(code, 1)
        self.assertFalse(inspected["valid"])
        self.assertEqual(len(inspected["errors"]), 2)
        self.assertIsNone(inspected["summary"])

    def test_dry_runs_never_launch_or_contact_the_resident(self):
        discovery = self.enterContext(patch("arkrogue.app.discover_resident_pid"))
        for command in ("run", "start"):
            code, output, stderr = self.call(
                command, self.spec_path, "--dry-run", "--json"
            )
            self.assertEqual(code, 0)
            self.assertEqual(stderr, "")
            self.assertTrue(json.loads(output)["valid"])
        self.run.assert_not_called()
        self.submit.assert_not_called()
        discovery.assert_not_called()

    def test_start_discovers_the_target_when_pid_is_omitted(self):
        with patch("arkrogue.app.discover_resident_pid", return_value=123) as discover:
            code, output, _ = self.call("start", self.spec_path)
        self.assertEqual((code, json.loads(output)), (0, {"session": 17}))
        discover.assert_called_once_with(self.service.state)
        self.assertEqual(self.submit.call_args.args[1], 123)

    def test_preflight_uses_stderr_and_passes_the_same_frozen_input(self):
        code, output, report = self.call("run", self.spec_path, "--seed", 21)
        self.assertEqual((code, output), (0, ""))
        self.assertIn("1 名干员", report)
        frozen = self.run.call_args.kwargs["frozen"]
        self.assertEqual(frozen["roguelike"]["seed"], 21)
        code, output, report = self.call("start", self.spec_path, "--pid", 123)
        self.assertEqual((code, json.loads(output)), (0, {"session": 17}))
        payload = self.submit.call_args.args[2]
        self.assertEqual((payload["operation"], payload["kind"]), ("start", "frozen"))
        self.assertIn("1 名干员", report)
        frozen_path = self.spec_path.with_name("frozen.json")
        frozen_path.write_text(json.dumps(payload["value"]), encoding="utf-8")
        code, output, stderr = self.call("start", "--frozen", frozen_path, "--dry-run")
        self.assertEqual((code, stderr), (0, ""))
        self.assertIn("[生效清单]", output)
        self.submit.assert_called_once()

    def test_catalog_metadata_is_available_and_list_text_is_unchanged(self):
        def read(kind, *args):
            code, output, error = self.call("catalog", kind, *args, "--json")
            self.assertEqual((code, error), (0, ""))
            return json.loads(output)

        self.assertEqual(read("squads")[0]["description"], "分队说明")
        self.assertIn("+3", read("scraps")[0]["battle_trigger"])
        exploration = read("exploration")
        self.assertEqual(exploration["grades"][4], {"grade": 4, "difficulty_id": "2:4"})
        self.assertEqual(exploration["zones"][0]["region_kind"], "portal")
        self.assertEqual(exploration["sub_weathers"][0]["min_grade"], 6)
        self.assertEqual(exploration["variations"][0]["region_kind"], "portal")
        self.assertIn("保密等级", self.call("catalog", "exploration")[1])
        relics = {row["id"]: row["inputs"] for row in read("relics")}
        self.assertEqual(relics["bound"]["binding"], "buff")
        self.assertTrue(relics["random"]["random_target"])
        self.assertTrue(relics["visits"]["zone_into_buff"])
        self.assertIn("bound\t测试来源", self.call("catalog", "relics")[1].splitlines())

    def test_draft_search_and_quick_start(self):
        code, output, error = self.call(
            "catalog", "operators", "--query", "测试", "--limit", 1, "--json"
        )
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(
            [row["id"] for row in json.loads(output)], ["fixture_operator"]
        )
        args = (
            "--stage",
            "测试地图",
            "--op",
            "测试干员",
            "--level",
            "28",
            "--seed",
            "17",
        )
        spec_path = self.spec_path.with_name("draft.json")
        code, output, error = self.call(
            "draft", *args, "--out", spec_path, "--validate", "--json"
        )
        self.assertEqual((code, error), (0, ""))
        report = json.loads(output)
        self.assertTrue(report["validation"]["valid"])
        self.assertEqual(report["spec"], json.loads(spec_path.read_bytes()))
        self.assertEqual(report["spec"]["stage"]["id"], "fixture_stage")
        code, output, error = self.call("start", *args, "--pid", 123)
        self.assertEqual((code, json.loads(output)), (0, {"session": 17}), error)
        self.assertEqual(
            self.submit.call_args.args[2]["value"]["roguelike"]["seed"], 17
        )
        code, output, error = self.call("run", *args)
        self.assertEqual((code, output), (0, ""), error)
        self.assertEqual(
            self.run.call_args.kwargs["frozen"]["operators"][0]["level"], 28
        )

    def test_stage_catalog_summary_and_full_output(self):
        def read(*options):
            code, output, error = self.call(
                "catalog", "stage", "fixture_stage", "--json", *options
            )
            self.assertEqual((code, error), (0, ""))
            return json.loads(output)

        summary = read()
        self.assertEqual(
            set(summary),
            {"stage", "hints", "box_candidates", "events", "hidden_groups", "enemies"},
        )
        self.assertEqual(
            summary["hints"],
            {
                "has_hunting_variant": False,
                "box_candidate_count": 1,
                "special_enemy_event_count": 1,
            },
        )
        self.assertEqual(
            summary["box_candidates"],
            [{**self.details["box_candidates"][0], "type_name": "丰饶树冢"}],
        )
        self.assertEqual(summary["hidden_groups"], self.details["hidden_groups"])
        self.assertEqual(
            summary["events"], [{**self.details["events"][0], "enemy_name": "测试敌人"}]
        )
        self.assertEqual(
            set(summary["enemies"][0]),
            {"id", "name", "level", "condition", "hidden_groups"},
        )
        self.assertEqual(
            read("--full"),
            {
                "stage": summary["stage"],
                "hints": summary["hints"],
                "details": self.details,
            },
        )


class ResidentDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.directory = self.state / "cache" / "cli-sessions"
        self.directory.mkdir(parents=True)
        self.live = {91, 92, 101, 102, 103, 104}
        self.enterContext(
            patch(
                "arkrogue.player.resident.process_running",
                side_effect=self.live.__contains__,
            )
        )

    def descriptor(self, pid, coordinator, *, resident=True):
        path = self.directory / f"{pid}.json"
        path.write_text(
            json.dumps(
                {
                    "coordinator_pid": coordinator,
                    "resident": resident,
                    "state": "environment_ready",
                }
            ),
            encoding="utf-8",
        )
        return path

    def test_selects_one_resident_and_cleans_dead_descriptors(self):
        self.descriptor(101, 91)
        one_shot = self.descriptor(102, 92, resident=False)
        one_shot.with_name("notes.json").write_text("{}", encoding="utf-8")
        dead_player = self.descriptor(105, 91)
        dead_coordinator = self.descriptor(103, 93)
        self.assertEqual(discover_resident_pid(self.state), 101)
        self.assertTrue(one_shot.exists())
        self.assertTrue(one_shot.with_name("notes.json").exists())
        self.assertFalse(dead_player.exists())
        self.assertFalse(dead_coordinator.exists())

    def test_lists_all_live_residents_when_target_is_ambiguous(self):
        self.descriptor(104, 92)
        self.descriptor(101, 91)
        with self.assertRaisesRegex(RuntimeError, r"101、104.*--pid"):
            discover_resident_pid(self.state)

    def test_suggests_serve_when_no_resident_is_running(self):
        self.descriptor(103, 91, resident=False)
        with self.assertRaisesRegex(RuntimeError, r"arkrogue serve"):
            discover_resident_pid(self.state)

    def test_resident_quit_uses_graceful_host_shutdown(self):
        host = Mock()
        host.snapshot.return_value = {"state": "stopped"}
        endpoint = ResidentEndpoint(self.state, 101, host, start=Mock())

        self.assertEqual(endpoint.dispatch({"operation": "quit"}), {"state": "stopped"})
        host.close.assert_called_once_with()
        host.control.assert_not_called()
        self.assertTrue(endpoint.closing)

    def test_launch_detached_uses_no_window_console_flag(self):
        process = Mock(pid=91)
        process.poll.return_value = None

        def spawn(*args, **kwargs):
            self.descriptor(101, 91)
            return process

        with patch(
            "arkrogue.player.resident.subprocess.Popen", side_effect=spawn
        ) as popen:
            result = launch_detached(self.state, ["serve"])

        self.assertEqual(result["pid"], 101)
        flags = popen.call_args.kwargs["creationflags"]
        self.assertTrue(flags & subprocess.CREATE_NO_WINDOW)
        self.assertTrue(flags & subprocess.CREATE_NEW_PROCESS_GROUP)
        self.assertFalse(flags & subprocess.DETACHED_PROCESS)

    def test_launch_detached_rejects_duplicate_resident_session(self):
        self.descriptor(101, 91)
        with patch("arkrogue.player.resident.subprocess.Popen") as popen:
            with self.assertRaises(DomainError) as caught:
                launch_detached(self.state, ["serve"])

        popen.assert_not_called()
        self.assertEqual(caught.exception.code, "cli.resident_already_running")
        self.assertIn("101", str(caught.exception))
        self.assertIn("arkrogue start", caught.exception.recovery)

    def test_launch_detached_propagates_child_diagnostic_on_early_exit(self):
        process = Mock(pid=91)
        process.poll.return_value = 1

        def spawn(*args, **kwargs):
            kwargs["stdout"].write(
                json.dumps(
                    {
                        "schema": "arkrogue-diagnostic-v1",
                        "domain": "cli",
                        "code": "cli.io_failed",
                        "phase": "serve",
                        "message": "用户数据目录正在被另一个实例使用",
                        "recovery": "请关闭占用进程后重试。",
                        "error_id": "a" * 32,
                        "path": None,
                        "request_id": None,
                        "session": None,
                        "context": None,
                        "impact": "本次操作未完成。",
                        "recovery_scope": None,
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                + b"\n"
            )
            kwargs["stdout"].flush()
            return process

        with patch("arkrogue.player.resident.subprocess.Popen", side_effect=spawn):
            with self.assertRaises(RemoteError) as caught:
                launch_detached(self.state, ["serve"])

        self.assertEqual(caught.exception.diagnostic.code, "cli.io_failed")
        self.assertIn("另一个实例使用", caught.exception.diagnostic.message)
        self.assertIn("log=", caught.exception.diagnostic.context)

    def test_repeated_resident_start_reuses_ready_record_without_hash_conflict(self):
        context = ("v1", "m1", "c1")
        host = PlayerHost(
            state=self.state,
            resources=Mock(),
            resource_context=lambda: context,
            authenticate_host=False,
        )
        host._generation = "gen-1"
        host._fixed_context = context
        host._process = Mock()
        host._process.poll.return_value = None
        record = (self.state / "prepared.json").resolve()
        frozen = {"roguelike": {"topic_id": "rogue_6"}, "stage": {"id": "ro6_n_1_2"}}
        prepare_calls = 0

        def fake_prepare(*args, **kwargs):
            nonlocal prepare_calls
            prepare_calls += 1
            record.write_text(
                json.dumps({"ready": True, "created_utc": f"t-{prepare_calls}"}),
                encoding="utf-8",
            )
            return record

        def fake_connect(path, progress, *, input_key=None):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            host._register(path, digest, context, input_key=input_key)

        service = ArkRogue(state=self.state)
        self.addCleanup(service.close)
        with (
            patch.object(service, "_frozen", return_value=frozen),
            patch("arkrogue.app.prepare_battle_input", side_effect=fake_prepare),
            patch.object(host, "require_idle"),
            patch.object(host, "connect", side_effect=fake_connect) as connect,
            patch.object(
                host, "start", side_effect=lambda p: {"prepared": str(p)}
            ) as start,
        ):
            for _ in range(4):
                result = service._start(
                    host,
                    Mock(),
                    SimpleNamespace(),
                    {"kind": "frozen", "value": frozen},
                    "rogue_6",
                )
                self.assertEqual(result, {"prepared": str(record)})

            self.assertEqual(prepare_calls, 1)
            self.assertEqual(connect.call_count, 1)
            self.assertEqual(start.call_count, 4)

            # External tampering with the connected prepared record is still rejected.
            record.write_text(
                json.dumps({"ready": True, "tampered": True}), encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "已就绪准备记录发生变化"):
                service._start(
                    host,
                    Mock(),
                    SimpleNamespace(),
                    {"kind": "frozen", "value": frozen},
                    "rogue_6",
                )
