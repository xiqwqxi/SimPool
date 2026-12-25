"""Data-backed Crisis free play for SimPool and independent Player runs."""

import json
from functools import cached_property
from hashlib import sha256
from pathlib import Path

from akmw.contracts.version import canonical_bytes

from .crisis_catalog import load_maps, selection

BASE = "archive_base"
# Torappu ProfessionMask. Only used when a selected effect excludes a profession.
_MASK = dict(WARRIOR=1, SNIPER=2, TANK=4, MEDIC=8, SUPPORT=16, CASTER=32, SPECIAL=64, PIONEER=128)


def is_crisis(stage):
    return isinstance(stage, str) and stage.startswith(
        ("crisis_v2_", "level_rune_", "tr_level_rune_")
    )


def _effects(packs, life):
    """Complete absent optional fields using the Player wire defaults."""
    for pack in packs:
        for effect in pack["runes"]:
            board = effect.setdefault("blackboard", [])
            for kv in board:
                if "value" not in kv and "valueStr" not in kv:
                    raise ValueError("Missing crisis effect value")
                kv.setdefault("value", 0)
                kv.setdefault("valueStr", None)
            if effect["key"] == "global_lifepoint":
                values = [kv["value"] for kv in board if kv["key"] == "value"]
                if len(values) != 1 or type(values[0]) is not int or values[0] < 1:
                    raise ValueError("Invalid crisis life override")
                life = values[0]
    return life


class CrisisCatalog:
    """One source snapshot per batch. No Player is needed for inspection."""

    def __init__(self, directory, *, character_table=None):
        self.directory = Path(directory)
        self.character_table = character_table

    @classmethod
    def from_installation(cls, installation):
        table = installation.table
        directory = getattr(installation, "crisis_dir", None)
        if directory is None:
            directory = table.parent.parent.parent / "Server/data/crisis"
        return cls(directory, character_table=table.with_name("character_table.json"))

    @classmethod
    def from_project(cls, root=".", *, config=None):
        from . import ArkRogueEvaluator

        return cls.from_installation(ArkRogueEvaluator.from_project(root, config).installation)

    @cached_property
    def maps(self):
        return load_maps(self.directory / "seasons")

    @cached_property
    def legacy(self):
        from .crisis_legacy import load_legacy

        path = self.directory / "permanent_crisis_archive.json"
        if not path.is_file():
            raise ValueError("Legacy boards require permanent_crisis_archive.json")
        return load_legacy(path)

    @cached_property
    def levels(self):
        """Load opening data from the caller's own installation only for Crisis."""
        path = self.directory / "crisis_levels.json"
        if not path.is_file():
            from akmw.contracts.errors import AKMWError

            raise AKMWError("CONFIG_MISSING", "Crisis plans require crisis_dir/crisis_levels.json")
        levels = json.loads(path.read_bytes())
        if not isinstance(levels, dict):
            raise ValueError("Expected a Crisis opening index keyed by level ID")
        return levels

    @cached_property
    def professions(self):
        if not self.character_table or not Path(self.character_table).is_file():
            raise ValueError("Character table required for crisis profession restrictions")
        characters = json.loads(Path(self.character_table).read_bytes())
        return {key: row["profession"] for key, row in characters.items()}

    def board(self, stage):
        entries = self.maps if stage.startswith("crisis_v2_") else self.legacy
        if stage not in entries:
            raise ValueError(f"Unknown crisis map ID {stage!r}. Use sim crisis to list the boards")
        return entries[stage]

    def select(self, stage, nodes=(), *, operators=None):
        """Return the ordered native packages and free-play score for one board."""
        if not isinstance(nodes, (list, tuple)):
            raise ValueError("Expected an ordered list of crisis nodes")
        entry = self.board(stage)
        if stage.startswith("crisis_v2_"):
            choice = selection(entry, list(nodes), operators)
        else:
            from .crisis_legacy import legacy_selection

            choice = legacy_selection(entry, list(nodes), operators)
        options = self.levels.get(choice["level_id"])
        if (
            not isinstance(options, dict)
            or type(options.get("life")) is not int
            or options["life"] < 1
        ):
            raise ValueError("Crisis level has no verified opening options")
        choice["schema"] = "akmw-crisis/1"
        choice["life"] = _effects(choice["packs"], options["life"])
        mask = choice["excluded_profession_mask"]
        forbidden = []
        if mask and operators:
            for actor in operators:
                key = actor["id"]
                profession = self.professions.get(key)
                if profession not in _MASK:
                    raise ValueError(f"Unknown crisis profession for {key}")
                if mask & _MASK[profession]:
                    forbidden.append(key)
        choice["forbidden_deployments"] = forbidden
        return choice

    def plan(self, template, stage, nodes=()):
        """Copy an ordinary team and axis, replacing the board and all its contracts."""
        from .plans import prepare

        if not isinstance(nodes, (list, tuple)) or BASE in nodes:
            raise ValueError("Expected crisis node IDs without the automatic archive marker")
        source = {k: v for k, v in template.items() if k not in ("stage", "runes", "crisis")}
        plan = prepare(dict(source, stage=stage, runes=list(nodes)), None, 2_147_483_647, False)
        self.bind(plan)
        return plan

    def bind(self, plan):
        """Rebuild instead of trusting effects or scores in a submitted or saved plan."""
        if plan["runes"][:1] != [BASE]:
            raise ValueError("Missing crisis archive marker")
        choice = self.select(plan["stage"], plan["runes"][1:], operators=plan["operators"])
        supplied = plan.get("crisis")
        if supplied is not None and canonical_bytes(supplied) != canonical_bytes(choice):
            raise ValueError("Crisis source, selected effects or score changed")
        for action in plan["actions"]:
            check_deployment(choice, action["kind"], action["target"])
        plan["crisis"] = choice
        return choice


def check_deployment(choice, kind, target):
    if choice and kind == "deploy" and target in choice["forbidden_deployments"]:
        raise ValueError(f"Crisis selection prohibits deploying {target}")


def receipt(choice):
    """Retain node and effect identities. The request holds the entire frozen selection."""
    return dict(
        **{key: value for key, value in choice.items() if key != "packs"},
        package_ids=[pack["id"] for pack in choice["packs"]],
        packages_sha256=sha256(canonical_bytes(choice["packs"])).hexdigest(),
    )


def verify_frozen(plan, frozen):
    """Verify the actual ordered effects, including selectors and blackboard values."""
    choice = plan.get("crisis")
    if not choice and not is_crisis(plan["stage"]):
        return
    if not choice or (
        choice["schema"] != "akmw-crisis/1"
        or choice["stage"] != plan["stage"]
        or [BASE, *choice["nodes"]] != plan["runes"]
        or len(choice["nodes"]) != len(choice["packs"])
        or frozen["stage"]["id"] != choice["stage"]
        or frozen["stage"]["level_id"] != choice["level_id"]
        or frozen["roguelike"]["hp"] != choice["life"]
        or frozen["roguelike"]["max_hp"] != choice["life"]
        or any(frozen["roguelike"].get(k) for k in ("relics", "squad", "shield"))
        or canonical_bytes(frozen.get("rune_packages")) != canonical_bytes(choice["packs"])
    ):
        raise ValueError("Crisis input or ordered effect packages differ from the plan")
