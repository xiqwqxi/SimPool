"""Exercise the frozen RecalRune adapter with no Player or game installation."""

import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from arkrogue.core.contracts import SCHEMAS
from arkrogue.experiments.recalrune import _selector_mask, build_recalrune
from arkrogue.spec.resolution.models import identity


def _rune(key, group=None):
    return {
        "runeId": key,
        "essential": True,
        "exclusiveGroupId": group,
        "packedRune": {
            "id": key,
            "description": None,
            "points": 0,
            "mutexGroupKey": group,
            "runes": [
                {
                    "key": "example",
                    "blackboard": [],
                    "selector": {"mapLayerMask": 1, "charIdFilter": None},
                }
            ],
        },
    }


class RecalRuneTest(unittest.TestCase):
    def setUp(self):
        self.template = json.loads((SCHEMAS / "player/examples.json").read_bytes())[
            "battle-input"
        ]
        self.template["roguelike"]["entry"]["initial_cost"] = 99
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.table = Path(directory.name) / "table.json"
        stages = {}
        for key, code in (("01-01", "7-18"), ("02-04", "H11-1")):
            stage_id = "level_recalrune_" + key
            stages[stage_id] = {
                "stageId": stage_id,
                "levelCode": code,
                "levelName": "Example " + code,
                "levelId": "Obt/Recalrune/" + stage_id,
                "runes": {
                    "base": _rune("base"),
                    "a": _rune("a", "choice"),
                    "b": _rune("b", "choice"),
                },
            }
        table = {"recalRuneData": {"seasons": {"season": {"stages": stages}}}}
        self.table.write_bytes(json.dumps(table).encode())

    def build(self, runes=("base", "b"), seed=42, stage="01-01"):
        return build_recalrune(
            self.template,
            stage_id="level_recalrune_" + stage,
            seed=seed,
            runes=runes,
            table_path=self.table,
            client=self.table.parent,
        )

    def test_preserves_team_and_order_but_discards_topic_effects(self):
        original = deepcopy(self.template)
        result = self.build(("b", "base"))
        self.assertEqual(result["operators"], original["operators"])
        self.assertEqual([p["id"] for p in result["rune_packages"]], ["b", "base"])
        self.assertEqual(result["stage"]["code"], "7-18")
        self.assertEqual(result["stage"]["difficulty"], 1)
        rogue = result["roguelike"]
        self.assertEqual((rogue["seed"], rogue["hp"], rogue["max_hp"]), (42, 2, 2))
        self.assertEqual(rogue["relics"], [])
        self.assertIsNone(rogue["squad"])
        self.assertNotIn("topic_entry", rogue)
        self.assertNotIn("initial_cost", rogue["entry"])
        self.assertEqual(
            rogue["entry"]["special_enemies"],
            {"stage_id": result["stage"]["id"], "events": []},
        )
        result["operators"].clear()
        self.assertEqual(self.template, original)

    def test_identity_binds_inputs_and_h11_opening_life(self):
        result = self.build(stage="02-04")
        self.assertEqual(result["stage"]["code"], "H11-1")
        self.assertEqual(result["roguelike"]["max_hp"], 3)
        digest = result.pop("config_sha256")
        self.assertEqual(digest, identity(result))
        self.assertEqual(digest, self.build(stage="02-04")["config_sha256"])
        for change in ({"stage": "01-01"}, {"seed": 0}, {"runes": ["base", "a"]}):
            params = {"stage": "02-04", **change}
            self.assertNotEqual(digest, self.build(**params)["config_sha256"])

    def test_incomplete_conflicting_or_unknown_selections_fail(self):
        for bad in (["a"], ["base"], ["base", "a", "b"], ["base", "a", "a"], ["x"]):
            with self.subTest(runes=bad), self.assertRaises(ValueError):
                self.build(bad)
        for bad in (-1, True, 2147483647):
            with self.subTest(seed=bad), self.assertRaises(ValueError):
                self.build(seed=bad)
        with self.assertRaises(ValueError):
            self.build(stage="01-02")

    def test_selector_combines_named_flags_and_rejects_unknown_labels(self):
        values = {"FIRST": 1, "SECOND": 2}
        self.assertEqual(_selector_mask("FIRST, SECOND", values), 3)
        with self.assertRaises(ValueError):
            _selector_mask("FIRST, UNKNOWN", values)
