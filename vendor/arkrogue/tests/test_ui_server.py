"""Client-free tests for the local browser UI server and API controller."""

import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from arkrogue.app import ArkRogue, _preview_single_operator
from arkrogue.cli.app import _parser
from arkrogue.ui.server import TOKEN_PLACEHOLDER, create_ui_server


class _StubService:
    def __init__(self):
        self.state = Path("stub-state")
        self.closed = False
        self.calls = []
        self.validation_result = {
            "valid": True,
            "errors": [],
            "warnings": [],
            "hints": [],
            "summary": {"stage_id": "ro6_n_1_2"},
            "battle_input": {
                "schema": "arkrogue-battle-input-v1",
                "stage": "ro6_n_1_2",
            },
        }

    def close(self):
        self.closed = True

    def status(self):
        self.calls.append(("status",))
        return {
            "state": str(self.state),
            "material_version": "test-v1",
            "unity_ready": True,
            "registered_topics": [{"id": "rogue_6", "name": "沉沦者的黑流树海"}],
            "built_topics": ["rogue_6"],
            "sessions": [{"pid": 4321, "topic_id": "rogue_6", "state": 2}],
        }

    def list_topics(self):
        return [{"id": "rogue_6", "name": "沉沦者的黑流树海"}]

    def describe_topic(self, topic_id):
        self.calls.append(("describe_topic", topic_id))
        return {"id": topic_id, "name": "沉沦者的黑流树海", "fields": []}

    def query_catalog(
        self,
        kind,
        identifier=None,
        *,
        topic_id=None,
        query=None,
        limit=None,
        full=False,
    ):
        self.calls.append(
            ("query_catalog", kind, identifier, topic_id, query, limit, full)
        )
        if kind == "stage":
            if full:
                return {
                    "stage": {"stage_id": identifier},
                    "details": {
                        "geometry": {
                            "mapData": {
                                "map": [[0, 1], [2, 3]],
                                "tiles": [
                                    {"tileKey": "tile_start", "heightType": 0},
                                    {"tileKey": "tile_road", "heightType": 0},
                                    {"tileKey": "tile_wall", "heightType": 1},
                                    {"tileKey": "tile_end", "heightType": 0},
                                ],
                            }
                        }
                    },
                }
            return {
                "stage": {"stage_id": identifier},
                "hints": {
                    "has_hunting_variant": False,
                    "box_candidate_count": 1,
                    "special_enemy_event_count": 1,
                },
                "box_candidates": [
                    {
                        "type": "trap_323_shsbox",
                        "type_name": "宝箱",
                        "row": 1,
                        "col": 4,
                        "exclusive_group": None,
                    }
                ],
                "events": [
                    {
                        "id": "1:0:0",
                        "enemy_id": "enemy_1000",
                        "enemy_name": "特殊敌人",
                        "special": True,
                    }
                ],
            }
        return [{"id": "ro6_n_1_2", "stage_id": "ro6_n_1_2", "name": "猎犬病原"}]

    def validate(self, spec):
        self.calls.append(("validate", spec))
        return dict(self.validation_result)

    def preview_operator_attributes(self, operators, *, topic_id=None, defaults=None):
        self.calls.append(
            ("preview_operator_attributes", operators, topic_id, defaults)
        )
        return {
            "operators": [
                {
                    "id": op.get("id") if isinstance(op, dict) else op,
                    "attributes": {
                        "maxHp": 2543,
                        "atk": 861,
                        "def": 168,
                        "magicResistance": 20.0,
                        "cost": 14,
                        "blockCnt": 1,
                        "attackSpeed": 100.0,
                        "respawnTime": 70,
                    },
                }
                for op in operators
            ]
        }

    def start(self, spec=None, *, frozen=None, pid=None):
        self.calls.append(("start", frozen, pid))
        return {"result": "accepted", "session": 7}

    def session(self, action="status", *, pid=None, **data):
        self.calls.append(("session", action, pid, data))
        return {
            "pid": pid or 4321,
            "state": 2,
            "state_name": "EnvironmentReady",
            "session": 7,
        }


