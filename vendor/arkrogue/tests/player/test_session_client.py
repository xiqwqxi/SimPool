"""Check public session routing without launching a native process."""

import unittest
from unittest.mock import Mock, patch

from arkrogue.player.session_client import BattleSessionClient


class BattleSessionClientTests(unittest.TestCase):
    def setUp(self):
        with (
            patch("arkrogue.player.session_client.PlayerClient"),
            patch("arkrogue.player.session_client.ObserverClient"),
            patch("arkrogue.player.session_client.BattleDevClient"),
        ):
            self.client = BattleSessionClient(4321)

    def test_mutation_uses_the_current_session_and_sequence_without_replay(self):
        self.client.control.get_status.return_value = {
            "session": 7,
            "next_sequence": 15,
        }
        self.client.control.send.side_effect = OSError("response lost")
        with self.assertRaisesRegex(OSError, "response lost"):
            self.client.end()
        self.client.control.send.assert_called_once_with("end", 7, 15, None)

    def test_observations_default_to_v2(self):
        self.client.observer.snapshot = Mock(return_value={"schema": "test-v2"})
        self.assertEqual(self.client.snapshot()["schema"], "test-v2")
        self.client.observer.snapshot.assert_called_once_with()
        self.client.units("enemy", offset=4)
        self.client.observer.units.assert_called_once_with("enemy", offset=4)
