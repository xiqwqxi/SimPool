"""Held-frame sequences and their evidence, without a game installation."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from arkrogue.experiments import replay
from arkrogue.experiments.effects import action_groups, observe_immediate
from arkrogue.experiments.evidence import recorded_effects
from arkrogue.experiments.screen_case import drive
from arkrogue.player.dev_control import (
    BattleDevClient,
    DevCommandError,
    _check_dev_wire,
)


def deployment(target, col):
    return dict(kind="deploy", target=target, row=2, col=col, dir=1, at=7)


class HeldDeployTests(unittest.TestCase):
    def setUp(self):
        self.actions = [
            deployment("unit", 4),
            deployment("base", 1),
            dict(kind="skill", target="unit", skill="sk", at=7),
        ]
        self.before = dict(
            pid=74,
            session=2,
            stage_id="s",
            observed_seed=5,
            step_batch=256,
            state="Running",
            frame=7,
            paused=True,
            pending_ops=0,
            stepping=False,
            is_playing=True,
            diagnostics_enabled=False,
            characters=[],
        )
        self.task = dict(
            plan=dict(actions=self.actions, stage="s", seed=5, checkpoints=[]),
            horizon=8,
            stop_when=[],
            decide_at=[],
        )
        self.client = Mock()
        self.rows = []
        self.unit = dict(
            id="unit",
            card_uid=13,
            instance_uid=24,
            grid_pos=dict(row=2, col=4),
            direction="right",
            skill_id="sk",
            in_skill=False,
            skill_ready=True,
            sp=40,
        )
        base = dict(
            id="base",
            card_uid=14,
            instance_uid=25,
            grid_pos=dict(row=2, col=1),
            direction="right",
        )
        self.stages = [
            dict(self.before, characters=[self.unit]),
            dict(self.before, characters=[self.unit, base]),
            dict(self.before, characters=[dict(self.unit, in_skill=True), base]),
        ]
        self.client.state.side_effect = self.stages
        held = dict(
            pid=74, immediate=True, applied_frame=7, pending_ops=0, queued=False
        )
        self.requests = [
            dict(held, cmd="deploy", char_id="unit", card_uid=13),
            dict(held, cmd="deploy", char_id="base", card_uid=14),
            dict(held, cmd="skill", char_id="unit", instance_uid=24),
        ]
        self.client.deploy.side_effect = self.requests[:2]
        self.client.skill.return_value = self.requests[2]
        self.client.step.return_value = dict(
            state=dict(self.stages[-1], frame=8),
            start_frame=7,
            target_frame=8,
        )

    def log(self, kind, **kwargs):
        self.rows.append(dict(kind=kind, **kwargs))

    def run_case(self):
        return drive(self.client, self.before, self.task, 256, self.log, Mock())

    def test_deploy_unlocks_base_then_cast_before_one_step(self):
        _, stop = self.run_case()
        self.assertEqual(stop, {"kind": "horizon", "at": 8})
        self.assertEqual(
            [e["kind"] for e in self.rows],
            ["sample", *(["submit", "effect"] * 3), "sample"],
        )
        self.assertEqual(
            [(r["frame"], r["effect"]) for r in self.rows if r["kind"] == "effect"],
            [(7, "landed"), (7, "landed"), (7, "skill_state")],
        )
        self.assertEqual(
            recorded_effects(self.rows, {7: self.before}),
            ["landed", "landed", "skill_state"],
        )
        self.assertEqual(
            [call[0] for call in self.client.mock_calls],
            ["deploy", "state", "deploy", "state", "skill", "state", "step"],
        )
        for call in self.client.mock_calls[0:6:2]:
            self.assertEqual(call.kwargs, {"immediate_frame": 7})
        self.assertEqual(self.client.step.call_args.kwargs["frames"], 1)
        altered = deepcopy(self.rows)
        altered[4]["state"] = altered[2]["state"]
        with self.assertRaises(ValueError):
            recorded_effects(altered, {7: self.before})

    def test_single_deployment_is_immediate_and_still_samples_next_frame(self):
        self.actions[:] = self.actions[:1]
        self.client.step.return_value["state"] = dict(self.stages[0], frame=8)
        self.run_case()
        self.assertEqual(
            [r["kind"] for r in self.rows], ["sample", "submit", "effect", "sample"]
        )
        self.assertEqual(self.rows[2]["frame"], 7)
        self.assertEqual(self.rows[3]["state"]["frame"], 8)
        self.client.deploy.assert_called_once_with(
            "unit", 2, 4, "right", immediate_frame=7
        )
        self.assertEqual(recorded_effects(self.rows, {7: self.before}), ["landed"])

    def test_replay_single_action_and_legacy_checkpoint_guard(self):
        app, host = Mock(), Mock()
        app._start.return_value = {"session": 2}
        host.snapshot.return_value = {"pid": 74}
        case = dict(self.task["plan"], actions=self.actions[:1], runes=[])
        frozen = {"stage": {}, "roguelike": {"hp": 3}}
        self.client.control.pid = 74
        opening = dict(self.before, cost=10, life_point=3)
        self.client.step.return_value["state"] = dict(
            self.stages[0], frame=8, life_point=3
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "record.json"
            archive.write_text(
                json.dumps(
                    {
                        "session": 2,
                        "pid": 74,
                        "input": frozen,
                        "outcome": "user_ended",
                    }
                ),
                encoding="utf8",
            )

            def run(plan, out):
                replay.run_case(
                    app,
                    host,
                    None,
                    None,
                    plan,
                    frozen,
                    out,
                    horizon=8,
                    batch=256,
                    identity={},
                )

            with self.assertRaisesRegex(ValueError, "action timing"):
                run(dict(case, resume={"before": 7}), root / "legacy")
            app._start.assert_not_called()
            with (
                patch.object(replay, "BattleSessionClient", return_value=self.client),
                patch.object(replay, "wait_ready", side_effect=[opening, archive]),
                patch.object(replay, "state_digest", return_value="digest"),
                redirect_stdout(StringIO()),
            ):
                run(case, root / "held")
            events = root / "held" / "events.jsonl"
            rows = list(map(json.loads, events.read_bytes().splitlines()))
        self.assertEqual(rows[0]["action_timing"], "held")
        self.assertEqual([r["target"] for r in rows if r["kind"] == "sample"], [7, 8])
        self.assertEqual([r["frame"] for r in rows if r["kind"] == "effect"], [7])
        self.assertEqual(recorded_effects(rows, {7: opening}), ["landed"])
        self.client.deploy.assert_called_once_with(
            "unit", 2, 4, "right", immediate_frame=7
        )

    def test_archived_queue_is_readable_only_with_legacy_timing(self):
        queued = {"queued": True, "char_id": "unit", "card_uid": 13}
        submit = {"kind": "submit", "action": self.actions[0], "receipt": queued}
        opening = {"kind": "opening"}
        states = {7: self.before, 8: dict(self.stages[0], frame=8)}
        self.assertEqual(recorded_effects([opening, submit], states), ["landed"])
        opening["action_timing"] = "held"
        with self.assertRaisesRegex(ValueError, "Queued command"):
            recorded_effects([opening, submit], states)

    def test_skill_not_ready_keeps_deployments_and_does_not_step(self):
        self.client.skill.side_effect = DevCommandError(
            "skill_not_ready", "not ready", response=dict(ok=False, pid=74, cmd="skill")
        )
        state, stop = self.run_case()
        self.assertEqual((stop["at"], stop["code"]), (7, "skill_not_ready"))
        self.assertEqual(state, self.stages[1])
        self.assertEqual(
            [r.get("effect") for r in self.rows if r["kind"] == "effect"],
            ["landed", "landed"],
        )
        self.client.step.assert_not_called()

    def test_queue_or_moved_frame_is_not_a_held_witness(self):
        action, receipt = self.actions[0], self.requests[0]
        for change in (
            dict(queued=True),
            dict(pending_ops=1),
            dict(applied_frame=8),
            dict(immediate=False),
            dict(pid=42),
            dict(char_id="other"),
        ):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                observe_immediate(
                    self.client, action, dict(receipt, **change), self.before, self.log
                )
        self.client.state.assert_not_called()
        for change in (
            dict(frame=8),
            dict(paused=False),
            dict(pending_ops=1),
            dict(session=3),
            dict(stepping=True),
        ):
            self.client.state.side_effect = [dict(self.stages[0], **change)]
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                observe_immediate(self.client, action, receipt, self.before, self.log)
        self.assertFalse(self.rows)

    def test_group_validation(self):
        a, b, skill = self.actions
        retreat = {"kind": "retreat", "target": "unit", "at": 7}
        for group in (
            self.actions,
            [a, a],
            [skill, a],
            [a, skill, b],
            [skill, skill],
            [a, retreat, a],
            [retreat, retreat],
            [skill, retreat, a, b, skill],
        ):
            with self.subTest(group=group):
                self.assertEqual(action_groups(group), {7: group})
        for invalid in (6, -1, True, 7.0):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                action_groups([a, dict(b, at=invalid)])

    def test_withdraw_and_replace_use_native_intermediate_state(self):
        self.before = dict(self.stages[0], cost=7)
        self.actions[:] = [
            {"kind": "retreat", "target": "unit", "at": 7},
            deployment("base", 4),
        ]
        self.client.withdraw.return_value = dict(self.requests[2], cmd="withdraw")
        self.client.deploy.side_effect = [self.requests[1]]
        base = dict(self.stages[1]["characters"][1], grid_pos={"row": 2, "col": 4})
        empty = dict(self.before, characters=[])
        replaced = dict(self.before, characters=[base], cost=1)
        self.client.state.side_effect = [empty, replaced]
        self.client.step.return_value["state"] = dict(replaced, frame=8)
        self.run_case()
        self.client.withdraw.assert_called_once_with("unit", immediate_frame=7)
        self.client.deploy.assert_called_once_with(
            "base", 2, 4, "right", immediate_frame=7
        )
        self.assertEqual(
            [r["state"]["cost"] for r in self.rows if r["kind"] == "effect"], [7, 1]
        )
        self.assertEqual(
            recorded_effects(self.rows, {7: self.before}), ["removed", "landed"]
        )
        self.client.step.assert_called_once()

    def test_duplicate_skills_reach_player_and_keep_first_effect_on_rejection(self):
        self.before = self.stages[0]
        self.actions[:] = [self.actions[2]] * 2
        self.client.state.side_effect = [
            dict(self.before, characters=[dict(self.unit, in_skill=True)])
        ]
        self.client.skill.side_effect = [
            self.requests[2],
            DevCommandError(
                "skill_not_ready",
                "not ready",
                response={"ok": False, "pid": 74, "cmd": "skill"},
            ),
        ]
        _, stop = self.run_case()
        self.assertEqual((stop["at"], stop["code"]), (7, "skill_not_ready"))
        self.assertEqual(self.client.skill.call_count, 2)
        self.assertEqual(recorded_effects(self.rows, {7: self.before}), ["skill_state"])
        self.client.step.assert_not_called()

    def test_dynamic_withdraw_follows_script_on_held_frame(self):
        self.before = self.stages[0]
        self.actions[:] = [self.actions[2]]
        self.task["decide_at"] = [7]
        action = {"at": 7, "kind": "retreat", "target": "unit", "instance_uid": 24}
        decide = Mock(return_value={"action": action})
        self.client.withdraw.return_value = dict(self.requests[2], cmd="withdraw")
        empty = dict(self.before, characters=[])
        self.client.state.side_effect = [
            dict(self.before, characters=[dict(self.unit, in_skill=True)]),
            empty,
        ]
        self.client.step.return_value["state"] = dict(empty, frame=8)
        drive(self.client, self.before, self.task, 256, self.log, decide)
        decide.assert_called_once_with(self.before)
        self.client.withdraw.assert_called_once_with(24, immediate_frame=7)
        self.assertEqual(
            [r["action"] for r in self.rows if r["kind"] == "submit"],
            [self.actions[0], action],
        )
        self.assertEqual(
            recorded_effects(self.rows, {7: self.before}), ["skill_state", "removed"]
        )

    def test_dynamic_stop_precedes_script(self):
        self.task["decide_at"] = [7]
        decide = Mock(return_value={"stop": {"kind": "policy"}})
        _, stop = drive(self.client, self.before, self.task, 256, self.log, decide)
        self.assertEqual(stop, {"at": 7, "kind": "policy"})
        self.assertFalse(self.client.mock_calls)

    def test_second_withdrawal_is_rejected_by_player(self):
        self.before = self.stages[0]
        self.actions[:] = [{"kind": "retreat", "target": "unit", "at": 7}] * 2
        self.client.withdraw.side_effect = [
            dict(self.requests[2], cmd="withdraw"),
            DevCommandError(
                "unit_not_found",
                "gone",
                response={"ok": False, "pid": 74, "cmd": "withdraw"},
            ),
        ]
        self.client.state.side_effect = [dict(self.before, characters=[])]
        _, stop = self.run_case()
        self.assertEqual((stop["at"], stop["code"]), (7, "unit_not_found"))
        self.assertEqual(self.client.withdraw.call_count, 2)
        self.assertEqual(recorded_effects(self.rows, {7: self.before}), ["removed"])
        self.client.step.assert_not_called()

    def test_low_level_wire_keeps_queued_default_and_accepts_frame_zero(self):
        client = BattleDevClient(12)
        client._request = Mock()
        client.deploy("unit", 2, 4, "right")
        self.assertNotIn("immediate_frame", client._request.call_args.args[0])
        client.deploy("unit", 2, 4, "right", immediate_frame=0)
        client.skill("unit", immediate_frame=0)
        client.withdraw("unit", immediate_frame=0)
        client.withdraw(24, immediate_frame=0)
        for call in client._request.call_args_list[1:]:
            payload = call.args[0]
            self.assertEqual(payload["immediate_frame"], 0)
            _check_dev_wire(json.dumps(payload))
        for frame in (-1, True, 1.5):
            with self.assertRaises(ValueError):
                client.skill("unit", immediate_frame=frame)
            with self.assertRaises(ValueError):
                client.withdraw("unit", immediate_frame=frame)
        with self.assertRaises(ValueError):
            client.deploy("unit", 2, 4, "right", immediate_frame=7, confirm=True)
        with self.assertRaises(ValueError):
            client.withdraw("unit", immediate_frame=7, confirm=True)
        client.withdraw(24)
        self.assertEqual(
            client._request.call_args.args[0], {"cmd": "withdraw", "unit_uid": 24}
        )
