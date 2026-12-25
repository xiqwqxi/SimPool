"""无游戏进程的开发态战斗控制与 T6 只读诊断单元测试。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from arkrogue.player.dev_control import (
    DEV_SCHEMA,
    BattleDevClient,
    DevCommandError,
    compile_predicate,
    render_ascii_map,
    validate_dev_response,
)
from arkrogue.player.process import PlayerProcess


def _ok(cmd: str, pid: int = 4321, **extra) -> dict:
    return {"schema": DEV_SCHEMA, "ok": True, "cmd": cmd, "pid": pid, **extra}


class DevControlTests(unittest.TestCase):
    def test_validate_response_and_error_propagation(self):
        with self.assertRaisesRegex(ValueError, "schema"):
            validate_dev_response({"schema": "other", "ok": True, "pid": 1})
        with self.assertRaisesRegex(ValueError, "pid"):
            validate_dev_response(_ok("state", pid=999), expected_pid=1)

        for code in (
            "commands_disabled",
            "pending_operation_exists",
            "battle_not_playing",
        ):
            with self.subTest(code=code):
                client = BattleDevClient(
                    4321,
                    transport=lambda _p, _m: {
                        "schema": DEV_SCHEMA,
                        "ok": False,
                        "cmd": "deploy",
                        "pid": 4321,
                        "error": code,
                        "message": f"detail:{code}",
                    },
                )
                with self.assertRaises(DevCommandError) as caught:
                    client.deploy("char_123_fang", 1, 2, "right")
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(caught.exception.message, f"detail:{code}")

    def test_argument_validation_and_request_limit(self):
        client = BattleDevClient(4321, transport=lambda _p, _m: _ok("state"))
        with self.assertRaises(ValueError):
            client.step()
        with self.assertRaises(ValueError):
            client.step(frames=1, seconds=1.0)
        with self.assertRaises(ValueError):
            client.step(frames=0)
        with self.assertRaises(ValueError):
            client.step(seconds=0.01)
        with self.assertRaises(ValueError):
            client.speed("super_fast")
        with self.assertRaises(ValueError):
            client.deploy("char_123_fang", 1, 2, "diagonal")
        with self.assertRaises(ValueError):
            client.diagnostics(-1)
        with self.assertRaises(ValueError):
            client.skill("x" * 20000)

    def test_diagnostics_pagination_aggregation(self):
        pages = {
            0: _ok(
                "diagnostics",
                summary={"current_bgm": "bgm_a", "bgm_switch_count": 1},
                oldest_sequence=2,
                latest_sequence=5,
                gap=True,
                bgm_history=[{"session": 1, "frame": 10, "bank_name": "bgm_a"}],
                logs=[{"sequence": 2, "level": "error", "message": "e1"}],
                resource_failures=[{"sequence": 3, "path": "a/b", "source": "load"}],
                next_cursor=3,
                has_more=True,
            ),
            3: _ok(
                "diagnostics",
                summary={"current_bgm": "bgm_b", "bgm_switch_count": 2},
                oldest_sequence=2,
                latest_sequence=5,
                gap=False,
                bgm_history=[
                    {"session": 1, "frame": 10, "bank_name": "bgm_a"},
                    {"session": 1, "frame": 120, "bank_name": "bgm_b"},
                ],
                logs=[{"sequence": 5, "level": "exception", "message": "e2"}],
                resource_failures=[
                    {"sequence": 4, "path": "c/d", "source": "bundle_failed"}
                ],
                next_cursor=5,
                has_more=False,
            ),
        }
        seen_cursors = []

        def transport(_pipe: str, wire: str) -> dict:
            req = json.loads(wire)
            seen_cursors.append(req["after"])
            return pages[req["after"]]

        client = BattleDevClient(4321, transport=transport)
        merged = client.diagnostics_all(after=0)
        self.assertEqual(seen_cursors, [0, 3])
        self.assertTrue(merged["gap"])
        self.assertEqual([x["sequence"] for x in merged["logs"]], [2, 5])
        self.assertEqual([x["sequence"] for x in merged["resource_failures"]], [3, 4])
        self.assertEqual(merged["next_cursor"], 5)
        self.assertFalse(merged["has_more"])
        self.assertEqual(merged["summary"]["current_bgm"], "bgm_b")

        stuck = BattleDevClient(
            4321,
            transport=lambda _p, _w: _ok(
                "diagnostics",
                logs=[],
                resource_failures=[],
                next_cursor=0,
                has_more=True,
            ),
        )
        with self.assertRaises(DevCommandError) as err:
            stuck.diagnostics_all(after=0)
        self.assertEqual(err.exception.code, "invalid_cursor_progress")

    def test_ascii_map_rendering(self):
        rendered = render_ascii_map(
            {
                "width": 4,
                "height": 2,
                "tiles": [
                    {
                        "row": 1,
                        "col": 0,
                        "buildable_type": "NONE",
                        "is_start": True,
                        "is_end": False,
                        "is_hidden": False,
                        "occupied_uid": None,
                    },
                    {
                        "row": 1,
                        "col": 1,
                        "buildable_type": "RANGED",
                        "is_start": False,
                        "is_end": False,
                        "is_hidden": False,
                        "occupied_uid": None,
                    },
                    {
                        "row": 1,
                        "col": 2,
                        "buildable_type": "MELEE",
                        "is_start": False,
                        "is_end": False,
                        "is_hidden": False,
                        "occupied_uid": 10,
                    },
                    {
                        "row": 1,
                        "col": 3,
                        "buildable_type": "NONE",
                        "is_start": False,
                        "is_end": True,
                        "is_hidden": False,
                        "occupied_uid": None,
                    },
                    {
                        "row": 0,
                        "col": 0,
                        "buildable_type": "NONE",
                        "is_start": False,
                        "is_end": False,
                        "is_hidden": False,
                        "occupied_uid": None,
                    },
                    {
                        "row": 0,
                        "col": 1,
                        "buildable_type": "MELEE",
                        "is_start": False,
                        "is_end": False,
                        "is_hidden": False,
                        "occupied_uid": None,
                    },
                    {
                        "row": 0,
                        "col": 2,
                        "buildable_type": "ALL",
                        "is_start": False,
                        "is_end": False,
                        "is_hidden": False,
                        "occupied_uid": None,
                    },
                    {
                        "row": 0,
                        "col": 3,
                        "buildable_type": "NONE",
                        "is_start": False,
                        "is_end": False,
                        "is_hidden": True,
                        "occupied_uid": None,
                    },
                ],
            }
        )
        lines = rendered.splitlines()
        self.assertIn("Map 4x2", lines[0])
        self.assertIn("1: S = @ E", lines[2])
        self.assertIn("0: # + * ?", lines[3])

    def test_predicate_compilation_and_wait_until_auto_pause(self):
        st = {
            "state": "Running",
            "is_playing": True,
            "paused": True,
            "cost": 18,
            "frame": 120,
            "elapsed_seconds": 4.0,
            "remaining_enemies": 5,
            "hand": [
                {"unique_id": 1, "char_id": "char_123_fang", "ready_to_spawn": True}
            ],
            "characters": [
                {"instance_uid": 7, "id": "char_123_fang", "skill_ready": True}
            ],
            "enemies": [{"instance_uid": 42, "id": "enemy_1584_dsbs", "mode_index": 1}],
            "diagnostics_summary": {"current_bgm": "m_bat_r6boss_02"},
        }
        self.assertTrue(compile_predicate("cost>=18")(st))
        self.assertFalse(compile_predicate("cost>=20")(st))
        self.assertTrue(compile_predicate("skill:char_123_fang")(st))
        self.assertTrue(compile_predicate("ready:char_123_fang")(st))
        self.assertTrue(compile_predicate("unit:7")(st))
        self.assertTrue(compile_predicate("enemy:enemy_1584_dsbs")(st))
        self.assertTrue(compile_predicate("enemy:42")(st))
        self.assertFalse(compile_predicate("enemy:enemy_9999_none")(st))
        self.assertTrue(compile_predicate("mode:enemy_1584_dsbs=1")(st))
        self.assertFalse(compile_predicate("mode:enemy_1584_dsbs=0")(st))
        self.assertTrue(compile_predicate("mode:42=1")(st))
        self.assertTrue(compile_predicate("bgm:r6boss")(st))
        self.assertFalse(compile_predicate("bgm:normal")(st))
        self.assertFalse(compile_predicate("finished")(st))
        with self.assertRaises(ValueError):
            compile_predicate("unknown_field>=1")
        with self.assertRaises(ValueError):
            compile_predicate("mode:enemy_1584_dsbs")
        with self.assertRaises(ValueError):
            compile_predicate("mode:enemy_1584_dsbs=abc")
        with self.assertRaises(ValueError):
            compile_predicate("bgm:")

        calls = []
        states = [
            {
                **_ok("state"),
                "state": "Running",
                "is_playing": True,
                "paused": True,
                "cost": 10,
            },
            {
                **_ok("state"),
                "state": "Running",
                "is_playing": True,
                "paused": False,
                "cost": 15,
            },
            {
                **_ok("state"),
                "state": "Running",
                "is_playing": True,
                "paused": False,
                "cost": 20,
            },
            {
                **_ok("state"),
                "state": "Running",
                "is_playing": True,
                "paused": True,
                "cost": 20,
            },
        ]

        def transport(_pipe: str, wire: str) -> dict:
            req = json.loads(wire)
            calls.append(req)
            if req["cmd"] == "state":
                return states.pop(0)
            if req["cmd"] == "speed":
                return _ok("speed", speed_level=req["level"])
            if req["cmd"] == "resume":
                return _ok("resume", paused=False)
            if req["cmd"] == "pause":
                return _ok("pause", paused=True)
            raise AssertionError(req)

        client = BattleDevClient(4321, transport=transport)
        result = client.wait_until(
            "cost>=20", speed="fast", poll_interval=0.0, timeout=5.0
        )
        self.assertTrue(result["matched"])
        self.assertFalse(result["terminated"])
        self.assertTrue(result["state"]["paused"])
        self.assertEqual(
            [c["cmd"] for c in calls],
            ["state", "speed", "resume", "state", "state", "pause", "state"],
        )

    def test_deploy_confirm_triggers_two_frame_step(self):
        cmds = []

        def transport(_pipe: str, wire: str) -> dict:
            req = json.loads(wire)
            cmds.append(req)
            if req["cmd"] == "deploy":
                return _ok(
                    "deploy",
                    queued=True,
                    pending_ops=1,
                    card_uid=5,
                    char_id="char_123_fang",
                    row=2,
                    col=3,
                    direction="right",
                )
            if req["cmd"] == "step":
                return _ok(
                    "step",
                    stepping=True,
                    start_frame=10,
                    start_seconds=0.33,
                    target_frame=12,
                    target_seconds=None,
                )
            if req["cmd"] == "state":
                return _ok(
                    "state",
                    state="Running",
                    is_playing=True,
                    paused=True,
                    stepping=False,
                    frame=12,
                )
            raise AssertionError(req)

        client = BattleDevClient(4321, transport=transport)
        res = client.deploy("char_123_fang", 2, 3, "right", confirm=True)
        self.assertTrue(res["confirmed"])
        self.assertEqual(res["state"]["frame"], 12)
        self.assertEqual([c["cmd"] for c in cmds], ["deploy", "step", "state"])
        self.assertEqual(cmds[1]["frames"], 2)

    def test_player_process_defaults_preserve_original_command_line(self):
        def capture_spawn(process_obj: PlayerProcess):
            captured = []
            captured_environment = []

            class DummyCtx:
                def __enter__(self):
                    class DummyStartup:
                        lpAttributeList = {"handle_list": [1]}

                    return DummyStartup(), {}

                def __exit__(self, *args):
                    return False

            def fake_create_process(*args):
                captured.append(args[1].value)
                return 1

            process_obj.kernel.CreateJobObjectW = lambda *a: 11
            process_obj.kernel.SetInformationJobObject = lambda *a: 1
            process_obj.kernel.AssignProcessToJobObject = lambda *a: 1
            process_obj.kernel.ResumeThread = lambda *a: 0
            process_obj.kernel.CloseHandle = lambda *a: 1
            process_obj.kernel.CreateProcessW = fake_create_process
            process_obj.directory = Path("D:/tmp/launch")
            with (
                patch(
                    "arkrogue.player.process.inherited_lease", return_value=DummyCtx()
                ),
                patch("arkrogue.player.process.c.WinDLL") as windll_mock,
                patch(
                    "arkrogue.player.process.environment",
                    side_effect=lambda directory, extra: (
                        captured_environment.append(extra) or None
                    ),
                ),
            ):
                attr_api = windll_mock.return_value
                attr_api.InitializeProcThreadAttributeList.return_value = 1
                attr_api.UpdateProcThreadAttribute.return_value = 1
                process_obj._spawn(
                    Path("D:/tmp/runtime/ArkRoguePlayer.exe"), None, lambda: None
                )
            return captured[0], captured_environment[0]

        default_proc = PlayerProcess(state=Path("D:/tmp"))
        default_cmd, default_environment = capture_spawn(default_proc)
        self.assertNotIn("--enable-battle-commands", default_cmd)
        self.assertNotIn("--enable-diagnostics", default_cmd)
        self.assertIn("--environment-only", default_cmd)
        self.assertEqual(default_environment["ARKROGUE_HOST_PID"], str(os.getpid()))
        self.assertEqual(
            default_environment["ARKROGUE_PIPE_TOKEN"], default_proc.pipe_token
        )
        self.assertEqual(len(default_proc.pipe_token), 64)

        dev_proc = PlayerProcess(
            state=Path("D:/tmp"),
            enable_battle_commands=True,
            enable_diagnostics=True,
        )
        dev_cmd, _ = capture_spawn(dev_proc)
        self.assertTrue(
            dev_cmd.endswith("--enable-battle-commands --enable-diagnostics")
        )

        self.assertNotIn("-job-worker-count", default_cmd)
        fast_env = dict(
            ARKROGUE_HEADLESS="1",
            ARKROGUE_SCREEN_FAST="1",
            ARKROGUE_EXPERIMENT="1",
            ARKROGUE_STEP_BATCH="64",
        )
        for flag in [None, *list(fast_env)[:3], "commands"]:
            with self.subTest(disable=flag), patch.dict(os.environ, fast_env):
                if flag and flag != "commands":
                    os.environ[flag] = "0"
                proc = PlayerProcess(
                    state=Path("D:/tmp"), enable_battle_commands=flag != "commands"
                )
                cmd, env = capture_spawn(proc)
                if flag is None:
                    self.assertIn("-batchmode -job-worker-count 1 ", cmd)
                    self.assertEqual(env["ARKROGUE_QUIET"], "1")
                    self.assertEqual(env["ARKROGUE_SCREEN_FAST"], "1")
                else:
                    self.assertNotIn("-job-worker-count", cmd)

        standalone_proc = PlayerProcess(state=Path("D:/tmp"), authenticate_host=False)
        _, standalone_environment = capture_spawn(standalone_proc)
        self.assertIsNone(standalone_proc.pipe_token)
        self.assertNotIn("ARKROGUE_HOST_PID", standalone_environment)
        self.assertNotIn("ARKROGUE_PIPE_TOKEN", standalone_environment)


if __name__ == "__main__":
    unittest.main()
