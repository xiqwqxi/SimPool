"""Offline managed rewind tests. Script only the transport and physical frame reads."""

import unittest
from unittest.mock import Mock

from arkrogue.experiments.checkpoint import state_digest
from arkrogue.experiments.rewind import branches, probe


def skill(tick):
    return dict(at=tick, kind="skill", target="caster", skill="s3")


def plan(*actions):
    return dict(
        seed=17,
        stage="stage",
        runes=["r1", "r2"],
        operators=[dict(id="caster", level=90)],
        actions=list(actions),
    )


def state(frame, *, spent=False, **changes):
    result = dict(
        pid=123,
        session=4,
        stage_id="stage",
        observed_seed=17,
        step_batch=256,
        frame=frame,
        state="Running",
        paused=True,
        is_playing=True,
        stepping=False,
        pending_ops=0,
        cost=8,
        max_cost=99,
        cost_timer_progress=0,
        life_point=3,
        temp_life_point=0,
        remaining_character_cnt=1,
        character_limit=2,
        remaining_enemies=1,
        hand=[dict(id="other", card_uid=11)],
        enemies=[dict(id="e", instance_uid=44, hp=90)],
        characters=[
            dict(
                id="caster",
                skill_id="s3",
                unique_id=55,
                instance_uid=33,
                in_skill=False,
                sp=0 if spent else 30,
            )
        ],
    )
    result.update(changes)
    return result


class BranchTests(unittest.TestCase):
    def test_half_open_suffix_and_control_revisit(self):
        a, b = plan(skill(4), skill(6), skill(8)), plan(skill(4), skill(7))
        result = branches([a, b], 6, 8)
        self.assertEqual(
            result, dict(at=6, through=8, arms=[[skill(6)], [skill(7)], [skill(6)]])
        )
        self.assertEqual(branches([plan()], 1, 18001)["arms"], [[], []])

    def test_rejects_different_start_conditions_and_pre_request_actions(self):
        first = plan(skill(4), skill(6))
        for change in (
            dict(seed=18),
            dict(stage="another"),
            dict(runes=["r3"]),
            dict(operators=[dict(id="caster", level=89)]),
            dict(actions=[skill(5), skill(6)]),
            dict(actions=[dict(skill(4), target="other"), skill(6)]),
        ):
            with (
                self.subTest(change=change),
                self.assertRaisesRegex(ValueError, "prefix"),
            ):
                branches([first, dict(first, **change)], 6, 8)

    def test_rejects_invalid_window_order_and_mixed_checkpoint_modes(self):
        for cases, at, end in (
            ([], 6, 8),
            ([plan()], 0, 8),
            ([plan()], 6, 6),
            ([plan()], 6, 18007),
            ([plan(skill(7), skill(6))], 6, 8),
            ([dict(plan(), resume={})], 6, 8),
            ([dict(plan(), save_at=6)], 6, 8),
        ):
            with (
                self.subTest(cases=cases, at=at, end=end),
                self.assertRaises(ValueError),
            ):
                branches(cases, at, end)


