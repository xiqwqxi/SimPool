"""Targeted conversion and rejection checks using the formal local catalog."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

from arkrogue.materials.catalog.battle_details import BattleDetails
from arkrogue.materials.catalog.data import Catalog
from arkrogue.spec.battle_configuration import (
    INT32_MAX,
    PROJECT,
    ConfigurationError,
    default_configuration,
    digest,
    freeze_configuration,
    load_json,
    save_json,
    validate_configuration,
)


class BattleConfigurationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.catalog = Catalog.load()
        except FileNotFoundError as error:
            raise unittest.SkipTest("需要本地客户端生成的目录") from error
        cls.details = BattleDetails(cls.catalog)
        cls.temporary_root = PROJECT / ".local/staging/configuration-tests"
        cls.temporary_root.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls.details.close()
        cls.temporary_root.rmdir()

    def setUp(self):
        self.configuration = default_configuration(self.catalog)

    def freeze(self):
        return freeze_configuration(
            self.configuration, self.catalog, stage_details=self.details.stage
        )

    def rejected(self, fragment):
        with self.assertRaisesRegex(ConfigurationError, fragment):
            self.freeze()

    def select_operator(self, key, *, phase, level):
        selected = self.configuration["operators"][0]
        selected.update(id=key, phase=phase, level=level)
        self.configuration["operators"] = [selected]
        return selected

    def test_default_snapshot_preserves_fixed_original_values(self):
        before = copy.deepcopy(self.configuration)
        result = self.freeze()
        self.assertEqual(self.configuration, before)
        self.assertEqual(result["stage"]["id"], "ro6_n_1_2")
        self.assertEqual(result["stage"]["node_type"], 1)
        self.assertEqual(result["stage"]["difficulty"], 1)
        self.assertEqual(result["operators"][0]["skin_id"], "char_123_fang#1")
        self.assertEqual(result["operators"][0]["potential_rank"], 0)
        self.assertEqual(result["operators"][0]["skill_index"], 0)
        self.assertEqual(result["operators"][0]["skill_level"], 7)
        self.assertEqual(result["catalog_sha256"], self.catalog.sha256)

    def test_strict_fields_types_and_base_identity(self):
        for change, message in [
            ({"level": True}, "level"),
            ({"level": 55.0}, "level"),
            ({"potential": 0}, "potential"),
            ({"trust": 201}, "trust"),
            ({"invented": 1}, "未知字段"),
        ]:
            with self.subTest(change=change):
                original = copy.deepcopy(self.configuration)
                self.configuration["operators"][0].update(change)
                self.rejected(message)
                self.configuration = original
        self.configuration["operators"].append(
            copy.deepcopy(self.configuration["operators"][0])
        )
        self.rejected("重复配置")

    def test_current_player_rejects_empty_squad(self):
        self.configuration["operators"] = []
        self.rejected("不能为空")

    def test_current_player_rejects_zero_hp(self):
        self.configuration["roguelike"]["hp"] = 0
        self.rejected("roguelike.hp")

    def test_seed_keeps_second_original_random_stream_in_int32(self):
        self.configuration["roguelike"]["seed"] = INT32_MAX
        self.rejected("roguelike.seed")

    def test_hp_and_original_level_limits(self):
        self.configuration["roguelike"]["hp"] = 9
        self.rejected("不能超过")
        self.configuration["roguelike"]["hp"] = 8
        self.configuration["operators"][0]["level"] = 56
        self.rejected("level")

    def test_battle_skill_level_does_not_require_account_upgrade_conditions(self):
        self.configuration["operators"][0].update(phase=0, level=40)
        self.assertEqual(self.freeze()["operators"][0]["skill_level"], 7)

    def test_original_mastery_and_template_fields(self):
        selected = self.select_operator("char_002_amiya", phase=2, level=80)
        selected.update(template_id="char_1001_amiya2", mastery=3)
        result = self.freeze()["operators"][0]
        self.assertEqual(result["id"], "char_002_amiya")
        self.assertEqual(result["template_id"], "char_1001_amiya2")
        self.assertEqual(result["skin_id"], "char_1001_amiya2#2")
        self.assertEqual(result["skill_level"], 10)
        selected["skill_level"] = 6
        self.rejected("专精前")

    def test_wrong_template_and_locked_mastery(self):
        self.configuration["operators"][0]["template_id"] = "char_1001_amiya2"
        self.rejected("不属于该基础干员")
        selected = self.select_operator("char_002_amiya", phase=1, level=70)
        selected.update(template_id=None, mastery=1)
        self.rejected("mastery.*尚未解锁")

    def test_base_identity_is_not_sent_as_an_additional_template(self):
        self.configuration["operators"][0]["template_id"] = "char_123_fang"
        self.rejected("默认形态须用 null")
        self.configuration["operators"][0].update(
            id="char_002_amiya", template_id="char_002_amiya"
        )
        self.rejected("默认形态须用 null")

    def test_operator_without_skill_uses_explicit_original_sentinel(self):
        selected = self.select_operator("char_285_medic2", phase=0, level=30)
        selected.update(skill_index=None, skill_level=1)
        result = self.freeze()["operators"][0]
        self.assertEqual(result["skill_index"], -1)
        self.assertIsNone(result["skill_id"])
        selected["skill_index"] = 1
        self.rejected("无技能")

    def test_favor_uses_original_percent_frames(self):
        selected = self.configuration["operators"][0]
        selected["trust"] = 1
        self.assertEqual(self.freeze()["operators"][0]["favor_battle_phase"], 0)
        selected["trust"] = 2
        self.assertEqual(self.freeze()["operators"][0]["favor_battle_phase"], 1)
        selected["trust"] = 100
        self.assertEqual(self.freeze()["operators"][0]["favor_battle_phase"], 50)

    def test_module_identity_and_level_without_account_acquisition_conditions(self):
        selected = self.select_operator("char_248_mgllan", phase=2, level=90)
        selected.update(trust=50, module={"id": "uniequip_002_mgllan", "level": 2})
        self.assertEqual(self.freeze()["operators"][0]["module"]["level"], 2)
        selected["trust"] = 49
        self.assertEqual(self.freeze()["operators"][0]["module"]["level"], 2)
        selected.update(trust=100)
        selected["module"]["level"] = 3
        validate_configuration(self.configuration, self.catalog)
        selected["module"]["level"] = 4
        self.rejected("module.level")
        selected["module"] = {"id": "uniequip_001_mgllan", "level": 1}
        self.rejected("可用战斗模组")

    def test_amiya_forms_use_only_their_original_module_group(self):
        groups = {
            None: "amiya",
            "char_1001_amiya2": "amiya2",
            "char_1037_amiya3": "amiya3",
        }
        selected = self.select_operator("char_002_amiya", phase=2, level=80)
        selected.update(trust=200)
        for template_id, suffix in groups.items():
            entry = (
                self.catalog.data["operators"]["char_002_amiya"]
                if template_id is None
                else self.catalog.data["templates"][template_id]
            )
            self.assertEqual(
                entry["module_ids"],
                [f"uniequip_001_{suffix}", f"uniequip_002_{suffix}"],
            )
            for module_template, module_suffix in groups.items():
                with self.subTest(template=template_id, module=module_suffix):
                    selected.update(
                        template_id=template_id,
                        module={"id": f"uniequip_002_{module_suffix}", "level": 3},
                    )
                    if module_template == template_id:
                        result = self.freeze()["operators"][0]
                        self.assertEqual(result["module"], selected["module"])
                    else:
                        self.rejected("可用战斗模组")

    def test_roguelike_special_modules_preserve_three_operator_inputs(self):
        operators = []
        for key, module_id in (
            ("char_003_kalts", "uniequip_004_kalts"),
            ("char_332_archet", "uniequip_004_archet"),
            ("char_206_gnosis", "uniequip_004_gnosis"),
        ):
            selected = copy.deepcopy(self.configuration["operators"][0])
            selected.update(
                id=key,
                phase=2,
                level=90,
                trust=200,
                skill_index=3,
                mastery=3,
                module={"id": module_id, "level": 3},
            )
            operators.append(selected)
        self.configuration["operators"] = operators
        frozen = self.freeze()["operators"]
        self.assertEqual(
            [(operator["id"], operator["module"]) for operator in frozen],
            [(operator["id"], operator["module"]) for operator in operators],
        )

    def test_sandbox_special_modules_reject_roguelike_configuration(self):
        for key, module_id in (
            ("char_416_zumama", "uniequip_004_zumama"),
            ("char_4058_pepe", "uniequip_003_pepe"),
            ("char_472_pasngr", "uniequip_004_pasngr"),
            ("char_1026_gvial2", "uniequip_004_gvial2"),
        ):
            with self.subTest(module=module_id):
                selected = self.select_operator(key, phase=2, level=90)
                selected.update(trust=200, module={"id": module_id, "level": 3})
                self.rejected("特限效果不适配集成战略.*sandbox")

    def test_relic_and_squad_layers_are_explicit_and_zero_is_preserved(self):
        rogue = self.configuration["roguelike"]
        rogue["relics"] = [{"id": "rogue_6_relic_legacy_2", "layer": 0}]
        rogue["squad"] = {"id": "rogue_6_band_1", "layer": 0}
        result = self.freeze()["roguelike"]
        self.assertEqual(result["relics"][0]["layer"], 0)
        self.assertEqual(
            result["relics"][0]["features"],
            self.catalog.data["relics"]["rogue_6_relic_legacy_2"]["buffs"],
        )
        self.assertEqual(result["squad"]["relic_id"], "rogue_6_band_1")
        self.assertEqual(result["squad"]["layer"], 0)
        del rogue["relics"][0]["layer"]
        self.rejected("缺少字段.*layer")

    def test_duplicate_items_and_item_categories(self):
        rogue = self.configuration["roguelike"]
        relic = {"id": "rogue_6_relic_legacy_2", "layer": 1}
        rogue["relics"] = [relic, dict(relic)]
        self.assertEqual(len(self.freeze()["roguelike"]["relics"]), 2)
        rogue["relics"] = [{"id": "rogue_6_band_1", "layer": 1}]
        self.rejected("不是当前目录")

    def test_special_enemy_selection_preserves_original_event_identity(self):
        from arkrogue.materials.catalog.battle_details import BattleDetails

        self.configuration["stage_id"] = "ro6_n_4_9"
        details = BattleDetails(self.catalog)
        try:
            event = next(
                e for e in details.stage("ro6_n_4_9")["events"] if e["special"]
            )
        finally:
            details.close()
        choice = {"stage_id": "ro6_n_4_9", "events": [event["id"]]}
        self.configuration["roguelike"]["entry"]["special_enemies"] = choice
        self.assertEqual(self.freeze()["roguelike"]["entry"]["special_enemies"], choice)
        self.configuration["stage_id"] = "ro6_n_1_2"
        self.rejected("属于其他地图")

    def test_special_enemy_selection_rejects_non_special_action(self):
        self.configuration["stage_id"] = "ro6_n_4_9"
        self.configuration["roguelike"]["entry"]["special_enemies"] = {
            "stage_id": "ro6_n_4_9",
            "events": ["0:0:0"],
        }
        self.rejected("不属于当前关卡")

    def test_legacy_fixed_special_selection_is_accepted_but_duplicates_are_rejected(
        self,
    ):
        from arkrogue.materials.catalog.battle_details import BattleDetails

        stage = "ro6_t_1"
        self.configuration["stage_id"] = stage
        details = BattleDetails(self.catalog)
        try:
            event = next(
                e
                for e in details.stage(stage)["events"]
                if e["special"] and not e["special_selectable"]
            )
        finally:
            details.close()
        choice = {"stage_id": stage, "events": [event["id"]]}
        self.configuration["roguelike"]["entry"]["special_enemies"] = choice
        self.assertEqual(self.freeze()["roguelike"]["entry"]["special_enemies"], choice)
        choice["events"].append(event["id"])
        self.rejected("出场动作重复")

    def test_stage_version_and_json_field_identity(self):
        self.configuration["material_version"] = "other"
        self.rejected("版本不一致")
        with tempfile.TemporaryDirectory(dir=self.temporary_root) as directory:
            path = Path(directory) / "duplicate.json"
            path.write_text('{"schema":"one","schema":"two"}', encoding="utf-8")
            with self.assertRaisesRegex(ConfigurationError, "重复字段"):
                load_json(path)

    def test_persistence_and_source_hash(self):
        with tempfile.TemporaryDirectory(dir=self.temporary_root) as directory:
            path = Path(directory) / "preset.json"
            save_json(path, self.configuration)
            restored, checksum = load_json(path)
            self.assertEqual(checksum, digest(path.read_bytes()))
            frozen = freeze_configuration(
                restored, self.catalog, config_sha256=checksum
            )
            self.assertEqual(frozen["config_sha256"], checksum)
            with self.assertRaises(FileExistsError):
                save_json(path, {"modified": True})
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")), self.configuration
            )

    def test_formed_entry_state_uses_original_catalog_and_keeps_target_order(self):
        entry = self.configuration["roguelike"]["entry"]
        options = self.configuration["roguelike"]["topic_options"]
        options["scrap_inventory"] = {"count": 2, "limit": 4, "value": 30}
        options["emergency_operators"] = ["char_123_fang"]
        entry["char_buffs"] = [
            {
                "id": "rogue_6_from_relic_9",
                "operators": ["char_124_kroos", "char_123_fang"],
            }
        ]
        before = copy.deepcopy(self.configuration)
        rogue = self.freeze()["roguelike"]
        result = rogue["entry"]
        self.assertEqual(self.configuration, before)
        self.assertEqual(
            rogue["topic_entry"]["scrap_inventory"], options["scrap_inventory"]
        )
        self.assertEqual(result["emergency_operators"], options["emergency_operators"])
        self.assertEqual(
            result["char_buffs"][0]["operators"], entry["char_buffs"][0]["operators"]
        )
        self.assertEqual(
            result["char_buffs"][0]["features"],
            self.catalog.data["theme_inputs"]["charBuffData"]["rogue_6_from_relic_9"][
                "buffs"
            ],
        )

    def test_unknown_value_is_allowed_only_without_a_battle_consumer(self):
        self.configuration["roguelike"]["topic_options"]["scrap_inventory"]["value"] = (
            None
        )
        frozen = self.freeze()
        self.assertEqual(frozen["schema"], "arkrogue-battle-input-v1")
        self.assertIsNone(
            frozen["roguelike"]["topic_entry"]["scrap_inventory"]["value"]
        )
        self.configuration["roguelike"]["relics"].append(
            {"id": "rogue_6_relic_cargo_19", "layer": 0}
        )
        self.rejected("scrap_inventory.value")

    def test_entry_state_rejects_missing_unknown_and_unbound_targets(self):
        entry = self.configuration["roguelike"]["entry"]
        options = self.configuration["roguelike"]["topic_options"]
        for value, message in [
            (["char_123_fang", "char_123_fang"], "重复绑定"),
            (["char_208_melan"], "不在本场出战编队"),
        ]:
            options["emergency_operators"] = value
            self.rejected(message)
        options["emergency_operators"] = []
        for buff, message in [
            ({"id": "unknown", "operators": ["char_123_fang"]}, "不是当前目录"),
            ({"id": "rogue_6_from_relic_9", "operators": []}, "不能为空"),
            (
                {
                    "id": "rogue_6_from_relic_9",
                    "operators": ["char_123_fang"],
                    "layer": 1,
                },
                "未知字段",
            ),
        ]:
            entry["char_buffs"] = [buff]
            self.rejected(message)
        buff = {"id": "rogue_6_from_relic_9", "operators": ["char_123_fang"]}
        entry["char_buffs"] = [buff, dict(buff)]
        self.rejected("既有增益重复")
        entry["char_buffs"] = []
        options["scrap_inventory"]["count"] = True
        self.rejected("scrap_inventory.count")
        options["scrap_inventory"]["count"] = 0
        del options["scrap_inventory"]["value"]
        self.rejected("缺少字段.*value")

    def test_legacy_configuration_has_explicit_empty_entry_in_new_snapshot(self):
        expected = self.freeze()["roguelike"]["entry"]
        del self.configuration["roguelike"]["entry"]
        self.assertEqual(self.freeze()["roguelike"]["entry"], expected)
        self.configuration["roguelike"]["entry"] = None
        self.rejected("entry 必须是对象")

    def test_random_targets_require_selected_effect_original_count_and_real_operator(
        self,
    ):
        rogue = self.configuration["roguelike"]
        key = "rogue_6_relic_legacy_52"
        rogue["relics"] = [{"id": key, "layer": 0}]
        override = {"relic_id": key, "operators": ["char_124_kroos"]}
        rogue["entry"]["random_targets"] = [override]
        result = self.freeze()["roguelike"]["entry"]["random_targets"][0]
        self.assertEqual(result["feature_key"], "char_random_target_attribute")
        self.assertEqual(result["operators"], override["operators"])
        override["operators"] = ["char_123_fang", "char_124_kroos"]
        self.rejected("原版要求的 1 名")
        override["operators"] = ["char_208_melan"]
        self.rejected("不在本场出战编队")
        override["operators"] = ["char_123_fang"]
        rogue["relics"] = []
        self.rejected("relic_id 不是当前目录")
        rogue["relics"] = [{"id": key, "layer": 1}]
        rogue["entry"]["random_targets"].append(dict(override))
        self.rejected("重复配置")

    def test_duplicate_random_relics_require_unambiguous_target_selection(self):
        rogue = self.configuration["roguelike"]
        for key in ("rogue_6_relic_legacy_52", "rogue_6_relic_legacy_136"):
            with self.subTest(relic=key):
                rogue["relics"] = [{"id": key, "layer": 1}] * 2
                rogue["entry"]["random_targets"] = []
                self.assertEqual(len(self.freeze()["roguelike"]["relics"]), 2)
                rogue["entry"]["random_targets"] = [
                    {"relic_id": key, "operators": ["char_123_fang"]}
                ]
                self.rejected("旧选择无法唯一对应藏品实例")
                rogue["entry"]["random_targets"] = [
                    {"relic_id": key, "relic_index": 0, "operators": ["char_123_fang"]},
                    {
                        "relic_id": key,
                        "relic_index": 1,
                        "operators": ["char_124_kroos"],
                    },
                ]
                selected = self.freeze()["roguelike"]["entry"]["random_targets"]
                self.assertEqual([row["relic_index"] for row in selected], [0, 1])
                self.assertNotEqual(selected[0]["operators"], selected[1]["operators"])

    def test_zone_entry_relic_requires_the_non_portal_visit_count(self):
        self.configuration["roguelike"]["relics"] = [
            {"id": "rogue_6_start_4", "layer": 0}
        ]
        report = validate_configuration(self.configuration, self.catalog)
        self.assertFalse(report["input_mapping_ready"])
        self.assertIn("zone_into_visits", " ".join(report["unresolved_inputs"]))
        self.rejected("请补充进入非黑潭区域次数")

    def exploration(self):
        value = {
            "difficulty_id": "2:3",
            "floor": 4,
            "zone_id": "zone_4",
            "zone_index": None,
            "normal_zone_visits": None,
            "main_weather_id": "rogue_6_weather_1_a",
            "sub_weather_id": None,
            "in_weather": True,
            "is_weather_source": False,
            "variations": ["variation_1"],
            "developments": ["rogue_6_outbuff_1"],
        }
        self.configuration["roguelike"]["topic_options"]["exploration"] = value
        return value

    def test_ordinary_region_rejects_utopia_and_portal_allows_one(self):
        value = self.exploration()
        with self.assertRaisesRegex(ConfigurationError, "黑潭"):
            self.freeze()
        value["zone_id"] = self.catalog.data["extensions"]["exploration"][
            "portal_zone_ids"
        ][0]
        self.freeze()
        value.update(zone_id=None, region_kind="portal")
        self.freeze()
        value["zone_id"] = "zone_4"
        with self.assertRaisesRegex(ConfigurationError, "区域类型"):
            self.freeze()
        value["zone_id"] = None
        value["variations"] = ["variation_1", "variation_2"]
        with self.assertRaisesRegex(ConfigurationError, "只能选择一个"):
            self.freeze()

    def test_weather_phase_follows_difficulty_without_changing_settled_state(self):
        value = self.exploration()
        value.update(variations=[], difficulty_id="2:12", normal_zone_visits=3)
        before = copy.deepcopy(self.configuration)
        for grade, suffix in [
            (2, "a"),
            (5, "a"),
            (6, "b"),
            (11, "b"),
            (12, "c"),
            (16, "c"),
        ]:
            value["difficulty_id"] = f"2:{grade}"
            actual = self.freeze()["roguelike"]
            self.assertEqual(
                actual["exploration"]["main_weather_id"], f"rogue_6_weather_1_{suffix}"
            )
            for field in ("hp", "max_hp", "gold", "shield"):
                self.assertEqual(actual[field], before["roguelike"][field])
            self.assertEqual(value["main_weather_id"], "rogue_6_weather_1_a")
        value.update(difficulty_id="2:1")
        with self.assertRaisesRegex(ConfigurationError, "实托邦"):
            self.freeze()
        value.update(
            difficulty_id="2:5",
            main_weather_id=None,
            in_weather=False,
            sub_weather_id="rogue_6_subweather_1",
        )
        with self.assertRaisesRegex(ConfigurationError, "方针"):
            self.freeze()

    def test_manual_stage_background_combination_preserves_choices(self):
        self.exploration()
        self.configuration["roguelike"]["topic_options"]["exploration"][
            "variations"
        ] = []
        self.configuration["stage_id"] = "ro6_b_7"
        before = copy.deepcopy(self.configuration)
        # 出现条件未知时允许组合；资源准备仍须核对实际隐藏波次。
        support = validate_configuration(self.configuration, self.catalog)
        self.assertTrue(support["input_mapping_ready"])
        self.assertEqual(self.configuration, before)
        with tempfile.TemporaryDirectory(dir=self.temporary_root) as directory:
            path = Path(directory) / "exploration.json"
            save_json(path, self.configuration)
            restored, _ = load_json(path)
        self.assertEqual(restored, before)
        self.assertEqual(
            self.freeze()["roguelike"]["exploration"],
            before["roguelike"]["topic_options"]["exploration"],
        )

    def test_exploration_rejects_wrong_identities_and_coordinate_types(self):
        for field, value in [
            ("difficulty_id", "3"),
            ("floor", 0),
            ("zone_index", -1),
            ("normal_zone_visits", True),
            ("main_weather_id", "variation_1"),
            ("variations", ["rogue_6_weather_1_a"]),
            ("developments", ["rogue_6_outbuff_1", "rogue_6_outbuff_1"]),
            ("in_weather", 1),
        ]:
            with self.subTest(field=field):
                self.exploration()[field] = value
                with self.assertRaisesRegex(ConfigurationError, field):
                    validate_configuration(self.configuration, self.catalog)

    def test_exploration_zero_false_and_unknown_are_not_interchanged(self):
        value = self.exploration()
        value.update(
            zone_index=0, normal_zone_visits=0, in_weather=False, variations=[]
        )
        support = validate_configuration(self.configuration, self.catalog)
        self.assertTrue(support["input_mapping_ready"])
        frozen = self.freeze()["roguelike"]["exploration"]
        self.assertEqual(frozen["zone_index"], 0)
        self.assertIs(frozen["in_weather"], False)
        self.assertIsNone(frozen["sub_weather_id"])

    def test_legacy_exploration_omission_does_not_assert_a_neutral_background(self):
        self.configuration["roguelike"]["topic_options"].pop("exploration", None)
        self.assertNotIn("exploration", self.freeze()["roguelike"])
        self.configuration["roguelike"]["topic_options"]["exploration"] = None
        self.assertIsNone(self.freeze()["roguelike"]["exploration"])
        self.assertTrue(
            validate_configuration(self.configuration, self.catalog)[
                "input_mapping_ready"
            ]
        )

    def test_repeatable_reserve_operators_support_multiple_instances_and_indexed_targets(
        self,
    ):
        reserve = {
            "id": "char_505_rcast",
            "template_id": None,
            "phase": 0,
            "level": 30,
            "potential": 1,
            "trust": 0,
            "skill_index": None,
            "skill_level": 1,
            "mastery": 0,
            "module": None,
        }
        self.configuration["operators"] = [
            copy.deepcopy(reserve),
            copy.deepcopy(reserve),
        ]
        rogue = self.configuration["roguelike"]
        relic_key = "rogue_6_relic_legacy_52"
        rogue["relics"] = [{"id": relic_key, "layer": 0}]
        buff_key = next(iter(self.catalog.data["theme_inputs"]["charBuffData"]))

        rogue["entry"]["char_buffs"] = [
            {"id": buff_key, "operators": ["char_505_rcast"]}
        ]
        self.rejected("在编队中存在多个实例")
        rogue["entry"]["char_buffs"] = [
            {
                "id": buff_key,
                "operators": ["char_505_rcast"],
                "operator_indices": [1],
            }
        ]
        rogue["entry"]["random_targets"] = [
            {
                "relic_id": relic_key,
                "operators": ["char_505_rcast"],
                "operator_indices": [0],
            }
        ]
        rogue["topic_options"]["emergency_operators"] = [
            "char_505_rcast",
            "char_505_rcast",
        ]
        frozen = self.freeze()
        self.assertEqual(len(frozen["operators"]), 2)
        self.assertTrue(all(op["skill_index"] == -1 for op in frozen["operators"]))
        self.assertEqual(
            frozen["roguelike"]["entry"]["char_buffs"][0]["operator_indices"], [1]
        )
        self.assertEqual(
            frozen["roguelike"]["entry"]["random_targets"][0]["operator_indices"], [0]
        )
        self.assertEqual(
            frozen["roguelike"]["entry"]["emergency_operators"],
            ["char_505_rcast", "char_505_rcast"],
        )

        rogue["topic_options"]["emergency_operators"] = ["char_505_rcast"] * 3
        self.rejected("重复绑定同一干员")
        rogue["topic_options"]["emergency_operators"] = []
        rogue["entry"]["char_buffs"] = [
            {
                "id": buff_key,
                "operators": ["char_505_rcast", "char_505_rcast"],
                "operator_indices": [0, 0],
            }
        ]
        self.rejected("重复")
        rogue["entry"]["char_buffs"] = []
        fang = default_configuration(self.catalog)["operators"][0]
        self.configuration["operators"] = [copy.deepcopy(fang), copy.deepcopy(fang)]
        self.rejected("重复配置同一基础干员")


if __name__ == "__main__":
    unittest.main()
