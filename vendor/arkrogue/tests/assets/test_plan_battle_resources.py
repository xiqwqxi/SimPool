"""Check selection boundaries and dependency/identity failures without Unity."""

import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from arkrogue.core.wire_ids import BATTLE_INPUT_SCHEMA

from arkrogue.core.client_version import VERSION
from arkrogue.core.errors import DomainError
from arkrogue.assets.planning.consumers import (
    FIXED_ACTION_RESOURCES,
    FIXED_COMPONENT_RESOURCES,
)
from arkrogue.assets.planning.planner import (
    Materials,
    ObjectReader,
    Planner,
    ResourceIndex,
    TABLE_STEMS,
    close_planning_cache,
    plan_snapshot,
    planning_environment,
    sha256,
)
from arkrogue.materials.verification import FileVerifier
from arkrogue.assets.planning.references import open_reference_index
from arkrogue.assets.conversion.battle_prep import atomic_json, merge_plans
from arkrogue.assets.conversion.selection import (
    fix_selected_sources,
    selected_file_records,
)
from arkrogue.materials.inventory import files_digest, merged_manifest
from arkrogue.assets.conversion.player_builder import (
    BOOTSTRAP_TABLES,
    select_content_rows,
    selection_digest,
)

TEST_ROOT = Path(__file__).resolve().parents[2] / ".local/staging/planner-tests"


def temporary_directory():
    TEST_ROOT.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=TEST_ROOT)


def plan_fixture_features(planner):
    rogue = planner.snapshot["roguelike"]
    topic_id = rogue.get("topic_id", "rogue_6")
    relics, squad = rogue["relics"], rogue.get("squad")
    extra = rogue.get("topic_entry", {}).get("extra_buffs", [])
    items = {row["id"]: {"type": 9} for row in relics}
    if squad:
        items[squad["id"]] = {"type": 12}
    definitions = {
        row["id"]: {"buffs": row.get("features", [])}
        for row in [*relics, *([squad] if squad else []), *extra]
    }
    topic = {"details": {topic_id: {"items": items, "relics": definitions}}}
    with patch(
        "arkrogue.assets.planning.effects.read_topic_for_resources",
        return_value=(topic, {}),
    ):
        planner.features(planner.battle_features())


