"""Same-session rewind experiment. Its branched traces are never published as episodes."""

import hashlib
import json
from bisect import bisect_right
from pathlib import Path
from shutil import copyfile

from pydantic_core import from_json

from akmw.contracts.errors import AKMWError
from akmw.infra.paths import within

from .comparison import digest_rows, frame_digests
from .deployments import by_frame, check_chain, check_requests, held_actions
from .plans import check_stages, prepare
from .quiet import quiet_mode
from .runtime import RUNTIME_KEYS, runtime_identity, sha256, write
from .trace import inspect_case, require, standard_observation

# A spawn followed by a removal can leave the same end roster but mutate object pools.
_ROSTER_EVENTS = frozenset(("appeared", "left", "enemy_born", "enemy_recycled", "enemy_exit"))


def _roster_change(row):
    return {k: row[k] for k in ("frame", "kind", "side", "uid") if k in row}


def _first_change(rows, at):
    events = (r for r in rows if r["kind"] in _ROSTER_EVENTS and r["frame"] > at)
    first = min(events, key=lambda r: r["frame"], default=None)
    return _roster_change(first) if first else None


def _bounds(summary, at, change):
    last = summary["frame"]
    end = min(last, at + 18000)
    if change is not None and change["frame"] <= end:
        end = change["frame"] - 1
        barrier = _roster_change(change)
    elif end < last:
        barrier = dict(kind="window_limit", frame=end + 1)
    elif summary["outcome"] in ("win", "lose"):
        barrier = dict(kind="terminal", frame=last)
        end -= 1
    else:
        barrier = dict(kind="recording_end", frame=last)
    return dict(
        at=at,
        through=end if end > at else None,
        frames=max(0, end - at),
        barrier=barrier,
        observed_end=last,
        advisory=True,
        certification_eligible=False,
    )


def _windows(path, summary, frames):
    """Read the verified file once. These are observed intervals, not predictions."""
    frames = list(frames)
    if not frames or any(type(t) is not int or not 0 < t < summary["frame"] for t in frames):
        raise ValueError("Choose positive save frames before the last recorded frame")
    with path.open("rb") as stream:
        changes = [r for r in map(from_json, stream) if r["kind"] in _ROSTER_EVENTS]
    changes.sort(key=lambda r: r["frame"])
    times = [r["frame"] for r in changes]
    changes.append(None)
    return [_bounds(summary, t, changes[bisect_right(times, t)]) for t in frames]


def rewind_windows(case, frames):
    """Estimate multiple intervals of one independent run in request order."""
    path = Path(case)
    return _windows(path / "frames.jsonl", inspect_case(path), frames)


def rewind_window(case, at):
    """Estimate the observed roster-stable interval of an independent run offline."""
    return rewind_windows(case, [at])[0]


def observation_digest(state):
    """Rebuild the Player's checkpoint digest without relying on its reported hash."""

    def digest(value):
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(raw.encode()).hexdigest()

    observed = {
        k: state[k]
        for k in (
            "stage_id",
            "frame",
            "observed_seed",
            "cost",
            "max_cost",
            "cost_timer_progress",
            "life_point",
            "temp_life_point",
            "remaining_character_cnt",
            "remaining_enemies",
            "character_limit",
            "pending_ops",
        )
    }
    for group in ("characters", "enemies", "hand"):
        units = [
            {k: v for k, v in row.items() if k not in ("unique_id", "instance_uid", "card_uid")}
            for row in state[group]
        ]
        observed[group] = sorted(units, key=digest)
    return digest(observed)


def _endpoint(path, record, through):
    matches = []
    with (path / "events.jsonl").open("rb") as stream:
        for line in stream:
            row = json.loads(line)
            if row["kind"] not in ("opening", "sample") or row["state"]["frame"] != through:
                continue
            state = row["state"]
            require(
                (state["pid"], state["session"]) == (record["pid"], record["session"]),
                "Independent endpoint belongs to another session",
            )
            matches.append(observation_digest(state))
    require(len(set(matches)) <= 1, "Ambiguous independent endpoint")
    return matches[0] if matches else None


