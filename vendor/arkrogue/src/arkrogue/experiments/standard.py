"""Compile ordinary StageDB selections for the isolated default battle mode."""

from copy import deepcopy
import hashlib
import json

from arkrogue.core.contracts import validate
from arkrogue.spec.resolution.models import identity

# These are distinct fields in BattleInOut.InParams. The launcher computes
# GetFinalDifficulty() only after the native player/slot conversion.
DIFFICULTY = {"NORMAL": 1, "FOUR_STAR": 2}
GROUP = {"NONE": 0, "EASY": 1, "NORMAL": 2, "TOUGH": 4, "ALL": 7}


class StandardTable:
    def __init__(self, path):
        data = path.read_bytes()
        self.sha256 = hashlib.sha256(data).hexdigest()
        table = json.loads(data)
        self.stages = table["stages"]
        self.custom = table.get("actCustomStageDatas") or {}

    def stage(self, case):
        key = case["stage"]
        row = self.stages.get(key)
        if not row or row["stageId"] != key:
            raise ValueError(f"Unknown StageDB id {key}")
        level = row.get("levelId")
        if (
            case["runes"]
            or row["stageType"] not in ("MAIN", "SUB", "DAILY", "ACTIVITY")
            or row["difficulty"] not in DIFFICULTY
            or row.get("diffGroup", "NONE") not in GROUP
            or row.get("isStoryOnly")
            or row.get("isPredefined")
            or row.get("isSkillSelectablePredefined")
            or (self.custom.get(key) or {}).get("overrideGameMode")
            or not level
            or any(x in level for x in ("..", ":", "\\"))
            or not all(level.split("/"))
        ):
            raise ValueError(f"Unsupported standard stage {key}")
        return {
            "id": key,
            "level_id": level,
            "name": row["name"],
            "code": row["code"],
            "difficulty": DIFFICULTY[row["difficulty"]],
            "node_type": 0,
            "standard": {
                "diff_group": GROUP[row.get("diffGroup", "NONE")],
                "stage_type": row["stageType"],
                "table_sha256": self.sha256,
            },
        }

    def compile(self, frozen, case):
        validate("player/battle-input.schema.json", frozen)
        result = {
            k: deepcopy(frozen[k])
            for k in (
                "schema",
                "material_version",
                "catalog_sha256",
                "source_manifest_sha256",
                "operators",
            )
        }
        result["stage"] = self.stage(case)
        # Player v1 still requires a resource topic and a positive HP in its
        # transport. The standard branch never constructs a RoguelikeMeta.
        result["roguelike"] = {
            "topic_id": "rogue_6",
            "seed": case["seed"],
            "hp": 1,
            "max_hp": 1,
            "shield": 0,
            "gold": 0,
            "remain_population": 0,
            "relics": [],
            "squad": None,
        }
        result["config_sha256"] = identity(result)
        validate("player/battle-input.schema.json", result)
        return result


def verify_clock(startup, *, client_clock=False, rewind=False):
    """Only the normal experiment process aligns its standard battles."""
    lines = startup.splitlines()
    aligned = "experiment_aligned_clock_v1" in lines
    if (
        client_clock != ("experiment_client_clock_v1" in lines)
        or aligned != (not client_clock and not rewind)
    ):
        raise RuntimeError("Unconfirmed experiment clock mode")
    return aligned


def verify_standard(stage, receipt, *, client_clock=False, aligned_clock=False):
    group = stage["standard"]["diff_group"]
    final = 2 if stage["difficulty"] == 2 else {0: 1, 1: 4, 2: 1, 4: 2, 7: 1}[group]
    expected = dict(
        mode="DEFAULT",
        game_tag="default",
        deterministic=not client_clock,
        stage_id=stage["id"],
        level_id=stage["level_id"],
        difficulty=stage["difficulty"],
        diff_group=group,
        final_difficulty=final,
    )
    if (
        not receipt
        or (aligned_clock and client_clock)
        or receipt.get("aligned_clock", False) is not aligned_clock
        or receipt.get("client_clock", False) is not client_clock
        or receipt.get("deterministic") is not expected["deterministic"]
        or any(receipt.get(k) != v for k, v in expected.items())
    ):
        raise RuntimeError("Standard mode or difficulty did not match the frozen stage")
