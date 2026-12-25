"""Client-free checks using a small synthetic battle catalog."""

import copy
import unittest

from arkrogue.spec.compiler import compile_spec, inspect_spec
from arkrogue.materials.catalog.data import Catalog
from arkrogue.spec.topics.rogue_6.triggered_scraps import WHITE_FISH
from arkrogue.core.errors import DomainError


def fixture_catalog():
    stage = {
        "stage_id": "fixture_stage",
        "name": "测试地图",
        "difficulty": "normal",
        "is_hunting": False,
        "variant": "original",
    }
    return Catalog(
        {
            "material_version": "fixture",
            "sources": {"manifest": {"sha256": "a" * 64}},
            "stages": {
                "fixture_stage": {
                    "id": "fixture_stage",
                    "name": "测试地图",
                    "code": "TEST",
                    "levelId": "fixture/level",
                    "isElite": False,
                    "isBoss": False,
                    "difficulty": 1,
                }
            },
            "stage_selection": {
                "entries": {
                    "fixture_stage": {
                        **stage,
                        "group_id": "fixture",
                        "category": "combat",
                        "layers": ["1"],
                    }
                },
                "layers": {"1": "测试层"},
                "categories": {"combat": "战斗"},
                "groups": {
                    "fixture": {
                        "id": "fixture",
                        "name": "测试地图",
                        "category": "combat",
                        "layers": ["1"],
                        "options": [stage],
                    }
                },
            },
            "operators": {
                "fixture_operator": {
                    "name": "测试干员",
                    "base_id": "fixture_operator",
                    "max_levels": {"0": 30, "1": 50},
                    "max_potential": 6,
                    "template_ids": [],
                    "skills": [],
                    "module_ids": [],
                    "default_template_skin": None,
                    "default_skins": {"0": "skin", "1": "skin"},
                    "skin_data": {
                        "skin": {"m_avatarId": "avatar", "m_battleSkin": "skin_asset"}
                    },
                    "subProfessionId": "fixture",
                }
            },
            "favor": {
                "by_percent": {"200": {"battle_phase": 1}, "0": {"battle_phase": 0}}
            },
            "templates": {},
            "skills": {},
            "extensions": {},
            "modules": {},
            "relics": {},
            "squads": {},
            "theme_inputs": {"charBuffData": {}},
        },
        "b" * 64,
    )


def fixture_spec():
    return {
        "schema": "arkrogue-spec-v1",
        "topic_id": "rogue_6",
        "stage": {"id": "测试地图"},
        "operators": [{"id": "测试干员", "elite": 0, "level": "max"}],
    }


def rules_catalog():
    catalog = fixture_catalog()
    data = catalog.data
    storm_id = "rogue_6_weather_2_a"
    data["extensions"]["exploration"] = {
        "difficulties": {
            "2:4": {
                "definition": {"modeDifficulty": 2, "grade": 4},
                "topic_extension": {"leftWeatherDesc": "早期"},
            }
        },
        "zones": {"portal": {"name": "测试黑潭"}, "normal": {"name": "测试区域"}},
        "portal_zone_ids": ["portal"],
        "main_weathers": {
            storm_id: {
                "id": storm_id,
                "name": "测试沙尘",
                "type": 2,
                "levelName": "早期",
            }
        },
        "sub_weathers": {"policy": {"name": "测试方针"}},
        "variations": {"variation_1": {"outerName": "测试乌托邦"}},
        "common_development": {"developments": {"dev": {"buffName": "测试生命游戏"}}},
    }
    data["squads"]["crew"] = {
        "name": "测试分队",
        "usage": "分队说明",
        "buffs": [],
        "band_ref": {"itemId": "crew"},
    }
    data["relics"] = {
        "bound": {"name": "测试来源", "buffs": []},
        "counter": {"name": "圆石祭坛", "buffs": []},
        "visits": {
            "name": "测试入区藏品",
            "buffs": [{"key": "zone_into_buff", "blackboard": []}],
        },
        "inventory": {
            "name": "树海贵宾套餐",
            "buffs": [
                {
                    "key": "global_buff_normal",
                    "blackboard": [
                        {
                            "key": "key",
                            "value": 0,
                            "valueStr": "rogue_6_relic_inventory_value",
                        }
                    ],
                }
            ],
        },
        "random": {
            "name": "测试随机藏品",
            "buffs": [
                {
                    "key": "char_random_target_attribute",
                    "blackboard": [{"key": "cnt", "value": 1, "valueStr": None}],
                }
            ],
        },
    }
    data["theme_inputs"]["charBuffData"]["buff"] = {
        "outerName": "测试来源",
        "buffs": [],
    }
    data["extensions"]["scraps"] = {WHITE_FISH: {"name": "白模鱼", "node": 1}}
    return catalog


