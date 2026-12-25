"""Check original consumer selection and unresolved dynamic input boundaries."""

import unittest

from arkrogue.assets.planning.consumers import (
    action_nodes,
    action_resources,
    component_resources,
)


PREFIX = "Torappu.Battle.Action.Nodes+"
TOKEN = {"inst": {"characterKey": "trap_target", "phase": 0}, "skillIndex": 0}


class ActionResourceTests(unittest.TestCase):
    def test_conditional_token_effect_requires_a_valid_instance(self):
        node = {
            "$type": PREFIX + "SpawnTokenOnTargetTileWithCondition",
            "_tokenToSpawn": {"inst": {"characterKey": ""}},
            "_tileEffect": "unused_effect",
        }
        self.assertEqual(action_resources(node), [])
        node["_tokenToSpawn"] = None
        self.assertEqual(action_resources(node)[0][0], "issue")
        self.assertEqual(len(action_resources(node)), 1)

    def test_explicit_effect_wins_and_empty_explicit_uses_blackboard(self):
        node = {
            "$type": PREFIX + "CreateEffect, Assembly-CSharp",
            "_effectKey": "fixed",
        }
        self.assertEqual(
            action_resources(node, {"effect": "override"}), [("effect", "fixed")]
        )
        node["_effectKey"] = ""
        self.assertEqual(
            action_resources(node, {"effect": "override"}), [("effect", "override")]
        )
        self.assertEqual(action_resources(node, {}), [])
        self.assertEqual(action_resources(node)[0][0], "issue")

    def test_blackboard_overrides_defaults_including_empty_strings(self):
        cases = [
            ("EmitProjectile", "projectile", "_projectileKey", "projectile"),
            (
                "EmitProjectileFromProjectile",
                "projectile",
                "_projectileKey",
                "projectile",
            ),
            ("BlockDamage", "effect", "_specifyBlockEffect", "effect"),
            ("TrapGarageSummonEnemy", "enemy_key", "_enemyKey", "enemy"),
        ]
        for action, key, field, kind in cases:
            with self.subTest(action=action):
                node = {"$type": PREFIX + action, field: "default"}
                self.assertEqual(
                    action_resources(node, {key: "selected"}), [(kind, "selected")]
                )
                self.assertEqual(action_resources(node, {key: ""}), [])
                self.assertEqual(action_resources(node, {}), [(kind, "default")])
                self.assertEqual(action_resources(node), [(kind, "default")])
                node[field] = ""
                self.assertEqual(action_resources(node, {}), [])
                self.assertEqual(action_resources(node)[0][0], "issue")

    def test_same_named_fields_on_other_actions_do_not_select_resources(self):
        for type_name in ["Elsewhere.CreateEffect", PREFIX + "CreateEffects", None]:
            node = {
                "$type": type_name,
                "_effectKey": "unused",
                "_projectileKey": "unused",
            }
            self.assertEqual(action_resources(node, {"effect": "unused"}), [])

    def test_static_token_returns_original_instance(self):
        node = {
            "$type": PREFIX + "SpawnTokenOnTargetTile",
            "_spawnTokenFromCards": False,
            "_readDataFromBlackboard": 0,
            "_useTokenKeyDirectly": False,
            "_tokenToSpawn": TOKEN,
        }
        result = action_resources(node)
        self.assertEqual(result, [("token_instance", TOKEN)])
        self.assertIs(result[0][1], TOKEN)
        for flag in ("_readDataFromBlackboard", "_useTokenKeyDirectly"):
            for value in [True, None]:
                with self.subTest(flag=flag, value=value):
                    dynamic = {**node, flag: value, "_tokenToSpawn": "unused"}
                    self.assertEqual(action_resources(dynamic)[0][0], "issue")

    def test_card_spawn_reuses_the_prepared_card_for_both_card_selectors(self):
        node = {
            "$type": PREFIX + "SpawnTokenOnTargetTile",
            "_spawnTokenFromCards": True,
            "_readDataFromBlackboard": False,
            "_useTokenKeyDirectly": False,
            "_spawnTokenKey": "unused",
        }
        self.assertEqual(action_resources(node), [])
        node["_useTokenKeyDirectly"] = True
        self.assertEqual(action_resources(node), [])
        node["_readDataFromBlackboard"] = True
        self.assertEqual(action_resources(node)[0][0], "issue")

    def test_static_token_rejects_unknown_instance_and_skips_known_invalid_key(self):
        node = {
            "$type": PREFIX + "SpawnTokenOnTargetTile",
            "_spawnTokenFromCards": False,
            "_readDataFromBlackboard": False,
            "_useTokenKeyDirectly": False,
        }
        self.assertEqual(action_resources(node)[0][0], "issue")
        node["_tokenToSpawn"] = {"inst": {"characterKey": ""}}
        self.assertEqual(action_resources(node), [])


