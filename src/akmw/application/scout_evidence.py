"""Verify Player evidence for scouting and independent confirmations."""

import json
from pathlib import Path

from akmw.backends.arkrogue import inspect_case
from akmw.backends.arkrogue.deployments import by_frame, check_groups
from akmw.backends.arkrogue.plans import Plan
from akmw.backends.arkrogue.runtime import runtime_identity
from akmw.contracts.version import stable_digest

_EFFECTS = {
    "deploy": {"landed"},
    "skill": {"skill_state", "fire_stopped", "sp_reset"},
    "retreat": {"removed", "base_disabled"},
}


def _verify_placement(action, receipt, before, after, required):
    fields = ("row", "col", "direction")
    # Older timing archives may contain only effect markers. Team experiments
    # can change a tile or facing, so require both independent position records.
    if not required and not (
        any(k in receipt for k in fields) or "characters" in before or "characters" in after
    ):
        return
    expected = (action.row, action.col, ("up", "right", "down", "left")[action.dir])
    if tuple(receipt.get(k) for k in fields) != expected:
        raise ValueError("deployment receipt contradicts or omits placement")
    if not all(isinstance(state.get("characters"), list) for state in (before, after)):
        raise ValueError("missing adjacent deployment samples")
    previous = {u["instance_uid"] for u in before["characters"]}
    landed = [
        u
        for u in after["characters"]
        if u.get("id") == action.target
        and u.get("instance_uid")
        and u["instance_uid"] not in previous
        and u.get("card_uid") == receipt.get("card_uid")
    ]
    if len(landed) != 1:
        raise ValueError("missing or ambiguous deployment instance")
    tile = landed[0].get("grid_pos") or {}
    if (tile.get("row"), tile.get("col"), landed[0].get("direction")) != expected:
        raise ValueError("observed deployment differs from requested placement")


def _verify_actions(directory, case, plan, index, *, require_placement=False):
    events = [json.loads(line) for line in (directory / "events.jsonl").read_bytes().splitlines()]
    submits = [e for e in events if e["kind"] == "submit"]
    effects = [e for e in events if e["kind"] == "effect"]
    samples = {e["state"]["frame"]: e["state"] for e in events if e["kind"] == "sample"}
    due = [a for a in plan.actions if a.at < case["trace"]["last"]]
    if (
        not events
        or events[0]["kind"] != "opening"
        or events[-1]["kind"] != "finish"
        or events[-1]["submitted"] != len(due)
        or events[0]["actions"] != [a.model_dump(exclude_none=True) for a in plan.actions]
        or events[0]["runes"] != plan.runes
        or (case["stage"], case["seed"]) != (plan.stage, plan.seed)
        or case["unwitnessed"]
        or not len(due) == case["submitted"] == case["witnessed"] == len(submits) == len(effects)
    ):
        raise ValueError("missing action evidence or inconsistent case")
    requested = [a.model_dump(exclude_none=True) for a in due]
    grouped = {tick for tick, group in by_frame(requested).items() if len(group) > 1}
    check_groups(
        requested,
        events,
        case["pid"],
        case["trace"]["last"],
        won=True,
    )
    for action, submit, effect in zip(due, submits, effects, strict=True):
        if action.at in grouped:
            if (
                submit["action"] != action.model_dump(exclude_none=True)
                or effect.get("action") != submit["action"]
            ):
                raise ValueError("Reordered same-frame actions")
            continue
        receipt = submit["receipt"]
        if (
            submit["action"] != action.model_dump(exclude_none=True)
            or receipt["queued"] is not True
            or receipt["ok"] is not True
            or receipt["pid"] != case["pid"]
            or receipt["cmd"] != ("withdraw" if action.kind == "retreat" else action.kind)
            or receipt["char_id"] != action.target
            or (effect["at"], effect["frame"]) != (action.at, action.at + 1)
            or effect["effect"] not in _EFFECTS[action.kind]
            or (effect["effect"] == "fire_stopped" and action.target != "char_4247_oxi")
            or (
                effect["effect"] == "base_disabled"
                and action.target != "token_10066_closur_ourbase"
            )
        ):
            raise ValueError("missing adjacent-frame action effect")
        for tick in (action.at, action.at + 1):
            state = samples.get(tick)
            if state is None or (
                state["pid"],
                state["session"],
                state["stage_id"],
                state["observed_seed"],
            ) != (case["pid"], case["session"], plan.stage, plan.seed):
                raise ValueError("missing or unrelated action boundary")
        if action.kind == "deploy":
            _verify_placement(
                action, receipt, samples[action.at], samples[action.at + 1], require_placement
            )
    return effects[index]["effect"] if index < len(due) else None


def _load(directory):
    data = json.loads((directory / "plan.json").read_bytes())
    if not isinstance(data, dict) or not isinstance(data.get("resume", {}), dict):
        raise ValueError("malformed plan")
    resume = data.pop("resume", {})
    data.pop("save_at", None)
    plan = Plan.model_validate(data)
    record = json.loads((directory / "record.json").read_bytes())
    summary = json.loads((directory / "summary.json").read_bytes())
    standard = not plan.runes
    runtime = summary.get("runtime")
    if standard:
        version = runtime_identity(runtime, standard=True)
        if not all(version.values()) or runtime != version:
            raise ValueError("incomplete standard Player installation")
    else:
        runtime = runtime or resume.get("runtime")
    execution = directory.parent / "execution.json"
    if execution.is_file():
        worker = json.loads(execution.read_bytes())
        current = runtime_identity(worker, standard=standard)
        if (
            not all(current.values())
            or worker["pid"] != record["pid"]
            or (runtime and runtime != current)
        ):
            raise ValueError("inconsistent Player installation")
        runtime = current
    binding = stable_digest(
        [record["snapshot_sha256"], record["input"], runtime], domain="arkrogue-timing-input/1"
    )
    return plan, binding


def checked(path: Path, *, require_placement=False):
    plan, frozen = _load(path)
    summary = inspect_case(path)
    _verify_actions(path, summary, plan, 0, require_placement=require_placement)
    version = runtime_identity(summary.get("runtime"), standard=not plan.runes)
    if not all(version.values()) or summary["trace"]["first"] != 0:
        raise ValueError("expected a complete independent Player prefix and build")
    return dict(
        plan=plan,
        frozen=frozen,
        runtime=version,
        summary=summary,
        evidence=stable_digest(summary["sha256"], domain="arkrogue-case/1"),
    )
