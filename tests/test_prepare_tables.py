"""Exercise table conversion with synthetic inputs and no installed game."""

import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock

tables = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/prepare_tables.py"))


class TableTests(unittest.TestCase):
    def test_stage_symbols_use_client_values(self):
        fields = ["stageType", "difficulty", "performanceStageFlag", "diffGroup", "appearanceStyle"]
        stage = {"stageId": "sample", **dict.fromkeys(fields, 13)}
        condition = {"requireChars": [{"evolvePhase": 13}]}
        data = {"stages": {"sample": stage}, "stageStartConds": {"sample": condition}}
        metadata = Mock()
        metadata.enum_values.return_value = {"SYMBOL": 13}
        tables["_stage_labels"](data, metadata)
        self.assertEqual(stage["difficulty"], "SYMBOL")
        self.assertEqual(condition["requireChars"][0]["evolvePhase"], "SYMBOL")

    def test_unknown_enum_is_an_error(self):
        metadata = Mock()
        metadata.enum_values.return_value = {"LOW": 0}
        with self.assertRaisesRegex(ValueError, "Unknown phase"):
            tables["_label_rows"]([{"phase": 2}], metadata, {"phase": "EvolvePhase"})

    def test_recalrune_preserves_masks_and_rejects_mismatched_packs(self):
        effects = [
            {"key": "one", "selector": {"professionMask": 5}, "blackboard": []},
            {"key": "two", "selector": None, "blackboard": None},
        ]
        pack = {"id": "effect", "runes": effects}
        rules = {"effect": {"runeId": "effect", "packedRune": pack}}
        season = {"stages": {"map": {"stageId": "map", "runes": rules}}}
        data = {"recalRuneData": {"seasons": {"sample": season}}}
        validate = Mock()
        tables["_prepare_runes"](data, validate)
        self.assertEqual(effects[0]["selector"], {"professionMask": 5})
        self.assertEqual(effects[1], {"key": "two", "blackboard": []})
        validate.assert_called_once_with("player/rune-packages.schema.json", [pack])
        pack["id"] = "other"
        with self.assertRaisesRegex(ValueError, "ID mismatch"):
            tables["_prepare_runes"](data, validate)

    def test_operator_skill_unlocks_and_module_levels(self):
        metadata = Mock()
        metadata.enum_values.return_value = {"LOW": 0, "HIGH": 1}
        skill = {
            "initialUnlockCond": {"phase": 0, "level": 1},
            "specializeLevelUpData": [{"unlockCond": {"phase": 1, "level": 5}}],
        }
        unit = {
            "profession": 1,
            "position": 0,
            "skills": [skill],
            "allSkillLvlup": [],
            "talents": [],
        }
        module = {"unlockEvolvePhase": 1, "type": 0}
        tables["_operator_labels"]({"unit": unit}, {"equipDict": {"module": module}}, metadata)
        self.assertEqual(skill["unlockCond"], {"phase": "LOW", "level": 1})
        self.assertEqual(skill["levelUpCostCond"][0]["unlockCond"], {"phase": "HIGH", "level": 5})
        self.assertEqual(module, {"unlockEvolvePhase": "HIGH", "type": "LOW"})


if __name__ == "__main__":
    unittest.main()