class UiServerTests(unittest.TestCase):
    def setUp(self):
        self.service = _StubService()
        self.launched = []

        def stub_launcher(state, arguments):
            self.launched.append((state, arguments))
            return {"event": "listening", "pid": 4321, "state": 2, "log": "serve.log"}

        self.token = "test-ui-token-12345"
        self.server = create_ui_server(
            service=self.service,
            launcher=stub_launcher,
            token=self.token,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.opener = build_opener(ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def _request(self, path, *, method="GET", body=None, token=None):
        headers = {}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["X-ArkRogue-Token"] = token
        req = Request(
            self.server.url.rstrip("/") + path,
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with self.opener.open(req, timeout=5) as resp:
                return resp.status, resp.headers, resp.read()
        except HTTPError as err:
            return err.code, err.headers, err.read()

    def test_rejects_non_loopback_host(self):
        with self.assertRaises(ValueError):
            create_ui_server(host="0.0.0.0", service=self.service)

    def test_index_injects_token_and_static_blocks_traversal(self):
        status, headers, raw = self._request("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        html = raw.decode("utf-8")
        self.assertIn(self.token, html)
        self.assertNotIn(TOKEN_PLACEHOLDER, html)

        status, headers, _ = self._request("/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("text/javascript", headers["Content-Type"])

        status, _, _ = self._request("/static/../server.py")
        self.assertEqual(status, 404)

    def test_post_requires_valid_csrf_token(self):
        status, _, _ = self._request("/api/validate", method="POST", body={"spec": {}})
        self.assertEqual(status, 403)

        status, _, _ = self._request(
            "/api/validate", method="POST", body={"spec": {}}, token="wrong"
        )
        self.assertEqual(status, 403)

    def test_status_topics_and_catalog_routes(self):
        status, _, raw = self._request("/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["material_version"], "test-v1")

        status, _, raw = self._request("/api/topics")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["topics"][0]["id"], "rogue_6")

        status, _, raw = self._request("/api/topics/rogue_6")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["id"], "rogue_6")

        status, _, raw = self._request("/api/catalog/stages?topic=rogue_6&limit=10")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["data"][0]["stage_id"], "ro6_n_1_2")

        status, _, raw = self._request("/api/catalog/stage/ro6_n_1_2?topic=rogue_6")
        self.assertEqual(status, 200)
        stage_data = json.loads(raw)["data"]
        self.assertEqual(stage_data["stage"]["stage_id"], "ro6_n_1_2")
        self.assertEqual(
            stage_data["map_preview"],
            {"rows": 2, "cols": 2, "grid": ["SR", "WE"]},
        )

    def test_validate_strips_battle_input_and_enforces_strict(self):
        self.service.validation_result["warnings"] = [{"message": "提示警告"}]
        status, _, raw = self._request(
            "/api/validate",
            method="POST",
            body={"spec": {"schema": "arkrogue-spec-v1"}, "strict": True},
            token=self.token,
        )
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertNotIn("battle_input", payload)
        self.assertTrue(payload["rejected"])

    def test_serve_and_session_lifecycle(self):
        status, _, raw = self._request(
            "/api/serve",
            method="POST",
            body={
                "topic_id": "rogue_6",
                "enable_control": True,
                "review_result": True,
            },
            token=self.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["pid"], 4321)
        self.assertEqual(
            self.launched[0][1],
            ["serve", "--topic", "rogue_6", "--enable-control", "--review-result"],
        )

        status, _, raw = self._request("/api/session/status?pid=4321")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["state_name"], "EnvironmentReady")

        status, _, _ = self._request(
            "/api/session/end", method="POST", body={"pid": 4321}, token=self.token
        )
        self.assertEqual(status, 200)

        status, _, _ = self._request(
            "/api/session/unknown", method="POST", body={}, token=self.token
        )
        self.assertEqual(status, 400)

    def test_start_rejects_invalid_and_submits_valid(self):
        self.service.validation_result["valid"] = False
        self.service.validation_result["errors"] = [{"message": "缺少关卡"}]
        status, _, raw = self._request(
            "/api/start",
            method="POST",
            body={"spec": {}, "pid": 4321},
            token=self.token,
        )
        self.assertEqual(status, 422)
        self.assertTrue(json.loads(raw)["rejected"])
        self.assertFalse(any(c[0] == "start" for c in self.service.calls))

        self.service.validation_result["valid"] = True
        self.service.validation_result["errors"] = []
        status, _, raw = self._request(
            "/api/start",
            method="POST",
            body={"spec": {"stage": "ro6_n_1_2"}, "pid": 4321},
            token=self.token,
        )
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertFalse(payload["rejected"])
        self.assertEqual(payload["accepted"]["session"], 7)

    def test_operator_attributes_route_validates_and_forwards(self):
        status, _, _ = self._request(
            "/api/operator-attributes",
            method="POST",
            body={"operators": []},
        )
        self.assertEqual(status, 403)

        status, _, _ = self._request(
            "/api/operator-attributes",
            method="POST",
            body={"operators": "bad"},
            token=self.token,
        )
        self.assertEqual(status, 400)

        status, _, _ = self._request(
            "/api/operator-attributes",
            method="POST",
            body={"operators": [], "defaults": "bad"},
            token=self.token,
        )
        self.assertEqual(status, 400)

        status, _, raw = self._request(
            "/api/operator-attributes",
            method="POST",
            body={
                "topic_id": "rogue_6",
                "defaults": {"elite": "max", "trust": 200},
                "operators": [{"id": "char_test"}],
            },
            token=self.token,
        )
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(payload["operators"][0]["id"], "char_test")
        self.assertEqual(payload["operators"][0]["attributes"]["atk"], 861)
        call = next(
            c for c in self.service.calls if c[0] == "preview_operator_attributes"
        )
        self.assertEqual(call[2], "rogue_6")
        self.assertEqual(call[3], {"elite": "max", "trust": 200})

    def test_preview_single_operator_merges_defaults_overrides_and_issues(self):
        class _Catalog:
            sha256 = "stub-sha"
            data = {
                "operators": {
                    "char_test": {
                        "id": "char_test",
                        "base_id": "char_test",
                        "name": "测试干员",
                        "description": "测试说明",
                        "max_levels": {"0": 50, "1": 80, "2": 90},
                        "max_potential": 6,
                        "skills": [],
                        "skill_limits": [],
                        "module_ids": ["mod_test"],
                        "talents": [],
                        "template_ids": ["char_test"],
                        "phases": [
                            {
                                "attributesKeyFrames": [
                                    {
                                        "level": 1,
                                        "data": {
                                            "maxHp": 800,
                                            "atk": 300,
                                            "def": 100,
                                            "magicResistance": 10.0,
                                            "cost": 12,
                                            "blockCnt": 1,
                                            "attackSpeed": 100.0,
                                            "respawnTime": 70,
                                        },
                                    },
                                    {
                                        "level": 50,
                                        "data": {
                                            "maxHp": 1200,
                                            "atk": 450,
                                            "def": 130,
                                            "magicResistance": 10.0,
                                            "cost": 12,
                                            "blockCnt": 1,
                                            "attackSpeed": 100.0,
                                            "respawnTime": 70,
                                        },
                                    },
                                ]
                            },
                            {
                                "attributesKeyFrames": [
                                    {
                                        "level": 1,
                                        "data": {
                                            "maxHp": 1200,
                                            "atk": 450,
                                            "def": 130,
                                            "magicResistance": 15.0,
                                            "cost": 14,
                                            "blockCnt": 1,
                                            "attackSpeed": 100.0,
                                            "respawnTime": 70,
                                        },
                                    },
                                    {
                                        "level": 80,
                                        "data": {
                                            "maxHp": 1800,
                                            "atk": 650,
                                            "def": 150,
                                            "magicResistance": 15.0,
                                            "cost": 14,
                                            "blockCnt": 1,
                                            "attackSpeed": 100.0,
                                            "respawnTime": 70,
                                        },
                                    },
                                ]
                            },
                            {
                                "attributesKeyFrames": [
                                    {
                                        "level": 1,
                                        "data": {
                                            "maxHp": 1800,
                                            "atk": 650,
                                            "def": 150,
                                            "magicResistance": 20.0,
                                            "cost": 14,
                                            "blockCnt": 1,
                                            "attackSpeed": 100.0,
                                            "respawnTime": 70,
                                        },
                                    },
                                    {
                                        "level": 90,
                                        "data": {
                                            "maxHp": 2400,
                                            "atk": 800,
                                            "def": 160,
                                            "magicResistance": 20.0,
                                            "cost": 14,
                                            "blockCnt": 1,
                                            "attackSpeed": 100.0,
                                            "respawnTime": 70,
                                        },
                                    },
                                ]
                            },
                        ],
                        "favorKeyFrames": [
                            {
                                "level": 0,
                                "data": {
                                    "maxHp": 0,
                                    "atk": 0,
                                    "def": 0,
                                    "magicResistance": 0.0,
                                    "cost": 0,
                                    "blockCnt": 0,
                                    "attackSpeed": 0.0,
                                    "respawnTime": 0,
                                },
                            },
                            {
                                "level": 50,
                                "data": {
                                    "maxHp": 200,
                                    "atk": 50,
                                    "def": 10,
                                    "magicResistance": 0.0,
                                    "cost": 0,
                                    "blockCnt": 0,
                                    "attackSpeed": 0.0,
                                    "respawnTime": 0,
                                },
                            },
                        ],
                        "potentialRanks": [
                            {"buff": {"attributes": {"attributeModifiers": []}}},
                            {
                                "buff": {
                                    "attributes": {
                                        "attributeModifiers": [
                                            {
                                                "attributeType": 1,
                                                "value": 25.0,
                                                "formulaItem": 0,
                                                "loadFromBlackboard": False,
                                                "fetchBaseValueFromSourceEntity": False,
                                            }
                                        ]
                                    }
                                }
                            },
                        ],
                    }
                },
                "templates": {},
                "skills": {},
                "modules": {
                    "mod_test": {
                        "id": "mod_test",
                        "name": "测试模组",
                        "selectable": True,
                        "unlock_phase": 2,
                        "unlock_level": 60,
                        "max_level": 1,
                        "raw": {"isSpecialEquip": False},
                        "battle_data": {
                            "phases": [
                                {
                                    "equipLevel": 1,
                                    "attributeBlackboard": [
                                        {"key": "atk", "value": 40},
                                        {"key": "max_hp", "value": 100},
                                    ],
                                    "parts": [],
                                }
                            ]
                        },
                    }
                },
                "favor": {
                    "by_percent": {
                        "0": {"battle_phase": 0},
                        "200": {"battle_phase": 50},
                    }
                },
            }

        catalog = _Catalog()
        defaults = {
            "elite": "max",
            "level": "max",
            "potential": 1,
            "trust": 200,
            "module": "max",
        }
        with patch("arkrogue.spec.descriptions._candidate_reason", return_value=None):
            res_default = _preview_single_operator(
                {"id": "char_test"}, defaults, catalog
            )
            self.assertEqual(res_default["attributes"]["maxHp"], 2700)
            self.assertEqual(res_default["attributes"]["atk"], 890)

            res_override = _preview_single_operator(
                {
                    "id": "char_test",
                    "elite": 1,
                    "level": 80,
                    "trust": 0,
                    "potential": 3,
                },
                defaults,
                catalog,
            )
            self.assertEqual(res_override["attributes"]["maxHp"], 1800)
            self.assertEqual(res_override["attributes"]["atk"], 675)
            self.assertNotIn("issue", res_override["attributes"])

            res_bad_lv = _preview_single_operator(
                {"id": "char_test", "level": 999}, defaults, catalog
            )
            self.assertIn("issue", res_bad_lv["attributes"])

            res_unknown = _preview_single_operator(
                {"id": "char_missing"}, defaults, catalog
            )
            self.assertIn("issue", res_unknown["attributes"])

        rogue = object.__new__(ArkRogue)
        self.assertEqual(rogue.preview_operator_attributes([]), {"operators": []})
        with self.assertRaises(ValueError):
            rogue.preview_operator_attributes("bad")

    def test_cli_ui_parser(self):
        args = _parser().parse_args(["ui", "--port", "18765", "--no-browser"])
        self.assertEqual(args.command, "ui")
        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.port, 18765)
        self.assertTrue(args.no_browser)

    def test_relic_estimated_effect_for_gold_and_scraps(self):
        from arkrogue.spec.topics.rogue_6.summary import relic_estimated_effect

        chalice = {
            "buffs": [
                {
                    "key": "gold_aspd",
                    "blackboard": [
                        {"key": "count", "value": 5},
                        {"key": "attack_speed", "value": 7},
                    ],
                }
            ]
        }
        rogue = {
            "gold": 23,
            "entry": {"gold": 99},
            "topic_entry": {"scrap_inventory": {"count": 4, "limit": 6, "value": 15}},
        }
        gold_est = relic_estimated_effect(chalice, {"state_driven": True}, rogue)
        self.assertIn("23 源石锭", gold_est)
        self.assertIn("+28", gold_est)

        red_relic = {
            "buffs": [{"key": "cnt", "blackboard": [{"key": "atk", "value": 0.05}]}]
        }
        count_est = relic_estimated_effect(red_relic, {"inventory": "count"}, rogue)
        self.assertIn("零件总数 4", count_est)
        self.assertIn("+20%", count_est)

        free_est = relic_estimated_effect(red_relic, {"inventory": "free"}, rogue)
        self.assertIn("空余格数 2", free_est)
        self.assertIn("+10%", free_est)

        value_est = relic_estimated_effect(chalice, {"inventory": "value"}, rogue)
        self.assertIn("零件估值 15", value_est)
        self.assertIn("+21", value_est)
        self.assertIn(
            "0 源石锭",
            relic_estimated_effect(
                chalice, {"state_driven": True}, {**rogue, "gold": 0}
            ),
        )

        legacy = {"entry": {"gold": 23}, "topic_entry": {"scraps": {"count": 4}}}
        self.assertIn(
            "23 源石锭", relic_estimated_effect(chalice, {"state_driven": True}, legacy)
        )
        self.assertIn(
            "零件总数 4",
            relic_estimated_effect(red_relic, {"inventory": "count"}, legacy),
        )


if __name__ == "__main__":
    unittest.main()
