"""Check reconstructed input units, scope and versioned provenance."""

import copy
import unittest

from arkrogue.materials.catalog.data import Catalog
from arkrogue.spec.battle_configuration import (
    ConfigurationError,
    default_configuration,
    freeze_configuration,
)


def context(**changes):
    result = {
        "difficulty_id": "2:8",
        "floor": 4,
        "zone_id": "zone_4",
        "zone_index": None,
        "normal_zone_visits": 2,
        "main_weather_id": None,
        "sub_weather_id": None,
        "in_weather": False,
        "is_weather_source": False,
        "variations": [],
        "developments": [],
    }
    result.update(changes)
    return result


def values(record):
    return {
        row["key"]: row["valueStr"] if row["valueStr"] is not None else row["value"]
        for row in record["blackboard"]
    }


class BackgroundRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.catalog = Catalog.load()
        except FileNotFoundError as error:
            raise unittest.SkipTest("需要本地客户端生成的目录") from error

    def setUp(self):
        self.configuration = default_configuration(self.catalog)
        self.configuration["roguelike"]["topic_options"]["exploration"] = context()

    def test_resource_candidates_include_supported_background_consumers_without_a_battle(
        self,
    ):
        from arkrogue.spec.topics.rogue_6.effects import resource_candidates, RULE_SET

        candidates = resource_candidates(self.catalog.data)
        records = [record for row in candidates.values() for record in row["records"]]
        self.assertTrue(all(row["source"] == RULE_SET for row in candidates.values()))
        self.assertTrue(
            any(
                record["key"] == "env_system_new"
                and values(record).get("key") == "env_047_rogue6_storm"
                for record in records
            )
        )
        self.assertTrue(
            any(
                record["key"] == "char_ability_new"
                and values(record).get("key") == "rogue_6_wooden_weather_4"
                for record in records
            )
        )
        self.assertTrue(
            all(
                "operators" not in row and "stage" not in row
                for row in candidates.values()
            )
        )

    def effects(self):
        frozen = freeze_configuration(self.configuration, self.catalog)
        return frozen["roguelike"]["generated_effects"]

    def test_manual_wind_is_passed_as_original_direction_name(self):
        self.configuration["roguelike"]["topic_options"]["exploration"] = context(
            main_weather_id="rogue_6_weather_2_b",
            in_weather=True,
        )
        self.configuration["roguelike"]["topic_options"]["wind_direction"] = "LEFT"
        record = next(
            r for r in self.effects()["runes"] if r["key"] == "env_system_new"
        )
        self.assertEqual(values(record)["direction"], "LEFT")
        self.configuration["roguelike"]["topic_options"]["wind_direction"] = "invalid"
        with self.assertRaisesRegex(ConfigurationError, "风向"):
            self.effects()

    def test_grade_region_and_level_filters_are_distinct(self):
        before = copy.deepcopy(self.configuration)
        effects = self.effects()
        first, elite, boss = effects["runes"]
        self.assertAlmostEqual(values(first)["atk"], 1.05**2)
        self.assertAlmostEqual(values(first)["max_hp"], 1.3 * 1.05**2)
        self.assertEqual(values(elite), {"atk": 1.15, "enemy_level_type": "ELITE"})
        self.assertEqual(values(boss), {"atk": 1.15, "enemy_level_type": "BOSS"})
        self.assertEqual(self.configuration, before)
        self.assertEqual(effects["rule_set"], "prts-rl06-2026-11-02-v3")
        self.assertEqual(effects["provenance"][0]["origin"], "prts_reconstruction")
        self.assertIn("独立重建假设", effects["provenance"][0]["note"])

    def test_lower_grade_reductions_do_not_accumulate(self):
        for grade, atk, hp in [
            (0, 0.7, 0.6),
            (1, 0.8, 0.8),
            (2, 0.85, 0.85),
            (3, 0.9, 0.9),
        ]:
            with self.subTest(grade=grade):
                self.configuration["roguelike"]["topic_options"]["exploration"] = (
                    context(difficulty_id=f"2:{grade}", normal_zone_visits=None)
                )
                self.assertEqual(
                    values(self.effects()["runes"][0]), {"atk": atk, "max_hp": hp}
                )

    def test_region_history_is_required_and_float32_overflow_is_rejected(self):
        selected = self.configuration["roguelike"]["topic_options"]["exploration"]
        selected["normal_zone_visits"] = None
        with self.assertRaisesRegex(ConfigurationError, "normal_zone_visits"):
            self.effects()
        selected["normal_zone_visits"] = 20000
        with self.assertRaisesRegex(ConfigurationError, "Single输入范围"):
            self.effects()

    def test_recovery_efficiency_uses_inverse_time_interval(self):
        selected = self.configuration["roguelike"]["topic_options"]["exploration"]
        selected.update(
            main_weather_id="rogue_6_weather_7_a", in_weather=True, difficulty_id="2:3"
        )
        rune = self.effects()["runes"][-1]
        self.assertEqual(rune["key"], "global_cost_recovery_mul")
        self.assertEqual(values(rune), {"scale": 1.25})
        selected["in_weather"] = False
        self.assertFalse(
            any(
                row["key"] == "global_cost_recovery_mul"
                for row in self.effects()["runes"]
            )
        )

    def test_development_totals_and_settled_entry_resources(self):
        rogue = self.configuration["roguelike"]
        before = {k: rogue[k] for k in ("hp", "max_hp", "gold", "shield")}
        # 第一组的两个分支及其共同前置；同类属性只生成一条汇总。
        rogue["topic_options"]["exploration"]["developments"] = [
            f"rogue_6_outbuff_{i}" for i in range(1, 7)
        ]
        growth = [
            row
            for row in self.effects()["outer_buffs"]
            if row["key"] == "char_attribute_mul"
        ]
        self.assertEqual(len(growth), 1)
        self.assertEqual(values(growth[0]), {"atk": 0.02, "def": 0.02, "max_hp": 0.05})
        frozen = freeze_configuration(self.configuration, self.catalog)["roguelike"]
        self.assertEqual({k: frozen[k] for k in before}, before)
        rogue["topic_options"]["exploration"]["developments"] = ["rogue_6_outbuff_4"]
        with self.assertRaisesRegex(ConfigurationError, "前置节点"):
            self.effects()

    def test_skill_cost_and_gold_variation_use_original_input_units(self):
        rogue = self.configuration["roguelike"]
        rogue["topic_options"]["exploration"].update(
            zone_id=None, region_kind="portal", variations=["variation_2"]
        )
        rogue["gold"] = 150
        effects = self.effects()
        skill, movement = effects["outer_buffs"]
        self.assertEqual(values(skill), {"scale": 0.6})
        self.assertEqual(
            values(movement), {"key": "rogue_6_wooden_weather_2", "cooldown": 3}
        )
        rogue["topic_options"]["exploration"]["variations"] = ["variation_7"]
        self.assertEqual(values(self.effects()["runes"][-1]), {"atk": 1.4, "max_hp": 2})

    def test_blackflow_weather_preserves_original_spawn_schedule(self):
        selected = self.configuration["roguelike"]["topic_options"]["exploration"]
        for suffix, multiplier, groups in [
            ("a", 1.1, ["shsdgo"]),
            ("b", 1.2, ["shsdgo", "shsdgo2"]),
            ("c", 1.3, ["shsdgo", "shsdgo2", "shsdgo3"]),
        ]:
            with self.subTest(suffix=suffix):
                selected.update(
                    main_weather_id=f"rogue_6_weather_1_{suffix}",
                    in_weather=True,
                    difficulty_id={"a": "2:3", "b": "2:8", "c": "2:12"}[suffix],
                )
                effects = self.effects()
                hidden = [
                    r
                    for r in effects["outer_buffs"]
                    if r["key"] == "level_hidden_group_enable"
                ]
                self.assertEqual(
                    [r["key"] for r in hidden],
                    ["level_hidden_group_enable"] * len(groups),
                )
                self.assertEqual(
                    [values(r) for r in hidden],
                    [{"key": group} for group in groups],
                )
                self.assertEqual(
                    values(effects["runes"][-1]),
                    {"atk": multiplier, "max_hp": multiplier},
                )
                self.assertIn("独立递增政策", effects["provenance"][-1]["note"])
                self.assertIn("可能与原版同阶段不同", effects["provenance"][-1]["note"])
        selected["in_weather"] = False
        self.assertFalse(
            any(
                r["key"] == "level_hidden_group_enable"
                for r in self.effects()["outer_buffs"]
            )
        )

    def test_blackflow_weather_does_not_add_spawn_groups_to_resident_battle(self):
        self.configuration["stage_id"] = "ro6_t_8"
        self.configuration["roguelike"]["topic_options"]["exploration"] = context(
            difficulty_id="2:4",
            main_weather_id="rogue_6_weather_1_a",
            in_weather=True,
        )
        effects = self.effects()
        self.assertFalse(
            any(
                row["key"] == "level_hidden_group_enable"
                for row in effects["outer_buffs"]
            )
        )
        self.assertEqual(values(effects["runes"][-1]), {"atk": 1.1, "max_hp": 1.1})

    def test_new_earth_uses_black_model_ability_without_targeting_changes(self):
        selected = self.configuration["roguelike"]["topic_options"]["exploration"]
        for suffix in ("a", "b", "c"):
            with self.subTest(suffix=suffix):
                selected.update(
                    main_weather_id=f"rogue_6_weather_10_{suffix}", in_weather=True
                )
                effects = self.effects()
                self.assertEqual(len(effects["outer_buffs"]), 1)
                self.assertEqual(effects["outer_buffs"][0]["key"], "char_ability_new")
                self.assertEqual(
                    values(effects["outer_buffs"][0]),
                    {"key": "rogue_3_setspinecolorbalck"},
                )
                self.assertIn("common_disturb", effects["provenance"][-1]["note"])
        selected["in_weather"] = False
        self.assertFalse(self.effects()["outer_buffs"])

    def test_special_difficulty_targets_preserve_database_identity(self):
        self.configuration["roguelike"]["topic_options"]["exploration"][
            "difficulty_id"
        ] = "2:16"
        effects = self.effects()
        targeted = [r for r in effects["runes"] if "enemy_db_id" in r]
        self.assertEqual(
            [r["enemy_db_id"] for r in targeted],
            [
                "enemy_2150_shchmr",
                "enemy_2148_shorbb",
                "enemy_2148_shorbb",
                "enemy_2137_shsdgo",
            ],
        )
        self.assertEqual(values(targeted[2]), {"Aura.value_damage": 100})
        self.assertFalse(any("enemy" in values(r) for r in targeted))
        boss_reduction = values(effects["outer_buffs"][1])
        self.assertEqual(boss_reduction["selector.side"], "enemy")
        self.assertEqual(boss_reduction["damage_scale"], 0.8)

    def test_growth_squad_upgrade_preserves_the_selected_layer(self):
        rogue = self.configuration["roguelike"]
        rogue["squad"] = {"id": "rogue_6_band_1", "layer": 2}
        rogue["topic_options"]["exploration"]["developments"] = [
            "rogue_6_outbuff_1",
            "rogue_6_outbuff_2",
            "rogue_6_outbuff_4",
            "rogue_6_outbuff_7",
            "rogue_6_outbuff_10",
            "rogue_6_difficulty_1",
        ]
        frozen = freeze_configuration(self.configuration, self.catalog)["roguelike"]
        self.assertEqual(frozen["squad"]["id"], "rogue_6_band_2")
        self.assertEqual(frozen["squad"]["layer"], 2)
        self.assertEqual(rogue["squad"]["id"], "rogue_6_band_1")


if __name__ == "__main__":
    unittest.main()
