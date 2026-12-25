import unittest

from arkrogue.player.observe import ObserverClient


class ObservationClientTests(unittest.TestCase):
    def test_units_uses_versioned_read_only_request(self):
        requests = []
        response = {
            "schema": "arkrogue-observation-v1",
            "api": {"major": 1, "minor": 0},
            "pid": 1234,
            "stream_id": "1234-5678",
            "kind": "units",
            "session": 4,
            "frame": 100,
            "collection": "character",
            "offset": 0,
            "total": 1,
            "next_offset": None,
            "units": [
                {
                    "instance_uid": 1,
                    "id": "char_001",
                    "collection": "character",
                    "hp": 100,
                    "max_hp": 100,
                    "attributes": {"attack": 200},
                    "baseline_attributes": {"attack": 180},
                    "effects_available": False,
                    "effects": [],
                }
            ],
        }

        def transport(pipe, request):
            requests.append((pipe, request))
            return response

        client = ObserverClient(1234, transport=transport)
        result = client.units("character")
        self.assertEqual(result["units"][0]["attributes"]["attack"], 200)
        self.assertEqual(requests[0][1], "units character 0\n")

    def test_waves_returns_group_schedule(self):
        response = {
            "schema": "arkrogue-observation-v1",
            "api": {"major": 1, "minor": 0},
            "pid": 1234,
            "stream_id": "1234-5678",
            "kind": "waves",
            "session": 4,
            "frame": 100,
            "elapsed_seconds": 12.5,
            "active_wave": 0,
            "wave_count": 2,
            "waves": [
                {
                    "index": 0,
                    "groups": [
                        {
                            "group": 0,
                            "offset_seconds": 3.0,
                            "enemy_id": "enemy_001",
                            "enemy_name": "测试敌人",
                            "count": 2,
                            "spawned": 1,
                            "random": False,
                        }
                    ],
                }
            ],
        }
        client = ObserverClient(1234, transport=lambda _pipe, _request: response)
        result = client.waves()
        self.assertEqual(result["waves"][0]["groups"][0]["spawned"], 1)

    def test_events_uses_cursor_request(self):
        requests = []
        response = {
            "schema": "arkrogue-observation-v1",
            "api": {"major": 1, "minor": 0},
            "pid": 1234,
            "stream_id": "1234-5678",
            "kind": "events",
            "oldest_sequence": 1,
            "latest_sequence": 2,
            "gap": False,
            "events": [
                {
                    "sequence": 2,
                    "session": 1,
                    "frame": 60,
                    "event": "wave_started",
                    "wave": 0,
                }
            ],
            "next_cursor": 2,
        }
        client = ObserverClient(
            1234, transport=lambda _pipe, request: requests.append(request) or response
        )
        self.assertEqual(client.events(1)["next_cursor"], 2)
        self.assertEqual(requests[0], "events 1\n")

    def test_rejects_pid_mismatch(self):
        response = {
            "schema": "arkrogue-observation-v1",
            "api": {"major": 1, "minor": 0},
            "pid": 9999,
            "stream_id": "9999-5678",
            "kind": "waves",
            "session": 4,
            "frame": 100,
            "elapsed_seconds": 12.5,
            "active_wave": None,
            "wave_count": 0,
            "waves": [],
        }
        client = ObserverClient(1234, transport=lambda _pipe, _request: response)
        with self.assertRaisesRegex(RuntimeError, "pid_mismatch"):
            client.waves()


if __name__ == "__main__":
    unittest.main()
