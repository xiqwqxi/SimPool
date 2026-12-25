"""One plan per Player. A rejected command is evidence only about that request."""

import json
import re
from pathlib import Path

from akmw.contracts.errors import AKMWError

from .deployments import check_groups, held_actions, held_ticks
from .plans import prepare
from .runtime import runtime_identity
from .trace import inspect_case, require


def _load(path):
    return json.loads(path.read_bytes())


def read_rejection(path: Path, plan: dict) -> dict:
    """Recheck the original slot journal without interpreting it as a battle archive."""
    try:
        slot = path.parent
        name = path.name.removeprefix("00-")
        index = int(name.removeprefix("plan-"))
        request = _load(slot.parent / "request.json")
        worker = _load(slot / "execution.json")
        plan = prepare(plan, None, request["horizon"], False)
        require(
            0 <= index < request["workers"] <= 64
            and path.name == f"00-plan-{index:03}"
            and slot.name == f"slot-{index + 1}"
            and all(runtime_identity(worker, standard=not plan["runes"]).values())
            and worker["plans"] == [name]
            and _load(slot.parent / f"{name}.json") == plan
            and _load(slot / "worker.json")["return_code"] == 1
            and not (path / "summary.json").exists(),
            "Wrong request or slot for rejection",
        )
        rows = [json.loads(line) for line in (path / "events.jsonl").read_bytes().splitlines()]
        first, last = rows[0], rows[-1]
        require(
            first["kind"] == "opening"
            and first["actions"] == plan["actions"]
            and first["runes"] == plan["runes"]
            and last["kind"] == "rejected",
            "Missing opening or terminal rejection",
        )
        # The replay driver also logs transport errors as 'rejected'. Its
        # skill identity check happens before submit, with a distinct log
        # ending. Reproduce that exact check against the last sample below.
        message = last["error"]
        code = message.split(":", 1)[0]
        log = (slot / "worker.log").read_text(encoding="utf8", errors="replace")
        ending = log.rstrip().splitlines()[-1]
        preflight = (
            message == "Equipped skill or target mismatch" and ending == f"ValueError: {message}"
        )
        require(
            preflight
            or (
                re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code)
                and ending == f"arkrogue.player.dev_control.DevCommandError: {message}"
            ),
            "Unconfirmed Player command rejection",
        )
        frame = first["state"]["frame"]
        session = first["state"]["session"]
        held_actions(first, worker)
        grouped = held_ticks(plan["actions"], first)
        pending = None
        submitted = 0
        for row in rows[:-1]:
            kind = row["kind"]
            if row is first or kind == "sample":
                state = row["state"]
                require(
                    (state["pid"], state["session"], state["stage_id"], state["observed_seed"])
                    == (worker["pid"], session, plan["stage"], plan["seed"])
                    and type(state["frame"]) is int
                    and frame <= state["frame"]
                    and (row is first or row["target"] == state["frame"])
                    and state["pending_ops"] == 0
                    and state["paused"] is True
                    and state["is_playing"] is True
                    and state["state"] == "Running",
                    "Unexpected rejection session or clock",
                )
                frame = state["frame"]
            elif kind == "submit":
                require(
                    pending is None
                    and (frame in grouped or row["receipt"]["queued"] is True)
                    and row["action"] == plan["actions"][submitted]
                    and row["action"]["at"] == frame,
                    "Invalid submitted prefix",
                )
                submitted += 1
                pending = frame
            elif kind == "effect":
                require(
                    pending is not None
                    and pending == row["at"] == (frame if pending in grouped else frame - 1)
                    and frame == row["frame"],
                    "Invalid post-action boundary",
                )
                if pending in grouped:
                    state = row["state"]
                pending = None
            else:
                require(kind == "step", "Interrupted rejection journal")
        require(
            rows[-2]["kind"] in ("sample", "effect")
            and pending is None
            and last["action"] == plan["actions"][submitted]
            and frame == last["action"]["at"] < request["horizon"],
            "Rejected action was not reached",
        )
        check_groups(plan["actions"], rows, worker["pid"], frame, rejection=last["action"])
        if preflight:
            action = last["action"]
            require(
                action["kind"] == "skill"
                and action.get("skill")
                and isinstance(state.get("characters"), list),
                "Missing skill preflight observation",
            )
            skills = [u.get("skill_id") for u in state["characters"] if u["id"] == action["target"]]
            require(skills != [action["skill"]], "Recorded skill matches the requested actor")
            return dict(
                action=action,
                frame=frame,
                error="skill_or_target_mismatch",
                origin="driver",
                observed_skills=skills,
            )
        rejection = dict(action=last["action"], frame=frame, error=code)
        # The last verified sample distinguishes cooldown from a shortage of cost.
        # Do not guess which card was requested when several share an actor ID.
        if last["action"]["kind"] == "deploy":
            cards = [c for c in state.get("hand", []) if c["char_id"] == last["action"]["target"]]
            if len(cards) == 1:
                fields = ("cost", "state", "ready_to_spawn", "respawn_remaining")
                rejection["deployment"] = dict(
                    balance=state.get("cost"),
                    card={k: cards[0][k] for k in fields if k in cards[0]},
                )
        return rejection
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError) as error:
        raise AKMWError("TRACE_GAP", "Incomplete rejection evidence") from error


def run_wave(player, plans, *, out, horizon):
    """Keep completed siblings only when every failed slot has a verified rejection."""
    if not 1 <= len(plans) <= 64:
        raise ValueError("Expected 1 to 64 plans")
    try:
        report = player.evaluate_many(plans, out=out, workers=len(plans), horizon=horizon)
    except AKMWError as lost:
        if lost.code != "BACKEND_LOST":
            raise
        wave = player.root / out
        results, pids, versions = [], set(), {}
        try:
            request = _load(wave / "request.json")
            require(
                (request["workers"], request["horizon"]) == (len(plans), horizon),
                "Unexpected wave",
            )
            for i, plan in enumerate(plans):
                slot = wave / f"slot-{i + 1}"
                path = slot / f"00-plan-{i:03}"
                worker = _load(slot / "execution.json")
                version = runtime_identity(worker, standard=not plan.get("runes"))
                require(
                    all(version.values()) and worker["plans"] == [f"plan-{i:03}"],
                    "Missing Player or plan identity",
                )
                # The StageDB digest must agree across all standard slots in a mixed wave.
                for key, value in version.items():
                    require(versions.setdefault(key, value) == value, "Incompatible slots")
                pids.add(worker["pid"])
                if (path / "summary.json").exists():
                    case = inspect_case(path)
                    require(
                        case["runtime"] == version
                        and case["pid"] == worker["pid"]
                        and case["frame"] <= horizon
                        and _load(slot / "worker.json")["return_code"] == 0
                        and _load(path / "plan.json") == prepare(plan, None, horizon, False),
                        "Mismatched completed sibling",
                    )
                    rejection = None
                else:
                    rejection = read_rejection(path, plan)
                results.append(
                    dict(directory=path.relative_to(player.root).as_posix(), rejected=rejection)
                )
            require(len(pids) == len(plans), "Incompatible slots")
        except (
            AKMWError,
            OSError,
            ValueError,
            TypeError,
            AttributeError,
            KeyError,
            IndexError,
        ) as error:
            raise lost from error
        if not any(row["rejected"] for row in results):
            raise
        return results
    require(len(report["cases"]) == len(plans), "Missing wave result")
    return [dict(directory=case["directory"], rejected=None) for case in report["cases"]]
