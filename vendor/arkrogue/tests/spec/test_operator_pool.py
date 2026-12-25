"""Benching an operator must preserve preparation while excluding battle effects."""

import copy
import unittest

from arkrogue.materials.catalog.data import Catalog
from arkrogue.spec.battle_configuration import (
    default_configuration,
    freeze_configuration,
)
from arkrogue.spec.operator_profiles import (
    empty_profile,
    normalize_document,
    resolve_document,
)


class OperatorPoolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.catalog = Catalog.load()
        except FileNotFoundError as error:
            raise unittest.SkipTest("需要本地客户端生成的目录") from error

    def test_benching_preserves_choices_and_projects_only_active_bindings(self):
        document = normalize_document(default_configuration(self.catalog), self.catalog)
        document["operator_pool"] = copy.deepcopy(document["operators"])
        benched = document["operators"].pop()
        key = benched["id"]
        entry = document["roguelike"]["entry"]
        document["roguelike"]["topic_options"]["emergency_operators"] = [key]
        entry["char_buffs"] = [{"id": "rogue_6_from_relic_1", "operators": [key]}]
        original = copy.deepcopy(document)
        resolved = resolve_document(document, empty_profile(), self.catalog)
        frozen = freeze_configuration(resolved, self.catalog)
        self.assertEqual(len(resolved["operator_pool"]), len(document["operators"]) + 1)
        self.assertEqual(resolved["roguelike"]["entry"], entry)
        self.assertEqual(frozen["roguelike"]["entry"]["char_buffs"], [])
        self.assertEqual(frozen["roguelike"]["entry"]["emergency_operators"], [])
        self.assertNotIn("operator_pool", frozen)
        self.assertEqual(document, original)
        document["operators"].append(copy.deepcopy(benched))
        frozen = freeze_configuration(
            resolve_document(document, empty_profile(), self.catalog), self.catalog
        )
        self.assertEqual(frozen["roguelike"]["entry"]["emergency_operators"], [key])
        self.assertEqual(
            frozen["roguelike"]["entry"]["char_buffs"][0]["operators"], [key]
        )

    def test_active_editor_updates_pool_and_stale_references_still_fail(self):
        document = normalize_document(default_configuration(self.catalog), self.catalog)
        document["operator_pool"] = copy.deepcopy(document["operators"])
        document["operators"][0]["overrides"]["potential"] = 2
        resolved = resolve_document(document, empty_profile(), self.catalog)
        self.assertEqual(resolved["operator_pool"][0]["potential"], 2)
        document["roguelike"]["topic_options"]["emergency_operators"] = [
            "char_249_mlyss"
        ]
        with self.assertRaisesRegex(ValueError, "不在本场出战编队"):
            resolve_document(document, empty_profile(), self.catalog)

    def test_benching_duplicate_reserve_operator_tracks_exact_instance(self):
        reserve = "char_505_rcast"
        template = {
            "id": reserve,
            "template_id": None,
            "overrides": {
                "phase": 0,
                "level": 30,
                "potential": 1,
                "trust": 0,
                "skill_index": None,
                "module": None,
            },
            "skill_tiers": {},
        }
        document = normalize_document(default_configuration(self.catalog), self.catalog)
        first = {**copy.deepcopy(template), "source_inst_id": 901}
        second = {**copy.deepcopy(template), "source_inst_id": 902}
        document["operators"] = [copy.deepcopy(first), copy.deepcopy(second)]
        document["operator_pool"] = [copy.deepcopy(first), copy.deepcopy(second)]
        document["roguelike"]["topic_options"]["emergency_operators"] = [
            reserve,
            reserve,
        ]
        document["roguelike"]["entry"]["char_buffs"] = [
            {
                "id": "rogue_6_from_relic_1",
                "operators": [reserve],
                "source_inst_ids": [902],
            }
        ]

        # 两名同名实例都在场时精确记录第二个实例 902 的槽位下标 1
        frozen_both = freeze_configuration(
            resolve_document(document, empty_profile(), self.catalog), self.catalog
        )
        self.assertEqual(
            frozen_both["roguelike"]["entry"]["char_buffs"][0]["operator_indices"], [1]
        )

        # 仅保留第二个实例 902 在出战编队时，不再冗余输出下标但仍保留其增益
        document["operators"] = [copy.deepcopy(second)]
        frozen = freeze_configuration(
            resolve_document(document, empty_profile(), self.catalog), self.catalog
        )
        self.assertEqual(frozen["roguelike"]["entry"]["emergency_operators"], [reserve])
        self.assertEqual(
            frozen["roguelike"]["entry"]["char_buffs"][0]["operators"], [reserve]
        )

        # 仅保留第一个实例 901 时，绑定到 902 的增益不得误套到 901
        document["operators"] = [copy.deepcopy(first)]
        frozen = freeze_configuration(
            resolve_document(document, empty_profile(), self.catalog), self.catalog
        )
        self.assertEqual(frozen["roguelike"]["entry"]["emergency_operators"], [reserve])
        self.assertEqual(frozen["roguelike"]["entry"]["char_buffs"], [])