class ComponentResourceTests(unittest.TestCase):
    def test_bslime_reads_both_original_lists_without_database_replacement(self):
        data = {
            "_buffs": [
                {"blackboard": [{"key": "projectile", "valueStr": "first"}]},
                {
                    "loadFromDB": True,
                    "blackboard": [{"key": "projectile", "valueStr": "original"}],
                },
            ],
            "_projectileBuffs": [
                {
                    "blackboard": [
                        {"key": "projectile", "valueStr": "second"},
                        {"key": "effect", "valueStr": "unused"},
                        {"key": "projectile", "valueStr": ""},
                        {"key": "projectile", "valueStr": 12},
                    ]
                }
            ],
        }
        result = component_resources("Torappu.Battle.Abilities.BslimeTalent_1", data)
        self.assertEqual(
            [r for r in result if r[0] != "issue"],
            [
                ("projectile", "first"),
                ("projectile", "original"),
                ("projectile", "second"),
            ],
        )
        self.assertFalse(any(r[0] == "issue" for r in result))
        self.assertEqual(component_resources("Other.BslimeTalent_1", data), [])

    def test_spawn_self_reuses_owner_and_does_not_read_unused_instance(self):
        name = "Torappu.Battle.Abilities.SpawnTokenOnTileAbility"
        self.assertEqual(
            component_resources(name, {"_spawnSelf": True, "_tokenToSpawn": "unused"}),
            [],
        )
        self.assertEqual(
            component_resources(name, {"_spawnSelf": 0, "_tokenToSpawn": TOKEN}),
            [("token_instance", TOKEN)],
        )
        self.assertEqual(
            component_resources(name, {"_tokenToSpawn": TOKEN})[0][0], "issue"
        )
        self.assertEqual(
            component_resources(name, {"_spawnSelf": False})[0][0], "issue"
        )

    def test_environment_uses_candidates_and_excludes_blackboard_lookup_name(self):
        data = {
            "_effectSettings": {
                "effectKey": "direct",
                "effectBBKey": "lookup_name",
                "extraLoadKeys": ["first", "", None, 1, "second"],
            }
        }
        self.assertEqual(
            component_resources("Torappu.Battle.EnvEffectToTile", data),
            [("effect", "direct"), ("effect", "first"), ("effect", "second")],
        )
        self.assertEqual(component_resources("Other.EnvEffectToTile", data), [])
        self.assertEqual(
            component_resources("Torappu.Battle.EnvEffectToTile", {})[0][0], "issue"
        )

    def test_unrelated_component_fields_do_not_become_resources(self):
        self.assertEqual(
            component_resources(
                "Torappu.Battle.Rogue2InfectionManager",
                {
                    "_effectSettings": {"effectKey": "unused"},
                    "_infectionDeckBuffKey": "unused",
                },
            ),
            [],
        )

    def test_extended_projectile_and_effect_option_components(self):
        cases = [
            (
                "Torappu.Battle.Abilities.AroundTargetRangedAttack",
                {"m_nextProjectileKey": "proj_next"},
                [("projectile", "proj_next")],
            ),
            (
                "Torappu.Battle.Abilities.BurstRangedAttack",
                {"_burstProjectiles": ["b1", ""], "_extraProjectileKeys": ["e1"]},
                [("projectile", "b1"), ("projectile", "e1")],
            ),
            (
                "Torappu.Battle.Abilities.ContinuouslyRangedHeal",
                {"_secondProjectileKey": "heal_2"},
                [("projectile", "heal_2")],
            ),
            (
                "Torappu.Battle.Abilities.DuoRangedAttack",
                {"_duoProjectileKey": "duo_p", "_extraProjectileKeys": ["extra_p"]},
                [("projectile", "extra_p"), ("projectile", "duo_p")],
            ),
            (
                "Torappu.Battle.Abilities.Leizi2Talent1Ability",
                {"_projectileKeyList": ["l1", "l2"]},
                [("projectile", "l1"), ("projectile", "l2")],
            ),
            (
                "Torappu.Battle.Abilities.MultiProjectileToTileAbility",
                {"_additionalProjectiles": ["tile_p"]},
                [("projectile", "tile_p")],
            ),
            (
                "Torappu.Battle.Abilities.ProjectileToTileWithExtraActionsAbility",
                {"_extraProjectileKeys": ["act_p"]},
                [("projectile", "act_p")],
            ),
        ]
        for class_name, data, expected in cases:
            with self.subTest(class_name=class_name):
                self.assertEqual(component_resources(class_name, data), expected)

        multi = "Torappu.Battle.Abilities.MultiRangedAttack"
        multi_data = {
            "_extraProjectileKeys": ["e0"],
            "_additionalProjectile": "p1",
            "_hookTheLastProjectile": "p_last",
            "_useMultiAdditionalProjectiles": False,
            "_additionalProjectiles": ["ignored"],
        }
        self.assertEqual(
            component_resources(multi, multi_data),
            [("projectile", "e0"), ("projectile", "p1"), ("projectile", "p_last")],
        )
        multi_data["_useMultiAdditionalProjectiles"] = True
        self.assertEqual(
            component_resources(multi, multi_data),
            [
                ("projectile", "e0"),
                ("projectile", "p1"),
                ("projectile", "p_last"),
                ("projectile", "ignored"),
            ],
        )

        self.assertEqual(
            component_resources(
                "Torappu.Battle.Abilities.VigilWolfEffectEmitter",
                {
                    "_castEffects": [{"_directionType": 0, "_effects": ["c0", "c1"]}],
                    "_vigilWolfCastEffects": [
                        {"_directionType": 0, "_effects": ["v0", "v1"]},
                        {"_directionType": 1, "_effects": ["v2", "v3"]},
                    ],
                },
            ),
            [("effect", "c0"), ("effect", "v0"), ("effect", "v2"), ("effect", "v3")],
        )
        self.assertEqual(
            component_resources(
                "Torappu.Battle.SpineEffectEmitter",
                {
                    "_spineEffectPresets": [
                        {"_directionType": 0, "_effects": ["s0", "s1"]},
                        {"_directionType": 2, "_effects": ["s2", "s3"]},
                    ]
                },
            ),
            [("effect", "s0"), ("effect", "s2"), ("effect", "s3")],
        )


class ActionTraversalTests(unittest.TestCase):
    def test_nested_nodes_are_yielded_and_strings_remain_unparsed(self):
        child = {"$type": PREFIX + "CreateEffect"}
        parent = {"$type": PREFIX + "IfNot", "children": [child]}
        data = {
            "nodes": [parent],
            "SerializedState": '{"$type":"ignored"}',
            "plain": {"_effectKey": "unused"},
        }
        self.assertEqual(list(action_nodes(data)), [parent, child])


if __name__ == "__main__":
    unittest.main()
