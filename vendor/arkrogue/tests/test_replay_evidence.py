import unittest

from arkrogue.experiments.evidence import witness, focus_result
from tools.recalrune_lab import decision_input


def boundary(frame, *units):
    return dict(frame=frame, characters=list(units), session=5, pending_ops=0)


class PlayerWitnessTests(unittest.TestCase):
    def setUp(self):
        self.op = dict(
            instance_uid=12,
            id="char_4247_oxi",
            sp=44,
            skill_ready=False,
            in_skill=False,
        )
        self.action = dict(target=self.op["id"], at=7279, kind="skill")
        self.reply = dict(char_id=self.op["id"], queued=True, instance_uid=12)

    def test_precharge_and_unchanged_state(self):
        before = boundary(7279, self.op)
        after = boundary(7280, dict(self.op, sp=0, skill_ready=True))
        self.assertEqual(witness(self.action, self.reply, before, after), "sp_reset")
        self.assertIsNone(
            witness(self.action, self.reply, before, boundary(7280, self.op))
        )
        self.assertIsNone(
            witness(self.action, self.reply, before, dict(after, session=3))
        )
        self.assertIsNone(
            witness(self.action, self.reply, before, dict(after, pending_ops=1))
        )
        self.assertIsNone(
            witness(self.action, self.reply, before, dict(after, frame=7281))
        )

    def test_same_operator_new_instance_not_evidence(self):
        after = boundary(7280, dict(self.op, instance_uid=13, sp=0))
        self.assertIsNone(
            witness(self.action, self.reply, boundary(7279, self.op), after)
        )

    def test_deploy_requires_card_and_direction(self):
        action = dict(self.action, kind="deploy", row=1, col=8, dir=3)
        unit = dict(
            self.op, grid_pos=dict(row=1, col=8), direction="left", card_uid=501
        )
        reply = dict(self.reply, card_uid=501)
        before = boundary(7279)
        after = boundary(7280, unit)
        self.assertEqual(witness(action, reply, before, after), "landed")
        self.assertIsNone(witness(dict(action, dir=1), reply, before, after))
        self.assertIsNone(witness(action, dict(reply, card_uid=502), before, after))
        self.assertIsNone(witness(action, reply, boundary(7279, unit), after))

    def test_target_identity(self):
        target = dict(id="enemy_1270_nhstlk_2", instance_uid=9, hp=100)
        case = dict(stage="level_recalrune_02-04", reference={"last_hp": 0})
        states = {
            7606: dict(enemies=[target]),
            7607: dict(enemies=[dict(target, hp=0)]),
        }
        self.assertTrue(focus_result(states, case)["local_goal"])
        states[7606]["enemies"].append(dict(target, instance_uid=10))
        with self.assertRaises(ValueError):
            focus_result(states, case)

    def test_untested_branch_has_no_target_verdict(self):
        self.assertEqual(focus_result({}, {"reference": {}}), {})

    def test_decision_rejects_inconsistent_condition(self):
        reports = [
            dict(
                case=f"0{i}-h11-{6437 + i}",
                passed=True,
                observed_actions=21,
                seed=8,
                events_sha256="a" * 64,
                target=dict(local_goal=bool(i)),
            )
            for i in range(2)
        ]
        self.assertEqual(
            [r["success"] for r in decision_input(reports)["observations"]],
            [False, True],
        )
        reports[1]["seed"] = 9
        with self.assertRaises(ValueError):
            decision_input(reports)
