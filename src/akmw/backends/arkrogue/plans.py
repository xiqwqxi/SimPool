"""Plan validation and immutable pre-request prefixes."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, model_validator

from akmw.contracts.errors import AKMWError

from .crisis import BASE, CrisisCatalog, is_crisis


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Action(Strict):
    at: NonNegativeInt
    kind: Literal["deploy", "skill", "retreat"]
    target: str = Field(min_length=1)
    skill: str | None = Field(default=None, min_length=1)
    row: NonNegativeInt | None = None
    col: NonNegativeInt | None = None
    dir: int | None = Field(default=None, ge=0, le=3)

    @model_validator(mode="after")
    def placement(self):
        if self.skill and self.kind != "skill":
            raise ValueError("skill identity only applies to skill requests")
        fields = (self.row, self.col, self.dir)
        if (self.kind == "deploy" and None in fields) or (
            self.kind != "deploy" and fields != (None, None, None)
        ):
            raise ValueError("deployment requires row, col, dir")
        return self


RECALRUNE = frozenset({"level_recalrune_02-04", "level_recalrune_01-01"})


class Plan(Strict):
    stage: str = Field(pattern=r"^[a-zA-Z0-9_#-]+$")
    seed: int = Field(ge=0, le=2147483646)
    runes: list[str] = Field(default_factory=list)
    crisis: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    operators: list[dict] = Field(min_length=1)
    actions: list[Action]
    checkpoints: list[NonNegativeInt] = Field(default_factory=list)

    @model_validator(mode="after")
    def order(self):
        if is_crisis(self.stage):
            if self.runes[:1] != [BASE]:
                self.runes = [BASE, *self.runes]
        elif self.crisis is not None:
            raise ValueError("Crisis effects require a crisis map")
        elif self.stage in RECALRUNE:
            if not self.runes:
                raise ValueError("RecalRune plans require the selected runes")
        elif self.runes or self.stage.startswith("level_"):
            raise ValueError("Standard plans require a StageDB id and no RecalRune effects")
        if len(self.runes) != len(set(self.runes)):
            raise ValueError("duplicate rune")
        previous = None
        targets = set()
        for action in self.actions:
            if previous is None or action.at > previous.at:
                targets.clear()
            elif action.at < previous.at:
                raise ValueError("request frames must be ordered")
            elif (
                previous.kind != "deploy"
                or action.kind == "retreat"
                or action.kind == "deploy"
                and action.target in targets
            ):
                raise ValueError(
                    "shared frames require distinct deployments then an optional skill"
                )
            targets.add(action.target)
            previous = action
        return self


def check_stages(plans, installation, slots):
    catalog = None
    for plan in plans:
        if is_crisis(plan["stage"]):
            catalog = catalog or CrisisCatalog.from_installation(installation)
            catalog.bind(plan)
    if all(p["runes"] for p in plans):
        return []
    from .stages import validate_plans

    try:
        return validate_plans(
            plans, installation.table, states=[installation.state(i) for i in slots]
        )
    except ValueError as exc:
        raise AKMWError("SCHEMA_MISMATCH", str(exc)) from exc


def prepare(candidate, checkpoint, horizon, save):
    if not isinstance(candidate, dict):
        raise ValueError("plan must be an object")
    if checkpoint is not None:
        if (
            not isinstance(checkpoint, dict)
            or checkpoint.get("schema") != "arkrogue-replay-checkpoint-v1"
            or type(checkpoint.get("before")) is not int
            or not 0 <= checkpoint["before"] <= horizon
            or not isinstance(checkpoint.get("prefix"), dict)
            or not isinstance(checkpoint["prefix"].get("actions"), list)
        ):
            raise AKMWError("SNAPSHOT_INCOMPATIBLE", "Invalid checkpoint or horizon")
        prefix = checkpoint["prefix"]
        if set(candidate) <= {"suffix", "checkpoints"}:
            if not isinstance(candidate.get("suffix"), list):
                raise ValueError("branch requires a suffix list")
            if any(Action.model_validate(a).at < checkpoint["before"] for a in candidate["suffix"]):
                raise AKMWError("SNAPSHOT_INCOMPATIBLE", "Suffix overlaps frozen prefix")
            candidate = dict(
                prefix,
                actions=prefix["actions"] + candidate["suffix"],
                checkpoints=candidate.get("checkpoints", []),
            )
    plan = Plan.model_validate(candidate)
    result = plan.model_dump(exclude={"actions"})
    result["actions"] = [a.model_dump(exclude_none=True) for a in plan.actions]
    if checkpoint is not None:
        # A compact axis names nodes only. Bind it to the exact saved inputs
        # before comparing prefixes. check_stages rechecks the live source.
        if is_crisis(result["stage"]) and "crisis" in prefix:
            result.setdefault("crisis", prefix["crisis"])
        earlier = {k: v for k, v in result.items() if k not in ("actions", "checkpoints")}
        earlier["actions"] = [a for a in result["actions"] if a["at"] < checkpoint["before"]]
        if earlier != prefix:
            raise AKMWError("SNAPSHOT_INCOMPATIBLE", "Branch changes frozen input or prefix")
        result["resume"] = checkpoint
    if save:
        result["save_at"] = horizon
        result["actions"] = [a for a in result["actions"] if a["at"] < horizon]
    return result
