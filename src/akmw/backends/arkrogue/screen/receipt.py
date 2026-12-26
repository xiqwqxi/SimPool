"""Reconcile the journal, native outcome and full frame stream before committing a trial."""

import json
import os
import re
import shutil
from uuid import uuid4

from akmw.infra.paths import within

from ..crisis import receipt as crisis_receipt
from ..deployments import by_frame, check_groups, check_steps, held_actions
from ..runtime import sha256
from ..trace import require, scan, standard_observation
from .spec import frame_gate
from .worker import PROTOCOL, verify_identity


def folder(path, ticket):
    token = ticket["token"]
    if not re.fullmatch("[a-f0-9]{32}", token):
        raise ValueError("Invalid screen attempt")
    return within(path, "attempts/" + token)


def _state(s, record, worker, plan):
    require(
        (s["pid"], s["session"], s["stage_id"], s["observed_seed"], s["step_batch"])
        == (worker["pid"], record["session"], plan["stage"], plan["seed"], worker["batch"])
        and not s["diagnostics_enabled"]
        and (not s["is_playing"] or s["paused"] and not s["stepping"] and not s["pending_ops"]),
        "Unrelated or unstable screening sample",
    )


def _journal(rows, task, record, worker, *, summary=False):
    require(
        rows[0]["kind"] == "opening" and rows[-1]["kind"] == "finish", "Missing screen boundaries"
    )
    plan = task["plan"]
    held = held_actions(rows[0], worker)
    end = rows[-1]
    stop = end["stop"]
    final = end["frame"]
    state = rows[0]["state"]
    _state(state, record, worker, plan)
    if worker.get("fast_opening"):
        require(state["frame"] == 0, "Missed frame zero")
    require(state["is_playing"] and end["outcome"] == record["outcome"], "Invalid screen identity")
    events = rows[1:-1]
    scripted = by_frame(plan["actions"])
    rules = {g["at"] for g in task["stop_when"] if g["on"] == "frame"}
    policy = set(task["decide_at"])
    horizon = task["horizon"]
    ticks = {
        *scripted,
        *policy,
        *rules,
        *plan["checkpoints"],
        horizon,
        *range(18000, horizon, 18000),
    }
    ticks.update(t + 1 for t in scripted)
    probes = {t + 1 for t in policy} - ticks
    ticks.update(probes)
    selective = summary and worker.get("selective_witness") is True
    ticks = sorted(t for t in ticks if t <= horizon)
    if stop and stop["kind"] == "missed_opening":
        require(
            not events
            and state["frame"] == final
            and state["frame"] > ticks[0]
            and stop["requested"] == ticks[0],
            "Unexpected missed boundary",
        )
        return state, [], []
    require(state["frame"] <= ticks[0], "Missed screening opening")
    samples = []
    actions = []
    grouped = []
    pending = None
    rejection = None
    pos = 0

    def take(kind):
        nonlocal pos
        require(pos < len(events) and events[pos]["kind"] == kind, f"Missing screen {kind}")
        row = events[pos]
        pos += 1
        return row

    for tick in ticks:
        if selective and tick in probes and pending is None:
            continue
        sample = take("sample")
        state = sample["state"]
        _state(state, record, worker, plan)
        require(
            sample["target"] == tick and state["frame"] == min(tick, final), "Screen tick mismatch"
        )
        if pending is not None:
            executed = pending["action"]
            effect = take("effect")
            require(
                (effect["at"], effect["frame"]) == (executed["at"], executed["at"] + 1)
                and state["frame"] == effect["frame"],
                "Missing adjacent-frame witness",
            )
            pending["effect"] = effect["effect"]
            pending = None
        if state["frame"] == tick and (tick in plan["checkpoints"] or tick in policy):
            samples.append(state)
        if not state["is_playing"]:
            require(stop is None, "Native settlement was overwritten")
            break
        if reason := state.get("screen_hit"):
            require(stop and stop["kind"] == reason, "Native screen guard mismatch")
            break
        require(state["frame"] == tick, "Unexplained short step")
        group = scripted.get(tick, ())
        if tick in policy or tick in rules:
            row = take("decision")
            require(row["at"] == tick, "Unexpected decision clock")
            decision = row["decision"]
            gate = frame_gate(task, state)
            if gate or tick not in policy:
                require(decision == ({"stop": gate} if gate else {}), "Frame guard mismatch")
            if "stop" in decision:
                require(stop == {"at": tick, **decision["stop"]}, "Wrong decision receipt")
                break
            if "action" in decision:
                action = decision["action"]
                require(action["at"] == tick and tick in policy, "Unexpected policy action")
                group = (*group, action)
                probes.discard(tick + 1)
        if tick == horizon:
            require(stop == {"kind": "horizon", "at": tick}, "Missing horizon stop")
            break
        immediate = held or len(group) > 1
        if immediate:
            grouped.extend(group)
        rejecting = stop and stop["kind"] == "rejected" and stop["at"] == tick
        for action in group:
            if rejecting and pos < len(events) and events[pos]["kind"] == "rejected":
                reject = take("rejected")
                require(
                    reject["action"] == action == stop["action"]
                    and reject["error"]["code"] == stop["code"],
                    "Wrong rejection receipt",
                )
                rejection = action
                break
            row = take("submit")
            receipt = row["receipt"]
            require(
                row["action"] == action
                and receipt["pid"] == record["pid"]
                and (immediate or (receipt["queued"] is True and not receipt.get("immediate")))
                and receipt["char_id"] == action["target"],
                "Unexpected screen action",
            )
            step = dict(action=action, receipt=receipt, effect=None)
            actions.append(step)
            if not immediate:
                pending = step
            else:
                event = take("effect")
                step["effect"] = event["effect"]
                state = event["state"]
                _state(state, record, worker, plan)
        if rejecting:
            require(rejection is not None, "Missing rejection receipt")
            break
    require(
        pos == len(events) and not pending and state["frame"] == final,
        "Incomplete screen journal",
    )
    if grouped:
        check_groups(
            grouped,
            rows,
            record["pid"],
            final,
            rejection=rejection,
            won=record["outcome"] == "win",
        )
    return state, actions, samples