def skill_times(plans, at, through, times):
    """Move just the skill at the branch point, keeping every other request fixed."""
    if (
        len(plans) != 1
        or not times
        or times[0] != at
        or times != sorted(set(times))
        or times[-1] >= through
    ):
        raise ValueError(
            "Expected one plan and increasing skill frames from --at to before --through"
        )
    plan = prepare(plans[0], None, through, False)
    actions = plan["actions"]
    index = next((i for i, a in enumerate(actions) if a["at"] == at and a["kind"] == "skill"), None)
    if index is None or (index + 1 < len(actions) and actions[index + 1]["at"] < times[-1]):
        raise ValueError("Need a skill at --at that does not move past the next action")
    return [
        dict(plan, actions=[*actions[:index], dict(actions[index], at=t), *actions[index + 1 :]])
        for t in times
    ]


def _inputs(plan, before):
    return {k: plan[k] for k in ("seed", "stage", "operators", "runes", "crisis") if k in plan} | {
        "actions": [a for a in plan["actions"] if a["at"] < before]
    }


def _window_diff(actual, expected, start, end):
    changed = [
        t for t in range(start + 1, end + 1) if t not in actual or actual[t] != expected.get(t)
    ]
    return dict(equal=not changed, changed_frames=len(changed), first_differences=changed[:10])


def split_trace(events, record, at, through, arms):
    """Validate every rewind marker, including the final repeated control."""
    require(
        len(events) > 2 and events[0]["kind"] == "start" and events[-1]["kind"] == "end",
        "Missing experimental trace boundary",
    )
    head = events[0]
    require(
        head["schema"] == "arkrogue-experiment-events-v1"
        and head["scale"] == 1 << 32
        and all(head[k] == record[k] for k in ("pid", "session", "snapshot_sha256"))
        and record["outcome"] == events[-1]["outcome"] == "user_ended"
        and events[-1]["complete"] is False
        and events[-1]["frame"] == through,
        "Unexpected live session identity or terminal",
    )
    prefix = []
    suffixes = []
    block = prefix
    for row in events[1:-1]:
        if row["kind"] in ("lab_save", "lab_restore"):
            require(
                row["frame"] == at
                and (row["kind"] == "lab_save") == (not suffixes)
                and (not suffixes or row.get("from") == through),
                "Invalid rewind marker",
            )
            block = []
            suffixes.append(block)
        else:
            require(row["kind"] not in ("start", "end", "error"), "Interrupted experiment")
            block.append(row)
    require(
        len(suffixes) == arms and events[-1]["frames"] == at + 1 + arms * (through - at),
        "Missing branches or unexpected step count",
    )
    for i, part in enumerate([prefix, *suffixes]):
        expected = range(at + 1) if i == 0 else range(at + 1, through + 1)
        require(
            [r["frame"] for r in part if r["kind"] == "frame"] == list(expected),
            "Non-contiguous branch time",
        )
        require(all(r.get("frame") in expected for r in part), "Event outside branch window")
    return prefix, suffixes


def _check_arm_effects(actions, effects, saved, *, held):
    """Validate queued singles and the ordered snapshots of held-frame groups."""

    def roster(state):
        return {
            (side, u["id"], u["instance_uid"])
            for side in ("characters", "enemies")
            for u in state[side]
        }

    require([r["action"] for r in effects] == actions, "Changed branch actions")
    offset = 0
    for group in by_frame(actions).values():
        steps = effects[offset : offset + len(group)]
        offset += len(group)
        if not held and len(group) == 1:
            require(
                steps[0]["effect"]
                and steps[0]["receipt"]["queued"] is True
                and not steps[0]["receipt"].get("immediate"),
                "Unverified branch operation",
            )
            continue
        before = steps[0].get("before")
        require(
            isinstance(before, dict)
            and all(
                before.get(k) == saved.get(k)
                for k in ("session", "stage_id", "observed_seed", "step_batch")
            ),
            "Unrelated branch observation",
        )
        check_chain(group, steps, saved["pid"], before, won=True)
        # Deployment followed by withdrawal may leave no frame-level roster trace.
        original = roster(saved)
        require(
            roster(before) == original and all(roster(s["state"]) == original for s in steps),
            "Branch changed the saved generation within a held frame",
        )


