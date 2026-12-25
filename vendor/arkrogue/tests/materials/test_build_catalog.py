"""Check source identity joins and missing exploration constraints."""

import copy
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from arkrogue.materials.catalog.topic_extractors import (
    exploration_catalog,
    scrap_catalog,
    extract_topic_extensions,
)
from arkrogue.materials.formats import table_schema
from arkrogue.core.layout import ResourceLayout


class ClientTableSchemaTests(unittest.TestCase):
    def test_table_schema_cache_hits_and_rebuilds_invalid_identity(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(table_schema._client_schemas, clear=True),
        ):
            state = Path(temporary)
            binary_sha, metadata_sha = "a" * 64, "b" * 64
            path = ResourceLayout(state).table_schema(binary_sha, metadata_sha)

            def load():
                return table_schema.load_table_schema_from_client(
                    state / "client",
                    binary_pe_sha256=binary_sha,
                    metadata_sha256=metadata_sha,
                    state=state,
                )

            declarations = {"Example": {"f": [["field", "System.Int32", 0]], "p": None}}
            with patch.object(
                table_schema, "extract_table_declarations", return_value=declarations
            ) as extract:
                schema = load()
                self.assertIs(load(), schema)
                extract.assert_called_once()
                table_schema._client_schemas.clear()
                self.assertEqual(load().sha256, schema.sha256)
                extract.assert_called_once()

                cache = json.loads(path.read_bytes())
                cache["roots_sha256"] = "changed"
                path.write_text(json.dumps(cache), encoding="utf-8")
                table_schema._client_schemas.clear()
                self.assertEqual(load().sha256, schema.sha256)
                self.assertEqual(extract.call_count, 2)
                self.assertNotEqual(
                    json.loads(path.read_bytes())["roots_sha256"], "changed"
                )


class ExplorationCatalogTests(unittest.TestCase):
    def setUp(self):
        self.topic = {
            "details": {
                "rogue_6": {
                    "difficulties": [
                        {
                            "modeDifficulty": 2,
                            "grade": 0,
                            "name": "Normal",
                            "equivalentGrade": 0,
                        },
                        {
                            "modeDifficulty": 5,
                            "grade": 0,
                            "name": "Monthly",
                            "equivalentGrade": 6,
                        },
                    ],
                    "zones": {
                        "named_portal_but_not_listed": {
                            "id": "named_portal_but_not_listed",
                            "isHiddenZone": False,
                        },
                        "listed_zone": {"id": "listed_zone", "isHiddenZone": False},
                    },
                    "gameConst": {"portalZones": ["listed_zone"]},
                    "variationData": {"variation": {"id": "variation", "type": 3}},
                    "difficultyUpgradeRelicGroups": {
                        "group": {
                            "relicData": [
                                {"relicId": "first", "equivalentGrade": 0},
                                {"relicId": "later", "equivalentGrade": 3},
                            ]
                        }
                    },
                    "relics": {"first": {}, "later": {}},
                    "nodeTypeData": {},
                }
            },
            "modules": {
                "rogue_6": {
                    "weather": {
                        "mainWeatherData": {"weather": {"id": "weather", "level": 2}},
                        "subWeatherData": {},
                    }
                }
            },
            "customizeData": {
                "rl06": {
                    "difficulties": [
                        {"modeDifficulty": 2, "grade": 0, "buffs": None},
                        {"modeDifficulty": 6, "grade": 0, "buffs": []},
                    ],
                    "commonDevelopment": {},
                }
            },
        }

    def test_difficulty_join_keeps_mode_identity_and_missing_definitions(self):
        before = copy.deepcopy(self.topic)
        rows = exploration_catalog(self.topic)["difficulties"]
        self.assertEqual(self.topic, before)
        self.assertEqual(rows["2:0"]["definition"]["name"], "Normal")
        self.assertIsNone(rows["5:0"]["topic_extension"])
        self.assertIsNone(rows["6:0"]["definition"])
        self.assertEqual(
            rows["2:0"]["relic_choices_by_table_equivalent_grade"]["group"], "first"
        )
        self.assertEqual(
            rows["5:0"]["relic_choices_by_table_equivalent_grade"]["group"], "later"
        )
        self.assertIsNone(rows["6:0"]["relic_choices_by_table_equivalent_grade"])
        self.topic["customizeData"]["rl06"]["difficulties"].append(
            {"modeDifficulty": 2, "grade": 0}
        )
        with self.assertRaisesRegex(ValueError, "身份重复"):
            exploration_catalog(self.topic)

    def test_portal_membership_and_unknown_occurrence_are_not_inferred(self):
        result = exploration_catalog(self.topic)
        self.assertFalse(result["zones"]["named_portal_but_not_listed"]["is_portal"])
        self.assertTrue(result["zones"]["listed_zone"]["is_portal"])
        self.assertTrue(
            all(value is None for value in result["occurrence_rules"].values())
        )
        self.assertEqual(result["variations"]["variation"]["type"], 3)
        self.assertEqual(result["main_weathers"]["weather"]["level"], 2)
        self.topic["details"]["rogue_6"]["gameConst"]["portalZones"] = ["unknown"]
        with self.assertRaisesRegex(ValueError, "不存在的区域"):
            exploration_catalog(self.topic)

    def test_source_dictionary_identity_mismatch_is_rejected(self):
        self.topic["modules"]["rogue_6"]["weather"]["mainWeatherData"]["weather"][
            "id"
        ] = "other"
        with self.assertRaisesRegex(ValueError, "字典键与身份不符"):
            exploration_catalog(self.topic)

    def test_missing_relic_and_lower_than_first_threshold_are_distinct(self):
        group = self.topic["details"]["rogue_6"]["difficultyUpgradeRelicGroups"][
            "group"
        ]
        group["relicData"] = [{"relicId": "first", "equivalentGrade": 3}]
        result = exploration_catalog(self.topic)
        self.assertIsNone(
            result["difficulties"]["2:0"]["relic_choices_by_table_equivalent_grade"][
                "group"
            ]
        )
        group["relicData"][0]["relicId"] = "missing"
        with self.assertRaisesRegex(ValueError, "不存在的效果条目"):
            exploration_catalog(self.topic)