def _status(stop, record, task, trace):
    """Native settlement wins at ties. Otherwise require the first exact event."""
    last = trace["last"]
    for gate in task["stop_when"]:
        if gate["on"] == "frame":
            continue
        if gate["on"] == "enemy_exit":
            matches = trace["exits"]
        else:
            matches = [u for u in trace["departed"] if u["target"] == gate["target"]]
        if matches:
            require(matches[0]["frame"] == last, "Screening stepped past a native event")
            if stop is not None:
                require(
                    stop["kind"] == gate["on"]
                    or (gate["on"] == "unit_left" and stop["kind"] == "enemy_exit"),
                    "Wrong stop precedence",
                )
    if stop is None:
        require(record["outcome"] in ("win", "lose"), "No natural terminal")
        return {"win": "won", "lose": "lost"}[record["outcome"]]
    kind = stop["kind"]
    require(record["outcome"] == "user_ended", "Artificial stop recorded as a settlement")
    if kind == "missed_opening":
        return "missed_opening"
    require(stop["at"] == last, "Wrong screen stop boundary")
    if kind == "enemy_exit":
        require(
            {"on": kind} in task["stop_when"]
            and trace["exits"]
            and trace["exits"][0]["frame"] == last,
            "Missing native exit",
        )
    elif kind == "unit_left":
        require(
            {"on": kind, "target": stop["target"]} in task["stop_when"]
            and any(
                e["target"] == stop["target"] and e["frame"] == last for e in trace["departed"]
            ),
            "Missing native departure",
        )
    if kind in ("gate", "enemy_exit", "unit_left", "policy"):
        return "stopped"
    require(kind in ("policy_error", "horizon", "rejected"), "Unknown screening stop")
    return kind


def _check(path, expected):
    require(
        not path.is_symlink() and path.is_file() and sha256(path) == expected,
        "Screen evidence changed",
    )


def _retain(source, target, expected):
    # Recovery must not mistake an interrupted copy for a completed archive.
    if not target.exists():
        part = target.with_name(f".{target.name}.{uuid4().hex}.part")
        with source.open("rb") as src, part.open("xb") as dst:
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        _check(part, expected)
        part.rename(target)
    _check(target, expected)