def review(directory, slot, worker, plans, at, through, references=None, *, controls=None):
    # Recheck the independent archives at comparison time, even after a live run.
    versions = _check_plans(
        plans, at, through, references, controls=controls, held=held_actions(worker)
    )
    runtime = runtime_identity(worker, standard=not plans[0]["runes"])
    journal = directory / "events.jsonl"
    rows = [json.loads(line) for line in journal.read_bytes().splitlines()]
    require(
        rows and rows[0]["kind"] == "opening" and rows[-1]["kind"] == "finish",
        "Missing control journal",
    )
    opened = rows[0]["state"]
    held = held_actions(rows[0], worker)
    pid, session = worker["pid"], opened["session"]
    require(
        opened["pid"] == pid
        and worker["muted"]
        and opened["stage_id"] == plans[0]["stage"]
        and opened["observed_seed"] == plans[0]["seed"],
        "Unexpected Player or plan",
    )
    source = directory / "record.json"
    trace = directory / "branches.jsonl"
    if slot is not None:
        path = Path(rows[-1]["record"]).resolve(strict=True)
        stream = path.with_suffix(".events.jsonl").resolve(strict=True)
        require(
            path.parent == stream.parent == (slot / "records").resolve(), "Invalid record location"
        )
        copyfile(path, source)
        copyfile(stream, trace)
    record = json.loads(source.read_bytes())
    standard = standard_observation(plans[0], record, opened, worker)
    require(
        (record["pid"], record["session"]) == (pid, session)
        and record["outcome"] == rows[-1]["outcome"],
        "Session changed",
    )

    def entries(kind):
        return [r for r in rows if r["kind"] == kind]

    saves = entries("lab_save")
    arms = entries("lab_arm")
    restores = entries("lab_restore")
    results = entries("lab_result")
    prefix = _inputs(plans[0], at)["actions"]
    samples = [opened, *[r["state"] for r in entries("sample")]]
    require(
        samples[-1]["frame"] == at
        and all(
            (s["pid"], s["session"], s["stage_id"], s["observed_seed"])
            == (pid, session, plans[0]["stage"], plans[0]["seed"])
            for s in samples
        ),
        "Sampled a different prefix or session",
    )
    effects = check_requests(prefix, rows, pid, at)
    require(
        len(prefix) == rows[-1]["submitted"] and all(r["effect"] for r in effects),
        "Unverified operation in common prefix",
    )
    for row in saves + restores + entries("lab_release"):
        receipt = row["receipt"]
        require(
            receipt["cmd"] == row["kind"] and receipt["ok"] is True and receipt["pid"] == pid,
            "Invalid live checkpoint receipt",
        )
    require(
        len(saves) == len(entries("lab_release")) == 1
        and saves[0]["at"] == at
        and len(plans) == len(restores)
        and len(results) == len(arms) == len(plans) + 1,
        "Incomplete managed checkpoint trial",
    )
    for i, r in enumerate(restores, 1):
        require(
            r["arm"] == i
            and r["state_sha256"] == saves[0]["state_sha256"] == observation_digest(samples[-1])
            and observation_digest(r["state"]) == r["state_sha256"]
            and (r["state"]["pid"], r["state"]["session"], r["state"]["frame"])
            == (pid, session, at)
            and all(r["state"][k] == samples[-1][k] for k in ("hand", "characters", "enemies")),
            "Restore changed the saved observation",
        )
    events = [json.loads(line) for line in trace.read_bytes().splitlines()]
    initial, suffixes = split_trace(events, record, at, through, len(arms))
    mappings = ({}, {}, {})
    common = digest_rows(initial, at, mappings=mappings)
    reference_digests = {}
    endpoints = {}
    reports = []
    hashes = []
    for i, (arm, results_row, changes) in enumerate(zip(arms, results, suffixes, strict=True)):
        idx = i % len(plans)
        actions = [a for a in plans[idx]["actions"] if at <= a["at"] < through]
        effects = [r for r in entries("lab_effect") if r["arm"] == i]
        _check_arm_effects(actions, effects, samples[-1], held=held)
        state = results_row["state"]
        require(
            arm["arm"] == results_row["arm"] == i
            and actions == arm["actions"]
            and (state["pid"], state["session"], state["frame"]) == (pid, session, through),
            "Unverified branch operation or endpoint",
        )
        hashes.append(digest_rows(changes, through, mappings=tuple(m.copy() for m in mappings)))
        item = dict(
            plan=idx,
            control_repeat=i == len(plans),
            roster_change=_first_change(changes, at),
            seconds=round(results_row["seconds_in_arm"], 4),
            state_sha256=results_row["state_sha256"],
            state_digest_valid=results_row["state_sha256"] == observation_digest(state),
            cost=state["cost"],
            life=state["life_point"],
            actions=actions,
            effects=[r["effect"] for r in effects],
            hp_writes=sum(r["kind"] == "hp_set" for r in changes),
        )
        item["enemy_hp"] = [
            {k: u[k] for k in ("id", "instance_uid", "hp")} for u in state["enemies"]
        ]
        if references:
            ref = references[idx]
            if ref not in reference_digests:
                other = json.loads((ref / "record.json").read_bytes())
                require(
                    other["snapshot_sha256"] == record["snapshot_sha256"]
                    and (other["pid"], other["session"]) != (pid, session),
                    "Reference must be an independent run of the same frozen input",
                )
                reference_digests[ref] = frame_digests(ref / "frames.jsonl", through)
                endpoints[ref] = _endpoint(ref, other, through)
            item["reference_endpoint_sha256"] = endpoints[ref]
            item["reference_endpoint_match"] = (
                endpoints[ref] == observation_digest(state) if endpoints[ref] is not None else None
            )
            comparison = reference_digests[ref]
            version = versions[ref]
            item["reference_runtime"] = version
            item["runtime_missing"] = [
                k for k in runtime if runtime[k] is None or version[k] is None
            ]
            item["runtime_mismatches"] = [
                k for k in runtime if k not in item["runtime_missing"] and runtime[k] != version[k]
            ]
            if version.get("aligned_clock") and not runtime.get("aligned_clock"):
                item["runtime_mismatches"].append("aligned_clock")
            item["reference_prefix"] = _window_diff(common, comparison, -1, at)
            item["reference_suffix"] = _window_diff(hashes[-1], comparison, at, through)
        reports.append(item)
    repeated = _window_diff(hashes[0], hashes[-1], at, through)
    repeated["state_equal"] = results[0]["state_sha256"] == results[-1]["state_sha256"] and all(
        results[0]["state"][k] == results[-1]["state"][k] for k in ("hand", "characters", "enemies")
    )
    repeated["state_digests_valid"] = all(r["state_digest_valid"] for r in reports)
    repeated["roster_stable"] = all(r["roster_change"] is None for r in reports)
    events_match = runtime_match = endpoints_match = independent_match = None
    if references:
        events_match = all(
            r["reference_prefix"]["equal"] and r["reference_suffix"]["equal"] for r in reports
        )
        runtime_match = all(
            not r["runtime_missing"] and not r["runtime_mismatches"] for r in reports
        )
        endpoints_match = all(r["reference_endpoint_match"] is True for r in reports)
        independent_match = events_match and runtime_match and endpoints_match
    stable = all(
        repeated[k] for k in ("equal", "state_equal", "state_digests_valid", "roster_stable")
    )
    return dict(
        schema="akmw-live-rewind/1",
        **({"action_timing": "held"} if held else {}),
        **({"standard": standard} if standard else {}),
        experimental=True,
        certification_eligible=False,
        pid=pid,
        session=session,
        muted=True,
        stage=plans[0]["stage"],
        seed=plans[0]["seed"],
        at=at,
        through=through,
        **runtime,
        prefix_passes=1,
        prefix_seconds=round(
            saves[0]["seconds"] - rows[0]["seconds"] - saves[0]["receipt"]["roundtrip_ms"] / 1000, 3
        ),
        branch_loop_seconds=round(results[-1]["seconds"] - saves[0]["seconds"], 3),
        save=saves[0]["receipt"],
        restores=[r["receipt"] for r in restores],
        branches=reports,
        control=repeated,
        control_passed=stable,
        reference_events_match=events_match,
        reference_runtime_match=runtime_match,
        reference_endpoints_match=endpoints_match,
        independent_match=independent_match,
        verification_passed=stable and independent_match is True,
        observed_frames=at + 1 + len(reports) * (through - at),
        sha256={p.name: sha256(p) for p in (source, trace, journal)},
    )


