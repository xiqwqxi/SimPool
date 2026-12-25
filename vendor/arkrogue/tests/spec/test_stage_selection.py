"""Check stage-family choices and the distinct original duel entry."""

import unittest

from arkrogue.materials.catalog.stage_selection import build_stage_selection
from arkrogue.materials.catalog.data import Catalog
from arkrogue.spec.battle_configuration import (
    ConfigurationError,
    default_configuration,
    freeze_configuration,
)
from arkrogue.spec.stage_selection import stage_choices
from arkrogue.spec.operator_profiles import normalize_document


class StageSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            source = Catalog.load()
        except FileNotFoundError as error:
            raise unittest.SkipTest("需要本地客户端生成的目录") from error
        data = {
            **source.data,
            "stage_selection": build_stage_selection(source.data["stages"]),
        }
        cls.catalog = Catalog(data, source.sha256)

    def freeze(self, **changes):
        config = default_configuration(self.catalog)
        del config["stage_id"]
        config["stage_selection"] = {
            "layer": "3",
            "category": "boss",
            "group_id": "ro6_b_1",
            "difficulty": "normal",
            "is_hunting": False,
            "variant": "original",
            **changes,
        }
        return freeze_configuration(config, self.catalog)["stage"]

    def test_relic_maps_follow_possession(self):
        from arkrogue.spec.topics.rogue_6.stages import (
            RELIC_STAGE_RULES,
            final_stage_id,
        )

        for relic, base, target in RELIC_STAGE_RULES:
            for selected in (base, target):
                with self.subTest(relic=relic, selected=selected):
                    held = [{"id": relic, "layer": 0}]
                    self.assertEqual(
                        final_stage_id(self.catalog.data, selected, held), target
                    )
                    self.assertEqual(
                        final_stage_id(self.catalog.data, selected, []), base
                    )

    def test_complete_catalog_preserves_every_original_entry(self):
        data = self.catalog.data
        self.assertEqual(set(data["stage_selection"]["entries"]), set(data["stages"]))

    def test_hunting_boss_changes_map_and_preserves_independent_context(self):
        normal, hunted = self.freeze(), self.freeze(is_hunting=True)
        self.assertEqual((normal["id"], hunted["id"]), ("ro6_b_1", "ro6_b_1_b"))
        self.assertNotEqual(normal["level_id"], hunted["level_id"])
        self.assertEqual(hunted["node_type"], 0)
        self.assertEqual(hunted["node_context_source"], "prts_reconstruction")
        self.assertEqual(normal["difficulty"], hunted["difficulty"])

    def test_emergency_uses_linked_stage_and_afterglow_is_independent(self):
        stage = self.freeze(
            layer="4",
            category="combat",
            group_id="ro6_n_4_1",
            difficulty="emergency",
            variant="afterglow",
        )
        self.assertEqual(stage["id"], "ro6_e_4_1_dlc1")
        self.assertEqual(stage["node_type"], 2)
        self.assertIn("DLC1", stage["level_id"])
        with self.assertRaisesRegex(ConfigurationError, "层级"):
            self.freeze(layer="1")

    def test_duel_is_available_in_its_layers_and_has_duel_context(self):
        result = stage_choices(self.catalog.data, layer="3", category="duel")
        self.assertEqual(
            {r["id"] for r in result["items"]}, {"ro6_duel_1", "ro6_duel_2"}
        )
        stage = self.freeze(category="duel", group_id="ro6_duel_1")
        self.assertEqual(stage["node_type"], 262144)
        with self.assertRaisesRegex(ConfigurationError, "层级"):
            self.freeze(layer="1", category="duel", group_id="ro6_duel_1")

    def test_stage_identity_and_selection_cannot_conflict(self):
        config = default_configuration(self.catalog)
        config["stage_selection"] = {}
        with self.assertRaisesRegex(ConfigurationError, "其中之一"):
            freeze_configuration(config, self.catalog)

    def test_incident_battle_is_available_without_hunting_and_keeps_its_stage_id(self):
        choices = stage_choices(self.catalog.data, layer="4", category="event")
        self.assertIn("ro6_t_14", {row["id"] for row in choices["items"]})
        stage = self.freeze(layer="4", category="event", group_id="ro6_t_14")
        self.assertEqual(stage["id"], "ro6_t_14")
        self.assertFalse(stage["is_hunting"])
        self.assertEqual(stage["node_type"], 32)
        hunted = self.freeze(
            layer="4",
            category="event",
            group_id="ro6_t_14",
            is_hunting=True,
            variant="ro6_c_6",
        )
        self.assertEqual(hunted["id"], "ro6_c_6")
        self.assertTrue(hunted["is_hunting"])

    def test_saved_incident_choices_preserve_the_map_and_normalize_the_category(self):
        for variant, stage_id, hunting in (
            ("original", "ro6_t_14", False),
            ("ro6_c_6", "ro6_c_6", True),
        ):
            with self.subTest(variant=variant):
                config = default_configuration(self.catalog)
                del config["stage_id"]
                config["stage_selection"] = {
                    "layer": "4",
                    "category": "hunting",
                    "group_id": "ro6_t_14",
                    "difficulty": "normal",
                    "is_hunting": True,
                    "variant": variant,
                }
                document = normalize_document(config, self.catalog)
                self.assertEqual(document["stage_selection"]["category"], "event")
                self.assertEqual(document["stage_selection"]["is_hunting"], hunting)
                self.assertEqual(config["stage_selection"]["category"], "hunting")
                stage = freeze_configuration(config, self.catalog)["stage"]
                self.assertEqual(stage["id"], stage_id)
                self.assertEqual(stage["is_hunting"], hunting)


if __name__ == "__main__":
    unittest.main()