def verify(install, path, info, ticket, identity=None, *, archived=False):
    """Accepted receipts are screening observations only, including natural wins."""
    work = folder(path, ticket)
    data = json.loads(within(work, "done.json").read_bytes())
    worker = data["worker"]
    task = ticket["task"]
    verify_identity(worker, info)
    require(
        data["schema"] == PROTOCOL
        and data["token"] == ticket["token"]
        and data["digest"] == ticket["digest"]
        and (identity is None or identity == worker),
        "Wrong screen completion",
    )
    execution = within(path, f"workers/{ticket['worker']}/execution.json")
    require(json.loads(execution.read_bytes()) == worker, "Worker receipt changed")
    if "invalid" in data:
        return dict(status="invalid", error=data["invalid"], worker=worker), []
    name = data["record"]
    require(
        re.fullmatch(r"player-[0-9]+-[0-9]+-[0-9]+\.json", name) is not None,
        "Invalid session filename",
    )
    if archived:
        record_path = within(work, "record.json")
        frames = within(work, "frames.jsonl")
    else:
        records = within(install.state(ticket["slot"]), "records")
        record_path = within(records, name)
        frames = record_path.with_suffix(".events.jsonl")
    events = within(work, "events.jsonl")
    files = {"record.json": record_path, "frames.jsonl": frames, "events.jsonl": events}
    for key, source in files.items():
        _check(source, data["sha256"][key])
    record = json.loads(record_path.read_bytes())
    frozen = record["input"]
    plan = task["plan"]
    require(
        re.fullmatch(rf"player-{worker['pid']}-[0-9]+-{record['session']}\.json", name)
        and record["pid"] == worker["pid"]
        and frozen["stage"]["id"] == plan["stage"]
        and frozen["roguelike"]["seed"] == plan["seed"]
        and frozen["material_version"] == worker["material"]
        and frozen["source_manifest_sha256"] == info["runtime"]["materials"]["manifest_sha256"]
        and (
            plan.get("crisis") is not None
            or [r["id"] for r in frozen.get("rune_packages", [])] == plan["runes"]
        )
        and [u["id"] for u in frozen["operators"]] == [u["id"] for u in plan["operators"]],
        "Screening frozen input mismatch",
    )
    rows = [json.loads(line) for line in events.read_bytes().splitlines()]
    require(rows[-1]["record"] == name, "Wrong native record")
    if task["decide_at"] or "appended" in data:
        shared = set(task["decide_at"]).intersection(a["at"] for a in plan["actions"])
        appended = [
            row["decision"]["action"]
            for row in rows
            if row["kind"] == "decision" and row["at"] in shared and "action" in row["decision"]
        ]
        require(data.get("appended", []) == appended, "Changed mixed-frame decisions")
    terminal, actions, samples = _journal(
        rows, task, record, worker, summary=info["record"] == "summary"
    )
    standard = standard_observation(plan, record, rows[0]["state"], worker)
    trace = scan(frames, record, terminal=terminal, screen=True)
    stop = rows[-1]["stop"]
    status = _status(stop, record, task, trace)
    output = dict(
        status=status,
        stage=plan["stage"],
        seed=plan["seed"],
        worker=worker,
        session=record["session"],
        snapshot_sha256=record["snapshot_sha256"],
        outcome=record["outcome"],
        frame=trace["last"],
        life=terminal["life_point"],
        remaining=terminal["remaining_enemies"],
        opening_frame=rows[0]["state"]["frame"],
        trace=trace,
        stop=stop,
        submitted=len(actions),
        witnessed=sum(bool(a["effect"]) for a in actions),
        actions=actions,
        samples=samples,
        standard=standard,
        advisories=task["advisories"],
        seconds=data["seconds"],
        drive_seconds=rows[-1]["drive_seconds"],
        sha256=data["sha256"],
    )
    if plan.get("crisis") is not None:
        output["crisis"] = crisis_receipt(plan["crisis"])
    if "seed_variant" in rows[0]:
        output["seed_variant"] = rows[0]["seed_variant"]
    cleanup = []
    if info["record"] == "full":
        output["directory"] = "attempts/" + ticket["token"]
        if not archived:
            for key in ("record.json", "frames.jsonl"):
                target = within(work, key)
                _retain(files[key], target, data["sha256"][key])
                cleanup.append((files[key], data["sha256"][key], target))
    elif not archived:
        # Only this worker's fresh trial. Never prune the installation or any other job.
        cleanup = [(file, data["sha256"][key], None) for key, file in files.items()]
    return output, cleanup


