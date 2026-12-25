"""Crisis deployment uses the existing Player contracts and resource planner."""

import json
from pathlib import Path
import unittest

from arkrogue.assets.planning.effects import EffectsPlanningMixin
from arkrogue.core.contracts import SCHEMAS
from arkrogue.experiments.recalrune import build_recalrune
from arkrogue.experiments.replay import input_spec


class Planning(EffectsPlanningMixin):
    def __init__(self):
        self.level_data = {"enemy_db_references": [{"id": "enemy_test"}]}
        self.feature_classifications = []
        self.errors = []

    def issue(self, reason, message):
        self.errors.append((reason, message))


class CrisisAdapterTest(unittest.TestCase):
    def test_node_ids_differ_from_ordered_native_effects(self):
        template = json.loads((SCHEMAS / "player/examples.json").read_bytes())[
            "battle-input"
        ]
        pack = dict(
            id="enemy_atk", points=0, mutexGroupKey="atk", description="", runes=[]
        )
        stage = "crisis_v2_04-01"
        crisis = dict(
            stage=stage,
            level_id="Obt/Crisis/V2/level_crisis_v2_04-01",
            name="Sample",
            code="CC",
            nodes=["node_3", "node_7"],
            packs=[pack, pack],
            life=1,
            schema="akmw-crisis/1",
        )
        opts = dict(
            stage_id=stage,
            runes=["archive_base", "node_3", "node_7"],
            crisis=crisis,
            seed=1,
            table_path=Path("."),
            client=Path("."),
        )
        snapshot = build_recalrune(template, **opts)
        self.assertEqual(snapshot["stage"]["level_id"], crisis["level_id"])
        self.assertEqual(snapshot["rune_packages"], crisis["packs"])
        self.assertEqual(snapshot["roguelike"]["hp"], 1)
        self.assertEqual(json.loads(input_spec(opts))["crisis"], crisis)
        opts["runes"].reverse()
        with self.assertRaises(ValueError):
            build_recalrune(template, **opts)

    def test_map_coordinates_and_unresolved_strings_are_distinct(self):
        planner = Planning()
        for location in ("(3,6)|(4,10)", "not-a-tile", "(1,2)|bad"):
            planner.battle_blackboard_rune(
                "map_tile_blackb_assign",
                {
                    "location": {"valueStr": location},
                    "zi_tile_type": {"valueStr": "Camp"},
                },
                "input",
            )
        self.assertEqual(len(planner.feature_classifications), 1)
        self.assertEqual(len(planner.errors), 2)

    def test_enemy_reference_must_resolve_on_this_level(self):
        planner = Planning()
        for enemy in ("enemy_test", "unknown"):
            planner.runes(
                [
                    (
                        "input",
                        dict(
                            key="enemy_mode_range_extendable",
                            blackboard=[dict(key="enemy", valueStr=enemy)],
                        ),
                    )
                ]
            )
        self.assertEqual(len(planner.feature_classifications), 1)
        self.assertEqual(len(planner.errors), 1)