class SpecTests(unittest.TestCase):
    def test_chinese_names_and_overrides_freeze_without_mutating_spec(self):
        spec = fixture_spec()
        original = copy.deepcopy(spec)
        frozen, summary = compile_spec(
            spec, fixture_catalog(), overrides={"seed": 7, "trust": 0}
        )
        self.assertEqual(spec, original)
        self.assertEqual(frozen["stage"]["id"], "fixture_stage")
        self.assertEqual(frozen["operators"][0]["level"], 30)
        self.assertEqual(frozen["operators"][0]["favor_battle_phase"], 0)
        self.assertEqual(frozen["roguelike"]["seed"], 7)
        self.assertEqual(summary["stage"]["id"], "fixture_stage")

    def test_unknown_input_reports_its_path(self):
        spec = fixture_spec()
        spec["stage"]["unknown"] = 1
        with self.assertRaises(DomainError) as error:
            compile_spec(spec, fixture_catalog())
        self.assertEqual(error.exception.path, "/stage")

    def test_wind_requires_an_active_storm(self):
        spec = fixture_spec()
        spec["topic"] = {"wind_direction": "LEFT"}
        with self.assertRaisesRegex(ValueError, "沙尘"):
            compile_spec(spec, fixture_catalog())

    def test_freezes_base_initial_cost(self):
        spec = fixture_spec()
        spec["entry"] = {"initial_cost": 13}
        frozen, _ = compile_spec(spec, fixture_catalog())
        self.assertEqual(frozen["roguelike"]["entry"]["initial_cost"], 13)

    def test_named_entry_targets_and_emergency_operator_are_frozen(self):
        spec = fixture_spec()
        spec["relics"] = ["测试随机藏品"]
        spec["entry"] = {
            "char_buffs": [{"id": "测试来源", "operators": ["测试干员"]}],
            "random_targets": [{"relic_id": "测试随机藏品", "operators": ["测试干员"]}],
        }
        spec["emergency_operators"] = ["测试干员"]
        result = inspect_spec(spec, rules_catalog())
        self.assertTrue(result["valid"], result["errors"])
        self.assertEqual(result["warnings"], [])
        entry = result["battle_input"]["roguelike"]["entry"]
        self.assertEqual(entry["char_buffs"][0]["id"], "buff")
        self.assertEqual(entry["char_buffs"][0]["operators"], ["fixture_operator"])
        self.assertEqual(entry["random_targets"][0]["relic_id"], "random")
        self.assertEqual(entry["random_targets"][0]["operators"], ["fixture_operator"])
        self.assertEqual(entry["emergency_operators"], ["fixture_operator"])

    def test_collects_schema_and_catalog_errors_across_domains(self):
        spec = fixture_spec()
        spec.update(
            stage={"id": "未知地图"},
            operators=[
                {"template": "missing"},
                {"id": "未知干员"},
                {"id": "测试干员", "elite": 2},
            ],
            squad="未知分队",
            relics=[{}, "未知藏品"],
            topic={
                "exploration": {
                    "zone_id": "missing",
                    "sub_weather_id": "missing",
                    "developments": ["missing"],
                },
                "scraps": {"items": {"missing/name~": 1}, "limit": 5, "value": 0},
                "wind_direction": "LEFT",
            },
            entry={
                "hp": 9,
                "max_hp": 8,
                "char_buffs": [{"id": "无此增益", "operators": ["目标不存在"]}],
            },
        )
        inspected = inspect_spec(spec, rules_catalog())
        self.assertFalse(inspected["valid"])
        self.assertIsNone(inspected["battle_input"])
        self.assertEqual(
            {item["path"] for item in inspected["errors"]},
            {
                "/stage/id",
                "/operators/0/id",
                "/operators/1/id",
                "/operators/2/elite",
                "/squad",
                "/relics/0/id",
                "/relics/0/layer",
                "/relics/1",
                "/topic/exploration/zone_id",
                "/topic/exploration/sub_weather_id",
                "/topic/exploration/developments/0",
                "/entry/hp",
                "/entry/char_buffs/0/id",
                "/entry/char_buffs/0/operators/0",
                "/topic/scraps/items/missing~1name~0",
                "/topic/wind_direction",
            },
        )

    def test_reports_inconsistent_target_roster_and_map_settings(self):
        spec = fixture_spec()
        spec.update(
            emergency_operators=["测试干员"] * 2,
            entry={
                "char_buffs": [{"id": "buff", "operators": ["测试干员", "测试干员"]}],
                "random_targets": [{"relic_id": "random", "operators": ["测试干员"]}],
            },
            box_layout={"stage_id": "other", "boxes": []},
            special_enemies={"stage_id": "other", "events": ["1:0:0"]},
        )
        result = inspect_spec(spec, rules_catalog())
        errors = {row["path"]: row["message"] for row in result["errors"]}
        self.assertEqual(
            errors.keys(),
            {
                "/emergency_operators/1",
                "/entry/char_buffs/0/operators",
                "/entry/random_targets/0/relic_id",
                "/box_layout",
                "/special_enemies",
            },
        )

    def test_warns_when_effect_inputs_are_missing_or_clamped(self):
        spec = fixture_spec()
        spec.update(
            topic={
                "exploration": {
                    "grade": 4,
                    "main_weather_id": "rogue_6_weather_2_a",
                    "is_weather_source": True,
                }
            },
            relics=["counter", "visits", "bound", "random", "inventory"],
            defaults={"mastery": 3, "skill_level": 7},
        )
        result = inspect_spec(spec, rules_catalog())
        self.assertTrue(result["valid"], result["errors"])
        self.assertEqual(
            {row["code"] for row in result["warnings"]},
            {
                "cli.default_clamped",
                "cli.weather_uncovered",
                "cli.weather_source_ignored",
                "cli.relic_counter_default",
                "cli.relic_visits_missing",
                "cli.relic_binding_missing",
                "cli.relic_target_missing",
                "cli.scrap_value_default",
            },
        )
        rogue = result["battle_input"]["roguelike"]
        self.assertFalse(rogue["exploration"]["is_weather_source"])
        self.assertNotIn("zone_into_visits", rogue["exploration"])
        self.assertEqual(rogue["topic_entry"]["scrap_inventory"]["value"], 0)

    def test_movement_scrap_warns_without_movement_or_in_hunting(self):
        catalog = rules_catalog()
        selection = catalog.data["stage_selection"]
        stage = selection["groups"]["fixture"]["options"][0]
        selection["groups"]["fixture"]["options"].append({**stage, "is_hunting": True})
        for used, hunt, warned in (
            (False, False, True),
            (True, True, True),
            (True, False, False),
        ):
            with self.subTest(used=used, hunting=hunt):
                spec = fixture_spec()
                spec["stage"] = "fixture_stage"
                spec["topic"] = {
                    "is_hunting": hunt,
                    "scraps": {
                        "items": {WHITE_FISH: 1},
                        "limit": 3,
                        "value": 0,
                        "used_move_scrap": used,
                    },
                }
                result = inspect_spec(spec, catalog)
                self.assertTrue(result["valid"], result["errors"])
                self.assertEqual(bool(result["warnings"]), warned)
                self.assertEqual(
                    result["battle_input"]["roguelike"]["shield"], 0 if warned else 3
                )

    def test_hints_use_the_compiled_weather_region_and_stage_details(self):
        catalog = rules_catalog()
        options = catalog.data["stage_selection"]["groups"]["fixture"]["options"]
        options.append({**options[0], "is_hunting": True})
        spec = fixture_spec()
        spec["stage"]["id"] = "fixture_stage"
        spec["topic"] = {
            "exploration": {
                "grade": 4,
                "zone_id": "portal",
                "main_weather_id": "rogue_6_weather_2_a",
                "in_weather": True,
            }
        }
        result = inspect_spec(
            spec,
            catalog,
            stage_details=lambda _: {
                "box_candidates": [{}],
                "events": [{"special": True}],
            },
        )
        self.assertTrue(result["valid"], result["errors"])
        self.assertEqual(
            {row["path"] for row in result["hints"]},
            {
                "/box_layout",
                "/special_enemies",
                "/topic/is_hunting",
                "/topic/wind_direction",
                "/topic/exploration/variations",
            },
        )