def _check_plans(plans, at, through, references, *, preflight=False, controls=None, held=None):
    if references is not None and len(references) != len(plans):
        raise ValueError("Expected one independent case per candidate")
    versions = {}
    # Repeated controls can share one independently verified archive. Scope
    # the cache to this call so a post-run review always reopens the evidence.
    inputs = {}
    for i, plan in enumerate(plans):
        if _inputs(plan, at) != _inputs(plans[0], at):
            raise AKMWError("SNAPSHOT_INCOMPATIBLE", "All plans must have the same prefix")
        if references:
            ref = references[i]
            if ref not in inputs:
                if controls is None:
                    summary = inspect_case(ref)
                    reference = json.loads((ref / "plan.json").read_bytes())
                else:
                    summary, reference = controls[ref]
                if summary["frame"] < through:
                    raise AKMWError("SNAPSHOT_INCOMPATIBLE", "Reference ends before the window")
                if preflight:
                    limit = _windows(ref / "frames.jsonl", summary, [at])[0]
                    if through > at + limit["frames"]:
                        barrier = limit["barrier"]
                        raise AKMWError(
                            "SNAPSHOT_INCOMPATIBLE",
                            f"Reference hits {barrier['kind']} at frame {barrier['frame']}. "
                            f"Observed window after {at} spans {limit['frames']} frames.",
                        )
                inputs[ref] = _inputs(reference, through)
                if (
                    inputs[ref]["actions"]
                    and held is not None
                    and held_actions(summary.get("worker", summary)) != held
                ):
                    raise AKMWError("SNAPSHOT_INCOMPATIBLE", "Reference action timing differs")
                versions[ref] = runtime_identity(summary.get("runtime"), standard=not plan["runes"])
            if _inputs(plan, through) != inputs[ref]:
                raise AKMWError("SNAPSHOT_INCOMPATIBLE", "Invalid reference plan")
    return versions


