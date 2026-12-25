"""Held-frame sequences and their evidence, without a game installation."""

from copy import deepcopy
import unittest
from unittest.mock import Mock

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
        self.assertEqual(action_groups(self.actions), {7: [a, b, skill]})
        for group in (
            [a, a],
            [skill, a],
            [a, skill, b],
            [skill, skill],
            [a, dict(b, at=6)],
            [a, dict(b, kind="retreat")],
        ):
            with self.subTest(group=group), self.assertRaises(ValueError):
                action_groups(group)

    def test_wire_preserves_single_action_and_frame_zero(self):
        import json

        client = BattleDevClient(12)
        client._request = Mock()
        client.deploy("unit", 2, 4, "right")
        self.assertNotIn("immediate_frame", client._request.call_args.args[0])
        client.deploy("unit", 2, 4, "right", immediate_frame=0)
        client.skill("unit", immediate_frame=0)
        for call in client._request.call_args_list[1:]:
            payload = call.args[0]
            self.assertEqual(payload["immediate_frame"], 0)
            _check_dev_wire(json.dumps(payload))
        for frame in (-1, True, 1.5):
            with self.assertRaises(ValueError):
                client.skill("unit", immediate_frame=frame)
        with self.assertRaises(ValueError):
            client.deploy("unit", 2, 4, "right", immediate_frame=7, confirm=True)
