"""Offline tests for the private screening worker and its native boundaries."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from arkrogue.core.battle_wire import encode_battle_input
from arkrogue.experiments.screen import verify
from arkrogue.experiments.screen_case import attempt, drive, start_screen
from arkrogue.player.dev_control import BattleDevClient, DevCommandError
from arkrogue.player.protocol import DEV_CHANNEL_SCHEMA
from arkrogue.player.experiment_seed import bind_seed


def frozen(seed=18, **options):
    config = dict(
        roguelike={"seed": seed, "topic_id": "rogue_6"},
        stage={"id": "s"},
        operators=[{"id": "u"}],
        **options,
    )
    canonical = json.dumps(
        config, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return dict(config, config_sha256=hashlib.sha256(canonical.encode()).hexdigest())


def normal_bytes(value):
    return encode_battle_input(json.loads(json.dumps(value, sort_keys=True)))


class ScreeningTests(unittest.TestCase):
    def test_pose_requires_fast_opening_and_verified_material(self):
        import os
        from types import SimpleNamespace

        from arkrogue.experiments.screen import _POSE_MATERIAL, configure_screen_pose

        fields = (
            "material_version",
            "binary_sha256",
            "metadata_sha256",
            "manifest_sha256",
            "catalog_sha256",
        )
        selected = dict(zip(fields, _POSE_MATERIAL, strict=True))
        version = SimpleNamespace(**selected)
        key = "ARKROGUE_SCREEN_POSE"
        with patch.dict(os.environ, {key: "bound"}):
            self.assertFalse(configure_screen_pose(version, fast=False))
            self.assertNotIn(key, os.environ)
            for field in fields:
                with self.subTest(field=field):
                    self.assertTrue(configure_screen_pose(version, fast=True))
                    self.assertEqual(os.environ[key], "bound")
                    other = SimpleNamespace(**{**selected, field: "different"})
                    self.assertFalse(configure_screen_pose(other, fast=True))
                    self.assertNotIn(key, os.environ)

    def test_bind_output_requires_a_new_worker_in_the_original_workspace(self):
        from types import SimpleNamespace

        from arkrogue.experiments.screen_pool import bind_output

        root = self.root / "project"
        active = root / "old"
        args = SimpleNamespace(pool_root=root, out=active)
        identity = dict(pid=79, batch=64, muted=True)
        target = root / "job" / "workers" / ("a" * 32)
        target.mkdir(parents=True)
        with self.assertRaises(ValueError):
            bind_output(args, str(target), identity)
        for job in (root / "job", self.root / "outside"):
            job.mkdir(exist_ok=True)
            (job / "screen.sqlite3").touch()
        for invalid in (
            self.root / "outside" / "workers" / ("b" * 32),
            root / "job" / "workers" / "bad-name",
            root / "job" / "siblings" / ("c" * 32),
        ):
            invalid.mkdir(parents=True)
            with self.assertRaises(ValueError):
                bind_output(args, str(invalid), identity)
            self.assertFalse((invalid / "execution.json").exists())
        with self.assertRaises(ValueError):
            bind_output(args, target.relative_to(root), identity)
        args.pool_root = None
        with self.assertRaises(ValueError):
            bind_output(args, target, identity)
        self.assertEqual(args.out, active)
        args.pool_root = root
        bind_output(args, str(target), identity)
        self.assertEqual(args.out, target)
        with self.assertRaises(ValueError):
            bind_output(args, str(target), dict(identity, pid=80))
        self.assertEqual(json.loads((target / "execution.json").read_bytes()), identity)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.state = dict(
            pid=79,
            session=3,
            stage_id="s",
            observed_seed=7,
            frame=5,
            state="Running",
            step_batch=64,
            pending_ops=0,
            diagnostics_enabled=False,
            is_playing=True,
            paused=True,
            stepping=False,
            characters=[],
        )
        self.task = dict(
            plan=dict(stage="s", seed=7, checkpoints=[], actions=[]),
            stop_when=[dict(on="enemy_exit")],
            decide_at=[],
            horizon=1200,
        )
        self.client = Mock()
        self.log = Mock()
        self.controller = Mock()

    def run_case(self, **overrides):
        return drive(
            self.client,
            self.state,
            dict(self.task, **overrides),
            64,
            self.log,
            self.controller,
        )

    def test_native_guard_or_settlement(self):
        after = dict(self.state, frame=111, screen_hit="enemy_exit")
        self.client.step.return_value = dict(
            start_frame=5, target_frame=1200, state=after
        )
        self.assertEqual(self.run_case(), (after, dict(kind="enemy_exit", at=111)))
        self.assertTrue(self.client.step.call_args.kwargs["until_exit"])
        self.controller.assert_not_called()
        terminal = dict(after, is_playing=False, paused=False)
        self.client.step.return_value = dict(
            start_frame=5, target_frame=1200, state=terminal
        )
        self.assertEqual(self.run_case(), (terminal, None))

    def test_distinct_missed_opening_and_horizon(self):
        self.task["plan"]["checkpoints"] = [0]
        self.assertEqual(
            self.run_case(), (self.state, dict(kind="missed_opening", requested=0))
        )
        self.client.step.assert_not_called()
        self.task["plan"]["checkpoints"] = []
        self.assertEqual(
            self.run_case(horizon=5), (self.state, dict(kind="horizon", at=5))
        )

    def test_unrelated_or_unexplained_state_aborts(self):
        for attrs in (
            dict(frame=23),
            dict(observed_seed=123),
            dict(pending_ops=1),
            dict(session=5),
            dict(step_batch=1),
            dict(stepping=True),
        ):
            state = dict(self.state, frame=1200)
            state.update(attrs)
            self.client.step.return_value = dict(
                start_frame=5, target_frame=1200, state=state
            )
            with self.assertRaises(RuntimeError):
                self.run_case()

    def test_dynamic_withdrawal_has_a_witness_even_with_simultaneous_guard(self):
        self.state["characters"] = [dict(id="u", instance_uid=8)]
        action = dict(kind="retreat", at=5, target="u", instance_uid=8)
        self.controller.return_value = {"action": action}
        self.client.withdraw.return_value = dict(
            pid=79,
            char_id="u",
            instance_uid=8,
            cmd="withdraw",
            queued=False,
            immediate=True,
            pending_ops=0,
            applied_frame=5,
        )
        removed = dict(self.state, characters=[])
        self.client.state.return_value = removed
        after = dict(self.state, frame=6, characters=[], screen_hit="unit_left")
        self.client.step.return_value = dict(start_frame=5, target_frame=6, state=after)
        task = dict(
            self.task, stop_when=[dict(on="unit_left", target="u")], decide_at=[5]
        )
        _, stop = drive(
            self.client, self.state, task, 64, self.log, self.controller, selective=True
        )
        self.assertEqual(stop, dict(kind="unit_left", at=6, target="u"))
        self.log.assert_any_call(
            "effect", action=action, at=5, frame=5, effect="removed", state=removed
        )
        self.log.assert_any_call("sample", target=6, state=after)
        self.client.withdraw.assert_called_once_with(8, immediate_frame=5)
        self.assertEqual(self.client.step.call_args.kwargs["frames"], 1)
        self.assertEqual(self.client.step.call_args.kwargs["until_left"], "u")

    def test_only_confirmed_rejections_are_isolated(self):
        action = dict(kind="skill", target="u", at=5)
        for reply in (
            None,
            dict(pid=80, cmd="skill", ok=False),
            dict(pid=79, cmd="deploy", ok=False),
            dict(pid=79, cmd="skill", ok=True),
        ):
            self.client.skill.side_effect = DevCommandError(
                "unit_not_found", "missing", response=reply
            )
            with self.assertRaises(DevCommandError):
                attempt(self.client, action, self.state)
        reply = dict(pid=79, cmd="skill", ok=False)
        self.client.skill.side_effect = DevCommandError(
            "unit_not_found", "missing", response=reply
        )
        self.assertEqual(
            attempt(self.client, action, self.state)[1]["code"], "unit_not_found"
        )
        self.client.skill.side_effect = DevCommandError(
            "pipe_timeout", "uncertain", response=reply
        )
        with self.assertRaises(DevCommandError):
            attempt(self.client, action, self.state)
        self.client.skill.side_effect = None
        self.client.skill.return_value = dict(pid=79, queued=False)
        with self.assertRaises(RuntimeError):
            attempt(self.client, action, self.state)

    def test_frame_only_optional_guard_request(self):
        client = BattleDevClient(100)
        client._request = Mock(return_value={"ok": True})
        client.step(frames=88, wait=False, until_exit=True, until_left="unit")
        client._request.assert_called_once_with(
            dict(cmd="step", frames=88, until_exit=1, until_left="unit")
        )
        for options in (
            dict(seconds=3, until_exit=True),
            dict(frames=3, until_exit=1),
            dict(frames=0),
        ):
            with self.assertRaises(ValueError):
                client.step(wait=False, **options)

    def test_dev_wire_branches_are_disjoint(self):
        from arkrogue.core.contracts import validator
        from arkrogue.player.dev_control import DEV_CONTRACT

        check = validator(DEV_CONTRACT)
        variants = check.schema["$defs"]
        self.assertIn("ok", variants["response"]["required"])
        for request in variants["request"]["oneOf"]:
            self.assertIs(request["additionalProperties"], False)
            self.assertNotIn("ok", request["properties"])
        valid = dict(cmd="step", frames=1, await_ms=180000)
        self.assertTrue(check.is_valid(valid))
        for bad in (
            dict(valid, ok=True),
            dict(valid, await_ms=0),
            dict(valid, await_ms=180001),
            dict(cmd="step", seconds=1, await_ms=1000),
            dict(cmd="state", ok=True, pid=100),
        ):
            self.assertFalse(check.is_valid(bad))

    def test_synchronous_step_is_one_request_even_on_bad_receipt(self):
        header = dict(schema=DEV_CHANNEL_SCHEMA, pid=100, ok=True)
        state = dict(
            header, cmd="state", stepping=False, frame=50, screen_hit="enemy_exit"
        )
        reply = dict(header, cmd="step", start_frame=3, target_frame=91, state=state)
        transport = Mock(return_value=reply)
        client = BattleDevClient(100, transport=transport)
        self.assertEqual(
            client.step(frames=88, until_exit=True, reply_state=True), reply
        )
        self.assertEqual(
            json.loads(transport.call_args.args[1]),
            dict(cmd="step", frames=88, await_ms=30000, until_exit=1),
        )
        for invalid in (
            None,
            dict(state, pid=50),
            dict(state, stepping=True),
            dict(state, cmd="skill"),
        ):
            transport.reset_mock()
            transport.return_value = dict(reply, state=invalid)
            with self.assertRaises(ValueError):
                client.step(frames=88, reply_state=True)
            transport.assert_called_once()
        transport.reset_mock()
        with self.assertRaises(ValueError):
            client.step(frames=2, reply_state=1)
        for options in (
            dict(seconds=2),
            dict(frames=3, wait=False),
            dict(frames=1, timeout=181),
        ):
            with self.assertRaises(ValueError):
                client.step(reply_state=True, **options)
        transport.assert_not_called()

    def test_only_empty_decision_probes_can_be_elided(self):
        def step(*, frames, **kwargs):
            nonlocal frame
            self.assertTrue(kwargs["reply_state"])
            frame += frames
            return dict(
                start_frame=frame - frames,
                target_frame=frame,
                state=dict(self.state, frame=frame),
            )

        self.client.step.side_effect = step
        self.controller.return_value = {}
        task = dict(
            self.task,
            horizon=14,
            decide_at=[5, 7, 9, 10, 13],
            stop_when=[dict(on="frame", at=8)],
        )
        task["plan"]["checkpoints"] = [6]
        for selective in (True, False):
            frame = 5
            self.log.reset_mock()
            _, stop = drive(
                self.client,
                self.state,
                task,
                64,
                self.log,
                self.controller,
                selective=selective,
                reply_state=True,
            )
            self.assertEqual(stop, dict(kind="horizon", at=14))
            targets = [
                c.kwargs["target"]
                for c in self.log.call_args_list
                if c.args[0] == "sample"
            ]
            self.assertEqual(
                targets, [5, 6, 7, 8, 9, 10] + ([] if selective else [11]) + [13, 14]
            )

    @patch.dict("os.environ", ARKROGUE_QUIET="1", ARKROGUE_HEADLESS="1")
    def test_quiet_capability_is_per_process(self):
        startup = self.root / "arkrogue-startup.log"
        verified = "quiet_session_verified outputs=2\nquiet_active_verified pid=10\n"
        startup.write_text(verified)
        self.assertFalse(verify(self.root, 10))
        startup.write_text(verified + "experiment_screen_step_v1\n")
        self.assertTrue(verify(self.root, 10))
        with self.assertRaises(RuntimeError):
            verify(self.root, 11)
        startup.write_text(verified + "quiet_session_verification_failed\n")
        with self.assertRaises(RuntimeError):
            verify(self.root, 10)

    def prepared(self):
        old = frozen()
        base = self.root / "connected.json"
        base.write_bytes(normal_bytes(old))
        return dict(
            snapshot=str(base),
            snapshot_sha256=hashlib.sha256(base.read_bytes()).hexdigest(),
            config_sha256=old["config_sha256"],
            schema="arkrogue-prepared-battle-v1",
            status="ready",
            ready=True,
            store_id="store",
            material_version="materials",
            catalog_sha256="catalog",
            source_manifest_sha256="source",
            selected_paths=["file"],
        )

    def test_same_input_bytes_as_full_preparation_for_seed_change(self):
        prep = self.prepared()
        original = deepcopy(prep)
        for seed in (0, 79, 2147483646):
            path, data = bind_seed(self.root, prep, encode_battle_input(frozen(seed)))
            self.assertEqual(json.loads(path.read_bytes()), data)
            self.assertEqual(
                Path(data["snapshot"]).read_bytes(), normal_bytes(frozen(seed))
            )
            self.assertEqual(
                data["snapshot_sha256"],
                hashlib.sha256(normal_bytes(frozen(seed))).hexdigest(),
            )
            self.assertEqual(data["selected_paths"], prep["selected_paths"])
        self.assertEqual(prep, original)
        self.assertEqual(Path(prep["snapshot"]).read_bytes(), normal_bytes(frozen()))

    def test_seed_change_cannot_override_configuration_or_preparation(self):
        prep = self.prepared()
        for changed in (
            frozen(-1),
            frozen(True),
            frozen(2147483647),
            frozen(2, extra=1),
            dict(frozen(2), config_sha256="changed"),
            dict(frozen(), operators=[]),
        ):
            with self.assertRaises(ValueError):
                bind_seed(self.root, prep, encode_battle_input(changed))
        for altered in (
            dict(prep, ready=False),
            dict(prep, snapshot="relative"),
            dict(prep, config_sha256="wrong"),
            dict(prep, snapshot_sha256="wrong"),
        ):
            with self.assertRaises(ValueError):
                bind_seed(self.root, altered, encode_battle_input(frozen(14)))
        self.assertFalse((self.root / "screen-input.json").exists())

    def test_only_one_connected_configuration_can_be_reused(self):
        app, host = Mock(), Mock()
        app._frozen.side_effect = lambda request: request["value"]
        app._start.return_value = dict(session=1)
        host.find_ready.return_value = dict(prepared="ready")
        host.start.return_value = dict(session=2)
        caches = {"bindings": {}}

        def start(snapshot):
            return start_screen(app, host, None, None, snapshot, caches)

        self.assertEqual(start(frozen()), (1, False))
        self.assertEqual(start(frozen(21)), (2, True))
        host.start.assert_called_once_with(
            "ready", screen_input=encode_battle_input(frozen(21))
        )
        self.assertEqual(start(frozen(21, extra="different")), (1, False))
        self.assertEqual(start(frozen()), (1, False))
        host.find_ready.return_value = None
        self.assertEqual(start(frozen(22)), (1, False))

    def test_seed_template_never_mutates_previous_frozen_inputs(self):
        from arkrogue.experiments.screen import seed_cache

        compiler = Mock(side_effect=lambda case: frozen(case["seed"]))
        load = seed_cache(compiler)
        base = dict(
            stage="s", seed=7, operators=[dict(id="x"), dict(id="y")], runes=["a", "b"]
        )
        first = load(json.dumps(base))
        first["roguelike"]["seed"] = 90
        first["operators"].clear()
        later = load(json.dumps(dict(base, seed=123)))
        self.assertEqual(later, frozen(123))
        later["stage"]["id"] = "changed"
        self.assertEqual(load(json.dumps(base)), frozen(7))
        self.assertEqual(compiler.call_count, 1)
        for changes in (
            dict(stage="t"),
            dict(operators=base["operators"][::-1]),
            dict(runes=["b", "a"]),
        ):
            load(json.dumps(dict(base, **changes)))
        self.assertEqual(compiler.call_count, 4)
        for seed in (True, -1, 2147483647):
            with self.assertRaises(ValueError):
                load(json.dumps(dict(base, seed=seed)))
        for i in range(16):
            load(json.dumps(dict(base, stage=f"map-{i}")))
        count = compiler.call_count
        load(json.dumps(base))
        self.assertEqual(compiler.call_count, count + 1)

    @patch.dict("os.environ", ARKROGUE_SCREEN_FAST="1")
    def test_repeat_keeps_exact_input_and_checks_current_session(self):
        app, host = Mock(), Mock()
        app._frozen.side_effect = lambda request: request["value"]
        app._start.return_value = dict(session=1)
        host.find_ready.return_value = dict(prepared="ready")
        host.start.return_value = dict(session=2)
        cache = {"bindings": {}}

        def run():
            return start_screen(app, host, None, None, frozen(), cache)

        self.assertEqual(run(), (1, False))
        self.assertEqual(run(), (2, False))
        key = hashlib.sha256(encode_battle_input(frozen())).hexdigest()
        host.find_ready.assert_called_once_with(key)
        host.start.assert_called_once_with("ready", screen_input=None)
        host.find_ready.return_value = None
        self.assertEqual(run(), (1, False))
        cache["preloaded"] = {key: "pending"}
        self.assertEqual(run(), (1, False))
        self.assertEqual(host.find_ready.call_count, 2)
        self.assertEqual(app._start.call_count, 3)

    @patch.dict("os.environ", ARKROGUE_SCREEN_FAST="0")
    def test_normal_opening_keeps_the_original_start(self):
        app, host = Mock(), Mock()
        app._frozen.side_effect = lambda request: request["value"]
        app._start.return_value = dict(session=1)
        cache = {"bindings": {}}
        for _ in range(2):
            start_screen(app, host, None, None, frozen(), cache)
        host.find_ready.assert_not_called()
        self.assertEqual(app._start.call_count, 2)

    def test_interleaved_maps_recheck_the_hosts_original_receipt(self):
        app, host = Mock(), Mock()
        app._frozen.side_effect = lambda request: request["value"]
        app._start.return_value = dict(session=1)
        host.find_ready.return_value = dict(prepared="ready")
        host.start.return_value = dict(session=2)
        caches = {"bindings": {}}
        for new in (frozen(), frozen(12, extra="other map")):
            self.assertEqual(
                start_screen(app, host, None, None, new, caches), (1, False)
            )
        key = hashlib.sha256(encode_battle_input(frozen())).hexdigest()
        self.assertEqual(
            start_screen(app, host, None, None, frozen(9), caches), (2, True)
        )
        host.find_ready.assert_called_once_with(key)
        self.assertEqual(len(caches["bindings"]), 2)