class ResourcePlanningTests(unittest.TestCase):
    def test_sprite_hub_selects_original_key_without_case_sensitivity(self):
        name = "arts/charavatars/avatar_hub"
        asset = {"id": 1}
        objects = Mock()
        objects.locate.return_value.read_typetree.return_value = {
            "_keys": ["char_test_littlepony#1"],
            "_values": ["arts/test/avatar"],
        }
        planner = Planner({}, {}, None, None, objects, Path("unused"), "unused")
        planner.roots[name] = asset
        planner.add = Mock()

        planner.hub(name, "char_test_littlePony#1", "operator avatar")

        self.assertFalse(planner.issues)
        planner.add.assert_called_with(
            "arts/test/avatar", f"operator avatar; {name}[char_test_littlePony#1]"
        )

    def test_asset_scan_uses_typed_card_plugin_and_effect_fields(self):
        source = "test.prefab"
        rows = [
            (
                "Torappu.Battle.PeriodModifySharedDataBbTalent",
                {"_cardEffectPluginName": "card_plugin"},
            ),
            (
                "Torappu.Battle.Kalts2StatesRecorder",
                {"_deckEffectBuffKey": "buff_identifier"},
            ),
            (
                "Torappu.Battle.CharacterSkinHooker",
                {"_replaceEffectPairs": [{"fromEffect": "lookup", "toEffect": "skin"}]},
            ),
            (
                "Torappu.Battle.CharacterSkinHooker",
                {
                    "_useFakeProjectile": False,
                    "_fakeProjectileConfigs": [
                        {
                            "originProjectileKey": "incoming",
                            "graphicProjectileKey": "visible",
                            "logicProjecitleKey": "logic",
                        },
                        {"graphicProjectileKey": "", "logicProjecitleKey": "second"},
                    ],
                },
            ),
            (
                "Torappu.Battle.Abilities.UberEffectEmitter",
                {
                    "_castEffects": [
                        {"_directionType": 0, "_effects": ["default", "unused"]},
                        {"_directionType": 1, "_effects": ["left", "right"]},
                    ],
                    "_hitEffects": [
                        {"_directionType": 0, "_effects": ["hit", "unused_hit"]},
                    ],
                },
            ),
            ("Torappu.Battle.Effects.PauseAnotherEffect", {"_effect": "existing"}),
            (
                "Torappu.Battle.WangStoneTriggerManager",
                {
                    "_triggeredEffectShowStatus": "onTriggerEffectShow",
                    "_triggeredLineEffectKey": "wang_stone_line",
                },
            ),
        ]
        objects = Mock()
        objects.graph.return_value = [
            (idx, "MonoBehaviour", data) for idx, (_, data) in enumerate(rows)
        ]
        objects.component_class.side_effect = [name for name, _ in rows]
        planner = Planner({}, {}, None, None, objects, Path("unused"), "unused")

        result = planner.scan_asset(source, {}, False)

        self.assertTrue(result["complete"])
        self.assertEqual(
            [(kind, target) for kind, target, _ in result["references"]],
            [
                ("card_effect_plugin", "card_plugin"),
                ("effect", "skin"),
                ("projectile", "visible"),
                ("projectile", "logic"),
                ("projectile", "second"),
                ("effect", "hit"),
                ("effect", "default"),
                ("effect", "left"),
                ("effect", "right"),
                ("effect", "wang_stone_line"),
            ],
        )

    def test_skill_scan_routes_the_fire_rain_system_from_its_fieldless_component(self):
        source = "battle/prefabs/[uc]skills/skchr_oxi_3"
        asset = {"original_path": "dyn/" + source + ".prefab"}
        behaviour = {"m_Name": "", "m_Script": {"m_FileID": 1, "m_PathID": 10}}
        objects = Mock()
        objects.graph.return_value = [
            (1, "MonoBehaviour", behaviour),
            (2, "MonoBehaviour", behaviour),
        ]
        objects.component_class.side_effect = [
            "Torappu.Battle.OxiFireRainSlotBehaviour",
            "Torappu.Battle.OtherBehaviour",
        ]
        planner = Planner({}, {}, None, None, objects, Path("unused"), "unused")
        planner.roots[source] = asset
        planner.pending.append(source)
        planner.add = Mock()

        planner.scan()

        self.assertFalse(planner.issues)
        planner.add.assert_called_once_with(
            "battle/prefabs/[uc]envsystems/env_051_oxi_fire_rain_slot", source
        )

    def test_character_scan_merges_fixed_resources_and_serialized_fields(self):
        source = "battle/prefabs/characters/char_2027_wang"
        behavior = "Torappu.Battle.Abilities.WangVisualStoneCtrlAbility"
        objects = Mock()
        objects.graph.return_value = [
            (
                1,
                "MonoBehaviour",
                {
                    "m_Script": {"m_FileID": 1, "m_PathID": 10},
                    "_envSystemId": "configured_stone_trigger",
                },
            ),
        ]
        objects.component_class.return_value = behavior
        planner = Planner({}, {}, None, None, objects, Path("unused"), "unused")

        with patch.dict(
            FIXED_COMPONENT_RESOURCES, {behavior: (("effect", "test_effect"),)}
        ):
            result = planner.scan_asset(source, {}, False)

        self.assertTrue(result["complete"])
        self.assertEqual(
            result["references"],
            [
                ["effect", "test_effect", source],
                ["environment", "configured_stone_trigger", source],
            ],
        )

    def test_fever_actions_use_serialized_key_or_constructor_default(self):
        planner = Planner({}, {}, None, None, Mock(), Path("unused"), "unused")
        planner.add = Mock()
        ensure = "Torappu.Battle.Action.Nodes+EnsureFeverSystem, Assembly-CSharp"
        planner.consume_templates(
            [
                {"$type": ensure},
                {
                    "$type": "Torappu.Battle.Action.Nodes+TryActiveFeverIfFull",
                    "_feverKey": "configured_fever",
                },
                {"$type": ensure, "_feverKey": ""},
            ],
            "fever template",
        )

        self.assertEqual(
            planner.add.call_args_list,
            [
                call("battle/prefabs/[uc]envsystems/env_033_fever", "fever template"),
                call(
                    "battle/prefabs/[uc]envsystems/configured_fever", "fever template"
                ),
            ],
        )

    def test_cast_skill_with_cost_selects_trap_panel_cost_hud_plugin(self):
        source = "battle/prefabs/[uc]skills/skchr_catap2_1"
        behaviour = {"m_Name": "", "m_Script": {"m_FileID": 1, "m_PathID": 10}}
        objects = Mock()
        objects.graph.return_value = [
            (1, "MonoBehaviour", behaviour),
            (2, "MonoBehaviour", behaviour),
        ]
        objects.component_class.side_effect = [
            "Torappu.Battle.CastSkillWithCost",
            "Torappu.Battle.CastSkillForTrapGarage",
        ]
        planner = Planner({}, {}, None, None, objects, Path("unused"), "unused")
        planner.roots[source] = {"original_path": "dyn/" + source + ".prefab"}
        planner.pending.append(source)
        planner.add = Mock()

        planner.scan()

        self.assertFalse(planner.issues)
        self.assertEqual(
            planner.add.call_args_list,
            [
                call(
                    "arts/ui/[uc]battlecommon/ui_battle_plugin/hudplugins/trap_panel_cost",
                    source,
                ),
                call(
                    "arts/ui/[uc]battlecommon/ui_battle_plugin/hudplugins/trap_panel_cost",
                    source,
                ),
            ],
        )

    def test_event_managers_use_component_resources(self):
        source = "battle/prefabs/[uc]envsystems/env_act44side_level_ctrl"
        rows = [
            (
                "Torappu.Battle.Act44SideBattleManager",
                {
                    "_cardBuffEffectPluginKey": "plugin_act44side_rushtime_effect",
                    "_screenEffectKey": "map_064_screen_01",
                },
            ),
            (
                "Torappu.Battle.Act46SideBattleManager",
                {
                    "_edgeLineRendererEffectKey": "map_067_xian_01",
                    "_addSpEffectKey": "trap_xdice1_start_02",
                    "_avalancheFxKeys": ["map_067_xue_01_1", ""],
                },
            ),
        ]
        objects = Mock()
        objects.graph.return_value = [
            (
                idx,
                "MonoBehaviour",
                {"m_Script": {"m_FileID": 1, "m_PathID": 10}, **data},
            )
            for idx, (_, data) in enumerate(rows, 1)
        ]
        objects.component_class.side_effect = [name for name, _ in rows]
        planner = Planner({}, {}, None, None, objects, Path("unused"), "unused")

        result = planner.scan_asset(source, {}, False)

        self.assertTrue(result["complete"])
        self.assertEqual(
            [(kind, target) for kind, target, _ in result["references"]],
            [
                ("card_effect_plugin", "plugin_act44side_rushtime_effect"),
                ("effect", "map_064_screen_01"),
                ("effect", "map_067_xian_01"),
                ("effect", "trap_xdice1_start_02"),
                ("effect", "map_067_xue_01_1"),
            ],
        )

    def test_trigger_env_and_fixed_actions_follow_runtime_conditions(self):
        planner = Planner({}, {}, None, None, Mock(), Path("unused"), "unused")
        planner.add = Mock()
        fixed_action = "Torappu.Battle.Action.Nodes+FixedTestAction"

        with patch.dict(
            FIXED_ACTION_RESOURCES, {fixed_action: (("effect", "fixed_fx"),)}
        ):
            planner.consume_templates(
                [
                    {
                        "$type": "Torappu.Battle.Action.Nodes+TriggerEnvSystem",
                        "_envKey": "env_043_stone_trigger",
                        "_tryRuntimeLoad": False,
                    },
                    {
                        "$type": "Torappu.Battle.Action.Nodes+TriggerEnvSystem",
                        "_envKey": "env_043_stone_trigger",
                        "_tryRuntimeLoad": True,
                    },
                ],
                "action template",
            )
            from arkrogue.assets.planning.consumers import action_resources

            self.assertEqual(
                action_resources({"$type": fixed_action}), [("effect", "fixed_fx")]
            )

        planner.add.assert_called_once_with(
            "battle/prefabs/[uc]envsystems/env_043_stone_trigger", "action template"
        )

    def test_asset_scan_selects_projectiles_from_typed_arrays(self):
        objects = Mock()
        objects.graph.return_value = [
            (
                1,
                "MonoBehaviour",
                {
                    "_projectileKey": "default_projectile",
                    "_extraProjectileKeys": ["extra_projectile", ""],
                },
            ),
            (2, "MonoBehaviour", {"_projectileKeys": ["preload"]}),
            (
                3,
                "MonoBehaviour",
                {
                    "_cruiseProjectileKeys": ["cruise"],
                    "_funnelProjectileKeys": ["funnel"],
                },
            ),
            (4, "MonoBehaviour", {"_projectileKeys": ["on_hit"]}),
            (5, "MonoBehaviour", {"_extraProjectileKeys": ["unrelated_identifier"]}),
            (
                6,
                "MonoBehaviour",
                {
                    "_projectileKey": "charge",
                    "_exProjectileKey": "extra_charge",
                    "_extraProjectileKeys": ["inherited"],
                },
            ),
        ]
        objects.component_class.side_effect = [
            "Torappu.Battle.Abilities.RangedAttack",
            "Torappu.Battle.Abilities.ExtraAbilityPreloads",
            "Torappu.Battle.Abilities.Whitw2Skill3FunnelRangedAttack",
            "Torappu.Battle.Projectiles.GdglowHitBehaviour",
            "Example.OtherComponent",
            "Torappu.Battle.Abilities.ExChargeRangedAttack",
        ]
        planner = Planner({}, {}, None, None, objects, Path("unused"), "unused")

        result = planner.scan_asset("test.prefab", {}, False)

        self.assertTrue(result["complete"])
        self.assertCountEqual(
            [(kind, target) for kind, target, _ in result["references"]],
            [
                ("projectile", "default_projectile"),
                ("projectile", "extra_projectile"),
                ("projectile", "preload"),
                ("projectile", "cruise"),
                ("projectile", "funnel"),
                ("projectile", "on_hit"),
                ("projectile", "charge"),
                ("projectile", "extra_charge"),
                ("projectile", "inherited"),
            ],
        )

    def test_token_skill_icon_uses_active_selected_level_and_icon_override(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.route = Mock()
        planner.add = Mock()
        hub_name = "arts/skills/hub_skillicon"
        hub_asset = {"id": 1}
        planner.roots[hub_name] = hub_asset
        planner.hub_entry = Mock(return_value="spritepack/skill_icons")
        planner.table = Mock(
            return_value={
                "device_skill": {
                    "iconId": "shared_device",
                    "levels": [
                        {"name": "passive", "skillType": 0, "prefabId": "passive"},
                        {"name": "manual", "skillType": 2, "prefabId": "manual"},
                    ],
                }
            }
        )
        planner.skill("device_skill", "token", level=1)
        planner.hub_entry.assert_not_called()
        planner.skill("device_skill", "token", level=2)
        planner.hub_entry.assert_called_once_with(
            hub_name, "skill_icon_shared_device", hub_asset
        )
        self.assertEqual(
            planner.add.call_args_list,
            [
                call(hub_name, "token"),
                call(
                    "spritepack/skill_icons",
                    f"token; {hub_name}[skill_icon_shared_device]",
                ),
            ],
        )

    def test_asset_scan_follows_child_projectiles_from_serialized_actions(self):
        action = {
            "$type": "Torappu.Battle.Action.Nodes+EmitProjectileFromProjectile",
            "_projectileKey": "child_projectile",
            "_emitOffsetBbKey": "emit_offset",
        }
        unrelated = {
            "$type": "Torappu.Battle.Action.Nodes+AlwaysNext",
            "_projectileKey": "unrelated_identifier",
        }
        objects = Mock()
        objects.graph.return_value = [
            (
                1,
                "MonoBehaviour",
                {"_actions": {"SerializedState": json.dumps([action, unrelated])}},
            )
        ]
        planner = Planner({}, {}, None, None, objects, Path("unused"), "unused")

        result = planner.scan_asset("parent_projectile.prefab", {}, False)

        self.assertTrue(result["complete"])
        self.assertEqual(
            result["references"],
            [["projectile", "child_projectile", "parent_projectile.prefab"]],
        )

    def test_derived_child_projectile_stop_effect_skips_issue_only_when_targetless(
        self,
    ):
        parent = "battle/prefabs/[uc]projectiles/parent_projectile"
        child_key = "child_range_projectile"
        child = f"battle/prefabs/[uc]projectiles/{child_key}"
        emit_action = {
            "$type": "Torappu.Battle.Action.Nodes+EmitProjectileFromProjectile",
            "_projectileKey": child_key,
        }
        stop_action = {
            "$type": "Torappu.Battle.Action.Nodes+CreateEffect",
            "_targetType": "TARGET",
            "_effectKey": "",
        }
        graphs = {
            parent: [
                (
                    1,
                    "MonoBehaviour",
                    {"_actions": {"SerializedState": json.dumps([emit_action])}},
                )
            ],
            child: [
                (10, "MonoBehaviour", {"_lifeTime": 0.1}),
                (11, "MonoBehaviour", {"_onlyCheckHitWhenStop": 1}),
                (
                    12,
                    "MonoBehaviour",
                    {
                        "_ev": 3,
                        "_overwriteActions": 1,
                        "_actions": {"SerializedState": json.dumps([stop_action])},
                    },
                ),
            ],
            "direct_emitter.prefab": [
                (20, "MonoBehaviour", {"_projectileKey": child_key}),
            ],
        }
        classes = {
            (parent, 1): "Torappu.Battle.Projectiles.ProjectileActionBehaviour",
            (child, 10): "Torappu.Battle.SimpleProjectile",
            (child, 11): "Torappu.Battle.Projectiles.SelectorHitBehaviour",
            (child, 12): "Torappu.Battle.Projectiles.ProjectileActionBehaviour",
            ("direct_emitter.prefab", 20): "Torappu.Battle.Abilities.RangedAttack",
        }
        objects = SimpleNamespace(
            graph=lambda asset: graphs[asset["name"]],
            component_class=lambda asset, path_id, _data: classes[
                (asset["name"], path_id)
            ],
        )

        def make_planner():
            index = Mock()
            index.asset.side_effect = lambda name: {
                "name": name,
                "original_path": f"{name}.prefab",
                "bundle_id": 1,
            }
            planner = Planner({}, {}, index, None, objects, Path("unused"), "unused")
            planner.add(parent, "root")
            return planner

        derived_only = make_planner()
        derived_only.scan()
        self.assertEqual(derived_only.issues, [])

        with_direct_source = make_planner()
        with_direct_source.add("direct_emitter.prefab", "root")
        with_direct_source.scan()
        self.assertEqual(len(with_direct_source.issues), 1)
        self.assertEqual(with_direct_source.issues[0]["subject"], child)

        graphs[child][1] = (11, "MonoBehaviour", {"_onlyCheckHitWhenStop": 0})
        hits_before_stop = make_planner()
        hits_before_stop.scan()
        self.assertEqual(len(hits_before_stop.issues), 1)
        self.assertEqual(hits_before_stop.issues[0]["subject"], child)

    def test_range_spawn_in_serialized_action_uses_the_configured_token_instance(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.token = Mock()
        action = {
            "$type": "Torappu.Battle.Action.Nodes+SpawnTokenOnRangeTileWithCondition",
            "_tokenToSpawn": {
                "inst": {"characterKey": "test_device", "phase": "PHASE_1"},
                "skillIndex": 1,
                "mainSkillLvl": 4,
            },
        }
        planner.consume_serialized_actions(
            {"SerializedState": json.dumps([action])}, "projectile on-hit action"
        )
        planner.token.assert_called_once_with(
            "test_device", "projectile on-hit action", 1, skill_index=1, skill_level=4
        )
        self.assertEqual(planner.issues, [])

    def test_target_spawn_in_serialized_action_selects_token_and_tile_effect(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.token = Mock()
        planner.route = Mock()
        action = {
            "$type": "Torappu.Battle.Action.Nodes+SpawnTokenOnTargetTileWithCondition",
            "_tokenToSpawn": {
                "inst": {"characterKey": "test_device", "phase": "PHASE_1"},
                "skillIndex": 1,
                "mainSkillLvl": 4,
            },
            "_tileEffect": "test_tile_effect",
        }
        planner.consume_serialized_actions(
            {"SerializedState": json.dumps([action])}, "spawn action"
        )
        planner.token.assert_called_once_with(
            "test_device", "spawn action", 1, skill_index=1, skill_level=4
        )
        planner.route.assert_called_once_with(
            "effect", "test_tile_effect", "spawn action"
        )
        self.assertEqual(planner.issues, [])

    def test_serialized_runtime_ui_plugin_loads_only_on_add(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.add = Mock()
        action = {
            "$type": "Torappu.Battle.Action.Nodes+AddOrRemoveRuntimeUIPlugin",
            "_name": "plugin_cost_imprison",
            "_isRemove": False,
        }
        planner.consume_serialized_actions(
            {"SerializedState": json.dumps([action, {**action, "_isRemove": True}])},
            "projectile action",
        )
        planner.add.assert_called_once_with(
            "arts/ui/[uc]battlecommon/ui_battle_plugin/plugin_cost_imprison",
            "projectile action",
        )
        self.assertEqual(planner.issues, [])

    def test_serialized_action_buff_reads_wrapped_blackboard_and_continues_graph(self):
        source = "test.prefab"
        action = {
            "$type": "Torappu.Battle.Action.Nodes+CreateBuff, Assembly-CSharp",
            "_buff": {
                "templateKey": "test_damage",
                "blackboard": {
                    "$type": "Torappu.Blackboard",
                    "$content": [
                        {"key": "base_atk_scale", "value": 1, "valueStr": None},
                        {"key": "effect", "value": 0, "valueStr": "test_hit"},
                    ],
                },
            },
        }
        next_action = {
            "$type": "Torappu.Battle.Action.Nodes+CreateEffect",
            "_effectKey": "test_followup",
        }
        objects = SimpleNamespace(
            graph=lambda _: [
                (
                    1,
                    "MonoBehaviour",
                    {"_extraActions": {"SerializedState": json.dumps([action])}},
                ),
                (2, "MonoBehaviour", {"SerializedState": json.dumps([next_action])}),
            ]
        )
        planner = Planner({}, {}, None, None, objects, Path("unused"), "unused")
        planner.templates = {"test_damage": {"start": {"$type": next_action["$type"]}}}

        result = planner.scan_asset(source, {}, False)

        self.assertTrue(result["complete"])
        self.assertEqual(
            result["references"],
            [
                ["template", "test_damage", source],
                ["effect", "test_hit", source],
                ["effect", "test_followup", source],
            ],
        )

    def test_peak_performance_uses_fixed_inline_database_and_derived_effect_inputs(
        self,
    ):
        buffs = [
            {
                "buffKey": "unit_peak",
                "templateKey": "peak_performance",
                "blackboard": [{"key": "effect", "valueStr": "direct_effect"}],
            },
            {
                "buffKey": "peak_performance[inf]",
                "templateKey": "empty",
                "loadFromDB": 1,
                "blackboard": [{"key": "Effect", "valueStr": "database_effect"}],
            },
            {
                "buffKey": "wrapper_peak",
                "templateKey": "humus_s_2[peak]",
                "blackboard": {
                    "$type": "Torappu.Blackboard",
                    "$content": [
                        {
                            "key": "peak_performance.effect",
                            "valueStr": "derived_effect",
                        },
                        {"key": "effect", "valueStr": "other_effect"},
                    ],
                },
            },
            {
                "buffKey": "unrelated_buff",
                "templateKey": "empty",
                "blackboard": [{"key": "effect", "valueStr": "other_effect"}],
            },
        ]
        objects = SimpleNamespace(
            graph=lambda _: [(1, "MonoBehaviour", {"_buffs": buffs})]
        )
        planner = Planner({}, {}, None, None, objects, Path("unused"), "unused")
        planner.templates = {"peak_performance": {}, "humus_s_2[peak]": {}, "empty": {}}

        result = planner.scan_asset("test.prefab", {}, False)

        self.assertTrue(result["complete"])
        self.assertEqual(
            [key for kind, key, _ in result["references"] if kind == "effect"],
            ["direct_effect", "database_effect", "derived_effect"],
        )
        self.assertIn(
            ["buff", "peak_performance[inf]", "test.prefab"], result["references"]
        )

    def test_serialized_buff_effect_uses_inline_value_or_replaces_database_record(self):
        node_type = "Torappu.Battle.Action.Nodes+CreateNoSourceBuff"
        nodes = [
            {
                "$type": node_type,
                "_buff": {
                    "buffKey": "inline_buff",
                    "templateKey": "empty",
                    "overrideEffectKey": "inline_effect",
                },
            },
            {
                "$type": node_type,
                "_buff": {
                    "buffKey": "database_buff",
                    "templateKey": "empty",
                    "loadFromDB": True,
                    "overrideEffectKey": "replaced_effect",
                },
            },
        ]
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.templates = {"empty": {}}
        emit = Mock()

        planner.consume_serialized_actions(
            {"SerializedState": json.dumps(nodes)}, "env action", emit
        )

        self.assertIn(
            call("effect", "inline_effect", "env action"), emit.call_args_list
        )
        self.assertIn(call("buff", "database_buff", "env action"), emit.call_args_list)
        self.assertNotIn(
            call("effect", "replaced_effect", "env action"), emit.call_args_list
        )

    def test_buff_override_action_preserves_preload_and_requires_written_effect(self):
        action = {
            "$type": "Torappu.Battle.Action.Nodes+CreateBuffWithOverrideEffect, Assembly-CSharp",
            "_effectKey": "written_effect",
            "_buff": {
                "buffKey": "replaced_buff",
                "templateKey": "empty",
                "overrideEffectKey": "old_effect",
            },
        }
        objects = SimpleNamespace(
            graph=lambda _: [(1, "MonoBehaviour", {"inline": action})]
        )
        planner = Planner({}, {}, None, None, objects, Path("unused"), "unused")
        planner.templates = {"empty": {}}

        result = planner.scan_asset("test.prefab", {}, False)

        references = [(kind, key) for kind, key, _ in result["references"]]
        self.assertCountEqual(
            references,
            [
                ("effect", "written_effect"),
                ("effect_preload", "old_effect"),
                ("template", "empty"),
            ],
        )

    def test_environment_rune_registers_each_additional_bgm_bank(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.route = Mock()
        board = [
            {"key": "key", "valueStr": "test_environment"},
            {
                "key": "extra_load_bgm",
                "valueStr": "battle.ON_GAME_READY.a|battle.ON_GAME_READY.b",
            },
        ]
        planner.preload_rune_resources(
            {"key": "env_system_new", "blackboard": board}, "filtered environment rune"
        )
        self.assertEqual(planner.required_audio_banks, set())
        planner.runes(
            [("environment rune", {"key": "env_system_new", "blackboard": board})]
        )
        planner.route.assert_called_with(
            "environment", "test_environment", "environment rune"
        )
        self.assertEqual(
            planner.required_audio_banks,
            {"battle.ON_GAME_READY.a", "battle.ON_GAME_READY.b"},
        )

    def test_topic_effect_references_use_original_buffs_and_report_the_input_path(self):
        rogue = {
            "topic_id": "rogue_2",
            "relics": [
                {"id": "relic", "layer": 0},
                {"id": "relic", "layer": 2, "features": [{"key": "forged"}]},
            ],
            "squad": {"id": "squad", "layer": 1},
            "entry": {
                "char_buffs": [{"id": "operator", "features": [{"key": "input"}]}]
            },
            "topic_entry": {
                "extra_buffs": [{"id": "dice", "layer": 1, "features": []}],
                "outer_buffs": [{"key": "outer"}],
            },
        }
        topic = {
            "details": {
                "rogue_2": {
                    "items": {"relic": {"type": 9}, "squad": {"type": 12}},
                    "relics": {
                        key: {"buffs": [{"key": key}]}
                        for key in ("relic", "squad", "dice")
                    },
                }
            }
        }
        planner = Planner(
            {"roguelike": rogue}, {}, None, None, None, Path("unused"), "unused"
        )
        with patch(
            "arkrogue.assets.planning.effects.read_topic_for_resources",
            return_value=(topic, {}),
        ):
            self.assertEqual(
                [item["features"][0]["key"] for item in planner.battle_features()],
                ["relic", "relic", "squad", "input", "dice", "outer"],
            )
            self.assertEqual([item["layer"] for item in rogue["relics"]], [0, 2])
            for row, invalid, path in (
                (rogue["relics"][1], "squad", "/roguelike/relics/1/id"),
                (rogue["squad"], "relic", "/roguelike/squad/id"),
                (
                    rogue["topic_entry"]["extra_buffs"][0],
                    "missing",
                    "/roguelike/topic_entry/extra_buffs/0/id",
                ),
            ):
                with self.subTest(path=path), patch.dict(row, id=invalid):
                    with self.assertRaises(DomainError) as raised:
                        planner.battle_features()
                    self.assertEqual(raised.exception.path, path)
                    self.assertEqual(raised.exception.phase, "planning")
                    self.assertEqual(
                        raised.exception.code, "content.topic_effect_reference_invalid"
                    )
            with patch.dict(rogue["squad"], relic_id="squad"):
                self.assertEqual(planner.battle_features()[2]["id"], "squad")
            with patch.dict(rogue["squad"], relic_id="relic"):
                with self.assertRaises(DomainError) as raised:
                    planner.battle_features()
                self.assertEqual(raised.exception.path, "/roguelike/squad/relic_id")

    def test_random_relic_targets_validate_signed_effect_and_instance_before_start(
        self,
    ):
        first = {
            "relic_id": "relic",
            "relic_index": 0,
            "feature_index": 0,
            "feature_key": "char_random_target_attribute",
            "operators": ["first"],
        }
        second = {**first, "relic_index": 1, "operators": ["second"]}
        rogue = {
            "topic_id": "rogue_6",
            "relics": [{"id": "relic", "layer": 1}] * 2,
            "entry": {"random_targets": [second, first]},
        }
        topic = {
            "details": {
                "rogue_6": {
                    "items": {"relic": {"type": 9}},
                    "relics": {"relic": {"buffs": [{"key": first["feature_key"]}]}},
                }
            }
        }
        planner = Planner(
            {"roguelike": rogue, "operators": [{"id": "first"}, {"id": "second"}]},
            {},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        with patch(
            "arkrogue.assets.planning.effects.read_topic_for_resources",
            return_value=(topic, {}),
        ):
            self.assertEqual(len(planner.battle_features()), 2)
            for changes, field in (
                ({"relic_index": 2}, "relic_index"),
                ({"relic_id": "other"}, "relic_id"),
                ({"feature_index": 1}, "feature_index"),
                ({"feature_key": "layer_char_random_target_attribute"}, "feature_key"),
                ({"relic_index": 1}, "feature_index"),
                ({"operators": []}, "operators"),
                ({"operators": ["absent"]}, "operators/0"),
            ):
                with self.subTest(changes=changes), patch.dict(first, changes):
                    with self.assertRaises(DomainError) as raised:
                        planner.battle_features()
                    self.assertEqual(
                        raised.exception.code, "content.relic_target_invalid"
                    )
                    self.assertEqual(raised.exception.phase, "planning")
                    self.assertEqual(
                        raised.exception.path,
                        "/roguelike/entry/random_targets/1/" + field,
                    )

    def test_level_story_plans_script_and_original_avg_reset_resources(self):
        planner = Planner(
            {},
            {},
            SimpleNamespace(asset=lambda name: {"logical_name": name}),
            None,
            None,
            Path("unused"),
            "unused",
        )
        planner.level_stories(
            {
                "waves": [
                    {
                        "fragments": [
                            {
                                "actions": [
                                    {"actionType": 0, "key": "enemy_1007_slime_2"},
                                    {
                                        "actionType": 2,
                                        "key": "obt/tutorial/level/main_01-07",
                                    },
                                ]
                            }
                        ]
                    }
                ]
            }
        )
        self.assertEqual(
            set(planner.roots),
            {
                "gamedata/story/obt/tutorial/level/main_01-07",
                "ui/[uc]common/cutin_controller",
                "premain/[pack]premainpanel/video_player",
            },
        )

    def test_battle_dialogue_plans_original_panel_and_command_dependencies(self):
        scripts = {
            "gamedata/story/first": (
                '[header(actId="sample")]\n[name="A [B]", avatarId="char_sample"]Text\n'
                '[summonenemy(enemyId="enemy_sample", x="1", y="2")]\n'
                '[summontrap(charId="trap_sample", skillIndex="0")]\n'
                '[createeffect(key="effect_sample")]\n[changesignal(signal="second.txt")]\n[end]'
            ),
            "gamedata/story/second": '[header]\n[changesignal(signal="first.txt")]\n[end]',
        }
        planner = Planner(
            {},
            {},
            SimpleNamespace(asset=lambda name: {"logical_name": name}),
            None,
            SimpleNamespace(text=lambda asset: scripts[asset["logical_name"]].encode()),
            Path("unused"),
            "unused",
        )
        action = {"actionType": 11, "key": "first"}
        level = {"branches": {"sample": {"phases": [{"actions": [action]}]}}}
        with (
            patch.object(planner, "hub") as hub,
            patch.object(planner, "enemy") as enemy,
            patch.object(planner, "token") as token,
            patch.object(planner, "route") as route,
        ):
            planner.level_dialogues(level)
        self.assertFalse(planner.issues)
        self.assertIn("gamedata/story/second", planner.roots)
        self.assertIn(
            "battle/[pack]common/prefabs/ui/dialoguepanel/dialog_panel", planner.roots
        )
        hub.assert_called_once_with(
            "arts/charavatars/avatar_hub",
            "char_sample",
            "gamedata/story/first:2 [name]",
        )
        enemy.assert_called_once_with(
            "enemy_sample", "gamedata/story/first:3 [summonenemy]", level=0
        )
        token.assert_called_once_with(
            "trap_sample",
            "gamedata/story/first:4 [summontrap]",
            0,
            skill_index=0,
            skill_level=1,
        )
        route.assert_called_once_with(
            "effect", "effect_sample", "gamedata/story/first:5 [createeffect]"
        )
        action["key"] = "first{1}"
        planner.level_dialogues(level)
        self.assertEqual(len(planner.issues), 1)
        self.assertEqual(
            planner.issues[0]["subject"],
            "LevelData.branches[sample].phases[0].actions[0].key",
        )

    def test_level_config_dialogue_plans_only_the_selected_action_holder_command(self):
        holder = "config/dialogue_command_holder"

        def command(key, effect):
            nodes = [
                {"$type": "Torappu.Battle.Action.Nodes+CreateEffect", "_effectKey": ""}
            ]
            return {
                "actionId": key,
                "actionArray": {"SerializedState": json.dumps(nodes)},
                "blackboard": [{"key": "effect", "valueStr": effect}],
            }

        planner = Planner(
            {},
            {},
            SimpleNamespace(asset=lambda name: {"logical_name": name}),
            None,
            SimpleNamespace(
                text=lambda asset: b'[executeactionarray(key="selected")]',
                graph=lambda asset: [
                    (
                        1,
                        "MonoBehaviour",
                        {
                            "_actionCommands": [
                                command("selected", "bubble_selected"),
                                command("unused", "bubble_unused"),
                            ]
                        },
                    )
                ],
            ),
            Path("unused"),
            "unused",
        )
        with patch.object(planner, "route") as route:
            planner.level_dialogues(
                {
                    "config_blackboard": [
                        {"key": "dialog_before_battle", "valueStr": "first"}
                    ]
                }
            )
        self.assertIn(holder, planner.roots)
        route.assert_called_once_with(
            "effect", "bubble_selected", "gamedata/story/first:1 [executeactionarray]"
        )
        self.assertFalse(planner.issues, planner.issues)

    def test_packed_rune_resource_uses_first_matching_string_in_original_order(self):
        snapshot = {
            "stage": {"difficulty": 0},
            "roguelike": {
                "topic_id": "rogue_6",
            },
            "rune_packages": [
                {
                    "runes": [
                        {
                            "key": "env_system_new",
                            "blackboard": [
                                {"key": "key", "value": 0, "valueStr": ""},
                                {"key": "KEY", "value": 0, "valueStr": "used"},
                                {"key": "key", "value": 0, "valueStr": "later"},
                            ],
                        },
                    ],
                },
            ],
        }
        planner = Planner(snapshot, {}, None, None, None, Path("unused"), "unused")
        with patch.object(planner, "route") as route:
            planner.runes()
        route.assert_called_once_with(
            "environment", "used", "rune_packages[0].runes[0]"
        )

    def test_packed_rune_predefined_skill_uses_native_single_to_int_conversion(self):
        row = {"inst": {"characterKey": "token_example"}, "alias": "selected"}
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.level_data = {"predefines": {"tokenCards": [row]}}
        effect = {
            "key": "level_predefines_skill_replace",
            "blackboard": [
                {"key": "key", "value": 0, "valueStr": "selected"},
                {"key": "skill", "value": 9, "valueStr": "skip for numeric lookup"},
                {"key": "Skill", "value": 1.99999999, "valueStr": None},
                {"key": "skill", "value": 3, "valueStr": None},
            ],
        }
        reason = "rune_packages[0].runes[0]"
        with patch.object(planner, "predefined_token") as predefined:
            planner.runes([(reason, effect)])
        predefined.assert_called_once_with(row, reason, card=True, skill_index=2)

    def test_rune_blackboard_writes_select_final_resource_without_mutating_input(self):
        def row(key, *, text=None, value=0):
            return {"key": key, "value": value, "valueStr": text}

        def rune(key, alias, *fields):
            return {"key": key, "blackboard": [row("rune_alias", text=alias), *fields]}

        snapshot = {
            "mode": "default",
            "stage": {"difficulty": 0},
            "rune_packages": [
                {
                    "runes": [
                        rune(
                            "assign_other_rune_blackb",
                            "Target",
                            row("token_key", text="token_intermediate"),
                        ),
                        rune(
                            "add_other_rune_blackb",
                            "Target",
                            row("skill", value=1),
                            row("token_key", text="ignored"),
                        ),
                        {
                            **rune(
                                "assign_other_rune_blackb",
                                "Target",
                                row("TOKEN_KEY", text="token_rewritten"),
                                row("skill", value=2),
                            ),
                            "selector": {"mapTagFilter": ["absent"]},
                        },
                        rune(
                            "assign_other_rune_blackb",
                            "Target",
                            row("token_key", text="filtered"),
                            row("filter_map_tag", text="absent|valid_other_map"),
                        ),
                        rune(
                            "assign_other_rune_blackb",
                            "target",
                            row("token_key", text="wrong_alias"),
                        ),
                        rune(
                            "insert_token_card",
                            "Target",
                            row("token_key", text="token_original"),
                            row("skill"),
                        ),
                    ]
                }
            ],
        }
        original = json.dumps(snapshot, sort_keys=True)
        planner = Planner(snapshot, {}, None, None, None, Path("unused"), "unused")
        with (
            patch.object(planner, "token") as token,
            patch.object(planner, "token_art"),
        ):
            planner.runes()
        self.assertEqual(
            token.call_args_list,
            [
                call(
                    "token_original",
                    "rune_packages[0].runes[5] (GatherInputAndLevelRunes)",
                    skill_index=0,
                    skill_level=1,
                ),
                call(
                    "token_rewritten",
                    "rune_packages[0].runes[5]",
                    skill_index=3,
                    skill_level=1,
                ),
            ],
        )
        self.assertEqual(planner.issues, [])
        self.assertEqual(json.dumps(snapshot, sort_keys=True), original)
        planner.level_data = {
            "runes": [
                rune(
                    "assign_other_rune_blackb",
                    "Target",
                    row("token_key", text="map_rewrite"),
                ),
            ]
        }
        with (
            patch.object(planner, "token") as token,
            patch.object(planner, "token_art"),
        ):
            planner.runes()
        self.assertEqual(
            token.call_args_list[-1],
            call(
                "map_rewrite", "rune_packages[0].runes[5]", skill_index=3, skill_level=1
            ),
        )
        planner.level_data = {"mapData": {"tags": ["valid_other_map"]}}
        with (
            patch.object(planner, "token") as token,
            patch.object(planner, "token_art"),
        ):
            planner.runes()
        self.assertEqual(
            token.call_args_list[-1],
            call("filtered", "rune_packages[0].runes[5]", skill_index=3, skill_level=1),
        )

    def test_excluded_runes_only_keep_resources_read_by_native_preload(self):
        def text(key, value):
            return {"key": key, "value": 0, "valueStr": value}

        def rune(key, alias, *fields):
            return {"key": key, "blackboard": [text("rune_alias", alias), *fields]}

        planner = Planner(
            {"mode": "default"}, {}, None, None, None, Path("unused"), "unused"
        )
        records = [
            (
                "exclude",
                {
                    "key": "EXCLUDE_OTHER_RUNE",
                    "blackboard": [
                        text("KEY", "renamed|ability||environment|legacy"),
                    ],
                },
            ),
            (
                "rename",
                rune(
                    "assign_other_rune_blackb",
                    "before",
                    text("rune_alias", "renamed"),
                    text("token_key", "rewritten_but_excluded"),
                ),
            ),
            (
                "card",
                rune("insert_token_card", "before", text("token_key", "original_card")),
            ),
            (
                "ability",
                rune(
                    "char_dynamic_ability_new", "ability", text("key", "runtime_only")
                ),
            ),
            (
                "environment",
                rune(
                    "env_system_new",
                    "environment",
                    text("key", "env_014_common_story"),
                    text("story", "runtime_story.txt"),
                ),
            ),
            (
                "LevelData.runes[0]",
                rune("insert_token_card", "legacy", text("token_key", "legacy_card")),
            ),
            (
                "retained",
                rune(
                    "insert_token_card", "Renamed", text("token_key", "retained_card")
                ),
            ),
        ]
        original = json.dumps(records, sort_keys=True)
        with (
            patch.object(planner, "token") as token,
            patch.object(planner, "token_art"),
            patch.object(planner, "route") as route,
            patch.object(planner, "battle_story") as story,
        ):
            planner.runes(records)
        self.assertEqual(
            token.call_args_list,
            [
                call(
                    "original_card",
                    "card (GatherInputAndLevelRunes)",
                    skill_index=-1,
                    skill_level=1,
                ),
                call("retained_card", "retained", skill_index=-1, skill_level=1),
            ],
        )
        route.assert_called_once_with(
            "environment",
            "env_014_common_story",
            "environment (GatherInputAndLevelRunes)",
        )
        story.assert_not_called()
        self.assertEqual(planner.issues, [])
        self.assertEqual(json.dumps(records, sort_keys=True), original)

    def test_native_rune_preload_precedes_map_tag_and_difficulty_filters(self):
        def rune(key, resource=None, tag=None, **fields):
            board = [{"key": "key", "value": 0, "valueStr": resource}]
            if tag is not None:
                board.append({"key": "filter_map_tag", "value": 0, "valueStr": tag})
            return {"key": key, "blackboard": board, **fields}

        snapshot = {
            "mode": "default",
            "stage": {"difficulty": 2},
            "rune_packages": [
                {
                    "runes": [
                        rune("env_gbuff_new", "packed_preload", "Present"),
                        rune("char_dynamic_ability_new", "filtered_ability", "||"),
                        rune("env_system_new", "", "absent"),
                        rune(
                            "char_dynamic_ability_new",
                            "matched_selector",
                            "||",
                            selector={"mapTagFilter": ["present"]},
                        ),
                        rune(
                            "char_dynamic_ability_new",
                            "cleared_selector",
                            selector={"mapTagFilter": ["absent"]},
                        ),
                    ]
                }
            ],
        }
        planner = Planner(snapshot, {}, None, None, None, Path("unused"), "unused")
        planner.level_data = {
            "mapData": {"tags": ["present"]},
            "runes": [
                rune("env_system_new", "legacy_preload", difficultyMask=1),
                rune("enemy_dynamic_ability_new", "wrong_difficulty", difficultyMask=1),
                rune(
                    "enemy_dynamic_ability_new",
                    "matched_tag",
                    "absent||present",
                    difficultyMask=3,
                ),
            ],
        }
        with patch.object(planner, "route") as route:
            planner.runes()
        self.assertCountEqual(
            route.call_args_list,
            [
                call(
                    "environment",
                    "legacy_preload",
                    "LevelData.runes[0] (GatherInputAndLevelRunes)",
                ),
                call(
                    "globalbuff",
                    "packed_preload",
                    "rune_packages[0].runes[0] (GatherInputAndLevelRunes)",
                ),
                call("ability", "matched_selector", "rune_packages[0].runes[3]"),
                call("ability", "cleared_selector", "rune_packages[0].runes[4]"),
                call("ability", "matched_tag", "LevelData.runes[2]"),
            ],
        )
        self.assertEqual(planner.issues, [])

    def test_selected_skill_resolves_skin_effect_from_template_blackboard(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        assign_skin_effect = {
            "$type": "Torappu.Battle.Action.Nodes+AssignEffectKeyBySkinId, Assembly-CSharp",
            "_skinIdKey": "skin_id",
            "_originEffect": "effect",
            "_toWriteKey": "effect",
        }
        defaults = (
            "Torappu.Battle.Action.Nodes+EnsureBlackboardDefaultValue, Assembly-CSharp"
        )
        planner.templates = {
            "svash2_s_2[build]": {
                "eventToActions": {
                    "ON_BUFF_TRIGGER": [
                        {
                            "_succeedNodes": [
                                {
                                    "$type": defaults,
                                    "_defaultSettings": [
                                        {
                                            "key": "effect",
                                            "valStr": "svash2_skill_02_hit_01",
                                        }
                                    ],
                                },
                                assign_skin_effect,
                            ]
                        }
                    ]
                }
            },
            "svash2_s_2[build][effect]": {
                "eventToActions": {
                    "ON_BUFF_START": [
                        {
                            "$type": defaults,
                            "_defaultSettings": [
                                {
                                    "key": "effect_first",
                                    "valStr": "svash2_skill_02_range_01",
                                },
                                {
                                    "key": "effect_second",
                                    "valStr": "svash2_skill_02_range_02",
                                },
                                {"key": "unused", "valStr": "unrelated_value"},
                            ],
                        }
                    ],
                    "ON_BUFF_TRIGGER": [assign_skin_effect],
                }
            },
        }
        roots = []
        planner.route = lambda category, key, reason: roots.append((category, key))
        planner.template("svash2_s_2[build]", "selected skill")
        planner.template("svash2_s_2[build][effect]", "selected skill")
        self.assertFalse(planner.issues)
        self.assertEqual(
            roots,
            [
                ("effect", "svash2_skill_02_hit_01"),
                ("effect", "svash2_skill_02_range_01"),
                ("effect", "svash2_skill_02_range_02"),
            ],
        )

    def test_database_buff_replaces_unused_inline_template_and_resources(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.templates = {"empty": {"templateKey": "empty"}}
        planner.table = lambda *args, **kwargs: {
            "silence": {
                "buffKey": "silence",
                "loadFromDB": False,
                "templateKey": "empty",
                "overrideEffectKey": "buff_silence",
            }
        }
        roots = []
        planner.route = lambda category, key, reason: roots.append((category, key))
        planner.consume(
            {
                "_buff": {
                    "buffKey": "silence",
                    "loadFromDB": True,
                    "templateKey": "unused_inline_template",
                    "overrideEffectKey": "unused_inline_effect",
                }
            },
            "selected action node",
        )
        self.assertFalse(planner.issues)
        self.assertEqual(roots, [("effect", "buff_silence")])
        self.assertEqual(planner.visited_templates, {"empty"})

    def test_layer_cost_and_schedule_features_keep_original_battle_input(self):
        keys = [
            "level_init_cost_add",
            "layer_char_attribute_add",
            "layer_char_attribute_mul",
            "misc_shuffle_deck_cost",
            "layer_after_battle_data",
            "rand_gain_char_buff",
            "ban_buff",
        ]
        features = [{"key": key, "blackboard": []} for key in keys]
        features.append(
            {
                "key": "level_hidden_group_disable",
                "blackboard": [{"key": "key", "valueStr": "shadvr"}],
            }
        )
        snapshot = {
            "roguelike": {
                "topic_id": "rogue_6",
                "relics": [{"id": "mixed_relic", "layer": 0, "features": features}],
            }
        }
        original = json.dumps(snapshot, sort_keys=True)
        planner = Planner(snapshot, {}, None, None, None, Path("unused"), "unused")
        roots = []
        planner.route = lambda *args: roots.append(args)
        plan_fixture_features(planner)
        self.assertFalse(planner.issues)
        self.assertFalse(roots)
        self.assertEqual(json.dumps(snapshot, sort_keys=True), original)
        self.assertEqual(
            {row["key"] for row in planner.feature_classifications},
            {*keys, "level_hidden_group_disable"},
        )

    def test_extra_enemy_uses_original_enemy_level_parameter_and_default(self):
        feature = {
            "key": "level_add_enemy_data",
            "blackboard": [
                {"key": "enemy_key", "valueStr": "enemy_2155_shloon"},
                {"key": "level", "value": 99},
            ],
        }
        planner = Planner(
            {
                "roguelike": {
                    "topic_id": "rogue_6",
                    "relics": [{"id": "relic", "features": [feature]}],
                }
            },
            {},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        requests = []
        planner.enemy = lambda key, reason, level, **kwargs: requests.append(
            (key, level)
        )
        plan_fixture_features(planner)
        level = {"key": "enemy_level", "value": 0.99999999}
        feature["blackboard"].append(level)
        plan_fixture_features(planner)
        level["value"] = -1.75
        plan_fixture_features(planner)
        self.assertFalse(planner.issues)
        self.assertEqual(
            requests,
            [
                ("enemy_2155_shloon", 0),
                ("enemy_2155_shloon", 1),
                ("enemy_2155_shloon", -2),
            ],
        )

    def test_buff_creation_by_id_loads_data_but_buff_conditions_do_not(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.templates = {"empty": {"templateKey": "empty"}}
        planner.table = lambda *args, **kwargs: {
            "sluggish": {
                "loadFromDB": False,
                "templateKey": "empty",
                "overrideEffectKey": "buff_slow",
            }
        }
        roots = []
        planner.route = lambda category, key, reason: roots.append((category, key))
        planner.consume(
            {
                "$type": "Torappu.Battle.Action.Nodes+CreateBuffById, Assembly-CSharp",
                "_buffKey": "sluggish",
                "_loadFromBlackboard": True,
            },
            "selected template",
        )
        planner.consume(
            {
                "$type": "Torappu.Battle.Action.Nodes+CheckContainsBuff, Assembly-CSharp",
                "_buffKey": "condition_only",
            },
            "selected condition",
        )
        self.assertFalse(planner.issues)
        self.assertEqual(roots, [("effect", "buff_slow")])
        self.assertEqual(planner.visited_buffs, {"sluggish"})

    def test_dynamic_buff_still_reports_missing_default(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.table = lambda *args, **kwargs: {}

        planner.consume(
            {
                "$type": "Torappu.Battle.Action.Nodes+CreateBuffById, Assembly-CSharp",
                "_buffKey": "missing_buff",
                "_loadFromBlackboard": True,
            },
            "selected template",
        )

        self.assertEqual(len(planner.issues), 1)
        self.assertIn("原版BuffDB不存在指定Buff", planner.issues[0]["reason"])

    def test_verified_nested_buff_blackboard_supplies_hit_effect(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        roots = []
        planner.route = lambda category, key, reason: roots.append((category, key))
        data = {
            "_buffs": [
                {
                    "blackboard": [
                        {"key": "projectile", "valueStr": "projectile_rogue_2_boom"},
                        {"key": "effect", "valueStr": "rogue_3_relic_fight_23"},
                    ]
                }
            ]
        }
        planner.prefab_blackboard_resources("unrelated_prefab", data)
        planner.prefab_blackboard_resources(
            "battle/prefabs/[uc]globalbuffs/enemy_get_damage[levitateandmassloss]",
            data,
        )
        self.assertFalse(planner.issues)
        self.assertEqual(
            roots,
            [
                ("effect", "rogue_3_relic_fight_23"),
            ],
        )

    def test_original_entry_package_plans_numeric_and_dynamic_effects_together(self):
        effects = [
            {"key": "bp_reward_increase", "blackboard": []},
            {"key": "unlock_system", "blackboard": []},
            {"key": "node_light_range", "blackboard": []},
            {
                "key": "enemy_attribute_mul",
                "blackboard": [{"key": "atk", "value": 1.2, "valueStr": None}],
            },
            {
                "key": "level_life_point_modify_add",
                "blackboard": [{"key": "value", "value": 1, "valueStr": None}],
            },
            {
                "key": "char_ability_new",
                "blackboard": [
                    {"key": "key", "value": 0, "valueStr": "selected_ability"}
                ],
            },
        ]
        snapshot = {
            "roguelike": {
                "topic_id": "rogue_6",
                "relics": [],
                "squad": None,
                "generated_effects": {
                    "rule_set": "original-rl06-entry-2026-11-03-v1",
                    "outer_buffs": effects,
                    "runes": [],
                },
            }
        }
        planner = Planner(snapshot, {}, None, None, None, Path("unused"), "unused")
        requested = []
        planner.route = lambda category, key, reason: requested.append((category, key))
        plan_fixture_features(planner)
        self.assertFalse(planner.issues)
        self.assertEqual(requested, [("ability", "selected_ability")])
        self.assertEqual(
            [row["key"] for row in planner.feature_classifications],
            [
                "bp_reward_increase",
                "unlock_system",
                "node_light_range",
                "enemy_attribute_mul",
                "level_life_point_modify_add",
            ],
        )

    def test_selected_map_trap_collects_its_dynamic_default_skin(self):
        source = "battle/prefabs/[uc]tokens/trap_027_stone"
        planner = Planner(
            {},
            {},
            None,
            None,
            SimpleNamespace(
                graph=lambda asset: [
                    (
                        1,
                        "MonoBehaviour",
                        {
                            "_defaultSkin": "skin_stone_cave",
                            "_skinHolder": {"m_FileID": 0, "m_PathID": 0},
                        },
                    )
                ]
            ),
            Path("unused"),
            "unused",
        )
        planner.roots[source] = {
            "logical_name": source,
            "original_path": source + ".prefab",
        }
        planner.pending.append(source)
        roots = []
        planner.add = lambda name, reason: roots.append(name)
        planner.scan()
        self.assertIn("battle/prefabs/skins/trap/skin_stone_cave", roots)
        self.assertFalse(planner.issues)

    def test_level_global_buff_uses_prefab_key_and_keeps_original_parameters(self):
        buff = {
            "prefabKey": "act27sisde_enemy_global_buff",
            "blackboard": [{"key": "scale", "value": 1.2}],
        }
        data = {"enemy_db_references": [], "tiles": [], "globalBuffs": [buff]}
        planner = Planner(
            {
                "stage": {"level_id": "test"},
                "roguelike": {
                    "topic_id": "rogue_6",
                },
            },
            {},
            SimpleNamespace(asset=lambda name: {"logical_name": name}),
            None,
            SimpleNamespace(text=lambda asset: b"unused"),
            Path("unused"),
            "unused",
        )
        roots = []
        planner.add = lambda name, reason: roots.append(name)
        planner.collect_audio_identities = lambda value: None
        planner.level_scene_pairs = lambda: {}
        with patch.object(
            planner,
            "read_level",
            return_value={
                "unparsed_selected_fields": [],
                "resource_references": data,
            },
        ):
            planner.level()
        self.assertIn(
            "battle/prefabs/[uc]globalbuffs/act27sisde_enemy_global_buff", roots
        )
        self.assertEqual(planner.level_data["globalBuffs"], [buff])
        self.assertFalse(planner.issues)

    def test_level_opera_follows_only_selected_serialized_buff_nodes(self):
        state = [
            {
                "$type": "Torappu.Battle.Opera.CreateBuffToCertainId",
                "_id": "enemy_boss",
                "_buff": {"templateKey": "boss_selected_buff"},
            }
        ]
        graph = {
            "_commands": [
                {
                    "key": "kill_boss",
                    "operaNodes": {"SerializedState": json.dumps(state)},
                }
            ]
        }
        planner = Planner(
            {},
            {},
            SimpleNamespace(asset=lambda name: {"logical_name": name}),
            None,
            SimpleNamespace(graph=lambda asset: [(1, "MonoBehaviour", graph)]),
            Path("unused"),
            "unused",
        )
        roots, consumed = [], []

        def add(name, reason):
            roots.append(name)
            planner.roots[name] = {"logical_name": name}

        planner.add = add
        planner.consume = lambda value, reason: consumed.append(value)
        planner.opera("rogue_6_boss1", "selected stage")
        self.assertEqual(roots, ["config/leveloperaconfig/rogue_6_boss1"])
        self.assertEqual(consumed, [state[0]["_buff"]])
        self.assertFalse(planner.issues)
        graph["_commands"][0]["operaNodes"]["SerializedState"] = json.dumps(
            [{"$type": "UnknownOperaNode"}]
        )
        planner.opera("rogue_6_boss1", "selected stage")
        self.assertIn("UnknownOperaNode", str(planner.issues))

    def test_level_opera_play_effect_plans_resource_and_rejects_missing_key(self):
        nodes = [
            {
                "$type": "Torappu.Battle.Opera.PlayEffect, Assembly-CSharp",
                "_effectKey": "dscout_skill_start",
            }
        ]
        graph = {
            "_commands": [
                {"key": "start", "operaNodes": {"SerializedState": json.dumps(nodes)}}
            ]
        }
        planner = Planner(
            {},
            {},
            SimpleNamespace(asset=lambda name: {}),
            None,
            SimpleNamespace(graph=lambda asset: [(1, "MonoBehaviour", graph)]),
            Path("unused"),
            "unused",
        )
        planner.add = lambda name, reason: planner.roots.setdefault(name, {})
        requests = []
        planner.route = lambda category, key, reason: requests.append((category, key))
        planner.opera("rune_05-01", "selected stage")
        self.assertEqual(requests, [("effect", "dscout_skill_start")])
        self.assertFalse(planner.issues)
        nodes[0]["_effectKey"] = ""
        graph["_commands"][0]["operaNodes"]["SerializedState"] = json.dumps(nodes)
        planner.opera("rune_05-01", "selected stage")
        self.assertIn("PlayEffect", str(planner.issues))
        self.assertEqual(len(requests), 1)

    def test_avalanche_effect_array_is_scoped_to_original_environment(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        requests = []
        planner.route = lambda category, key, reason: requests.append((category, key))
        source = "battle/prefabs/[uc]envsystems/env_037_act46side"
        for index in range(8):
            planner.dynamic_field(
                source, 1, f"._avalancheFxKeys[{index}]", f"snow_{index}"
            )
        self.assertEqual(requests, [("effect", f"snow_{index}") for index in range(8)])
        planner.dynamic_field("other", 1, "._avalancheFxKeys[0]", "unrelated")
        self.assertEqual(len(requests), 8)

    def test_level_rune_prefabs_preload_before_original_difficulty_mask(self):
        snapshot = {
            "stage": {"difficulty": 1},
            "roguelike": {
                "topic_id": "rogue_6",
            },
        }
        planner = Planner(snapshot, {}, None, None, None, Path("unused"), "unused")
        planner.level_data = {
            "runes": [
                {
                    "key": "env_system_new",
                    "difficultyMask": 1,
                    "blackboard": [{"key": "key", "valueStr": "chosen_environment"}],
                },
                {
                    "key": "env_system_new",
                    "difficultyMask": 2,
                    "blackboard": [{"key": "key", "valueStr": "emergency_environment"}],
                },
            ]
        }
        routes = []
        planner.route = lambda category, key, reason: routes.append((category, key))
        planner.runes()
        self.assertCountEqual(
            routes,
            [
                ("environment", "chosen_environment"),
                ("environment", "emergency_environment"),
            ],
        )

    def test_token_card_illust_uses_eligible_default_skin(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.table = lambda *args, **kwargs: {
            "buildinEvolveMap": {"token": {0: "first", 2: "later"}},
            "charSkins": {
                "first": {
                    "charId": "token",
                    "m_illustId": "first_illust",
                    "m_avatarId": "token_avatar",
                },
                "later": {"charId": "token", "m_illustId": "later_illust"},
            },
        }
        paths = []
        avatars = []
        planner.hub = lambda name, key, reason: avatars.append((name, key))
        planner.add = lambda path, reason, optional=False: paths.append(
            (path, optional)
        )
        planner.token_art("token", 1, "card")
        self.assertEqual(
            paths,
            [
                ("arts/characters/token/first_illustb", True),
                ("arts/characters/token/first_illust", True),
            ],
        )
        self.assertEqual(avatars, [("arts/charavatars/avatar_hub", "token_avatar")])

    def test_unknown_required_token_remains_a_preparation_failure(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.table = lambda *args, **kwargs: {}
        planner.token("display_group", "skill token")
        self.assertEqual(len(planner.issues), 1)

    def test_token_query_prefers_character_database_and_falls_back_only_when_absent(
        self,
    ):
        character = {
            "phases": [{"characterPrefabKey": "character_prefab"}],
            "skills": [],
        }
        token = {"phases": [{"characterPrefabKey": "token_prefab"}], "skills": []}
        for character_rows, expected in [
            ({"sensor": character}, "character_prefab"),
            ({}, "token_prefab"),
        ]:
            with self.subTest(character_present=bool(character_rows)):
                planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
                planner.table = lambda stem, *args, **kwargs: (
                    character_rows if "character_table" in stem else {"sensor": token}
                )
                requests = []
                planner.route = lambda category, key, reason: requests.append(
                    (category, key)
                )
                planner.add = lambda *args, **kwargs: None
                planner.token("sensor", "predefined unit", skill_index=-1)
                self.assertEqual(requests, [("token", expected)])
                self.assertFalse(planner.issues)

    def test_map_runes_keep_numeric_rules_and_plan_new_resources(self):
        numeric = [
            "global_forbid_location",
            "char_attribute_mul",
            "char_respawntime_mul",
            "level_hidden_group_disable",
            "enemy_attackradius_mul",
            "enemy_weight_add",
            "char_skill_cd_mul",
            "char_skill_blackb_mul",
            "char_cost_add",
            "cbuff_max_cost",
            "char_skill_cd_add",
            "enemy_attribute_add",
            "enemy_skill_cd_mul",
        ]
        runes = [{"key": key, "difficultyMask": 2, "blackboard": []} for key in numeric]
        runes.extend(
            [
                {
                    "key": "enemy_dynamic_ability_new",
                    "difficultyMask": 2,
                    "blackboard": [{"key": "key", "valueStr": "invisible"}],
                },
                {
                    "key": "env_gbuff_new_with_verify",
                    "difficultyMask": 2,
                    "blackboard": [{"key": "key", "valueStr": "route_change"}],
                },
                {
                    "key": "level_enemy_replace",
                    "difficultyMask": 2,
                    "blackboard": [
                        {"key": "key", "valueStr": "old_alias"},
                        {"key": "value", "valueStr": "new_alias"},
                    ],
                },
            ]
        )
        planner = Planner(
            {
                "stage": {"difficulty": 2},
                "roguelike": {
                    "topic_id": "rogue_6",
                },
            },
            {},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        planner.level_data = {
            "runes": runes,
            "enemy_db_references": [{"id": "new_alias"}],
        }
        requests = []
        planner.route = lambda category, key, reason: requests.append((category, key))
        planner.runes()
        self.assertFalse(planner.issues)
        self.assertEqual(
            requests, [("ability", "invisible"), ("globalbuff", "route_change")]
        )
        self.assertEqual(len(planner.feature_classifications), len(numeric) + 1)
        self.assertEqual(
            {
                row["key"]: row["resource_consumption"]
                for row in planner.feature_classifications
                if row["key"] in numeric
            },
            dict.fromkeys(numeric, "none_original_rune_preprocess"),
        )
        planner.level_data["enemy_db_references"] = []
        planner.runes()
        self.assertIn("new_alias", str(planner.issues))
        planner.issues.clear()
        planner.snapshot["stage"]["difficulty"] = 1
        requests.clear()
        planner.runes()
        self.assertEqual(requests, [("globalbuff", "route_change")])
        self.assertFalse(planner.issues)
        planner.level_data["runes"] = [
            {"key": "unmapped_rule", "difficultyMask": 1, "blackboard": []}
        ]
        planner.runes()
        self.assertIn("unmapped_rule", str(planner.issues))

    def test_random_predefine_rune_keeps_all_normal_and_hard_unit_candidates(self):
        rune = {
            "key": "level_predefine_tokens_random_spawn_on_tile",
            "blackboard": [
                {"key": "token_key", "valueStr": "token_not_in_predefines"},
            ],
        }
        level = {
            "enemy_db_references": [],
            "tiles": [],
            "predefines": {
                "tokenInsts": [
                    {
                        "inst": {"characterKey": "normal_token", "phase": 1},
                        "skillIndex": 0,
                        "mainSkillLvl": 2,
                    },
                    {
                        "inst": {"characterKey": "hidden_token", "phase": 0},
                        "hidden": True,
                        "skillIndex": -1,
                        "mainSkillLvl": 0,
                    },
                ]
            },
            "hardPredefines": {
                "tokenInsts": [
                    {
                        "inst": {"characterKey": "hard_token", "phase": 2},
                        "skillIndex": 1,
                        "mainSkillLvl": 3,
                    },
                ]
            },
        }
        original = json.dumps(level, sort_keys=True)
        planner = Planner(
            {},
            {},
            SimpleNamespace(asset=lambda name: {}),
            None,
            None,
            Path("unused"),
            "unused",
        )
        planner.add = lambda *args, **kwargs: None
        planner.read_level = lambda asset: {
            "unparsed_selected_fields": [],
            "resource_references": level,
        }
        planner.level_scene_pairs = lambda: {}
        units = []
        planner.token = lambda key, reason, phase, **kwargs: units.append(
            (key, phase, kwargs["skill_index"], kwargs["skill_level"])
        )

        planner.collect_level_resources("obt/roguelike/ro5/selected")
        planner.runes([("selected.runes[0]", rune)])

        self.assertFalse(planner.issues, planner.issues)
        self.assertEqual(
            units,
            [
                ("normal_token", 1, 0, 2),
                ("hidden_token", 0, -1, 0),
                ("hard_token", 2, 1, 3),
            ],
        )
        self.assertEqual(json.dumps(level, sort_keys=True), original)
        self.assertEqual(
            planner.feature_classifications[0]["resource_consumption"],
            "existing_level_predefines",
        )

    def test_random_predefine_rune_requires_level_without_inventing_units(self):
        rune = {
            "key": "level_predefine_tokens_random_spawn_on_tile",
            "blackboard": [{"key": "token_key", "valueStr": "unmatched_token"}],
        }
        for level in (
            None,
            {},
            {"predefines": None},
            {"predefines": {"tokenInsts": []}},
        ):
            with self.subTest(level=level):
                planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
                planner.level_data = level
                planner.token = lambda *args, **kwargs: self.fail(
                    "position randomization must not create a new token candidate"
                )
                planner.route = lambda *args, **kwargs: self.fail(
                    "position randomization must not request a new resource"
                )

                planner.runes([("selected.runes[0]", rune)])

                if level is None:
                    self.assertEqual(len(planner.issues), 1)
                    self.assertIn("LevelData", planner.issues[0]["reason"])
                    self.assertFalse(planner.feature_classifications)
                else:
                    self.assertFalse(planner.issues, planner.issues)
                    self.assertEqual(
                        planner.feature_classifications[0]["resource_consumption"],
                        "existing_level_predefines",
                    )

    def test_level_predefined_preload_uses_original_card_array_and_keeps_hidden_cards(
        self,
    ):
        planner = Planner(
            {"stage": {"difficulty": 2}}, {}, None, None, None, Path("unused"), "unused"
        )
        instance = {"id": "base_instance"}
        base_card = {"id": "base_card", "hidden": True}
        hard_card = {"id": "hard_card", "hidden": True}
        options = {"isHardTrainingLevel": True}
        level = {
            "predefined_card_options": options,
            "predefines": {"characterInsts": [instance], "characterCards": [base_card]},
            "hardPredefines": {"characterCards": [hard_card]},
        }
        with patch.object(planner, "predefined_character") as preload:
            planner.level_predefined_characters(level, "default")
            self.assertEqual(
                preload.call_args_list,
                [
                    call(instance, "LevelData.predefines.characterInsts[0]"),
                    call(hard_card, "LevelData.hardPredefines.characterCards[0]"),
                ],
            )
            preload.reset_mock()
            planner.snapshot["stage"]["difficulty"] = 1
            planner.level_predefined_characters(level, "default")
            self.assertEqual(
                preload.call_args_list,
                [
                    call(instance, "LevelData.predefines.characterInsts[0]"),
                    call(base_card, "LevelData.predefines.characterCards[0]"),
                ],
            )
            preload.reset_mock()
            options["isPredefinedCardsSelectable"] = True
            planner.level_predefined_characters(level, "default")
            preload.assert_called_once_with(
                instance, "LevelData.predefines.characterInsts[0]"
            )

    def test_rune_level_script_uses_misc_registration_instead_of_stage_mapping(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        with (
            patch.object(
                planner,
                "table",
                return_value={
                    "levelScriptDataLevelDict": {"stage": ["stage_script"]},
                    "levelScriptDataMiscList": ["registered_script"],
                },
            ) as table,
            patch.object(planner, "add") as add,
        ):
            planner.runes(
                [
                    (
                        name,
                        {
                            "key": "env_level_script_new",
                            "blackboard": [
                                {"key": "level_script_id", "valueStr": name}
                            ],
                        },
                    )
                    for name in ("stage_script", "registered_script")
                ]
            )

        table.assert_called_with(
            TABLE_STEMS["LevelScriptDB"], "Torappu.Battle.LevelScriptDataMap"
        )
        add.assert_called_once_with(
            "gamedata/levelscripts/formal/registered_script", "registered_script"
        )
        self.assertFalse(planner.issues, planner.issues)

    def test_level_camera_plugin_uses_explicit_topic_and_retains_missing_context(self):
        level = {
            "enemy_db_references": [],
            "tiles": [],
            "cameraPlugin": "rogue_6_boss",
        }
        for mode_id in ("rogue_6", None):
            with self.subTest(topic=mode_id):
                planner = Planner(
                    {},
                    {},
                    SimpleNamespace(asset=lambda name: {}),
                    None,
                    None,
                    Path("unused"),
                    "unused",
                )
                added = []
                planner.add = lambda name, *args: added.append(name)
                planner.read_level = lambda asset: {
                    "unparsed_selected_fields": [],
                    "resource_references": level,
                }
                planner.level_scene_pairs = lambda: {}
                planner.collect_level_resources("arbitrary/map", mode_id=mode_id)
                camera = "ui/rogueliketopic/topics/rogue_6/cameraplugin/rogue_6_boss"
                if mode_id is None:
                    self.assertNotIn(camera, added)
                    self.assertIn("主题身份", str(planner.issues))
                else:
                    self.assertIn(camera, added)
                    self.assertFalse(planner.issues)

    def test_inline_enemy_uses_declared_resource_fields_without_database_lookup(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.table = lambda *args, **kwargs: self.fail(
            "inline enemy must not query EnemyDatabase"
        )
        routes, icons = [], []
        planner.route = lambda category, key, reason: routes.append((category, key))
        planner.add = lambda *args, **kwargs: None
        planner.hub = lambda name, key, reason: icons.append(key)
        planner.consume = lambda *args: None
        planner.enemy(
            "inline_alias",
            "selected map",
            resource_override={
                "prefabKey": {"m_defined": True, "m_value": "original_prefab"},
            },
            use_db=False,
        )
        self.assertEqual(routes, [("enemy", "original_prefab")])
        self.assertEqual(icons, ["original_prefab"])
        self.assertIn(
            (
                "inline_alias",
                0,
                json.dumps(
                    {"prefabKey": {"m_defined": True, "m_value": "original_prefab"}},
                    sort_keys=True,
                ),
                False,
            ),
            planner.enemy_ids,
        )
        self.assertFalse(planner.issues)

    def test_missing_icon_requires_verified_scene_default_but_not_a_guessed_sprite(
        self,
    ):
        planner = Planner(
            {},
            {},
            SimpleNamespace(asset=lambda name: {"logical_name": name}),
            None,
            SimpleNamespace(
                default_icon=lambda scene: {"logical_name": "arts/[pack]common/missing"}
            ),
            Path("unused"),
            "unused",
        )
        hub = "arts/enemies/ahub_enemy_icons"
        planner.hubs[hub] = {}
        planner.roots[hub] = {}
        planner.scene_name = "selected_scene"
        roots = []
        planner.add = lambda name, reason: roots.append(name)
        planner.hub(hub, "enemy_without_icon", "selected map")
        self.assertFalse(planner.issues)
        self.assertIn("arts/[pack]common/missing", roots)
        self.assertEqual(
            planner.feature_classifications[0]["resource_consumption"],
            "original_art_collection_default_icon",
        )
        planner.hubs[hub]["invalid_mapping"] = ""
        planner.hub(hub, "invalid_mapping", "selected map")
        self.assertTrue(planner.issues)

    def test_card_buff_action_uses_the_card_plugin_resource_channel(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        requested = []
        for node in ("CreateCardBuffToAllCardWithEffect", "CreateCardBuffToMaxCost"):
            planner.dynamic_field(
                "template[original]",
                0,
                f"{node}._cardBuffEffectPlugin",
                "plugin_rogue6_char_chimera",
                emit=lambda kind, target, reason: requested.append((kind, target)),
            )
        self.assertEqual(
            requested, [("card_effect_plugin", "plugin_rogue6_char_chimera")] * 2
        )

    def test_rune_and_relic_card_buffs_select_the_original_animation_and_audio(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        animation_board = [
            {"key": "card_anim", "value": 1, "valueStr": ""},
            {"key": "CARD_ANIM", "value": 0, "valueStr": "selected"},
            {"key": "card_anim", "value": 0, "valueStr": "later"},
        ]
        with patch.object(planner, "route") as route:
            planner.runes(
                [
                    (
                        "profession",
                        {
                            "key": "card_buff_by_profession",
                            "blackboard": animation_board,
                        },
                    ),
                    ("verified", {"key": "card_buff_with_verify", "blackboard": []}),
                    ("legacy", {"key": "gbuff_lifepoint", "blackboard": []}),
                ]
            )
            planner.features(
                [
                    {
                        "id": "relic",
                        "features": [
                            {"key": "deck_card_buff", "blackboard": animation_board},
                        ],
                    }
                ]
            )
        self.assertEqual(
            route.call_args_list,
            [
                call("card_animation", "selected", "profession"),
                call("card_animation", "selected", "relic.features[0]"),
            ],
        )
        self.assertIn(
            "battle.ON_CUSTOM_TRIGGER.ON_BATTLE_UI_CARD_ANIM_selected",
            planner.audio_identities,
        )
        self.assertEqual(
            [row["resource_consumption"] for row in planner.feature_classifications],
            ["none_original_card_data_preprocess", "none_original_rune_preprocess"],
        )
        self.assertEqual(planner.issues, [])

    def test_token_skill_selection_does_not_request_unselected_slots(self):
        token = {
            "phases": [{"characterPrefabKey": "token"}],
            "skills": [
                {"skillId": "missing_1"},
                {"skillId": "missing_2"},
                {"skillId": "real_3"},
            ],
        }
        skill = {"levels": [{"prefabId": "real_3"}]}
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.table = lambda stem, *args, **kwargs: (
            {"token": token}
            if "token_table" in stem
            else {"real_3": skill}
            if "skill_table" in stem
            else {}
        )
        requested = []
        planner.route = lambda category, key, reason: requested.append((category, key))
        planner.add = lambda *args, **kwargs: None
        planner.token("token", "selected third skill", skill_index=2)
        self.assertEqual(requested, [("token", "token"), ("skill", "real_3")])
        self.assertFalse(planner.issues)
        planner.token("token", "unknown skill")
        self.assertIn("尚未取得实际技能选择", str(planner.issues))
        planner.issues.clear()
        requested.clear()
        planner.token(
            "token",
            "parent skill level ten with one data row",
            skill_index=2,
            skill_level=10,
        )
        self.assertEqual(requested, [("token", "token"), ("skill", "real_3")])
        self.assertFalse(planner.issues)
        planner.issues.clear()
        requested.clear()
        planner.token(
            "token", "predefined zero skill level", skill_index=0, skill_level=0
        )
        self.assertEqual(requested, [("token", "token")])
        self.assertFalse(planner.issues)

    def test_actual_talent_token_applies_host_candidate_module_and_skill_precedence(
        self,
    ):
        def candidate(phase, level, token, potential=0, **extra):
            return {
                "unlockCondition": {"phase": phase, "level": level},
                "requiredPotentialRank": potential,
                "tokenKey": token,
                **extra,
            }

        bundle = {"candidates": [candidate(1, 80, "early"), candidate(2, 60, "later")]}
        data = {
            "talents": [bundle],
            "skills": [
                {"skillId": "first"},
                {"skillId": "third", "overrideTokenKey": "selected_skill_token"},
            ],
        }
        module = {
            "battle_data": {
                "phases": [
                    {
                        "equipLevel": 3,
                        "parts": [
                            {
                                "target": 4,
                                "isToken": False,
                                "addOrOverrideTalentDataBundle": {
                                    "candidates": [
                                        candidate(2, 60, "module_token", talentIndex=0)
                                    ]
                                },
                            },
                            {
                                "target": 4,
                                "isToken": True,
                                "addOrOverrideTalentDataBundle": {
                                    "candidates": [
                                        candidate(2, 1, "child_only", talentIndex=0)
                                    ]
                                },
                            },
                        ],
                    }
                ]
            }
        }
        planner = Planner(
            {},
            {"modules": {"module": module}},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        host = {
            "phase": 2,
            "level": 1,
            "potential_rank": 0,
            "skill_id": "first",
            "module": None,
        }
        self.assertEqual(planner.operator_token(data, host), "early")
        host.update(level=90, module={"id": "module", "level": 3})
        self.assertEqual(planner.operator_token(data, host), "module_token")
        host["skill_id"] = "third"
        self.assertEqual(planner.operator_token(data, host), "selected_skill_token")

    def test_exploration_features_and_numeric_card_modifier_keep_other_battle_effects(
        self,
    ):
        features = [
            {"key": key, "blackboard": []}
            for key in [
                "zone_into_reward",
                "unlock_node",
                "immediate_reward_on_collection_complete",
                "shop_refresh_cost_node",
                "deck_card_buff",
            ]
        ]
        features.append(
            {
                "key": "char_ability_new",
                "blackboard": [{"key": "key", "valueStr": "selected_ability"}],
            }
        )
        animation = (
            "arts/ui/[uc]battlecommon/ui_battle_plugin/cardeffect/cardanim/"
            "plugin_common_buff_refresh_once"
        )
        ability = "battle/prefabs/[uc]dynamicabilities/selected_ability"

        def asset(name):
            if name not in {ability, animation}:
                raise ValueError("找不到原版资源")
            return {"logical_name": name}

        planner = Planner(
            {
                "roguelike": {
                    "topic_id": "rogue_6",
                    "relics": [{"id": "selected", "features": features}],
                    "squad": None,
                }
            },
            {},
            SimpleNamespace(asset=asset),
            None,
            None,
            Path("unused"),
            "unused",
        )
        plan_fixture_features(planner)
        self.assertFalse(planner.issues)
        self.assertEqual(set(planner.roots), {ability})
        features[4]["blackboard"] = [
            {"key": "card_anim", "valueStr": "plugin_common_buff_refresh_once"}
        ]
        plan_fixture_features(planner)
        self.assertFalse(planner.issues)
        self.assertEqual(set(planner.roots), {ability, animation})
        features[4]["blackboard"] = [
            {"key": "card_anim", "valueStr": "unknown_animation"}
        ]
        plan_fixture_features(planner)
        self.assertEqual(
            planner.issues[0]["subject"],
            animation.rsplit("/", 1)[0] + "/unknown_animation",
        )

    def test_rush_time_card_effect_uses_battle_ui_plugin_resource(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        roots = []
        planner.add = lambda name, reason: roots.append(name)
        environment = "battle/prefabs/[uc]envsystems/env_act44side_level_ctrl"
        planner.dynamic_field(
            environment,
            1,
            "._cardBuffEffectPluginKey",
            "plugin_act44side_rushtime_effect",
        )
        planner.dynamic_field(environment, 1, "._screenEffectKey", "map_064_screen_01")
        self.assertEqual(
            roots,
            [
                "arts/ui/[uc]battlecommon/ui_battle_plugin/cardeffect/plugin_act44side_rushtime_effect",
                "battle/prefabs/effects/map_064_screen_01",
            ],
        )

    def test_card_effect_enum_is_not_an_effect_resource(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        routes = []
        planner.route = lambda *args: routes.append(args)
        planner.dynamic_field("deck", 0, "._deckBuff.cardEffectType", "NONE")
        self.assertFalse(routes)
        planner.dynamic_field("deck", 0, ".effect", "NONE")
        self.assertEqual(routes[0][0:2], ("effect", "NONE"))
        planner.dynamic_field("other", 0, ".other.cardEffectType", "NONE")
        self.assertEqual(len(routes), 2)

    def test_exploration_features_and_enemy_addition_keep_battle_consumers(self):
        keys = [
            "up_reward",
            "map_gen_delta",
            "change_stage",
            "layer_meet_node_types",
            "battle_extra_gold_per_layer",
            "immediate_zone_clear",
            "immediate_cost",
            "vehicle_move_no_ap_cost",
            "layer_scrap_owned",
        ]
        features = [{"key": key, "blackboard": []} for key in keys]
        features.extend(
            [
                {
                    "key": "enemy_attribute_add",
                    "blackboard": [
                        {"key": "one_minus_status_resistance", "value": 1.5}
                    ],
                },
                {
                    "key": "global_buff_normal",
                    "blackboard": [
                        {"key": "key", "valueStr": "rogue_6_relic_inventory"}
                    ],
                },
            ]
        )
        snapshot = {
            "roguelike": {
                "topic_id": "rogue_6",
                "relics": [{"id": "selected", "layer": 0, "features": features}],
            }
        }
        original = json.dumps(snapshot, sort_keys=True)
        planner = Planner(snapshot, {}, None, None, None, Path("unused"), "unused")
        roots = []
        planner.route = lambda category, key, reason: roots.append((category, key))
        plan_fixture_features(planner)
        self.assertEqual(planner.issues, [])
        self.assertEqual(roots, [("globalbuff", "rogue_6_relic_inventory")])
        self.assertEqual(
            {row["key"] for row in planner.feature_classifications},
            {*keys, "enemy_attribute_add"},
        )
        self.assertEqual(json.dumps(snapshot, sort_keys=True), original)

    def test_hidden_group_filters_existing_schedule_without_hound_constraints(self):
        planner = Planner.__new__(Planner)
        planner.feature_classifications = []
        action = {
            "actionType": 6,
            "key": "trap_344_shadvr",
            "count": 1,
            "routeIndex": 10,
            "hiddenGroup": "shadvr",
        }
        planner.level_data = {
            "routes": [{} for _ in range(12)],
            "waves": [{"fragments": [{"actions": [action]}]}],
        }
        original = json.dumps(planner.level_data, sort_keys=True)
        planner.hidden_group("shadvr", "relic")
        self.assertEqual(planner.feature_classifications[0]["matching_actions"], 1)
        planner.hidden_group("shadvr2", "relic")
        self.assertEqual(planner.feature_classifications[1]["matching_actions"], 0)
        self.assertEqual(json.dumps(planner.level_data, sort_keys=True), original)
        with self.assertRaisesRegex(ValueError, "字符串key"):
            planner.hidden_group("", "relic")

    def test_buff_target_does_not_load_absent_enemy_audio(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.level_data = {}
        planner.table_reader = None
        planner.snapshot = {}
        planner.enemy_ids = {("enemy_2137_shsdgo", 0, "null")}
        planner.audio_identities = {
            "enemy_2137_shsdgo",
            "enemy_2145_cadejo",
            "rogue_6_level_15",
            "enemy_shchmr_dot",
        }
        with patch(
            "arkrogue.materials.catalog.audio_data.plan_battle_audio",
            return_value={"roots": [], "issues": []},
        ) as select:
            planner.audio()
        self.assertEqual(
            select.call_args.kwargs["audio_identities"],
            {"enemy_2137_shsdgo", "rogue_6_level_15", "enemy_shchmr_dot"},
        )

    def test_original_tile_audio_absence_checks_reference_and_current_mapping(self):
        old_table = "5e96594c42e740c4acbe6c6da928878d206dd34e14ea81083d25dcdb5adccfc8"
        current_table = (
            "6e259f1b6ab3015707e596488f6b36bdafc07a233f7bdfc84dfa7f5173b6ae94"
        )
        index = SimpleNamespace(asset=Mock())
        absent = [
            {
                "logical_name": f"audio/sound_beta_2/ambience/a_bat/a_bat_{clip}",
                "reason": f"AudioDB battle.ON_ENVSYS_TRIGGER_TILE.env_038_act47side.{event}.sounds.asset",
            }
            for event, clip in (("tile_float", "fltgrdp"), ("tile_drop", "fltgrdwn"))
        ]
        other = {"logical_name": absent[0]["logical_name"], "reason": "another event"}
        planner = Planner({}, {}, index, None, None, Path("unused"), "unused")
        planner.level_data = {}
        with patch.object(planner, "add") as add:
            for table_hash in (old_table, current_table, "unrelated-update", None):
                for available in (False, True):
                    with self.subTest(table=table_hash, available=available):
                        add.reset_mock()
                        index.asset.return_value = {} if available else None
                        plan = {
                            "roots": [*absent, other],
                            "issues": [],
                            "source": {"sha256": table_hash},
                        }
                        with patch(
                            "arkrogue.materials.catalog.audio_data.plan_battle_audio",
                            return_value=plan,
                        ):
                            planner.audio()
                        recognized = not available
                        self.assertEqual(
                            plan.get("unavailable_original_clips", []),
                            absent if recognized else [],
                        )
                        self.assertEqual(add.call_count, 1 if recognized else 3)
                        add.assert_called_with(other["logical_name"], other["reason"])

    def test_batch_preparation_uses_shared_store_and_individual_inventories(
        self,
    ):
        with temporary_directory() as temporary:
            root = Path(temporary)
            materials = root / "materials/version"
            materials.mkdir(parents=True)
            names = [
                "Arknights_Data/boot.config",
                "Arknights_Data/PersistentData/Bundles/a.ab",
                "Arknights_Data/PersistentData/Bundles/b.ab",
            ]
            manifest = {
                "files": [
                    {
                        "path": name,
                        "size": 1,
                        "sha256": hashlib.sha256(b"a").hexdigest(),
                    }
                    for name in names
                ]
            }
            for name in names:
                source = materials / "client" / name
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_bytes(b"a")
            manifest["files_digest_sha256"] = files_digest(manifest["files"])
            raw = json.dumps(manifest).encode()
            (materials / "manifest.json").write_bytes(raw)
            source_identity = hashlib.sha256(raw).hexdigest()
            catalog_path = root / "catalog/version/battle-catalog.json"
            catalog_path.parent.mkdir(parents=True)
            catalog_path.write_text(
                json.dumps(
                    {"operators": {"example": {"talents": []}}, "templates": {}}
                ),
                encoding="utf-8",
            )
            catalog_identity = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
            snapshots = [root / "a.json", root / "b.json"]
            plans = []
            for index, snapshot in enumerate(snapshots):
                snapshot.write_text(
                    json.dumps(
                        {
                            **json.loads(
                                (
                                    Path(__file__).resolve().parents[2]
                                    / "schemas/player/examples.json"
                                ).read_bytes()
                            )["battle-input"],
                            "test_identity": index,
                            "catalog_sha256": catalog_identity,
                            "source_manifest_sha256": source_identity,
                            "config_sha256": str(index) * 64,
                            "roguelike": {
                                "topic_id": "rogue_6",
                                "mode": 2,
                                "seed": 1,
                                "hp": 8,
                                "max_hp": 8,
                                "shield": 0,
                                "gold": 0,
                                "remain_population": 0,
                                "relics": [],
                                "squad": None,
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                plans.append(
                    {
                        "schema": "arkrogue-resource-plan-v1",
                        "ready": True,
                        "material_version": VERSION,
                        "source_manifest_sha256": source_identity,
                        "catalog_sha256": catalog_identity,
                        "config_sha256": str(index) * 64,
                        "snapshot_sha256": hashlib.sha256(
                            snapshot.read_bytes()
                        ).hexdigest(),
                        "roots": [],
                        "issues": [],
                        "packages": [
                            {
                                "name": f"{snapshot.stem}.ab",
                                "status": "verified_fixed_source",
                                "source": {
                                    "fixed": True,
                                    "relative_path": names[index + 1],
                                    "path": str(
                                        materials / "client" / names[index + 1]
                                    ),
                                    "bytes": 1,
                                    "sha256": hashlib.sha256(b"a").hexdigest(),
                                },
                            }
                        ],
                    }
                )
            converted = root / "converted"
            converted.mkdir()
            (converted / "prepared.json").write_text(
                json.dumps(
                    {
                        "store_id": "d" * 64,
                        "last_preparation": {
                            "converted_files": 0,
                            "new_files": 0,
                            "new_bytes": 0,
                        },
                        "state_root": str(root),
                        "resource_root": str(converted / "Arknights_Data"),
                        "files": [
                            {
                                "path": name,
                                "output_sha256": "c" * 64,
                                "output_bytes": 1,
                                "storage": "runtime"
                                if name.endswith("boot.config")
                                else "resource",
                            }
                            for name in names
                        ],
                    }
                ),
                encoding="utf-8",
            )
            args = SimpleNamespace(
                snapshot=snapshots[0],
                also=[snapshots[1]],
                cache_root=root / "cache/battle-resources",
                catalog=catalog_path,
                resources=root / "index",
                materials=materials,
                metadata=root / "metadata",
                python_tools=root / "tools",
                codec_source=root / "codec",
                client=None,
                no_convert=False,
            )
            from arkrogue.assets.conversion.battle_prep import _assemble

            with (
                patch(
                    "arkrogue.assets.conversion.battle_prep.plan_snapshot",
                    side_effect=plans,
                ) as planning,
                patch(
                    "arkrogue.assets.conversion.player_builder.prepare",
                    return_value=converted,
                ),
                patch(
                    "arkrogue.assets.conversion.battle_prep.atomic_json",
                    wraps=atomic_json,
                ) as publish,
            ):
                result = _assemble(args)
                publications = [
                    (str(path.resolve()), record)
                    for (path, record), _ in publish.call_args_list
                    if path.name == "prepared.json"
                ]
                self.assertEqual(
                    [path for path, _ in publications],
                    list(reversed(result["battles"])),
                )
                self.assertEqual(publications[-1][1], result)
                edited = json.loads(snapshots[0].read_bytes())
                edited["config_sha256"] = "7" * 64
                edited["roguelike"]["hp"] = 4
                args.snapshot = root / "edited.json"
                args.snapshot.write_text(json.dumps(edited), encoding="utf-8")
                args.also = []
                numeric = _assemble(args)
                self.assertEqual(planning.call_count, 2)
                self.assertEqual(numeric["config_sha256"], "7" * 64)
                self.assertNotEqual(
                    numeric["snapshot_sha256"], result["snapshot_sha256"]
                )
                self.assertEqual(numeric["store_id"], result["store_id"])
            self.assertTrue(result["ready"])
            self.assertEqual(result["schema"], "arkrogue-prepared-battle-v1")
            inventory = json.loads(Path(result["prepared_resources"]).read_bytes())
            self.assertEqual(set(inventory["selected_paths"]), {names[0], names[1]})
            self.assertFalse(list(args.cache_root.glob("*/set-*")))
            for index, path in enumerate(result["battles"]):
                launch = json.loads(Path(path).read_bytes())
                self.assertEqual(
                    launch["snapshot_sha256"], plans[index]["snapshot_sha256"]
                )
                self.assertEqual(
                    set(launch["selected_paths"]), {names[0], names[index + 1]}
                )
                self.assertEqual(launch["store_id"], "d" * 64)
                self.assertTrue(Path(launch["plan"]).is_file())
                own_inventory = Path(launch["prepared_resources"])
                self.assertEqual(own_inventory.parent, Path(path).parent)
                self.assertEqual(
                    set(json.loads(own_inventory.read_bytes())["selected_paths"]),
                    set(launch["selected_paths"]),
                )

    def test_level_enemy_resource_override_keeps_undefined_values_and_separates_variants(
        self,
    ):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        source = {
            "enemies": [
                {
                    "key": "enemy",
                    "value": [
                        {
                            "level": 0,
                            "enemyData": {
                                "prefabKey": {"m_defined": True, "m_value": "base"},
                                "talentBlackboard": [],
                            },
                        }
                    ],
                }
            ]
        }
        planner.table = lambda *_args, **_kwargs: source
        routes, consumed = [], []
        planner.route = lambda category, key, reason: routes.append((category, key))
        planner.add = lambda *_args, **_kwargs: None
        planner.hub = lambda *_args, **_kwargs: None
        planner.consume = lambda value, _reason: consumed.append(value)
        inherited = {
            "prefabKey": {"m_defined": False, "m_value": "ignored"},
            "talentBlackboard": [{"key": "summon.enemy_key", "valueStr": "summon"}],
        }
        planner.enemy("enemy", "level", resource_override=inherited)
        planner.enemy(
            "enemy",
            "level",
            resource_override={"prefabKey": {"m_defined": True, "m_value": "variant"}},
        )
        self.assertEqual(routes, [("enemy", "base"), ("enemy", "variant")])
        self.assertEqual(consumed[0]["talentBlackboard"], inherited["talentBlackboard"])
        self.assertEqual(
            source["enemies"][0]["value"][0]["enemyData"]["talentBlackboard"], []
        )

    def test_enemy_level_lookup_requires_exact_nonnegative_level(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        rows = [
            {"level": 0, "enemyData": {"prefabKey": "base"}},
            {"level": 2, "enemyData": {"prefabKey": "variant"}},
        ]
        planner.table = lambda *_args: {"enemies": [{"key": "enemy", "value": rows}]}
        selected = []
        planner.route = lambda category, key, reason: selected.append(key)
        planner.add = lambda *_args, **_kwargs: None
        planner.hub = lambda *_args: None
        planner.consume = lambda *_args: None

        planner.enemy("enemy", "effect", -1)
        planner.enemy("enemy", "effect", 2)
        planner.enemy("enemy", "effect", 1, input_path="effect.enemy_level")
        self.assertEqual(selected, ["base", "variant"])
        self.assertEqual(len(planner.issues), 1)
        self.assertEqual(planner.issues[0]["subject"], "effect.enemy_level")
        self.assertIn("没有等级 1", planner.issues[0]["reason"])

    def test_batch_selection_keeps_shared_packages_once_and_checks_identity(self):
        def plan(identity, package):
            return {
                "material_version": VERSION,
                "source_manifest_sha256": identity,
                "catalog_sha256": "catalog",
                "snapshot_sha256": package,
                "roots": [{"logical_name": package}],
                "issues": [],
                "packages": [
                    {
                        "name": package,
                        "source": {"sha256": package},
                        "status": "verified_fixed_source",
                    }
                ],
            }

        a, b = plan("source", "a.ab"), plan("source", "b.ab")
        combined = merge_plans([a, a, b])
        self.assertEqual(
            [row["name"] for row in combined["packages"]], ["a.ab", "b.ab"]
        )
        self.assertEqual(len(a["packages"]), 1)
        with self.assertRaisesRegex(ValueError, "身份不一致"):
            merge_plans([a, plan("other-source", "b.ab")])
        conflicting = plan("source", "a.ab")
        conflicting["packages"][0]["source"]["sha256"] = "different-bytes"
        with self.assertRaisesRegex(ValueError, "来源不一致"):
            merge_plans([a, conflicting])

    def test_audio_delegation_keeps_music_voice_suffix_and_reports_missing_bank(
        self,
    ):
        music = "audio/sound_beta_2/music/beta1_180603/m_bat_failed_intro_voice"
        selected = {
            "roots": [{"logical_name": music, "reason": "original LOSE bank intro"}],
            "issues": [],
            "source": {},
        }
        index = SimpleNamespace(source={})
        planner = Planner({}, {}, index, None, None, Path("unused"), "unused")
        planner.level_data = {"bgmEvent": "rl6normal1"}
        requested = []
        planner.add = lambda name, reason: requested.append(name)
        with patch(
            "arkrogue.materials.catalog.audio_data.plan_battle_audio",
            side_effect=lambda *_args, **_kwargs: selected,
        ):
            planner.audio()
            self.assertEqual(requested, [music])
            self.assertFalse(planner.issues)
            selected = {
                "roots": [],
                "issues": [
                    {
                        "subject": "missing_music_bank",
                        "reason": "required bank missing",
                    }
                ],
            }
            planner.audio()
        self.assertEqual(planner.issues[0]["subject"], "missing_music_bank")
        self.assertIn("missing", planner.issues[0]["reason"])

    def plan_character_voice(
        self, *, missing=(), invalid=(), required=False, theme=None
    ):
        index = ResourceIndex.__new__(ResourceIndex)
        index._asset_cache = {}
        index.source = {}
        index._database_sha256 = "index"
        index.bundles = {
            1: {"id": 1, "name": "voice.ab"},
            2: {"id": 2, "name": "voice_dependency.ab"},
        }
        index.dependencies = {1: [2]}
        index.connection = sqlite3.connect(":memory:")
        self.addCleanup(index.connection.close)
        index.connection.row_factory = sqlite3.Row
        index.connection.executescript("""
            CREATE TABLE assets(logical_name TEXT, bundle_id INTEGER, original_path TEXT);
            INSERT INTO assets VALUES ('audio/voice/deploy', 1, 'deploy.wav');
            INSERT INTO assets VALUES ('audio/voice/skill', 1, 'skill.wav');
            INSERT INTO assets VALUES ('battle/required', 2, 'required.prefab');
        """)

        def bundle(name):
            if name in missing:
                raise FileNotFoundError(name)
            if name in invalid:
                raise ValueError(f"资源包身份不符：{name}")
            return {"fixed": True, "sha256": name}

        materials = Materials.__new__(Materials)
        materials.manifest = {"hot_update_version": VERSION}
        materials.manifest_sha256 = "manifest"
        materials._bundle = Mock(side_effect=bundle)
        planner = Planner(
            {"catalog_sha256": "catalog"}, {}, index, materials, None, None, None
        )
        planner.level_data = {}
        planner.voice_skins = {"character": {}}
        roots = [
            {"logical_name": f"audio/voice/{cue}", "reason": cue}
            for cue in ("deploy", "skill", "unindexed")
        ]
        with (
            patch.object(planner, "table"),
            patch.object(planner, "audio_tables"),
            patch.object(planner, "service_table"),
            patch(
                "arkrogue.materials.catalog.audio_data.character_voice_roots",
                return_value=roots,
            ),
            patch(
                "arkrogue.materials.catalog.audio_data.plan_battle_audio",
                return_value={"roots": [], "issues": []},
            ),
        ):
            if required:
                planner.add("battle/required", "required battle resource")
            planner.audio()
            lookups = materials._bundle.call_args_list.copy()
            result = planner.result()
        return result, lookups

    def test_missing_indexed_voice_dependency_is_optional(self):
        result, lookups = self.plan_character_voice(missing={"voice_dependency.ab"})

        self.assertTrue(result["ready"])
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["roots"], [])
        self.assertEqual(result["packages"], [])
        self.assertEqual(lookups, [call("voice.ab"), call("voice_dependency.ab")])
        audio = result["audio"]
        self.assertEqual(
            audio["unavailable_character_voice_packages"], ["voice_dependency.ab"]
        )
        for root in audio["character_voice_roots"][:2]:
            self.assertTrue(root["indexed"])
            self.assertFalse(root["available"])
            self.assertEqual(root["missing_bundle"], "voice_dependency.ab")
        unindexed = audio["character_voice_roots"][2]
        self.assertFalse(unindexed["indexed"])
        self.assertFalse(unindexed["available"])
        self.assertNotIn("missing_bundle", unindexed)

    def test_available_indexed_voices_and_dependencies_are_selected(self):
        result, _ = self.plan_character_voice()

        self.assertTrue(result["ready"])
        self.assertEqual(
            [row["logical_name"] for row in result["roots"]],
            ["audio/voice/deploy", "audio/voice/skill"],
        )
        self.assertEqual(
            [row["name"] for row in result["packages"]],
            ["voice.ab", "voice_dependency.ab"],
        )
        self.assertEqual(result["audio"]["unavailable_character_voice_packages"], [])
        for root in result["audio"]["character_voice_roots"][:2]:
            self.assertTrue(root["indexed"])
            self.assertTrue(root["available"])

    def test_corrupt_voice_dependency_blocks_even_if_voice_package_is_missing(self):
        result, _ = self.plan_character_voice(
            missing={"voice.ab"}, invalid={"voice_dependency.ab"}
        )

        self.assertFalse(result["ready"])
        self.assertEqual(
            [row["subject"] for row in result["issues"]], ["voice_dependency.ab"]
        )

    def test_missing_voice_dependency_required_by_battle_still_blocks(self):
        result, _ = self.plan_character_voice(
            missing={"voice_dependency.ab"}, required=True
        )

        self.assertFalse(result["ready"])
        self.assertEqual(
            [row["logical_name"] for row in result["roots"]], ["battle/required"]
        )
        self.assertEqual(
            [row["status"] for row in result["packages"]], ["missing_or_mismatched"]
        )

    def test_public_i18n_packages_survive_selection_without_units_or_relics(self):
        current_script = "gamedata/[uc]lua/hotfixes/currenthotfix.lua"
        paths = {"i18n/local_pref": 2, "i18n/string_map": 3, current_script: 4}
        index = SimpleNamespace(
            source={},
            database_sha256="index",
            dependencies={},
            bundles={
                1: {"id": 1, "name": "common.ab"},
                2: {"id": 2, "name": "local_pref.ab"},
                3: {"id": 3, "name": "string_map.ab"},
                4: {"id": 4, "name": "current_lua.ab"},
            },
            table_name=lambda stem: stem,
            lua_scripts=lambda: [current_script],
            asset=lambda name: {"logical_name": name, "bundle_id": paths.get(name, 1)},
            closure=lambda roots: sorted(roots),
        )
        materials = SimpleNamespace(
            manifest_sha256="manifest",
            manifest={"hot_update_version": VERSION},
            bundle=lambda _name: {"fixed": True},
        )
        snapshot = {
            "schema": BATTLE_INPUT_SCHEMA,
            "material_version": VERSION,
            "source_manifest_sha256": "manifest",
            "config_sha256": "config",
            "catalog_sha256": "catalog",
            "stage": {"node_type": 1, "difficulty": 1},
            "operators": [],
            "roguelike": {"topic_id": "rogue_6", "relics": [], "squad": None},
        }
        planner = Planner(
            snapshot,
            {"material_version": VERSION},
            index,
            materials,
            None,
            Path("unused"),
            "unused",
        )
        with patch.object(planner, "scan"):
            result = planner.public_resources()
        self.assertTrue(result["ready"])
        self.assertTrue(set(paths) <= {row["logical_name"] for row in result["roots"]})
        self.assertTrue(
            {"local_pref.ab", "string_map.ab", "current_lua.ab"}
            <= {row["name"] for row in result["packages"]}
        )

    def test_any_required_table_mapping_missing_stops_before_battle_selection(self):
        snapshot = {
            "schema": BATTLE_INPUT_SCHEMA,
            "material_version": VERSION,
            "source_manifest_sha256": "manifest",
            "config_sha256": "config",
            "catalog_sha256": "catalog",
        }
        index = SimpleNamespace(
            source={},
            database_sha256="index",
            bundles={},
            dependencies={},
            closure=lambda _roots: [],
        )
        for table in BOOTSTRAP_TABLES:
            with self.subTest(table=table):
                mapping = {
                    key: value for key, value in TABLE_STEMS.items() if key != table
                }
                planner = Planner(
                    snapshot,
                    {"material_version": VERSION},
                    index,
                    SimpleNamespace(
                        manifest_sha256="manifest",
                        manifest={"hot_update_version": VERSION},
                    ),
                    None,
                    Path("unused"),
                    "unused",
                )
                with (
                    patch("arkrogue.assets.planning.planner.TABLE_STEMS", mapping),
                    patch.object(planner, "level") as level,
                ):
                    result = planner.run()
                self.assertFalse(result["ready"])
                self.assertIn(table, result["issues"][0]["reason"])
                self.assertEqual(result["roots"], [])
                level.assert_not_called()

    def test_single_battle_planning_reuses_catalog_index_digests_and_tables(self):
        with temporary_directory() as directory:
            state = Path(directory)
            materials = state / "materials" / "version"
            materials.mkdir(parents=True)
            (materials / "manifest.json").write_bytes(b"{}")
            catalog = state / "battle-catalog.json"
            catalog.write_bytes(b'{"material_version":"version"}')
            snapshot = {
                "catalog_sha256": sha256(catalog),
                "roguelike": {"topic_id": "rogue_6"},
            }
            resources = state / "resources.sqlite"
            metadata = state / "declarations.sqlite"
            metadata.write_bytes(b"initial-declarations")

            def write_resources(path, name):
                with sqlite3.connect(path) as connection:
                    connection.executescript("""
                        CREATE TABLE source(sha256 TEXT);
                        INSERT INTO source VALUES ('original-index');
                        CREATE TABLE bundles(id INTEGER, name TEXT);
                        CREATE TABLE dependencies(bundle_id INTEGER, ordinal INTEGER, dependency_id INTEGER);
                        INSERT INTO dependencies VALUES (1, 0, 2);
                    """)
                    connection.execute("INSERT INTO bundles VALUES (1, ?)", (name,))
                connection.close()

            write_resources(resources, "initial")
            reuse = {}
            catalog_reads = []
            read_bytes = Path.read_bytes

            def track_reads(path):
                if path == catalog:
                    catalog_reads.append(path)
                return read_bytes(path)

            def reader(*_, metadata, index_digests, verifier, state, check_same_thread):
                return SimpleNamespace(
                    sources={
                        "resource_index": {"sha256": index_digests["resource_index"]}
                    },
                    unity=None,
                    public_key=None,
                    close=lambda: None,
                    release_bundles=lambda: None,
                )

            with (
                patch.object(Path, "read_bytes", track_reads),
                patch(
                    "arkrogue.assets.planning.planner.sha256", wraps=sha256
                ) as digest,
                patch(
                    "arkrogue.materials.catalog.store.CatalogReader", side_effect=reader
                ) as reader_mock,
                patch("arkrogue.assets.planning.planner.Materials"),
                patch("arkrogue.assets.planning.planner.Planner") as planner,
                patch(
                    "arkrogue.assets.planning.request.bind_plan",
                    side_effect=lambda plan, _: plan,
                ),
            ):
                planner.return_value.run.side_effect = dict

                def plan(stage, *, force=False):
                    with FileVerifier(state, force=force) as verifier:
                        return plan_snapshot(
                            {**snapshot, "stage_id": stage},
                            catalog,
                            resources,
                            materials,
                            metadata,
                            state,
                            state,
                            reuse=reuse,
                            verifier=verifier,
                            reference_cache=False,
                        )

                first = plan("first")
                first_catalog, first_index = planner.call_args.args[1:3]
                self.assertIsInstance(
                    reader_mock.call_args.kwargs["verifier"], FileVerifier
                )
                self.assertEqual(reader_mock.call_args.kwargs["state"], state)
                second = plan("second")
                second_catalog, second_index = planner.call_args.args[1:3]
                self.assertNotEqual(first["snapshot_sha256"], second["snapshot_sha256"])
                self.assertEqual(catalog_reads, [catalog])
                self.assertEqual(
                    digest.call_args_list, [call(resources), call(metadata)]
                )
                self.assertIs(second_catalog, first_catalog)
                self.assertIs(second_index.bundles, first_index.bundles)
                self.assertIs(second_index.dependencies, first_index.dependencies)
                self.assertIsNot(second_index.connection, first_index.connection)

                digest.reset_mock()
                replacement = resources.with_suffix(".new")
                write_resources(replacement, "changed")
                replacement.replace(resources)
                metadata.write_bytes(b"different-sized-declarations")
                plan("third")
                new_index = planner.call_args.args[2]
                self.assertEqual(new_index.bundles[1]["name"], "changed")
                self.assertIsNot(new_index.bundles, first_index.bundles)
                self.assertEqual(
                    digest.call_args_list, [call(resources), call(metadata)]
                )

                digest.reset_mock()
                plan("fourth", force=True)
                self.assertEqual(catalog_reads, [catalog, catalog])
                self.assertEqual(
                    digest.call_args_list, [call(resources), call(metadata)]
                )

    def test_planning_readers_are_reused_and_released_on_file_change(self):
        with temporary_directory() as directory:
            root = Path(directory)
            client = root / "client"
            catalog = root / "battle-catalog.json"
            resources = root / "resources.sqlite"
            manifest = root / "manifest.json"
            metadata = root / "metadata.sqlite"
            for path in (
                catalog,
                resources,
                manifest,
                metadata,
                client / "Arknights_Data/il2cpp_data/Metadata/global-metadata.dat",
                client / "Arknights_Data/sharedassets0.assets",
                client / "Arknights_Data/PersistentData/Bundles/resource.idx",
            ):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"original")
            materials = SimpleNamespace(
                client=client,
                manifest_path=manifest,
                manifest={"manifest_name": "resource.idx"},
            )
            first, second = Mock(), Mock()
            first.sources = second.sources = {"resource_index": {"sha256": "original"}}
            cache = {}
            with (
                patch(
                    "arkrogue.assets.planning.planner.Materials",
                    return_value=materials,
                ),
                patch(
                    "arkrogue.materials.catalog.store.CatalogReader",
                    side_effect=[first, second],
                ) as read,
                patch("arkrogue.assets.planning.planner.ResourceIndex") as index,
                patch("arkrogue.assets.planning.planner.ObjectReader"),
            ):

                def open_readers():
                    return planning_environment(
                        resources,
                        root,
                        metadata,
                        root,
                        root,
                        None,
                        cache,
                        None,
                        keep_readers=True,
                        catalog_path=catalog,
                    )

                try:
                    with open_readers(), open_readers():
                        read.assert_called_once()
                        index.assert_called_once()
                    metadata.write_bytes(b"changed metadata")
                    with open_readers():
                        self.assertEqual(read.call_count, 2)
                        first.close.assert_called_once()
                finally:
                    close_planning_cache(cache)
                second.close.assert_called_once()

    def test_parsed_tables_reuse_memory_without_publishing_a_reference_record(self):
        reader = Mock()
        reader.text_source.return_value = (
            {
                "logical_name": "gamedata/excel/audio_data",
                "original_path": "table",
                "bundle_id": 2,
            },
            "table.ab",
        )
        references = Mock()
        materials = Mock()
        materials.verify.return_value = {"sha256": "table-digest"}
        cache = {}
        decode = Mock(return_value=({"audio": [1]}, {"bundle_id": 2}))
        for _ in range(2):
            planner = Planner(
                {},
                {},
                None,
                materials,
                None,
                None,
                "public-key",
                reader,
                cache,
                references=references,
            )
            value, _provenance = planner.table_fact(
                "audio", "gamedata/excel/audio_data", decode
            )
            self.assertEqual(value, {"audio": [1]})
        decode.assert_called_once()
        references.resolve.assert_not_called()

    def test_dependency_cycle_and_missing_dependency(self):
        with temporary_directory() as directory:
            path = Path(directory) / "index.sqlite"
            with sqlite3.connect(path) as connection:
                connection.executescript("""
                    CREATE TABLE source(sha256 TEXT);
                    INSERT INTO source VALUES ('original-index');
                    CREATE TABLE bundles(id INTEGER,name TEXT);
                    INSERT INTO bundles VALUES (1,'a'),(2,'b'),(3,'unselected');
                    CREATE TABLE dependencies(bundle_id INTEGER,ordinal INTEGER,dependency_id INTEGER);
                    INSERT INTO dependencies VALUES (1,0,2),(2,0,1);
                    CREATE TABLE assets(id INTEGER,logical_name TEXT,bundle_id INTEGER);
                    INSERT INTO assets VALUES (1,'battle/prefabs/effects/one',1);
                    INSERT INTO assets VALUES (2,'gamedata/excel/stage_tableab0123',1);
                    INSERT INTO assets VALUES (3,'gamedata/excel/stage_table_archive',1);
                """)
            connection.close()
            index = ResourceIndex(path)
            try:
                self.assertEqual(index.closure({1}), [1, 2])
                self.assertEqual(
                    index.asset("BATTLE/PREFABS/EFFECTS/ONE")["bundle_id"], 1
                )
                self.assertEqual(
                    index.table_name("gamedata/excel/stage_table"),
                    "gamedata/excel/stage_tableab0123",
                )
                index.dependencies[2].append(99)
                with self.assertRaisesRegex(ValueError, "不存在的包"):
                    index.closure({1})
            finally:
                index.connection.close()

    def test_split_damage_requires_the_hit_effect_only_when_enabled(self):
        def lookup(name, *, allow_missing=False):
            if name.endswith("/present"):
                return {"logical_name": name}
            if name.endswith("/missing") and allow_missing:
                return None
            raise ValueError(f"特效无法唯一匹配：{name}")

        planner = Planner(
            {}, {}, SimpleNamespace(asset=lookup), None, None, Path("unused"), "unused"
        )
        node = {
            "$type": "Torappu.Battle.Action.Nodes+SplitDamageByMultiAttack, Assembly-CSharp",
            "_damageConfig": {"hitEffectKey": "present", "createEffect": False},
        }
        planner.consume(node, "damage")
        self.assertIn("battle/prefabs/effects/present", planner.roots)
        node["_damageConfig"]["hitEffectKey"] = "missing"
        planner.consume(node, "damage")
        self.assertEqual(planner.issues, [])
        node["_damageConfig"]["createEffect"] = True
        planner.consume(node, "damage")
        self.assertEqual(
            [issue["subject"] for issue in planner.issues],
            ["battle/prefabs/effects/missing"],
        )

    def test_hierarchy_does_not_scan_other_prefabs_in_shared_package(self):
        def obj(identifier, kind, data):
            return SimpleNamespace(
                path_id=identifier,
                type=SimpleNamespace(name=kind),
                read_typetree=lambda: data,
            )

        def pointer(identifier):
            return {"m_FileID": 0, "m_PathID": identifier}

        root = obj(1, "GameObject", {"component": pointer(2)})
        selected = obj(2, "MonoBehaviour", {"_effect": "selected", "owner": pointer(1)})
        unrelated = obj(3, "MonoBehaviour", {"_effect": "unrelated"})
        file = SimpleNamespace(objects={1: root, 2: selected, 3: unrelated})
        for item in file.objects.values():
            item.assets_file = file
        reader = ObjectReader(None, None, None)
        reader.locate = lambda _asset: root
        self.assertEqual([row[0] for row in reader._graph({})], [1, 2])

    def test_hub_selects_only_requested_key_and_reports_missing_key(self):
        added = []
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        planner.hubs["hub"] = {"selected": "arts/selected", "other": "arts/other"}
        planner.roots["hub"] = {}
        planner.add = lambda name, reason, **kwargs: added.append(name)
        planner.hub("hub", "selected", "test")
        self.assertEqual(added, ["hub", "arts/selected"])
        planner.hub("hub", "missing", "test")
        self.assertEqual(len(planner.issues), 1)
        self.assertNotIn("arts/other", added)

    def test_selected_dynamic_feature_and_unknown_feature(self):
        snapshot = {
            "roguelike": {
                "topic_id": "rogue_6",
                "squad": None,
                "relics": [
                    {
                        "id": "selected_relic",
                        "features": [
                            {
                                "key": "char_ability_new",
                                "blackboard": [
                                    {"key": "key", "valueStr": "selected_ability"}
                                ],
                            },
                            {"key": "unknown_future_feature", "blackboard": []},
                        ],
                    }
                ],
            }
        }
        planner = Planner(snapshot, {}, None, None, None, Path("unused"), "unused")
        requested = []
        planner.route = lambda category, key, reason: requested.append((category, key))
        plan_fixture_features(planner)
        self.assertEqual(requested, [("ability", "selected_ability")])
        self.assertEqual(len(planner.issues), 1)
        self.assertIn("unknown_future_feature", planner.issues[0]["reason"])

    def test_original_numeric_features_and_lifepoint_rune_need_no_resource(self):
        keys = [
            "char_squad_attribute_mul",
            "char_squad_attribute_add",
            "char_squad_attribute_mul_ex",
            "char_squad_attribute_add_ex",
            "char_random_target_attribute_random_multi",
            "layer_char_attribute_mul_by_prob",
            "layer_char_attribute_final_scaler",
            "char_cost_add",
            "layer_level_char_limit_add",
            "level_init_cost_add_by_layer",
            "level_init_cost_add_by_squad",
            "level_max_cost_set",
            "level_max_cost_add",
            "level_life_point_add",
            "level_life_point_modify_scale",
            "level_cost_increase_time_mul",
            "misc_shuffle_deck_atk",
            "enemy_skill_attributedata_assign",
            "global_buff_override_blackboard",
            "deck_mutation_effect",
            "roguelike_character_in_candle",
            "misc_rogue_message_list",
        ]
        planner = Planner(
            {
                "roguelike": {
                    "topic_id": "rogue_6",
                    "relics": [
                        {
                            "id": "entry",
                            "features": [
                                {"key": key, "blackboard": []} for key in keys
                            ],
                        }
                    ],
                    "squad": None,
                },
                "stage": {"difficulty": 8},
            },
            {},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        plan_fixture_features(planner)
        planner.level_data = {
            "runes": [
                {"key": "global_lifepoint", "difficultyMask": 8, "blackboard": []}
            ]
        }
        planner.runes()
        self.assertFalse(planner.issues, planner.issues)
        self.assertEqual(len(planner.feature_classifications), len(keys) + 1)

    def test_cost_selected_target_uses_random_target_ability_resources(self):
        planner = Planner(
            {
                "roguelike": {
                    "topic_id": "rogue_6",
                    "relics": [
                        {
                            "id": "entry",
                            "features": [
                                {
                                    "key": "char_specific_target_attribute_cost",
                                    "blackboard": [
                                        {"key": "effect", "valueStr": "selected_effect"}
                                    ],
                                }
                            ],
                        }
                    ],
                    "squad": None,
                }
            },
            {},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        requested = []
        planner.route = lambda category, key, reason: requested.append((category, key))
        plan_fixture_features(planner)
        self.assertFalse(planner.issues, planner.issues)
        self.assertEqual(
            requested, [("ability", "EmptyEffect"), ("effect", "selected_effect")]
        )

    def test_global_buff_prepares_camera_effect_for_conditional_and_normal_records(
        self,
    ):
        planner = Planner(
            {
                "roguelike": {
                    "topic_id": "rogue_6",
                    "relics": [
                        {
                            "id": "entry",
                            "features": [
                                {
                                    "key": key,
                                    "blackboard": [
                                        {"key": "key", "valueStr": "buff"},
                                        {"key": "effect", "valueStr": "camera_effect"},
                                    ],
                                }
                                for key in (
                                    "global_buff_normal",
                                    "global_buff_with_condition",
                                )
                            ],
                        }
                    ],
                    "squad": None,
                }
            },
            {},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        requested = []
        planner.route = lambda category, key, reason: requested.append((category, key))
        plan_fixture_features(planner)
        self.assertFalse(planner.issues, planner.issues)
        self.assertEqual(
            requested, [("globalbuff", "buff"), ("effect", "camera_effect")] * 2
        )

    def test_layer_hidden_group_uses_existing_level_schedule(self):
        planner = Planner(
            {
                "roguelike": {
                    "topic_id": "rogue_6",
                    "relics": [
                        {
                            "id": "entry",
                            "features": [
                                {
                                    "key": "level_hidden_group_enable_layer",
                                    "blackboard": [],
                                }
                            ],
                        }
                    ],
                    "squad": None,
                }
            },
            {},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        plan_fixture_features(planner)
        self.assertFalse(planner.issues, planner.issues)
        self.assertEqual(
            planner.feature_classifications[0]["resource_consumption"],
            "existing_level_schedule",
        )

    def test_random_token_feature_prepares_every_original_candidate(self):
        planner = Planner(
            {
                "roguelike": {
                    "topic_id": "rogue_6",
                    "relics": [
                        {
                            "id": "entry",
                            "features": [
                                {
                                    "key": "misc_random_insert_token_card",
                                    "blackboard": [
                                        {
                                            "key": "token_key",
                                            "valueStr": "trap_a|trap_b",
                                        },
                                        {"key": "skill", "value": 0},
                                        {"key": "level", "value": 1},
                                    ],
                                }
                            ],
                        }
                    ],
                    "squad": None,
                }
            },
            {},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        requested = []
        planner.token = lambda key, reason, **options: requested.append((key, options))
        plan_fixture_features(planner)
        self.assertFalse(planner.issues, planner.issues)
        self.assertEqual(
            requested,
            [
                ("trap_a", {"skill_index": 0}),
                ("trap_b", {"skill_index": 0}),
            ],
        )

    def test_enemy_blackboard_string_override_remains_unresolved(self):
        planner = Planner(
            {
                "roguelike": {
                    "topic_id": "rogue_6",
                    "relics": [
                        {
                            "id": "entry",
                            "features": [
                                {
                                    "key": "enemy_talent_blackboard_assign",
                                    "blackboard": [
                                        {"key": "talent_key", "valueStr": "talent"},
                                        {"key": "key", "valueStr": "factor"},
                                        {"key": "value", "value": 3.0},
                                    ],
                                },
                                {
                                    "key": "enemy_skill_blackboard_assign",
                                    "blackboard": [
                                        {"key": "skill_name", "valueStr": "skill"},
                                        {"key": "key", "valueStr": "enemy_key"},
                                        {
                                            "key": "value_str",
                                            "valueStr": "dynamic_resource",
                                        },
                                    ],
                                },
                            ],
                        }
                    ],
                    "squad": None,
                }
            },
            {},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        plan_fixture_features(planner)
        self.assertEqual(len(planner.feature_classifications), 1)
        self.assertEqual(
            planner.feature_classifications[0]["key"], "enemy_talent_blackboard_assign"
        )
        self.assertEqual(len(planner.issues), 1)
        self.assertIn("dynamic_resource", planner.issues[0]["reason"])
        self.assertIn("skill_name='skill'", planner.issues[0]["reason"])
        self.assertIn("key='enemy_key'", planner.issues[0]["reason"])

    def test_spawn_skill_override_requires_a_level_enemy_reference(self):
        feature = {
            "key": "enemy_skill_blackboard_assign",
            "blackboard": [
                {"key": "skill_name", "valueStr": "Spawn"},
                {"key": "key", "valueStr": "enemy_key"},
                {"key": "value_str", "valueStr": "replacement"},
            ],
        }
        for references in ([], [{"id": "replacement"}]):
            with self.subTest(references=references):
                planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
                planner.level_data = {"enemy_db_references": references}
                planner.features([{"id": "entry", "features": [feature]}])
                if references:
                    self.assertFalse(planner.issues)
                    self.assertEqual(
                        planner.feature_classifications[0]["target_enemy"],
                        "replacement",
                    )
                else:
                    self.assertFalse(planner.feature_classifications)
                    self.assertIn("不在本场敌人引用", planner.issues[0]["reason"])

    def test_enemy_blackboard_override_missing_required_keys_is_noop(self):
        records = [
            {
                "key": "enemy_talent_blackboard_assign",
                "blackboard": [
                    {"key": "key", "valueStr": "enemy_key"},
                    {"key": "value_str", "valueStr": "unused_enemy"},
                ],
            },
            {
                "key": "enemy_skill_blackboard_assign",
                "blackboard": [
                    {"key": "skill_name", "valueStr": "skill"},
                    {"key": "value_str", "valueStr": "unused_enemy"},
                ],
            },
        ]
        planner = Planner(
            {
                "roguelike": {
                    "topic_id": "rogue_6",
                    "relics": [{"id": "entry", "features": records}],
                    "squad": None,
                }
            },
            {},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        plan_fixture_features(planner)
        self.assertFalse(planner.issues, planner.issues)
        self.assertEqual(
            [x["resource_consumption"] for x in planner.feature_classifications],
            ["none_original_missing_blackboard_key"] * 2,
        )

    def test_environment_feature_uses_original_blackboard_key(self):
        snapshot = {
            "roguelike": {
                "topic_id": "rogue_6",
                "relics": [],
                "squad": None,
                "generated_effects": {
                    "rule_set": "entry",
                    "outer_buffs": [
                        {
                            "key": "misc_add_env_system",
                            "blackboard": [
                                {"key": "key", "valueStr": "env_047_rogue6_storm"}
                            ],
                        }
                    ],
                },
            }
        }
        planner = Planner(snapshot, {}, None, None, None, Path("unused"), "unused")
        requested = []
        planner.route = lambda category, key, reason: requested.append(
            (category, key, reason)
        )
        plan_fixture_features(planner)
        self.assertEqual(
            requested, [("environment", "env_047_rogue6_storm", "entry.features[0]")]
        )
        self.assertFalse(planner.issues, planner.issues)
        snapshot["roguelike"]["generated_effects"]["outer_buffs"][0]["blackboard"][0][
            "valueStr"
        ] = ""
        plan_fixture_features(planner)
        self.assertEqual(len(requested), 1)
        self.assertTrue(planner.issues)

    def test_topic_token_feature_uses_first_string_and_numeric_values(self):
        planner = Planner({}, {}, None, None, None, Path("unused"), "unused")
        selected = []
        planner.token = lambda key, reason, **kwargs: selected.append((key, kwargs))
        planner.features(
            [
                {
                    "id": "topic_entry",
                    "features": [
                        {
                            "key": "misc_insert_token_card",
                            "blackboard": [
                                {"key": "token_key", "value": 8, "valueStr": None},
                                {
                                    "key": "TOKEN_KEY",
                                    "value": 0,
                                    "valueStr": "first_token",
                                },
                                {
                                    "key": "token_key",
                                    "value": 0,
                                    "valueStr": "later_token",
                                },
                                {"key": "skill", "value": 9, "valueStr": "text"},
                                {"key": "SKILL", "value": -0.75, "valueStr": None},
                                {"key": "skill", "value": 2, "valueStr": None},
                                {"key": "skill_level", "value": 1.75, "valueStr": None},
                            ],
                        }
                    ],
                }
            ]
        )
        self.assertFalse(planner.issues, planner.issues)
        self.assertEqual(
            selected, [("first_token", {"skill_index": -1, "skill_level": 1})]
        )

    def test_original_entry_exploration_features_preserve_input_and_other_consumers(
        self,
    ):
        features = [
            {
                "key": "shop_recycle_discount",
                "blackboard": [
                    {"key": "ratio", "value": 0.5, "valueStr": None},
                    {"key": "in_weather", "value": 1.0, "valueStr": None},
                ],
            },
            {
                "key": "shop_ban_slot",
                "blackboard": [
                    {"key": "count", "value": 3.0, "valueStr": None},
                    {"key": "in_weather", "value": 1.0, "valueStr": None},
                ],
            },
            {
                "key": "copper_exchange",
                "blackboard": [
                    {"key": "trig_type", "valueStr": "PUT_BACK"},
                    {"key": "id", "valueStr": "rogue_5_copper_B_01_a"},
                ],
            },
            {
                "key": "secret_into_reward_once",
                "blackboard": [
                    {"key": "id", "valueStr": "rogue_5_band_23_3_sp"},
                    {"key": "count", "value": 1.0},
                ],
            },
            {
                "key": "spzone_battle_temp_char",
                "blackboard": [
                    {"key": "count", "value": 1.0},
                    {"key": "squad_limit", "value": 13.0},
                ],
            },
            {
                "key": "battle_finish_char_buff",
                "blackboard": [
                    {"key": "char_buff_list", "valueStr": "battleEntranceDisableBuff"},
                    {"key": "battle_result", "value": 3.0},
                    {"key": "is_duel", "value": 1.0},
                ],
            },
            {
                "key": "map_ban_clear",
                "blackboard": [{"key": "in_weather", "value": 1.0, "valueStr": None}],
            },
            {
                "key": "char_ability_new",
                "blackboard": [{"key": "key", "valueStr": "entry_ability"}],
            },
            {"key": "unknown_future_feature", "blackboard": []},
        ]
        snapshot = {
            "roguelike": {
                "topic_id": "rogue_6",
                "relics": [],
                "generated_effects": {
                    "rule_set": "original-rl06-entry-2026-11-03-v1",
                    "outer_buffs": features,
                },
            }
        }
        original = json.dumps(snapshot, sort_keys=True)
        planner = Planner(snapshot, {}, None, None, None, Path("unused"), "unused")
        requested = []
        planner.route = lambda category, key, reason: requested.append((category, key))

        plan_fixture_features(planner)

        self.assertEqual(json.dumps(snapshot, sort_keys=True), original)
        self.assertEqual(requested, [("ability", "entry_ability")])
        self.assertEqual(len(planner.issues), 1, planner.issues)
        self.assertIn("unknown_future_feature", planner.issues[0]["reason"])
        self.assertEqual(
            {
                row["key"]: row["resource_consumption"]
                for row in planner.feature_classifications
            },
            dict.fromkeys(
                (
                    "shop_recycle_discount",
                    "shop_ban_slot",
                    "copper_exchange",
                    "secret_into_reward_once",
                    "spzone_battle_temp_char",
                    "battle_finish_char_buff",
                    "map_ban_clear",
                ),
                "none_unregistered_battle_relic",
            ),
        )

    def test_unregistered_exploration_features_do_not_request_battle_resources(self):
        keys = [
            "layer_pass_stage",
            "relic_layer_reward",
            "next_recruit_upgrade_char_buff",
            "item_cover_set",
            "change_node_content",
            "force_add_choice",
            "force_next_scene",
            "immediate_node_attach_buff",
            "init_gift",
            "init_mode_relic",
            "init_support_multi_chance",
            "weather_prob_up_once",
            "zone_into_cost_once",
            "zone_into_force_weather",
            "zone_into_reward_once",
        ]
        squad_keys = [
            "change_shop_slot_pool",
            "immediate_recruit",
            "immediate_reward_on_weather_clear",
            "limited_direct_upgrade",
            "node_into_reward",
            "random_node_clear_on_vehicle_move",
            "recruit_cost",
            "recruit_cost_sub_profession",
            "shop_recycle_reward",
            "upgrade_cost",
            "upgrade_cost_sub_profession",
        ]
        battle_keys = ["char_attribute_mul", "level_char_limit_add"]
        planner = Planner(
            {
                "roguelike": {
                    "topic_id": "rogue_6",
                    "relics": [
                        {
                            "id": "selected",
                            "features": [{"key": k, "blackboard": []} for k in keys],
                        }
                    ],
                    "squad": {
                        "id": "selected_squad",
                        "features": [
                            {"key": key, "blackboard": []}
                            for key in squad_keys + battle_keys
                        ],
                    },
                }
            },
            {},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        plan_fixture_features(planner)
        self.assertFalse(planner.issues, planner.issues)
        self.assertEqual(
            {
                row["key"]: row["resource_consumption"]
                for row in planner.feature_classifications
            },
            {
                **dict.fromkeys(keys + squad_keys, "none_unregistered_battle_relic"),
                **dict.fromkeys(battle_keys, "none_original_data_preprocess"),
            },
        )
        self.assertFalse(planner.roots)

    def test_bound_character_buffs_collect_only_selected_resources(self):
        planner = Planner(
            {
                "roguelike": {
                    "topic_id": "rogue_6",
                    "relics": [],
                    "squad": None,
                    "entry": {
                        "char_buffs": [
                            {
                                "id": "bound_buff",
                                "features": [
                                    {
                                        "key": "char_ability_new",
                                        "blackboard": [
                                            {
                                                "key": "key",
                                                "valueStr": "selected_ability",
                                            }
                                        ],
                                    },
                                    {
                                        "key": "char_attribute_add",
                                        "blackboard": [
                                            {"key": "attack_speed", "value": 50}
                                        ],
                                    },
                                    {"key": "unknown_bound_feature", "blackboard": []},
                                ],
                            }
                        ]
                    },
                }
            },
            {},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        requested = []
        planner.route = lambda category, key, reason: requested.append((category, key))
        plan_fixture_features(planner)
        self.assertEqual(requested, [("ability", "selected_ability")])
        self.assertEqual(len(planner.issues), 1)
        self.assertIn("unknown_bound_feature", planner.issues[0]["reason"])
        self.assertEqual(
            planner.feature_classifications[0]["key"], "char_attribute_add"
        )

    def test_random_attribute_resources_include_original_ability_and_selected_effect(
        self,
    ):
        planner = Planner(
            {
                "roguelike": {
                    "topic_id": "rogue_6",
                    "squad": None,
                    "relics": [
                        {
                            "id": "random_relic",
                            "features": [
                                {
                                    "key": "char_random_target_attribute",
                                    "blackboard": [
                                        {"key": "effect", "valueStr": "selected_effect"}
                                    ],
                                }
                            ],
                        }
                    ],
                }
            },
            {},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        requested = []
        planner.route = lambda category, key, reason: requested.append((category, key))
        plan_fixture_features(planner)
        self.assertEqual(
            requested, [("ability", "EmptyEffect"), ("effect", "selected_effect")]
        )
        self.assertFalse(planner.issues)

    def test_fix_transaction_preserves_baseline_identity_and_appends_inventory(self):
        with temporary_directory() as directory:
            root = Path(directory)
            material = root / "materials"
            (material / "client").mkdir(parents=True)
            source = root / "official.ab"
            source.write_bytes(b"official-selected-package")
            manifest = {"files": [], "files_digest_sha256": files_digest([])}
            manifest_path = material / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            original_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
            relative = "Arknights_Data/PersistentData/Bundles/selected.ab"
            source_row = {
                "path": str(source),
                "relative_path": relative,
                "bytes": source.stat().st_size,
                "source_mtime_ns": source.stat().st_mtime_ns,
                "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            }
            plan = {
                "source_manifest_sha256": original_sha,
                "roots": [],
                "packages": [{"status": "available_not_fixed", "source": source_row}],
            }
            try:

                def fail_manifest(path, value, **kwargs):
                    if path.name == "resource-inventory.json":
                        raise OSError("simulated manifest commit failure")
                    return atomic_json(path, value, **kwargs)

                with patch(
                    "arkrogue.assets.conversion.selection.atomic_json",
                    side_effect=fail_manifest,
                ):
                    with self.assertRaisesRegex(OSError, "commit failure"):
                        fix_selected_sources(
                            material, plan, "frozen-snapshot", root / "new-staging"
                        )
                self.assertEqual(
                    hashlib.sha256(manifest_path.read_bytes()).hexdigest(), original_sha
                )
                self.assertFalse((material / "client" / relative).exists())
                self.assertFalse((material / ".battle-import.lock").exists())
                result = fix_selected_sources(
                    material, plan, "frozen-snapshot", root / "new-staging"
                )
                copied = material / "client" / relative
                self.assertEqual(copied.read_bytes(), source.read_bytes())
                current = merged_manifest(material)
                self.assertEqual(current["files"][0]["sha256"], source_row["sha256"])
                self.assertEqual(result["source_manifest_sha256"], original_sha)
                self.assertTrue((material / "resource-inventory.json").is_file())
                self.assertFalse((material / ".battle-import.lock").exists())
                with self.assertRaisesRegex(ValueError, "不得覆盖现有文件"):
                    fix_selected_sources(
                        material, plan, "frozen-snapshot", root / "new-staging"
                    )
            finally:
                # Only independent files made by this fixture.
                for path in root.rglob("*"):
                    if path.is_file():
                        path.chmod(stat.S_IREAD | stat.S_IWRITE)

    def test_selection_keeps_complete_index_but_only_selected_packages(self):
        selected = "Arknights_Data/PersistentData/Bundles/selected.ab"
        unselected = "Arknights_Data/PersistentData/Bundles/other.ab"
        index = "Arknights_Data/PersistentData/Bundles/current.idx"
        hot = "Arknights_Data/PersistentData/Bundles/hot_update_list.json"
        rows = [
            {"path": value}
            for value in [
                selected,
                unselected,
                index,
                hot,
                "Arknights_Data/sharedassets1.assets",
                "GameAssembly.dll",
            ]
        ]
        plan = {
            "packages": [
                {
                    "status": "verified_fixed_source",
                    "source": {"relative_path": selected},
                }
            ]
        }
        chosen = {row["path"] for row in selected_file_records({"files": rows}, plan)}
        self.assertIn(index, chosen)
        self.assertIn(hot, chosen)
        self.assertIn(selected, chosen)
        self.assertNotIn(unselected, chosen)

    def test_converter_selection_is_explicit_and_identity_is_order_independent(self):
        first, second = "Arknights_Data/first.ab", "Arknights_Data/second.ab"
        native = "GameAssembly.dll"
        manifest = {"files": [{"path": name} for name in (first, second, native)]}
        self.assertEqual(select_content_rows(manifest, None), manifest["files"][:2])
        self.assertEqual(
            select_content_rows(manifest, {second, native}), [{"path": second}]
        )
        self.assertEqual(
            selection_digest({first, second}), selection_digest({second, first})
        )
        self.assertNotEqual(selection_digest({first}), selection_digest({second}))
        with self.assertRaisesRegex(ValueError, "不属于固定清单"):
            select_content_rows(manifest, {"unknown.ab"})

    def test_module_uses_selected_phase_resource_and_direction_type_icon(self):
        catalog = {
            "modules": {
                "module_id": {
                    "selectable": True,
                    "char_id": "char_one",
                    "raw": {
                        "uniEquipIcon": "wrong_inventory_icon",
                        "typeIcon": "battle_direction",
                    },
                    "battle_data": {
                        "phases": [
                            {"equipLevel": 1, "parts": [{"resKey": "level_one_part"}]},
                            {"equipLevel": 2, "parts": [{"resKey": "selected_part"}]},
                        ]
                    },
                }
            }
        }
        planner = Planner({}, catalog, None, None, None, Path("unused"), "unused")
        requested, icons = [], []
        planner.route = lambda category, key, reason: requested.append((category, key))
        direct = []
        planner.add = lambda name, reason, **kwargs: direct.append(name)
        planner.hub = lambda hub, key, reason: icons.append(key)
        planner.module({"id": "module_id", "level": 2}, "char_one")
        self.assertEqual(requested, [("equip", "selected_part")])
        self.assertEqual(direct, ["battle/prefabs/[uc]equips/module_id"])
        self.assertEqual(icons, ["battle_direction"])
        self.assertFalse(planner.issues)

    def test_empty_effective_skill_prefab_skips_asset_but_keeps_icon(self):
        character = {
            "phases": [{"characterPrefabKey": "char_one"}],
            "skills": [{"skillId": "empty_skill"}],
            "skin_data": {
                "default": {
                    "m_battleSkin": {
                        "overwritePrefab": False,
                        "skinOrPrefabId": "DefaultSkin",
                    }
                }
            },
        }
        skill = {"iconId": "visible_icon", "levels": [{"prefabId": None}]}
        character["displayTokenDict"] = {"display_only": False}
        planner = Planner(
            {},
            {"operators": {"char_one": character}, "skills": {"empty_skill": skill}},
            None,
            None,
            None,
            Path("unused"),
            "unused",
        )
        requested, icons = [], []
        planner.add = lambda name, reason, **kwargs: None
        planner.route = lambda category, key, reason: requested.append((category, key))
        planner.hub = lambda hub, key, reason: icons.append(key)
        planner.operator(
            {
                "id": "char_one",
                "phase": 0,
                "skin_id": "default",
                "avatar_id": "avatar",
                "sub_profession_id": "branch",
                "skill_id": "empty_skill",
                "skill_level": 1,
            }
        )
        self.assertNotIn(("skill", None), requested)
        self.assertIn("skill_icon_visible_icon", icons)
        self.assertFalse(planner.issues)
        planner.table = lambda *args, **kwargs: {"empty_skill": skill}
        planner.skill("empty_skill", "preset token")
        planner.skill(None, "empty token skill slot")
        self.assertFalse(planner.issues)
        self.assertFalse(any(category == "skill" for category, _ in requested))
        planner.skill("empty_skill", "preset token", override="real_override")
        self.assertIn(("skill", "real_override"), requested)

    def test_updated_client_can_supply_exact_old_bundle_but_not_changed_bytes(self):
        with temporary_directory() as directory:
            client = Path(directory)
            materials = Materials.__new__(Materials)
            materials.official_client = client
            materials.official_verified_cache = {}
            materials.manifest_sha256 = "fixed-manifest"
            materials.streaming_manifest = "unused"
            materials.bundle_sources = {}
            materials.files = {}
            for relative in (
                "GameAssembly.dll",
                "Arknights_Data/il2cpp_data/Metadata/global-metadata.dat",
            ):
                path = client / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"runtime")
                materials.files[relative] = {
                    "size": 7,
                    "sha256": hashlib.sha256(b"runtime").hexdigest(),
                }
            hot = client / "Arknights_Data/PersistentData/Bundles"
            hot.mkdir(parents=True)
            (hot / "hot_update_list.json").write_bytes(
                b"new manifest with different size"
            )
            materials.files[
                "Arknights_Data/PersistentData/Bundles/hot_update_list.json"
            ] = {
                "size": 3,
                "sha256": hashlib.sha256(b"old").hexdigest(),
            }
            bundle = hot / "shared.ab"
            bundle.write_bytes(b"expected")
            expected = {"abSize": 8, "md5": hashlib.md5(b"expected").hexdigest()}
            materials.layer_entry = lambda name, entry, layer: entry
            result = materials.official_bundle("shared.ab", expected)
            self.assertEqual(result["sha256"], hashlib.sha256(b"expected").hexdigest())
            with patch("arkrogue.materials.formats.index_reader.verify_file") as verify:
                materials.official_bundle("shared.ab", expected)
                verify.assert_not_called()
            salted_name = "shared.123abc.ab"
            renamed = materials.official_bundle(salted_name, expected)
            self.assertEqual(Path(renamed["path"]), bundle)
            self.assertEqual(
                renamed["relative_path"],
                f"Arknights_Data/PersistentData/Bundles/{salted_name}",
            )

            def overwrite(target: Path, payload: bytes) -> None:
                before = target.stat()
                target.write_bytes(payload)
                after = target.stat()
                if after.st_mtime_ns <= before.st_mtime_ns:
                    os.utime(
                        target,
                        ns=(after.st_atime_ns, before.st_mtime_ns + 1_000_000_000),
                    )

            with self.assertRaises(FileNotFoundError):
                materials.official_bundle(salted_name, {**expected, "md5": "opaque"})
            overwrite(bundle, b"changed!")
            with self.assertRaisesRegex(ValueError, "MD5不匹配"):
                materials.official_bundle(salted_name, expected)
            with self.assertRaisesRegex(ValueError, "MD5不匹配"):
                materials.official_bundle("shared.ab", expected)
            overwrite(bundle, b"short")
            with self.assertRaisesRegex(ValueError, "尺寸不匹配"):
                materials.official_bundle("shared.ab", expected)
            overwrite(bundle, b"expected")
            with self.assertRaisesRegex(ValueError, "尺寸不符"):
                materials.official_bundle("shared.ab", {**expected, "md5": "opaque"})
            (client / "GameAssembly.dll").write_bytes(b"replaced runtime")
            with self.assertRaisesRegex(ValueError, "尺寸不符"):
                materials.official_bundle("shared.ab", expected)

    def test_current_overlay_wins_and_corrupt_identity_never_falls_back(self):
        with temporary_directory() as directory:
            root = Path(directory)
            client = root / "client"
            hot = "Arknights_Data/PersistentData/Bundles/"
            base = "Arknights_Data/StreamingAssets/AB/Windows/"
            blobs = {hot + "selected.ab": b"current", base + "selected.ab": b"old----"}
            entry = {
                "name": "selected.ab",
                "abSize": 7,
                "md5": hashlib.md5(b"current").hexdigest(),
            }
            blobs[hot + "hot_update_list.json"] = json.dumps(
                {"abInfos": [entry]}
            ).encode()
            files = []
            for relative, data in blobs.items():
                path = client / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                files.append(
                    {
                        "path": relative,
                        "size": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
                )
            (root / "manifest.json").write_text(
                json.dumps(
                    {
                        "hot_update_version": VERSION,
                        "files": files,
                        "files_digest_sha256": files_digest(files),
                    }
                ),
                encoding="utf-8",
            )
            materials = Materials(root)
            self.assertEqual(
                materials.bundle("selected.ab")["layer"], "PersistentData/Bundles"
            )
            (client / (hot + "selected.ab")).write_bytes(b"corrupt")
            # Use a fresh reader: cached identities are valid only within one
            # immutable preparation operation.
            with self.assertRaisesRegex(ValueError, "材料身份不符"):
                Materials(root).bundle("selected.ab")

    def test_bundle_cache_reuses_recent_packages_and_limits_decoded_size(self):
        sizes = {b"a.ab": 3, b"b.ab": 3, b"c.ab": 3, b"large.ab": 7}
        index = SimpleNamespace(
            bundles={name: {"name": name.decode()} for name in sizes}
        )
        materials = SimpleNamespace(bundle=lambda name: {"path": name})
        opened = []

        def load(data):
            opened.append(data)
            entry = SimpleNamespace(reader=SimpleNamespace(Length=sizes[data]))
            bundle = SimpleNamespace(files={"CAB": entry})
            return SimpleNamespace(files={"bundle": bundle})

        def select(name):
            reader.load({"bundle_id": name})
            return reader.loaded

        reader = ObjectReader(
            SimpleNamespace(load=load), index, materials, retain_bundles=True
        )
        with (
            patch.object(ObjectReader, "BUNDLE_CACHE_BYTES", 6),
            patch.object(Path, "read_bytes", lambda path: path.name.encode()),
        ):
            first = select(b"a.ab")
            select(b"b.ab")
            self.assertIs(select(b"a.ab"), first)
            select(b"c.ab")
            self.assertIs(select(b"a.ab"), first)
            select(b"b.ab")
            large = select(b"large.ab")
            self.assertIs(select(b"large.ab"), large)
            self.assertIs(select(b"a.ab"), first)
            self.assertIsNot(select(b"large.ab"), large)
        self.assertEqual(
            opened, [b"a.ab", b"b.ab", b"c.ab", b"b.ab", b"large.ab", b"large.ab"]
        )

    def test_graph_cache_keeps_only_identical_verified_package(self):
        source = {"sha256": "first"}
        index = SimpleNamespace(bundles={1: {"name": "selected.ab"}})
        materials = SimpleNamespace(bundle=lambda _: source)
        reader = ObjectReader(None, index, materials)
        calls = []

        def graph(asset):
            calls.append(source["sha256"])
            return iter([(1, "MonoBehaviour", {"version": source["sha256"]})])

        reader._graph = graph
        asset = {"bundle_id": 1, "original_path": "selected.prefab"}
        self.assertEqual(list(reader.graph(asset)), list(reader.graph(asset)))
        self.assertEqual(calls, ["first"])
        source["sha256"] = "changed"
        self.assertEqual(list(reader.graph(asset))[0][2]["version"], "changed")
        self.assertEqual(calls, ["first", "changed"])

    def test_component_owner_lookup_tracks_the_loaded_bundle(self):
        index = SimpleNamespace(bundles={1: {"name": "first"}, 2: {"name": "second"}})
        materials = SimpleNamespace(bundle=lambda name: {"path": name})
        mono = SimpleNamespace(name="MonoBehaviour")
        bundles = {
            b"first": SimpleNamespace(
                objects=[
                    SimpleNamespace(path_id=5, type=mono, assets_file="First"),
                    SimpleNamespace(path_id=9, type=mono, assets_file="First"),
                    SimpleNamespace(path_id=9, type=mono, assets_file="Other"),
                ],
            ),
            b"second": SimpleNamespace(
                objects=[SimpleNamespace(path_id=5, type=mono, assets_file="Second")],
            ),
        }

        def resolve(owner, pointer, bundle_id):
            return {"resolved": {"data": {"m_Namespace": "Test", "m_ClassName": owner}}}

        reader = ObjectReader(
            SimpleNamespace(load=bundles.__getitem__),
            index,
            materials,
        )
        reader.scripts = SimpleNamespace(resolve=resolve)
        data = {"m_Script": {"m_FileID": 1, "m_PathID": 11}}
        with patch.object(Path, "read_bytes", lambda path: path.name.encode()):
            self.assertEqual(
                reader.component_class({"bundle_id": 1}, 5, data), "Test.First"
            )
            with self.assertRaisesRegex(ValueError, "不能唯一定位"):
                reader.component_class({"bundle_id": 1}, 9, data)
            self.assertEqual(
                reader.component_class({"bundle_id": 2}, 5, data), "Test.Second"
            )
            self.assertEqual(
                reader.component_class({"bundle_id": 1}, 5, data), "Test.First"
            )

    def test_reference_facts_survive_reopen_and_require_matching_identity(self):
        with temporary_directory() as temporary:
            path = Path(temporary) / "references.sqlite"
            with open_reference_index(path, "version") as references:
                references.resolve("graph", ["old", "asset"], lambda: [])
                references.resolve(
                    "graph",
                    ["old", "incomplete"],
                    lambda: ["partial"],
                    complete=lambda _: False,
                )
            with open_reference_index(path, "version") as references:

                def unexpected():
                    self.fail("已确认没有引用的对象被重新解析")

                self.assertEqual(
                    references.resolve("graph", ["old", "asset"], unexpected), []
                )
                self.assertEqual(
                    references.resolve(
                        "graph", ["old", "incomplete"], lambda: ["done"]
                    ),
                    ["done"],
                )
                self.assertEqual(
                    references.resolve(
                        "graph", ["new", "asset"], lambda: ["new source"]
                    ),
                    ["new source"],
                )
                references.connection.execute(
                    "UPDATE facts SET data = ? WHERE key = ?",
                    (b"corrupt", '["old","asset"]'),
                )
                self.assertEqual(
                    references.resolve(
                        "graph", ["old", "asset"], lambda: ["recovered"]
                    ),
                    ["recovered"],
                )
            with open_reference_index(path, "new version") as references:
                self.assertEqual(
                    references.resolve(
                        "graph", ["old", "asset"], lambda: ["new version"]
                    ),
                    ["new version"],
                )
            path.write_bytes(b"not a SQLite database")
            with open_reference_index(path, "version", check=True) as references:
                self.assertIsNone(references.build_result("complete"))

    def test_invalid_serialized_audio_leaves_the_reference_record_incomplete(self):
        objects = SimpleNamespace(
            graph=lambda _: [(1, "MonoBehaviour", {"SerializedState": "{"})]
        )
        planner = Planner({}, {}, None, None, objects, Path("unused"), "unused")
        facts = planner.scan_asset("test.prefab", {}, False)
        self.assertFalse(facts["complete"])
        self.assertEqual(
            facts["references"][0][:2], ["issue", "selected_serialized_audio_state"]
        )

    def test_scan_asset_applies_spine_vigil_wolf_and_multi_ranged_typed_rules(self):
        objects = SimpleNamespace(
            component_class=lambda _asset, path_id, _data: {
                1: "Torappu.Battle.Abilities.MultiRangedAttack",
                2: "Torappu.Battle.SpineEffectEmitter",
                3: "Torappu.Battle.Abilities.VigilWolfEffectEmitter",
            }[path_id],
            graph=lambda _asset: [
                (
                    1,
                    "MonoBehaviour",
                    {
                        "_additionalProjectile": "proj_add",
                        "_hookTheLastProjectile": "proj_last",
                        "_useMultiAdditionalProjectiles": 0,
                        "_additionalProjectiles": ["proj_disabled"],
                    },
                ),
                (
                    2,
                    "MonoBehaviour",
                    {
                        "_spineEffectPresets": [
                            {"_directionType": 0, "_effects": ["sp0", "sp_unused"]}
                        ]
                    },
                ),
                (
                    3,
                    "MonoBehaviour",
                    {
                        "_vigilWolfCastEffects": [
                            {"_directionType": 0, "_effects": ["vw0", "vw_unused"]}
                        ]
                    },
                ),
            ],
        )
        planner = Planner({}, {}, None, None, objects, Path("unused"), "unused")
        facts = planner.scan_asset("unit.prefab", {}, False)
        refs = {(kind, target) for kind, target, _ in facts["references"]}
        self.assertIn(("projectile", "proj_add"), refs)
        self.assertIn(("projectile", "proj_last"), refs)
        self.assertNotIn(("projectile", "proj_disabled"), refs)
        self.assertIn(("effect", "sp0"), refs)
        self.assertNotIn(("effect", "sp_unused"), refs)
        self.assertIn(("effect", "vw0"), refs)
        self.assertNotIn(("effect", "vw_unused"), refs)


if __name__ == "__main__":
    unittest.main()
