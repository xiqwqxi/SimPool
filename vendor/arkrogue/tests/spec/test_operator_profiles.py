"""Archive updates must preserve explicit overrides and immutable snapshots."""

import copy
import tempfile
import unittest
from pathlib import Path

from arkrogue.materials.catalog.data import Catalog
from arkrogue.spec.battle_configuration import PROJECT, default_configuration
from arkrogue.spec.operator_profiles import (
    empty_profile,
    normalize_document,
    resolve_document,
    save_profile,
    load_profile,
    default_operator,
    identity,
    skill_identity,
    tier_fields,
    validate_profile,
)
from arkrogue.spec.descriptions import render_description, operator_details
from arkrogue.materials.catalog.battle_details import merge_defined


class ProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.catalog = Catalog.load()
        except FileNotFoundError as error:
            raise unittest.SkipTest("需要本地客户端生成的目录") from error

    def profile(self, key="char_003_kalts"):
        operator = default_operator(self.catalog, key)
        skill = skill_identity(self.catalog, operator)
        row = {k: copy.deepcopy(v) for k, v in operator.items() if k != "mastery"}
        row.update(masteries={skill: 1 if key == "char_003_kalts" else 0}, modules={})
        row["skill_level"] = 7
        profile = empty_profile()
        profile["operators"][identity(key)] = row
        return validate_profile(profile, self.catalog)

    def test_old_document_keeps_explicit_values_after_archive_import(self):
        old = default_configuration(self.catalog)
        document = normalize_document(old, self.catalog)
        profile = self.profile("char_123_fang")
        self.assertEqual(resolve_document(document, profile, self.catalog), old)

    def test_latest_archive_and_explicit_override_restore(self):
        profile = self.profile()
        document = normalize_document(default_configuration(self.catalog), self.catalog)
        document["operators"] = [
            {
                "id": "char_003_kalts",
                "template_id": None,
                "overrides": {},
                "skill_tiers": {},
            }
        ]
        snapshot = resolve_document(document, profile, self.catalog)
        row = profile["operators"][identity("char_003_kalts")]
        row["level"] = 80
        self.assertEqual(
            resolve_document(document, profile, self.catalog)["operators"][0]["level"],
            80,
        )
        self.assertEqual(snapshot["operators"][0]["level"], 90)
        document["operators"][0]["overrides"]["level"] = 70
        row["level"] = 85
        self.assertEqual(
            resolve_document(document, profile, self.catalog)["operators"][0]["level"],
            70,
        )
        document["operators"][0]["overrides"] = {}
        self.assertEqual(
            resolve_document(document, profile, self.catalog)["operators"][0]["level"],
            85,
        )

    def test_all_ten_tiers_and_unlocked_modes(self):
        for tier in range(1, 11):
            fields = tier_fields(tier)
            self.assertEqual(fields["skill_level"] + fields["mastery"], tier)
            self.assertLessEqual(fields["skill_level"], 7)
        with self.assertRaises(ValueError):
            tier_fields(11)
        operator = default_operator(self.catalog, "char_003_kalts")
        details = operator_details(operator, self.catalog)
        self.assertTrue(
            any(
                not m["special"] and m["levels"][0]["allowed"]
                for m in details["modules"]
            )
        )
        self.assertTrue(
            any(m["special"] and m["levels"][0]["allowed"] for m in details["modules"])
        )
        normal = next(m for m in details["modules"] if m["id"] == "uniequip_002_kalts")
        self.assertIn("1500", normal["levels"][2]["description"])
        self.assertNotIn("1700", normal["levels"][2]["description"])
        operator.update(phase=0, level=1)
        details = operator_details(operator, self.catalog)
        self.assertTrue(any(m["levels"][0]["allowed"] for m in details["modules"]))
        archive = operator_details(operator, self.catalog, archive=True)
        self.assertTrue(all(not m["levels"][0]["allowed"] for m in archive["modules"]))
        self.assertFalse(details["skills"][0]["levels"][9]["allowed"])

    def test_module_talent_changes_keep_names_conditions_and_base_text(self):
        operator = default_operator(self.catalog, "char_1042_phatm2")
        operator.update(
            level=85, potential=2, module={"id": "uniequip_002_phatm2", "level": 3}
        )
        details = operator_details(operator, self.catalog)
        module = next(
            row for row in details["modules"] if row["id"] == "uniequip_002_phatm2"
        )
        level = next(row for row in module["levels"] if row["level"] == 3)
        self.assertIn("18%", level["trait_changes"][0]["description"])
        change = level["talent_changes"][0]
        self.assertEqual(change["name"], "堕梦")
        self.assertIn("速度-12", change["before"])
        self.assertIn("速度-20", change["after"])
        self.assertIn("90点", change["after"])
        self.assertTrue(change["active"])
        operator.update(phase=1, level=60)
        details = operator_details(operator, self.catalog)
        level = next(
            row
            for row in next(
                row for row in details["modules"] if row["id"] == "uniequip_002_phatm2"
            )["levels"]
            if row["level"] == 3
        )
        self.assertFalse(level["talent_changes"][0]["active"])
        self.assertIn("精英二", level["talent_changes"][0]["condition"])

    def test_attributes_follow_growth_and_distinguish_summon_talent(self):
        operator = default_operator(self.catalog, "char_003_kalts")
        operator.update(level=60, trust=0)
        attributes = operator_details(operator, self.catalog)["attributes"]
        self.assertEqual(
            (attributes["maxHp"], attributes["atk"], attributes["def"]),
            (1578, 457, 201),
        )
        operator["trust"] = 50
        attributes = operator_details(operator, self.catalog)["attributes"]
        self.assertEqual((attributes["maxHp"], attributes["def"]), (1778, 221))
        operator.update(trust=100, potential=6)
        full_trust = operator_details(operator, self.catalog)["attributes"]
        self.assertEqual(
            (full_trust["atk"], full_trust["cost"], full_trust["respawnTime"]),
            (482, 18, 66),
        )
        operator["trust"] = 200
        self.assertEqual(
            operator_details(operator, self.catalog)["attributes"], full_trust
        )
        operator["module"] = {"id": "uniequip_002_kalts", "level": 3}
        details = operator_details(operator, self.catalog)
        self.assertEqual(
            (details["attributes"]["atk"], details["attributes"]["def"]), (542, 266)
        )
        module = next(
            row for row in details["modules"] if row["id"] == operator["module"]["id"]
        )
        changes = module["levels"][2]["talent_changes"]
        self.assertEqual(
            [(row["name"], row["token"]) for row in changes],
            [
                ("不毁重构", False),
                ("不毁重构", True),
            ],
        )

    def test_invalid_import_preserves_original(self):
        staging = PROJECT / ".local/staging"
        staging.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=staging) as directory:
            path = Path(directory) / "operators.json"
            original = self.profile()
            save_profile(original, self.catalog, path)
            invalid = copy.deepcopy(original)
            invalid["operators"][identity("char_003_kalts")]["level"] = 999
            with self.assertRaises(ValueError):
                save_profile(invalid, self.catalog, path)
            self.assertEqual(load_profile(self.catalog, path), original)
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_account_cultivation_requirements_remain_independent_of_battle_inputs(self):
        profile = self.profile()
        row = profile["operators"][identity("char_003_kalts")]
        row.update(
            phase=0, level=1, skill_level=7, masteries={}, modules={}, module=None
        )
        with self.assertRaisesRegex(ValueError, "档案基础技能等级.*尚未解锁"):
            validate_profile(profile, self.catalog)
        row.update(skill_level=1, modules={"uniequip_002_kalts": 3})
        with self.assertRaisesRegex(ValueError, "档案模组尚未解锁"):
            validate_profile(profile, self.catalog)
        row.update(phase=2, level=90, trust=0)
        with self.assertRaisesRegex(ValueError, "档案模组的信赖不足"):
            validate_profile(profile, self.catalog)

    def test_description_formats_and_missing_values(self):
        result = render_description(
            "<@x>攻击 {ATK:0%}，防御 {-def:0.0}，未知 {x}</>",
            [{"key": "atk", "value": 1.25}, {"key": "def", "value": 3.5}],
        )
        self.assertEqual(result["text"], "攻击 125%，防御 -3.5，未知 —")
        self.assertEqual(result["unresolved"], ["x"])

    def test_description_expands_original_escaped_line_breaks(self):
        result = render_description(
            r"第一段\n\n<@x>攻击 {atk:0%}</>", [{"key": "atk", "value": 1.8}]
        )
        self.assertEqual(result["text"], "第一段\n\n攻击 180%")

    def test_enemy_override_retains_undefined_base_fields(self):
        self.assertEqual(
            merge_defined(
                {"attributes": {"atk": 80, "def": 20}},
                {
                    "attributes": {
                        "atk": {"m_defined": True, "m_value": 100},
                        "def": {"m_defined": False, "m_value": 0},
                    }
                },
            ),
            {"attributes": {"atk": 100, "def": 20}},
        )


if __name__ == "__main__":
    unittest.main()
