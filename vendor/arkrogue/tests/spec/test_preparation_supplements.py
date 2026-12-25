"""Check original box recipes and special-operator inputs without starting Player."""

import copy
import unittest

from arkrogue.materials.catalog.data import Catalog
from arkrogue.spec.battle_configuration import (
    default_configuration,
    freeze_configuration,
)
from arkrogue.spec.topics.rogue_6.box_layout import compile_boxes
from arkrogue.spec.operator_profiles import (
    default_operator,
    empty_profile,
    normalize_document,
    resolve_document,
)
from arkrogue.materials.catalog.battle_details import (
    BattleDetails,
    cached_stage_details,
)
from arkrogue.materials.catalog.battle_masters import imported_masters
from arkrogue.spec.operator_masters import validate_masters


class PreparationSupplementsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.catalog = Catalog.load()
        except FileNotFoundError as error:
            raise unittest.SkipTest("需要本地客户端生成的目录") from error
        cls.details = BattleDetails(cls.catalog)

    @classmethod
    def tearDownClass(cls):
        cls.details.close()

    def test_box_layout_uses_same_level_type_and_position(self):
        stage = "ro6_n_1_2"
        before = copy.deepcopy(cached_stage_details(self.catalog.sha256, stage))
        layout = {
            "stage_id": stage,
            "boxes": [
                {"type": "trap_323_shsbox", "row": 5, "col": 4},
                {"type": "trap_321_shnbox", "row": 3, "col": 7},
            ],
        }
        result = compile_boxes(
            layout, stage, self.catalog, stage_details=self.details.stage
        )
        bad, normal = result["boxes"]
        self.assertTrue(bad["branch_id"])
        self.assertEqual(bad["source_alias"], "trap_323_shsbox#1")
        self.assertEqual(normal["source_alias"], "trap_321_shnbox#2")
        self.assertEqual(before, cached_stage_details(self.catalog.sha256, stage))
        self.assertEqual(set(layout["boxes"][0]), {"type", "row", "col"})

    def test_box_layout_rejects_illegal_type_position_and_random_group(self):
        stage = "ro6_n_4_9"
        treasure = {"type": "trap_320_shtlbx", "row": 1, "col": 5}
        normal = {"type": "trap_321_shnbox", "row": 3, "col": 8}
        self.assertEqual(
            compile_boxes(
                {"stage_id": stage, "boxes": [treasure]},
                stage,
                self.catalog,
                stage_details=self.details.stage,
            )["boxes"][0]["source_alias"],
            "trap_320_shtlbx#1",
        )
        for boxes in ([{**normal, "type": treasure["type"]}], [normal, treasure]):
            with self.subTest(boxes=boxes), self.assertRaises(ValueError):
                compile_boxes(
                    {"stage_id": stage, "boxes": boxes},
                    stage,
                    self.catalog,
                    stage_details=self.details.stage,
                )

    def test_box_scope_and_bounds_fail_explicitly(self):
        for value in (
            {"stage_id": "other", "boxes": []},
            {
                "stage_id": "ro6_n_1_1",
                "boxes": [{"type": "trap_321_shnbox", "row": 10000, "col": 0}],
            },
        ):
            with self.assertRaises(ValueError):
                compile_boxes(value, "ro6_n_1_1", self.catalog)

    def test_masters_survive_document_resolution_and_freeze(self):
        config = default_configuration(self.catalog)
        op = default_operator(self.catalog, "char_4230_mcnist")
        op["battle_masters"] = [
            {"id": "master_mcnist_2", "level": 3},
            {"id": "master_mcnist_3", "level": 2},
        ]
        config["operators"] = [op]
        document = normalize_document(config, self.catalog)
        resolved = resolve_document(document, empty_profile(), self.catalog)
        self.assertEqual(
            resolved["operators"][0]["battle_masters"], op["battle_masters"]
        )
        frozen = freeze_configuration(resolved, self.catalog)
        self.assertEqual(frozen["operators"][0]["battle_masters"], op["battle_masters"])

    def test_imported_exploration_master_is_not_a_battle_talent(self):
        row = {
            "charId": "char_4230_mcnist",
            "m_masterDict": {
                "master_mcnist_1": 2,
                "master_mcnist_2": 3,
                "master_mcnist_6": 1,
            },
        }
        self.assertEqual(
            imported_masters(row, self.catalog), [{"id": "master_mcnist_2", "level": 3}]
        )
        with self.assertRaises(ValueError):
            validate_masters(
                {
                    "id": "char_123_fang",
                    "battle_masters": [{"id": "master_mcnist_2", "level": 3}],
                },
                self.catalog,
            )


if __name__ == "__main__":
    unittest.main()
