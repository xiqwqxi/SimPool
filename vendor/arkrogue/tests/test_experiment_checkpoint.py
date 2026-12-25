"""Offline checks for process-isolated Player experiments."""

import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from arkrogue.assets.deploy.connection import _experiment_boot
from arkrogue.experiments.checkpoint import checkpoint, verify_checkpoint
from arkrogue.player.dev_control import BattleDevClient


class ExperimentTests(unittest.TestCase):
    def test_private_boot_material_does_not_change_source(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / "boot.config"
            data = b"one=1\nsingle-instance=\r\ntwo=2\n"
            source.write_bytes(data)
            original = dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
            row = original.copy()
            effective = _experiment_boot(source, row, root, False)
            self.assertEqual(effective.read_bytes(), b"one=1\ntwo=2\n")
            self.assertEqual(source.read_bytes(), data)
            self.assertEqual(
                row["sha256"], hashlib.sha256(effective.read_bytes()).hexdigest()
            )
            other = original.copy()
            self.assertEqual(_experiment_boot(source, other, root, True), effective)
            self.assertEqual(other, row)
            with self.assertRaises(ValueError):
                _experiment_boot(source, row, root, False)

    def test_pre_request_checkpoint(self):
        case = dict(
            stage="s",
            runes=["x"],
            seed=11,
            operators=[],
            actions=[dict(at=4), dict(at=5)],
        )
        state = dict(
            stage_id="s",
            frame=5,
            observed_seed=11,
            cost=3,
            max_cost=99,
            cost_timer_progress=0,
            life_point=2,
            temp_life_point=0,
            remaining_character_cnt=1,
            remaining_enemies=2,
            character_limit=4,
            pending_ops=0,
            characters=[],
            hand=[],
            enemies=[dict(instance_uid=23, id="e", hp=4)],
            is_playing=True,
            paused=True,
            state="Running",
        )

        def make():
            return checkpoint(case, {"a": 2}, {"material": "version"}, state)

        previous = make()
        self.assertEqual(previous["action_timing"], "held")
        legacy = previous.copy()
        del legacy["action_timing"]
        with self.assertRaisesRegex(RuntimeError, "mismatch"):
            verify_checkpoint(legacy, make())
        self.assertEqual(previous["prefix"]["actions"], [dict(at=4)])
        state["enemies"][0]["instance_uid"] += 1
        verify_checkpoint(previous, make())
        state["enemies"][0]["hp"] -= 1
        with self.assertRaisesRegex(RuntimeError, "mismatch"):
            verify_checkpoint(previous, make())
        state["pending_ops"] = 1
        with self.assertRaises(ValueError):
            make()

    def test_busy_pipe_only_retries_state(self):
        client = BattleDevClient(10)
        error = OSError()
        error.winerror = 231
        client._request = Mock(side_effect=[error, {"frame": 3}])
        self.assertEqual(client.state(), {"frame": 3})
        client._request = Mock(side_effect=error)
        with self.assertRaises(OSError):
            client.step(frames=3)
        client._request.assert_called_once()