def _screen_controls(job, ids):
    """Bind selected archives to their verified tickets, never to a caller-supplied path."""
    from .screen.receipt import folder

    if job.info.get("client_clock"):
        raise ValueError("Client clock results cannot be used as fork controls")
    if job.info["record"] != "full":
        raise ValueError("Fork verification requires a full screening job")
    if isinstance(ids, (int, str)):
        ids = [ids]
    names = [str(name) for name in ids]
    selected = set(names)
    if not selected:
        raise ValueError("Choose at least one independent case")
    paths, controls = {}, {}
    for ticket, actual in job._verified_cases(selected):
        if actual["status"] not in ("won", "lost", "horizon", "stopped"):
            raise ValueError("Choose independent battles with a verified stop or settlement")
        if actual["submitted"] != actual["witnessed"]:
            raise ValueError("An independent battle has unwitnessed actions")
        path = folder(job.path, ticket)
        paths[ticket["id"]] = path
        # Include dynamic decisions and omit unissued requests after a stop.
        plan = dict(ticket["task"]["plan"], actions=[a["action"] for a in actual["actions"]])
        controls[path] = (dict(actual, runtime=actual["worker"]), plan)
    if paths.keys() != selected:
        raise ValueError("Missing independent case or no committed battle for this ID")
    return [paths[name] for name in names], controls, names