class ProbeTests(unittest.TestCase):
    def run_probe(
        self, cases, steps, *, original=None, reads=(), receipt=None, command=None
    ):
        self.events = []
        self.client = Mock()
        self.client.battle._request.side_effect = command or (
            lambda request: dict(request, pid=123, ok=True)
        )
        self.client.step.side_effect = [dict(state=s) for s in steps]
        self.client.state.side_effect = reads

        def submit(client, action):
            return {
                "cmd": "skill",
                "pid": 123,
                "char_id": "caster",
                "instance_uid": 33,
                "immediate": True,
                "queued": False,
                "applied_frame": action["at"],
                "pending_ops": 0,
                **(receipt or {}),
            }

        self.submit = Mock(side_effect=submit)

        def log(kind, **data):
            self.events.append((kind, data))

        probe(
            self.client, original or state(6), branches(cases, 6, 8), log, self.submit
        )

    def events_of(self, kind):
        return [item for name, item in self.events if name == kind]

    def test_repeated_control_matches_without_resubmitting_prefix_or_end(self):
        self.run_probe(
            [plan(skill(4), skill(8)), plan(skill(4), skill(7))],
            [state(8), state(7), state(8, spent=True), state(8)],
            reads=[state(6), state(7, spent=True), state(6)],
        )
        self.submit.assert_called_once_with(self.client, skill(7))
        self.assertEqual(
            [c.kwargs["frames"] for c in self.client.step.call_args_list], [2, 1, 1, 2]
        )
        self.assertEqual(
            [e["state_sha256"] for e in self.events_of("lab_restore")],
            [self.events_of("lab_save")[0]["state_sha256"]] * 2,
        )
        first, changed, repeat = self.events_of("lab_result")
        self.assertNotEqual(first["state_sha256"], changed["state_sha256"])
        self.assertEqual(first["state_sha256"], repeat["state_sha256"])

    def test_same_session_revisits_a_after_b_and_logs_every_result(self):
        # A casts at 6 and B waits one frame. The last A deliberately drifts at frame 8.
        # Keep all three observations so downstream review can measure the discrepancy.
        self.run_probe(
            [plan(skill(6)), plan(skill(7))],
            [
                state(7, spent=True),
                state(8, spent=True),
                state(7),
                state(8, spent=True, cost=9),
                state(7, spent=True),
                state(8, spent=True, cost=10),
            ],
            reads=[
                state(6, spent=True),
                state(6),
                state(7, spent=True),
                state(6),
                state(6, spent=True),
            ],
        )
        self.assertEqual(
            [c.args[0]["cmd"] for c in self.client.battle._request.call_args_list],
            ["lab_save", "lab_restore", "lab_restore", "lab_release"],
        )
        self.assertEqual(
            [c.args[1]["at"] for c in self.submit.call_args_list], [6, 7, 6]
        )
        self.assertEqual(
            [r["effect"] for r in self.events_of("lab_effect")], ["sp_reset"] * 3
        )
        self.assertEqual(
            [r["before"]["frame"] for r in self.events_of("lab_effect")], [6, 7, 6]
        )
        self.assertEqual(
            [r["state"]["frame"] for r in self.events_of("lab_effect")], [6, 7, 6]
        )
        results = self.events_of("lab_result")
        self.assertEqual([r["arm"] for r in results], [0, 1, 2])
        self.assertEqual(
            [r["state_sha256"] for r in results],
            [state_digest(state(8, spent=True, cost=n)) for n in (8, 9, 10)],
        )
        self.assertEqual(len(self.events_of("lab_release")), 1)

    def test_rewind_allows_held_actions_and_logs_each_state(self):
        enabled = state(6)
        enabled["characters"][0]["in_skill"] = True
        self.run_probe(
            [plan(skill(6), skill(6))],
            [state(7), state(8)] * 2,
            reads=[enabled, state(6), state(6), enabled, state(6)],
        )
        self.assertEqual(
            [c.kwargs["frames"] for c in self.client.step.call_args_list], [1, 1, 1, 1]
        )
        effects = self.events_of("lab_effect")
        self.assertEqual([r["arm"] for r in effects], [0, 0, 1, 1])
        self.assertEqual([r["effect"] for r in effects], ["skill_state"] * 4)
        self.assertEqual([r["state"] for r in effects], [enabled, state(6)] * 2)
        self.assertEqual([r.get("before") for r in effects], [state(6), None] * 2)
        self.assertEqual([r["receipt"]["applied_frame"] for r in effects], [6] * 4)

    def test_restore_checks_live_identity_even_when_portable_digest_matches(self):
        for group, field in (
            ("characters", "unique_id"),
            ("characters", "instance_uid"),
            ("hand", "card_uid"),
            ("enemies", "instance_uid"),
        ):
            restored = state(6)
            restored[group][0][field] += 1
            self.assertEqual(state_digest(restored), state_digest(state(6)))
            with (
                self.subTest(group=group, field=field),
                self.assertRaisesRegex(RuntimeError, "mismatch"),
            ):
                self.run_probe([plan()], [state(8)], reads=[restored])
            self.assertEqual(len(self.events_of("lab_arm")), 1)

    def test_restore_checks_observed_state_before_next_branch(self):
        with self.assertRaisesRegex(RuntimeError, "mismatch"):
            self.run_probe([plan()], [state(8)], reads=[state(6, cost=7)])
        self.assertEqual(len(self.events_of("lab_result")), 1)
        self.assertEqual(len(self.events_of("lab_restore")), 1)

    def test_changed_roster_prevents_restore(self):
        with self.assertRaisesRegex(RuntimeError, "saved generation"):
            self.run_probe([plan()], [state(8, enemies=[])])
        self.assertEqual(len(self.events_of("lab_result")), 1)
        self.assertFalse(self.events_of("lab_restore"))

    def test_transient_held_roster_change_prevents_unsafe_restore(self):
        changed = state(6)
        changed["characters"][0]["in_skill"] = True
        changed["characters"].append({"instance_uid": 98, "id": "summon"})
        with self.assertRaisesRegex(RuntimeError, "saved generation"):
            self.run_probe(
                [plan(skill(6), skill(6))],
                [state(7), state(8)],
                reads=[changed, state(6)],
            )
        self.assertEqual(len(self.events_of("lab_effect")), 2)
        self.assertEqual(
            [r.args[0]["cmd"] for r in self.client.battle._request.call_args_list],
            ["lab_save"],
        )

    def test_live_paused_boundary_required_before_save(self):
        for invalid in (
            state(7),
            state(6, paused=False),
            state(6, is_playing=False),
            state(6, stepping=True),
            state(6, pending_ops=1),
            state(6, state="Over"),
        ):
            with (
                self.subTest(state=invalid),
                self.assertRaisesRegex(RuntimeError, "boundary"),
            ):
                self.run_probe([plan()], [], original=invalid)
            self.client.battle._request.assert_not_called()

    def test_restore_rejects_different_session_or_inputs(self):
        for change in (
            dict(pid=124),
            dict(session=5),
            dict(stage_id="other"),
            dict(observed_seed=18),
        ):
            with (
                self.subTest(change=change),
                self.assertRaisesRegex(RuntimeError, "boundary"),
            ):
                self.run_probe([plan()], [state(8)], reads=[state(6, **change)])
            self.assertEqual(len(self.events_of("lab_arm")), 1)

    def test_skipped_or_unstable_steps_never_count_as_branch_results(self):
        for case, bad_step in (
            (plan(skill(7)), state(8)),
            (plan(skill(6)), state(7, spent=True, pending_ops=1)),
            (plan(skill(6)), state(7, spent=True, session=5)),
            (plan(), state(9)),
        ):
            with (
                self.subTest(case=case, bad_step=bad_step),
                self.assertRaisesRegex(RuntimeError, "boundary"),
            ):
                self.run_probe([case], [bad_step], reads=[state(6, spent=True)])
            self.assertFalse(self.events_of("lab_result"))

    def test_ambiguous_or_wrong_skill_fails_before_submit(self):
        unit = state(6)["characters"][0]
        for units in (
            [],
            [dict(unit, skill_id="s2")],
            [unit, dict(unit, instance_uid=34)],
        ):
            with self.subTest(units=units), self.assertRaisesRegex(ValueError, "skill"):
                self.run_probe(
                    [plan(skill(6))], [], original=state(6, characters=units)
                )
            self.submit.assert_not_called()

    def test_acceptance_alone_or_another_units_effect_does_not_count(self):
        for receipt, after in (
            ({"queued": True}, []),
            ({}, [state(6)]),
            ({"char_id": "other"}, []),
            ({"instance_uid": 34}, [state(6, spent=True)]),
        ):
            with (
                self.subTest(receipt=receipt),
                self.assertRaisesRegex(RuntimeError, "Unconfirmed"),
            ):
                self.run_probe([plan(skill(6))], [], reads=after, receipt=receipt)
            self.assertFalse(self.events_of("lab_result"))
            self.assertFalse(any(e["effect"] for e in self.events_of("lab_effect")))

    def test_wrong_command_or_player_receipt_fails_at_each_control_step(self):
        for invalid in ("lab_save", "lab_restore", "lab_release"):
            for change in (dict(cmd="unrelated"), dict(pid=456), dict(ok=False)):

                def respond(request):
                    result = dict(request, pid=123, ok=True)
                    if request["cmd"] == invalid:
                        result.update(change)
                    return result

                with (
                    self.subTest(invalid=invalid, change=change),
                    self.assertRaisesRegex(RuntimeError, "receipt"),
                ):
                    self.run_probe(
                        [plan()],
                        [state(8), state(8)],
                        reads=[state(6)],
                        command=respond,
                    )
                self.assertFalse(self.events_of(invalid))
