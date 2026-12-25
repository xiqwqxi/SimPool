"""Preview must respect the original difficulty mask of hidden spawn groups."""

import unittest

from arkrogue.materials.catalog.battle_details import (
    level_hidden_groups,
    special_enemy_events,
)


class SpecialEnemyPreviewTests(unittest.TestCase):
    def test_only_original_random_group_is_selectable(self):
        enemy = "enemy_2001_duckmi"
        actions = [
            {"key": enemy, "count": 1, "actionType": 0},
            {"key": enemy, "count": 1, "actionType": 1},
            {"key": enemy, "count": 1, "randomSpawnGroupPackKey": "pack"},
            {"key": enemy, "count": 1, "randomSpawnGroupKey": "random"},
            {"key": "other", "count": 1, "randomSpawnGroupKey": "random"},
        ]
        events = special_enemy_events(
            [{"fragments": [{"actions": actions}]}],
            [{"id": enemy}, {"id": "other"}],
            0,
        )
        self.assertEqual(
            [event["id"] for event in events], [f"0:0:{i}" for i in range(4)]
        )
        self.assertEqual([event["special"] for event in events], [True] * 4)
        self.assertEqual(
            [event["special_selectable"] for event in events],
            [False, False, False, True],
        )


class HiddenGroupTests(unittest.TestCase):
    def test_emergency_group_is_not_shown_for_normal_stage(self):
        runes = [
            {
                "key": "level_hidden_group_enable",
                "difficultyMask": 2,
                "blackboard": [{"key": "key", "valueStr": "raid"}],
            }
        ]
        self.assertEqual(level_hidden_groups(runes, 1), {"raid": False})
        self.assertEqual(level_hidden_groups(runes, 2), {"raid": True})

    def test_unrelated_groups_remain_unknown_and_matching_enables_accumulate(self):
        runes = [
            {
                "key": "level_hidden_group_enable",
                "difficultyMask": mask,
                "blackboard": [{"key": "key", "valueStr": "shared"}],
            }
            for mask in (1, 2)
        ]
        self.assertEqual(level_hidden_groups(runes, 1), {"shared": True})
        self.assertNotIn("dynamic", level_hidden_groups(runes, 1))


if __name__ == "__main__":
    unittest.main()
