"""Small archive-format examples, independent of any game, account or local run."""

from contextlib import redirect_stdout
import gzip
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools import export_recalrune_cases as export


def slot():
    return dict(
        slot=0,
        actor="char_4152_morphs",
        template="",
        skill_index=2,
        skill_level=10,
        skill_id="skill_three",
        module="equipment",
        module_level=3,
    )


def battle():
    start = dict(
        ok=True,
        state="entered",
        slots=[slot()],
        stage_id="level_recalrune_02-04",
        level_id="sample",
        score=25,
        runes=["base", "choice"],
    )
    state = dict(valid=True, battle="1", seed=100, dp=10, life=3, frame=0)
    result = dict(finished=True, gameResult=2, life=0, endFrame=7608)
    return start, state, result


def write(path, obj):
    data = json.dumps(obj).encode()
    path.write_bytes(gzip.compress(data) if path.suffix == ".gz" else data)


class CaseTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_one_based_skill_and_module(self):
        raw = slot()
        op = export.operator(raw)
        self.assertEqual(
            (op["skill_index"], op["skill_level"], op["mastery"]), (3, 7, 3)
        )
        self.assertEqual(op["module"], {"id": "equipment", "level": 3})
        cases = {"case": {"operators": [op], "raw_slots": [raw]}}
        char = {
            "phases": [{}, {}, {"maxLevel": 90}],
            "potentialRanks": [0] * 5,
            "skills": [{}, {}, {"skillId": "skill_three"}],
        }
        chars = {op["id"]: char}
        export.validate_profiles(cases, chars, {"equipment": {"charId": op["id"]}})
        with self.assertRaisesRegex(ValueError, "wrong module"):
            export.validate_profiles(cases, chars, {"equipment": {"charId": "other"}})
        with self.assertRaisesRegex(ValueError, "module"):
            export.operator(raw | {"module_level": 0})
        bare = export.operator(
            raw | {"module": "", "module_level": 0, "skill_level": 6}
        )
        self.assertIsNone(bare["module"])
        self.assertEqual((bare["skill_level"], bare["mastery"]), (6, 0))

    def test_stage_checks_identity_groups_and_score(self):
        def rune(name, group, score):
            return dict(
                runeId=name,
                exclusiveGroupId=group,
                essential=True,
                score=score,
                packedRune={"id": name},
            )

        case = dict(stage="stage", level="level", score=25, runes=["base", "choice"])
        runes = {
            "base": rune("base", None, 25),
            "choice": rune("choice", "variant", 0),
            "alternate": rune("alternate", "variant", 0),
        }
        season = dict(
            stages={"stage": dict(stageId="stage", levelId="level", runes=runes)}
        )
        export.validate_stage(case, {"season": season})
        for bad in (
            {"score": 24},
            {"level": "other"},
            {"runes": ["base"]},
            {"runes": ["base", "choice", "alternate"]},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                export.validate_stage(case | bad, {"season": season})
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            export.validate_stage(case, {"a": season, "b": season})

    def test_bad_receipt_is_rejected(self):
        action = dict(kind="skill", target="actor")
        receipt = dict(kind=2, target="actor", result=1, seq=8, skill="")
        for changed in (
            dict(seq=7),
            dict(result=0),
            dict(target="other"),
            dict(kind=3),
        ):
            with self.assertRaises(ValueError):
                export.confirmed(6437, action, True, 6438, receipt | changed, 8)
        with self.assertRaises(ValueError):
            export.confirmed(6437, action, True, 6439, receipt, 8)

    def test_natural_seed_preserves_unreached_plan_and_binds_evidence(self):
        start, state, result = battle()
        start["stage_id"] = "level_recalrune_01-01"
        folder = self.root / "native-l3-next/fresh01"
        folder.mkdir(parents=True)
        plan = self.root / "native-l3/matrix-col1-t6881.json"
        plan.parent.mkdir()
        action = dict(kind="skill", target=slot()["actor"])
        scheduled = [dict(at=frame, until=frame, **action) for frame in range(120, 156)]
        scheduled.append(
            dict(kind="deploy", target="trap_012_mine", row=1, col=2, dir=1, at=6880)
        )
        write(plan, scheduled)
        write(folder / "start.json", start)
        write(
            folder / "initial.json",
            dict(battle="1", state=state, receipt={"seq": 2}, cards=[]),
        )
        write(
            folder / "last-snapshot.json",
            dict(battle="1", result=result | {"endFrame": 121}),
        )
        write(
            folder / "actions.json",
            [
                dict(
                    action=action,
                    submit=dict(accepted=True, frame=120, seq=2),
                    after_frame=121,
                    receipt=dict(
                        kind=2, target=action["target"], result=1, seq=3, skill=""
                    ),
                    dp_before=10,
                    dp_after=10,
                )
            ],
        )
        write(
            folder / "samples.jsonl",
            {"battle": "1", "units": [{"id": action["target"], "hpMax": 100}]},
        )
        binding = {"plan_sha": export.digest(plan)}
        write(folder / "frozen.json", binding)
        write(
            folder.parent / "verified.json",
            {
                "rows": [
                    dict(
                        battle="1",
                        seed=100,
                        end=121,
                        binding=binding,
                        receipts={"matched": 1},
                        actual={"leaks": []},
                    )
                ]
            },
        )
        case = export.matrix(self.root, fresh=True)
        ref = case["reference"]
        self.assertEqual(
            (len(case["actions"]), ref["matched"], ref["due"], ref["unreached"]),
            (37, 1, 1, 36),
        )
        self.assertEqual(case["checkpoints"], [120, 121])
        self.assertEqual(case["actions"][-1]["at"], 6880)
        self.assertEqual(
            ref["sha256"]["native-l3/matrix-col1-t6881.json"], binding["plan_sha"]
        )
        # The unexecuted suffix is still part of the experiment.
        scheduled[5]["target"] = "different"
        write(plan, scheduled)
        with self.assertRaisesRegex(ValueError, "natural prefix"):
            export.matrix(self.root, fresh=True)

    def test_h11_uses_the_second_exit_and_observes_activation(self):
        folder = self.root / "native-l3/mo6438"
        folder.mkdir(parents=True)
        start, state, result = battle()
        write(folder / "start.json", dict(initial=state, start=start))
        actor = slot()["actor"]
        at = 6438
        plan = {
            str(t): dict(kind="skill", target=actor) for t in range(at - 17, at + 4)
        }
        write(folder / "plan.json", dict(seed=100, runes=start["runes"], actions=plan))
        dog = "enemy_1270_nhstlk_2"
        turns = [
            [
                int(t),
                a,
                True,
                int(t) + 1,
                dict(seq=i, kind=2, result=1, skill="", target=actor),
            ]
            for i, (t, a) in enumerate(plan.items())
        ]
        unit = dict(id=actor, hpMax=1912, sp=37, spMax=37, alive=True)
        observations = [
            dict(frame=t, morphs=unit | {"inSkill": t > at}, silver=None, unit=None)
            for t in (at, at + 1)
        ]
        capture = dict(
            start=start,
            initial=state,
            battle="1",
            request=7279,
            result=result,
            actions=turns,
            observations=observations,
            deaths=[[6142, 10, dog, 0, 0, 0, 2]],
            leaks=[[7608, 11, dog, 0, 0, 1, 1], [7700, 12, dog, 0, 0, 321, 1]],
            hit_records=[
                [7607, 3, 0, actor, 11, dog, 40000 * export.SCALE, export.SCALE]
            ],
        )
        path = folder / "capture.json.gz"
        write(path, capture)
        case = export.h11(self.root, at)
        self.assertEqual(case["actions"][17]["at"], at)
        ref = case["reference"]
        self.assertEqual(
            (ref["target_uid"], ref["target_reason"], ref["last_hp"]), (11, "leak", 1)
        )
        self.assertEqual(ref["morphs_active"], at + 1)
        observations[1]["morphs"]["inSkill"] = False
        write(path, capture)
        with self.assertRaisesRegex(ValueError, "activation"):
            export.h11(self.root, at)

    def test_check_mode_never_modifies_output(self):
        cases = {"sample": {"seed": 1, "reference": {"matched": 2, "end_frame": 80}}}
        out = self.root / "cases"
        path = out / "sample.json"
        with redirect_stdout(StringIO()):
            export.publish(out, cases, verify=False)
            export.publish(out, cases, verify=True)
            self.assertEqual(export.read(path), cases["sample"])
            path.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "outdated"):
                export.publish(out, cases, verify=True)
            self.assertEqual(path.read_bytes(), b"changed")
