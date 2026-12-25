"""Offline audio evidence and bounded status polling for screening Players."""

import os
from pathlib import Path
import unittest
from unittest.mock import Mock, call, patch

from arkrogue.core.errors import DomainError
from arkrogue.experiments import replay
from arkrogue.experiments.quiet import live_quiet, quiet_mode


def no_outputs(*ticks):
    return "\n".join(
        [
            "quiet_session_verified outputs=0",
            "quiet_no_outputs_verified pid=17",
            *(f"quiet_no_outputs_check pid=17 tick={tick}" for tick in ticks),
        ]
    )


class QuietEvidenceTests(unittest.TestCase):
    def test_outputs_require_a_muted_active_session_for_this_pid(self):
        session = "quiet_session_verified outputs=2\n"
        active = "quiet_active_verified pid=17\n"
        self.assertEqual(quiet_mode(session + active, 17), "active")
        self.assertEqual(quiet_mode(active, 17, legacy=True), "active")
        self.assertIsNone(quiet_mode(session + active, 18))
        for text in (
            session,
            active,
            "quiet_session_verified outputs=0\n" + active,
            session + active + "quiet_session_verification_failed",
            session + active + no_outputs(1000, 1500),
        ):
            with self.subTest(text=text):
                self.assertIsNone(quiet_mode(text, 17))

    def test_no_outputs_requires_continuous_fresh_checks(self):
        text = no_outputs(1000, 1500, 4500)
        self.assertEqual(quiet_mode(text, 17, now=7500), "no_outputs")
        self.assertIsNone(quiet_mode(text, 17, now=7501))
        self.assertIsNone(quiet_mode(text, 17, now=4499))
        self.assertIsNone(quiet_mode(text, 18))
        for invalid in (
            no_outputs(),
            no_outputs(1000),
            no_outputs(1000, 1499),
            no_outputs(1000, 4001, 4501),
            no_outputs(1000, 1500, 1000),
            no_outputs(2**64 - 500, 2**64),
            text.replace("pid=17 tick=1500", "pid=18 tick=1500"),
            text.replace("outputs=0", "outputs=1"),
            text + "\nquiet_session_verification_failed",
        ):
            with self.subTest(text=invalid):
                self.assertIsNone(quiet_mode(invalid, 17))

    @patch.dict(os.environ, ARKROGUE_HEADLESS="1", ARKROGUE_QUIET="1")
    def test_live_checks_use_system_uptime_and_require_both_flags(self):
        text = no_outputs(1000, 1500)
        with patch("ctypes.WinDLL", create=True) as library:
            ticks = library.return_value.GetTickCount64
            ticks.return_value = 1500
            self.assertEqual(live_quiet(text, 17), "no_outputs")
            ticks.return_value = 4501
            self.assertIsNone(live_quiet(text, 17))
            ticks.return_value = 1500
            for key in ("ARKROGUE_HEADLESS", "ARKROGUE_QUIET"):
                with self.subTest(key=key), patch.dict(os.environ, {key: "0"}):
                    self.assertIsNone(live_quiet(text, 17))


def communication_error(
    winerror=231, phase="status", code="player.communication_failed"
):
    failure = DomainError("pipe busy", code=code, phase=phase)
    failure.__cause__ = OSError()
    failure.__cause__.winerror = winerror
    return failure


class WaitReadyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ARKROGUE_SCREEN_FAST="1"))
        self.clock = self.enterContext(patch.object(replay, "time"))
        self.clock.monotonic.return_value = 0
        self.host, self.client = Mock(), Mock()

    def test_busy_opening_rechecks_status_and_pauses_once(self):
        self.host.refresh.side_effect = [
            communication_error(),
            {"state_name": "Running"},
        ]
        paused = {"is_playing": False, "frame": 0}
        self.client.state.side_effect = [{"is_playing": True}, paused]
        self.assertEqual(
            replay.wait_ready(self.host, self.client, 3, opening=True), paused
        )
        self.assertEqual(
            self.host.refresh.call_args_list, [call(confirm_failure=False)] * 2
        )
        self.client.pause.assert_called_once_with()

    def test_busy_cleanup_waits_for_the_requested_session(self):
        ready = dict(
            state_name="EnvironmentReady", last_record_session=3, last_record="r.json"
        )
        self.host.refresh.side_effect = [
            dict(ready, last_record_session=2, last_record="old.json"),
            communication_error(),
            ready,
        ]
        record = replay.wait_ready(self.host, self.client, 3, opening=False)
        self.assertEqual(record, Path("r.json"))
        self.assertEqual(self.client.mock_calls, [])

    def test_only_fast_status_pipe_busy_is_retried(self):
        for fast, error in (
            ("0", communication_error()),
            ("1", communication_error(winerror=109)),
            ("1", communication_error(phase="pause")),
            ("1", communication_error(code="player.other")),
        ):
            with (
                self.subTest(fast=fast, error=error),
                patch.dict(os.environ, ARKROGUE_SCREEN_FAST=fast),
            ):
                self.host.refresh.side_effect = [error]
                with self.assertRaises(DomainError) as raised:
                    replay.wait_ready(self.host, self.client, 3, opening=True)
                self.assertIs(raised.exception, error)
        self.clock.sleep.assert_not_called()

    def test_busy_pause_command_is_never_replayed(self):
        self.host.refresh.return_value = {"state_name": "Running"}
        self.client.state.return_value = {"is_playing": True}
        self.client.pause.side_effect = [communication_error()]
        with self.assertRaises(DomainError):
            replay.wait_ready(self.host, self.client, 3, opening=True)
        self.client.pause.assert_called_once_with()
        self.clock.sleep.assert_not_called()

    def test_busy_status_cannot_renew_its_own_grace_period(self):
        def expire_grace(_):
            self.clock.monotonic.return_value = 12

        self.host.refresh.side_effect = [communication_error(), communication_error()]
        self.clock.sleep.side_effect = expire_grace
        with self.assertRaises(DomainError):
            replay.wait_ready(self.host, self.client, 3, opening=False)
        self.assertEqual(self.host.refresh.call_count, 2)