def verify_fork(path, references, *, screen_job=None):
    """Compare to independent case directories or IDs in a full screening job, offline."""
    path = Path(path)
    request = json.loads((path / "request.json").read_bytes())
    archived = json.loads((path / "report.json").read_bytes())
    slot = request["slot"]
    at, through = request["at"], request["through"]
    require(
        type(slot) is int and slot > 0 and (at, through) == (archived["at"], archived["through"]),
        "Unexpected trial request",
    )
    directory = path / f"slot-{slot}"
    meta = json.loads((directory / "execution.json").read_bytes())
    held_actions(meta, archived)
    startup = (directory / "startup.log").read_text(encoding="utf8", errors="replace")
    require(
        meta["plans"]
        and meta["plans"] == [f"plan-{i:03}" for i in range(len(meta["plans"]))]
        and meta["pid"] == archived["pid"]
        and meta.get("aligned_clock", False) is False
        and "experiment_aligned_clock_v1" not in startup.splitlines()
        and quiet_mode(startup, meta["pid"], legacy=True) is not None,
        "Trial identity mismatch",
    )
    # Legacy archives may omit version metadata. Do not infer it from the
    # other file, the currently installed Player, or the reference.
    for key in RUNTIME_KEYS:
        if meta.get(key) is None or archived.get(key) is None:
            meta[key] = None
        else:
            require(meta[key] == archived[key], "Trial identity mismatch")
    case = directory / "00-plan-000"
    for name in ("record.json", "events.jsonl", "branches.jsonl"):
        require(sha256(case / name) == archived["sha256"][name], "Trial file changed")
    plans = [
        prepare(json.loads((path / f"{stem}.json").read_bytes()), None, through, False)
        for stem in meta["plans"]
    ]
    if not plans[0]["runes"]:
        # Older trials recorded StageDB inside the standard opening receipt only.
        table = archived.get("standard", {}).get("table_sha256")
        require(
            table == meta.get("stage_table_sha256") == archived.get("stage_table_sha256", table),
            "Standard trial table identity mismatch",
        )
    controls = None
    if screen_job is not None:
        references, controls, names = _screen_controls(screen_job, references)
    report = review(
        case, None, dict(meta, muted=True), plans, at, through, references, controls=controls
    )
    if screen_job is not None:
        report["screen_references"] = dict(
            job=screen_job.info["job"],
            requests_sha256=screen_job.info["requests_sha256"],
            ids=names,
            attempts=[ref.name for ref in references],
            sha256=[controls[ref][0]["sha256"] for ref in references],
        )
    return report


def fork(evaluator, candidates, *, at, through, out, slot=1, batch=64, references=None):
    if (
        not candidates
        or any(type(n) is not int for n in (at, through, batch, slot))
        or not 0 < at < through <= at + 18000
        or not 1 <= batch <= 64
        or slot < 1
        or references is not None
        and len(references) != len(candidates)
    ):
        raise ValueError("Invalid rewind window, workers or references")
    plans = [prepare(p, None, through, False) for p in candidates]
    installation = evaluator.installation
    advisories = check_stages(plans, installation, [slot])
    _check_plans(plans, at, through, references, preflight=True, held=True)
    installation.check(slot)
    root = evaluator.root
    dest = within(root, (root / out).relative_to(root).as_posix())
    dest.mkdir(parents=True, exist_ok=False)
    inputs = []
    for i, plan in enumerate(plans):
        path = dest / f"plan-{i:03}.json"
        write(path, plan)
        inputs.append(path)
    write(
        dest / "request.json",
        dict(
            at=at,
            through=through,
            slot=slot,
            batch=batch,
            references=[str(p) for p in references or []],
        ),
    )
    directory = dest / f"slot-{slot}"
    worker = installation.launch(slot, inputs, directory, at, batch, rewind_through=through)
    report = review(
        directory / "00-plan-000", installation.state(slot), worker, plans, at, through, references
    )
    report["wall_seconds"] = round(worker["finished"] - worker["started"], 3)
    report["advisories"] = advisories
    write(dest / "report.json", report)
    if not report["control_passed"] or (references and not report["verification_passed"]):
        raise AKMWError("SNAPSHOT_INCOMPATIBLE", f"Fork check failed, see {dest / 'report.json'}")
    return report