def verify_summary(path, info, ticket, entry, executions):
    """Audit the small durable receipt without claiming to re-scan discarded frames."""
    work = folder(path, ticket)
    done = json.loads(within(work, "done.json").read_bytes())
    key = ticket["worker"]
    if key not in executions:
        worker = within(path, f"workers/{key}/execution.json")
        executions[key] = json.loads(worker.read_bytes())
        verify_identity(executions[key], info)
    require(
        done["schema"] == PROTOCOL
        and done["token"] == ticket["token"]
        and done["digest"] == ticket["digest"]
        and done["worker"] == executions[key] == entry["worker"],
        "Inconsistent screen summary",
    )
    if "invalid" in done:
        require(
            entry["status"] == "invalid" and entry["error"] == done["invalid"],
            "Incorrect rejection before launch",
        )
        return
    plan = ticket["task"]["plan"]
    trace = entry["trace"]
    standard = entry.get("standard") or {}
    client_clock = info.get("client_clock", False)
    aligned_clock = info.get("aligned_clock", False) and plan["runes"] == []
    require(
        standard.get("client_clock", False) is client_clock
        and standard.get("aligned_clock", False) is aligned_clock
        and (not aligned_clock or standard.get("deterministic") is True)
        and (not client_clock or (plan["runes"] == [] and standard.get("deterministic") is False)),
        "Changed battle clock summary",
    )
    held = held_actions(done["worker"])
    if entry["status"] != "missed_opening":
        groups = by_frame(plan["actions"])
        policy = set(ticket["task"]["decide_at"])
        # A mixed-frame decision survives summary cleanup even if a preceding
        # scripted operation was rejected before the callback's action ran.
        for action in done.get("appended", []):
            tick = action["at"]
            require(tick in groups and tick in policy, "Unexpected mixed-frame decision")
            groups[tick].append(action)
            policy.remove(tick)
        if held and entry["status"] == "rejected" and entry["frame"] not in groups:
            require(entry["frame"] in policy, "Unexpected policy rejection")
            groups[entry["frame"]] = [entry["stop"]["action"]]
        retained = {}
        if held or policy or any(len(g) > 1 for g in groups.values()):
            for step in entry["actions"]:
                tick = step["action"]["at"]
                if held and tick not in groups:
                    require(tick in policy, "Unexpected policy operation")
                    groups[tick] = [step["action"]]
                retained.setdefault(tick, []).append(step)
        for tick, group in groups.items():
            if not held and len(group) == 1 and tick not in policy:
                continue
            steps = retained.get(tick, ())
            rejected = tick == entry["frame"] and entry["status"] == "rejected"
            if tick >= entry["frame"] and not rejected:
                require(not steps, "Operation beyond terminal frame")
                continue
            require(group[0]["at"] == tick, "Wrong action frame")
            if not held and len(group) == 1:
                require(
                    (not steps and entry["stop"]["action"] == group[0])
                    if rejected
                    else (
                        len(steps) == 1
                        and steps[0]["action"] == group[0]
                        and steps[0]["receipt"]["queued"] is True
                    ),
                    "Missing or changed mixed-frame decision",
                )
                continue
            check_steps(
                group,
                steps,
                entry["worker"]["pid"],
                rejected=entry["stop"]["action"] if rejected else None,
                won=entry["outcome"] == "win",
            )
    require(
        entry.get("crisis") == (crisis_receipt(plan["crisis"]) if plan.get("crisis") else None),
        "Changed crisis selection",
    )
    require(
        entry["sha256"] == done["sha256"]
        and re.fullmatch(
            rf"player-{entry['worker']['pid']}-[0-9]+-{entry['session']}\.json", done["record"]
        )
        and entry["seconds"] == done["seconds"]
        and (plan["stage"], plan["seed"]) == (entry["stage"], entry["seed"])
        and entry["frame"] == trace["last"]
        and trace["counts"]["frame"] == trace["last"] - trace["first"] + 1
        and entry["submitted"] == len(entry["actions"])
        and entry["witnessed"] == sum(bool(a["effect"]) for a in entry["actions"])
        and _status(entry["stop"], entry, ticket["task"], trace) == entry["status"],
        "Changed screen summary",
    )


def discard_verified_scratch(files):
    # A full receipt owns its archived pair. Recheck both copies after the
    # ledger commit before removing either original from the live slot.
    try:
        for file, expected, retained in files:
            if retained is not None and (
                retained.is_symlink()
                or not retained.is_file()
                or retained.samefile(file)
                or sha256(retained) != expected
            ):
                return
    except OSError:
        return
    for file, expected, _ in files:
        try:
            if file.stat().st_nlink == 1 and not file.is_symlink() and sha256(file) == expected:
                file.unlink()
        except OSError:
            pass  # The receipt was already committed. Leave locked scratch alone.