class ScrapCatalogTests(unittest.TestCase):
    def setUp(self):
        self.topic = {
            "details": {
                "rogue_6": {
                    "archiveComp": {
                        "scrap": {
                            "scraps": {
                                key: {"scrapId": key}
                                for key in ("move", "goods", "passive")
                            }
                        }
                    },
                    "items": {
                        key: {"id": key, "name": key, "type": 48}
                        for key in ("move", "goods", "passive")
                    },
                }
            },
            "modules": {
                "rogue_6": {
                    "scrap": {
                        "scrapItemToType": {"move": 1, "goods": 2, "passive": 3},
                        "moveScrapData": {
                            "move": {
                                "scrapId": "move",
                                "scrapDesc": "移动",
                                "node": ["ALL"],
                                "range": "range",
                                "rangeType": 0,
                                "count": 3,
                                "step": 1,
                            }
                        },
                        "goodsScrapData": {
                            "goods": {
                                "scrapId": "goods",
                                "scrapDesc": "货物",
                                "value": 4,
                                "extra": {"condition": "original"},
                            }
                        },
                        "passiveScrapData": {
                            "passive": {
                                "scrapId": "passive",
                                "scrapDesc": "被动",
                                "node": 2,
                                "count": -1,
                                "buffs": [{"key": "original"}],
                            }
                        },
                        "moveScrapRangeData": {
                            "range": {
                                "id": "range",
                                "direction": 1,
                                "grids": [{"row": 1, "col": 0}],
                            }
                        },
                    }
                }
            },
        }

    def test_retains_complete_definitions_and_exact_move_range(self):
        before = copy.deepcopy(self.topic)
        result = scrap_catalog(self.topic)
        module = self.topic["modules"]["rogue_6"]["scrap"]
        for key, field in (
            ("move", "moveScrapData"),
            ("goods", "goodsScrapData"),
            ("passive", "passiveScrapData"),
        ):
            self.assertEqual(result[key]["definition"], module[field][key])
        self.assertEqual(
            result["move"]["range_data"], module["moveScrapRangeData"]["range"]
        )
        self.assertEqual(result["move"]["node"], ["ALL"])
        self.assertEqual(result["passive"]["node"], 2)
        self.assertEqual(self.topic, before)

    def test_nonlocal_move_ranges_keep_explicit_none(self):
        definition = self.topic["modules"]["rogue_6"]["scrap"]["moveScrapData"]["move"]
        for range_type in (1, 2):
            with self.subTest(range_type=range_type):
                definition.update(range=None, rangeType=range_type)
                self.assertIsNone(scrap_catalog(self.topic)["move"]["range_data"])

    def test_missing_or_mismatched_original_move_range_is_rejected(self):
        module = self.topic["modules"]["rogue_6"]["scrap"]
        for range_id in (None, "missing"):
            with self.subTest(range_id=range_id):
                module["moveScrapData"]["move"]["range"] = range_id
                with self.assertRaisesRegex(ValueError, "原版移动范围"):
                    scrap_catalog(self.topic)
        module["moveScrapData"]["move"]["range"] = "range"
        module["moveScrapRangeData"]["range"]["id"] = "another"
        with self.assertRaisesRegex(ValueError, "原版移动范围"):
            scrap_catalog(self.topic)

    def test_unregistered_topic_has_no_extensions(self):
        self.assertEqual(extract_topic_extensions("other", {}), {})


