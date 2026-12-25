"""Read a minimal external StageDB and freeze ordinary stages without a Player."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from arkrogue.core.contracts import SCHEMAS
from arkrogue.experiments.standard import StandardTable, verify_standard
from arkrogue.spec.resolution.models import identity


def row(key, code, group="NONE", *, difficulty="NORMAL", kind="MAIN", folder="Main"):
    return {
        "stageId": key,
        "stageType": kind,
        "levelId": f"Obt/{folder}/level_{key.removesuffix('#f#')}",
        "name": "Example " + code,
        "code": code,
        "difficulty": difficulty,
        "diffGroup": group,
    }


def case(key, seed=42):
    return {"stage": key, "seed": seed, "runes": []}


def receipt(key, level, difficulty, group, final):
    return dict(
        mode="DEFAULT",
        game_tag="default",
        deterministic=True,
        stage_id=key,
        level_id=level,
        difficulty=difficulty,
        diff_group=group,
        final_difficulty=final,
    )


class StandardStageTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "stage_table.json"
        self.template = json.loads((SCHEMAS / "player/examples.json").read_bytes())[
            "battle-input"
        ]
        self.template["roguelike"]["entry"]["initial_cost"] = 99
        rows = [
            row("main_07-16", "7-18"),
            row("main_07-16#f#", "7-18", difficulty="FOUR_STAR"),
            row("main_09-01#f#", "9-2", "NORMAL", difficulty="FOUR_STAR"),
            row("easy_11-18", "11-20", "EASY", kind="SUB"),
            row("main_11-18", "11-20", "NORMAL", kind="SUB"),
            row("tough_11-18", "11-20", "TOUGH", kind="SUB"),
            row("hard_11-01", "H11-1", "TOUGH", kind="SUB", folder="Hard"),
            row("main_12-14", "12-16", "ALL"),
        ]
        self.data = {"stages": {r["stageId"]: r for r in rows}}
        self.table = self.load_table()

    def load_table(self):
        self.path.write_bytes(json.dumps(self.data).encode())
        return StandardTable(self.path)

    def test_normal_and_challenge_share_level_but_not_identity(self):
        normal = self.table.compile(self.template, case("main_07-16"))
        challenge = self.table.compile(self.template, case("main_07-16#f#"))
        for result, key, difficulty in (
            (normal, "main_07-16", 1),
            (challenge, "main_07-16#f#", 2),
        ):
            stage = result["stage"]
            self.assertEqual(stage["code"], "7-18")
            self.assertEqual(stage["difficulty"], difficulty)
            self.assertEqual(stage["standard"]["diff_group"], 0)
            verify_standard(
                stage,
                receipt(key, "Obt/Main/level_main_07-16", difficulty, 0, difficulty),
            )
        self.assertNotEqual(normal["config_sha256"], challenge["config_sha256"])

    def test_group_and_original_difficulty_are_independent(self):
        for key, kind, difficulty, group, final in (
            ("easy_11-18", "SUB", 1, 1, 4),
            ("main_11-18", "SUB", 1, 2, 1),
            ("tough_11-18", "SUB", 1, 4, 2),
            ("hard_11-01", "SUB", 1, 4, 2),
            ("main_09-01#f#", "MAIN", 2, 2, 2),
            ("main_12-14", "MAIN", 1, 7, 1),
        ):
            with self.subTest(stage=key):
                stage = self.table.compile(self.template, case(key))["stage"]
                self.assertEqual(stage["standard"]["stage_type"], kind)
                self.assertEqual(stage["standard"]["diff_group"], group)
                self.assertEqual(stage["difficulty"], difficulty)
                level = self.data["stages"][key]["levelId"]
                verify_standard(stage, receipt(key, level, difficulty, group, final))

    def test_unknown_stage_or_selections_requiring_special_rules(self):
        key = "main_07-16"
        for bad in (case("7-18"), case("missing"), dict(case(key), runes=["special"])):
            with self.subTest(case=bad), self.assertRaises(ValueError):
                self.table.stage(bad)
        for change in (
            dict(stageId="different"),
            dict(difficulty="SIX_STAR"),
            dict(diffGroup="UNKNOWN"),
            dict(stageType="CAMPAIGN"),
            dict(isStoryOnly=True),
            dict(isPredefined=True),
            dict(isSkillSelectablePredefined=True),
        ):
            self.data["stages"][key] = dict(row(key, "7-18"), **change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.load_table().stage(case(key))
        self.data["stages"][key] = row(key, "7-18")
        self.data["actCustomStageDatas"] = {key: {"overrideGameMode": "ACT27SIDE"}}
        with self.assertRaises(ValueError):
            self.load_table().stage(case(key))

    def test_missing_or_unsafe_level_path(self):
        key = "main_07-16"
        for value in (None, "", "/root", "a//b", "a/../b", "a\\b", "C:/b"):
            self.data["stages"][key]["levelId"] = value
            with self.subTest(level=value), self.assertRaises(ValueError):
                self.load_table().stage(case(key))

    def test_frozen_input_keeps_operators_and_isolates_topic_and_source(self):
        original = deepcopy(self.template)
        selection = case("tough_11-18")
        result = self.table.compile(self.template, selection)
        self.assertEqual(result["operators"], original["operators"])
        self.assertEqual(result["stage"]["node_type"], 0)
        self.assertNotIn("rune_packages", result)
        rogue = result["roguelike"]
        self.assertEqual(rogue["seed"], 42)
        self.assertNotIn("entry", rogue)
        self.assertNotIn("topic_entry", rogue)
        self.assertEqual(rogue["relics"], [])
        self.assertIsNone(rogue["squad"])
        result["operators"][0]["level"] = 0
        result["stage"]["standard"]["diff_group"] = 0
        self.assertEqual(self.template, original)
        fresh = self.table.compile(self.template, selection)
        self.assertEqual(fresh["operators"], original["operators"])
        self.assertEqual(fresh["stage"]["standard"]["diff_group"], 4)

    def test_identity_binds_seed_and_original_table_bytes(self):
        args = case("main_07-16")
        frozen = self.table.compile(self.template, args)
        self.assertEqual(
            frozen["stage"]["standard"]["table_sha256"],
            hashlib.sha256(self.path.read_bytes()).hexdigest(),
        )
        digest = frozen.pop("config_sha256")
        self.assertEqual(identity(frozen), digest)
        self.assertNotEqual(
            digest,
            self.table.compile(self.template, case("main_07-16", 43))["config_sha256"],
        )
        self.path.write_bytes(self.path.read_bytes() + b"\n")
        self.assertEqual(
            digest, self.table.compile(self.template, args)["config_sha256"]
        )
        self.assertNotEqual(
            digest,
            StandardTable(self.path).compile(self.template, args)["config_sha256"],
        )

    def test_receipt_must_bind_mode_level_and_both_difficulty_fields(self):
        stage = self.table.stage(case("tough_11-18"))
        good = receipt("tough_11-18", "Obt/Main/level_tough_11-18", 1, 4, 2)
        verify_standard(stage, good)
        client = dict(good, deterministic=False, client_clock=True)
        verify_standard(stage, client, client_clock=True)
        with self.assertRaises(RuntimeError):
            verify_standard(stage, client)
        with self.assertRaises(RuntimeError):
            verify_standard(stage, good, client_clock=True)
        with self.assertRaises(RuntimeError):
            verify_standard(stage, dict(good, deterministic=False), client_clock=True)
        for change in (
            dict(mode="ROGUELIKE"),
            dict(deterministic=False),
            dict(game_tag="roguelike"),
            dict(stage_id="main_11-18"),
            dict(level_id="Obt/Main/level_main_11-18"),
            dict(difficulty=2),
            dict(diff_group=2),
            dict(final_difficulty=1),
        ):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                verify_standard(stage, dict(good, **change))
        for missing in good:
            with self.subTest(missing=missing), self.assertRaises(RuntimeError):
                verify_standard(stage, {k: v for k, v in good.items() if k != missing})
        with self.assertRaises(RuntimeError):
            verify_standard(stage, None)
