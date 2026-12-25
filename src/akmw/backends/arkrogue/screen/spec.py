"""JSON-only screening inputs and deterministic decisions at held frame boundaries."""

import json
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from pydantic import Field, NonNegativeInt, model_validator

from ..crisis import CrisisCatalog, check_deployment, is_crisis
from ..plans import Action, Strict, prepare
from ..stages import level_index, load_catalog, validate_indexed


@dataclass(frozen=True)
class InvalidSource:
    reason: str


def encode(obj):
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def digest(obj):
    return sha256(encode(obj).encode()).hexdigest()


def first_leak():
    """Stop at the first native enemy_exit event, regardless of the debit."""
    return {"on": "enemy_exit"}


def unit_left(target):
    """Stop on leaving the field, including voluntary retreat or replacement."""
    return {"on": "unit_left", "target": target}


def at_frame(frame, test):
    return {"on": "frame", "at": frame, **test}


def hp_below(target, value):
    """A missing unit has no HP reading. Use 'absent' to test absence."""
    return {"test": "hp_below", "target": target, "value": value}


class Gate(Strict):
    on: Literal["frame", "enemy_exit", "unit_left"]
    at: NonNegativeInt | None = None
    test: (
        Literal["hp_below", "absent", "not_ready", "life_below", "cost_below", "remaining_above"]
        | None
    ) = None
    target: str | None = Field(default=None, min_length=1, max_length=256)
    value: NonNegativeInt | None = None

    @model_validator(mode="after")
    def check(self):
        if self.on == "frame":
            if self.at is None or self.test is None:
                raise ValueError("Frame condition requires at and test")
        elif self.at is not None or self.test is not None:
            raise ValueError("An event stop cannot specify a frame")
        targeted = self.on == "unit_left" or self.test in ("hp_below", "absent", "not_ready")
        numeric = self.test in ("hp_below", "life_below", "cost_below", "remaining_above")
        if (self.target is not None) != targeted or (self.value is not None) != numeric:
            raise ValueError("Wrong target or value for condition")
        if targeted and (not self.target.isascii() or self.target.strip() != self.target):
            raise ValueError("Use an exact Player unit id")
        return self


class Options(Strict):
    horizon: int = Field(default=11000, ge=1, le=2147483647)
    observe: list[NonNegativeInt] = Field(default_factory=list)
    decide_at: list[NonNegativeInt] = Field(default_factory=list)
    stop_when: list[Gate] = Field(default_factory=list)

    @model_validator(mode="after")
    def boundaries(self):
        if sum(g.on == "unit_left" for g in self.stop_when) > 1:
            raise ValueError("Only one continuous departure guard per case")
        if any(t > self.horizon for t in self.observe) or any(
            t >= self.horizon for t in self.decide_at
        ):
            raise ValueError("Observation or decision outside horizon")
        if any(g.at is not None and g.at > self.horizon for g in self.stop_when):
            raise ValueError("Frame condition outside horizon")
        return self


class Requests:
    """Preflight slots once. Bad candidates are isolated by the caller."""

    def __init__(self, installation, workers, defaults, policy, *, client_clock=False):
        self.defaults = Options.model_validate(defaults).model_dump(exclude_none=True)
        self.client_clock = client_clock
        self.policy = policy
        if self.defaults["decide_at"] and not policy:
            raise ValueError("Dynamic decisions require a callback and policy_id")
        self.installation = installation
        self.workers = workers
        self.catalog = None
        self.crisis = None

    def prepare(self, index, source):
        if isinstance(source, dict) and "plan" in source:
            plan = source["plan"]
            spec = Options.model_validate(
                {**self.defaults, **{k: v for k, v in source.items() if k not in ("id", "plan")}}
            )
        else:
            plan = source
            spec = Options.model_validate(self.defaults)
        plan = prepare(plan, None, spec.horizon, False)
        if self.client_clock and plan["runes"]:
            raise ValueError("Client clock supports standard stages only")
        if not self.policy and spec.decide_at:
            raise ValueError("Missing policy for decision points")
        if any(t > spec.horizon for t in plan["checkpoints"]):
            raise ValueError("Checkpoint outside horizon")
        plan["checkpoints"] = sorted(set(plan["checkpoints"]) | set(spec.observe))
        advisories = []
        if is_crisis(plan["stage"]):
            self.crisis = self.crisis or CrisisCatalog.from_installation(self.installation)
            self.crisis.bind(plan)
        elif not plan["runes"]:
            if self.catalog is None:
                self.catalog = load_catalog(self.installation.table.with_name("stage_table.json"))
                self.indexes = [
                    level_index(self.installation.state(i + 1)) for i in range(self.workers)
                ]
            advisories = validate_indexed([(index, plan)], self.catalog, self.indexes)
        return dict(
            plan=plan,
            horizon=spec.horizon,
            decide_at=sorted(set(spec.decide_at)),
            stop_when=[g.model_dump(exclude_none=True) for g in spec.stop_when],
            advisories=advisories,
        )


def frame_gate(task, state):
    """Evaluate before submitting anything at the boundary, in declaration order."""
    for gate in task["stop_when"]:
        if gate["on"] != "frame" or gate["at"] != state["frame"]:
            continue
        test = gate["test"]
        value = gate.get("value")
        if "target" in gate:
            units = [u for u in state["characters"] if u["id"] == gate["target"]]
            if test == "absent":
                hit, reading = not units, len(units)
            elif test == "not_ready":
                reading = any(u["skill_ready"] for u in units)
                hit = not reading
            else:
                reading = min((u["hp"] for u in units), default=None)
                hit = reading is not None and reading < value
        else:
            reading = state[
                {
                    "life_below": "life_point",
                    "cost_below": "cost",
                    "remaining_above": "remaining_enemies",
                }[test]
            ]
            hit = reading > value if test == "remaining_above" else reading < value
        if hit:
            return dict(kind="gate", rule=gate, observed=reading)
    return None


def decide(ticket, state, policy):
    task = ticket["task"]
    at = state["frame"]
    if hit := frame_gate(task, state):
        return {"stop": hit}
    if at not in task["decide_at"]:
        return {}
    try:
        command = policy(ticket["id"], deepcopy(state))
        if command is None:
            return {}
        if not isinstance(command, dict):
            raise ValueError("A decision must be an action, {'stop': reason} or None")
        if set(command) == {"stop"}:
            if not isinstance(command["stop"], str) or not command["stop"].strip():
                raise ValueError("Missing policy stop reason")
            return {"stop": dict(kind="policy", reason=command["stop"][:512])}
        raw = dict(command)
        uid = raw.pop("instance_uid", None)
        action = Action.model_validate({"at": at, **raw})
        check_deployment(task.get("plan", {}).get("crisis"), action.kind, action.target)
        if action.at != at:
            raise ValueError("Only current-frame actions are allowed")
        result = action.model_dump(exclude_none=True)
        if uid is not None:
            if action.kind != "retreat" or type(uid) is not int or not 0 < uid < 2**32:
                raise ValueError("instance_uid requires a retreat and a positive uint32")
            result["instance_uid"] = uid
        return {"action": result}
    except Exception as error:
        return {"stop": dict(kind="policy_error", reason=f"{type(error).__name__}: {error}"[:512])}