class DerivedFieldTests(unittest.TestCase):
    def test_derived_candidates_are_not_replaced_by_absent_base_slot(self):
        from arkrogue.materials.catalog.store import TableReader

        reader = object.__new__(TableReader)
        reader.projection = {}
        reader.visited_types = set()
        reader.objects = 0
        reader.fields = lambda name: [
            {"name": "candidates", "type": "derived"},
            {"name": "candidates", "type": "base"},
        ]
        reader.field = lambda table, index: index
        reader.value = lambda position, name, path: (
            ["original talent"] if name == "derived" else None
        )
        self.assertEqual(
            reader.object(0, "EquipTalentDataBundle", "test"),
            {"candidates": ["original talent"]},
        )


class AttributesLayoutTests(unittest.TestCase):
    @staticmethod
    def fixture_schema(metadata_sha256):
        fields = [[f"field_{index}", "System.Single", 0] for index in range(30)]
        fields[17] = ["blockVolume", "System.Int32", 0]
        fields[29] = ["isolateImmune", "System.Boolean", 0]
        return table_schema.TableSchema(
            metadata_sha256,
            {
                "Torappu.AttributesData": {"f": fields},
                "Torappu.AttributesDeltaData": {"f": fields},
            },
        )

    def test_block_volume_minus_one_is_not_read_as_nan_resistance(self):
        from arkrogue.materials.catalog.store import TableReader

        metadata_sha256 = "a" * 64
        payload = bytearray(72)
        struct.pack_into("<HH", payload, 0, 62, 8)
        struct.pack_into("<H", payload, 4 + 17 * 2, 4)
        struct.pack_into("<ii", payload, 64, 64, -1)
        reader = TableReader(bytes(payload), self.fixture_schema(metadata_sha256))
        try:
            for name in ("Torappu.AttributesData", "Torappu.AttributesDeltaData"):
                with self.subTest(name=name):
                    value = reader.object(64, name, "fixture")
                    self.assertEqual(value["blockVolume"], -1)
                    self.assertNotIn("epDamageResistance", value)
        finally:
            reader.close()

    def test_isolation_immunity_uses_the_appended_slot(self):
        from arkrogue.materials.catalog.store import TableReader

        payload = bytearray(73)
        struct.pack_into("<HH", payload, 0, 64, 9)
        struct.pack_into("<H", payload, 4 + 17 * 2, 4)
        struct.pack_into("<H", payload, 4 + 29 * 2, 8)
        struct.pack_into("<ii?", payload, 64, 64, -1, True)
        reader = TableReader(bytes(payload), self.fixture_schema("a" * 64))
        try:
            for name in ("Torappu.AttributesData", "Torappu.AttributesDeltaData"):
                with self.subTest(name=name):
                    value = reader.object(64, name, "fixture")
                    self.assertEqual(value["blockVolume"], -1)
                    self.assertTrue(value["isolateImmune"])
        finally:
            reader.close()


if __name__ == "__main__":
    unittest.main()
