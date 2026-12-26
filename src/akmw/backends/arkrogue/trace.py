"""Validate a session-local frame stream. HP deltas are net changes, never hit attribution."""

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from shutil import copyfile

from pydantic_core import from_json

from akmw.contracts.errors import AKMWError

from .crisis import is_crisis, verify_frozen
from .crisis import receipt as crisis_receipt
from .deployments import by_frame, check_requests, held_actions
from .runtime import runtime_identity, sha256, write


def require(ok, reason):
    if not ok:
        raise AKMWError("TRACE_GAP", reason)


SCOUT_EVENTS = frozenset(
    (
        "scout_schedule",
        "scout_wave",
        "scout_action",
        "scout_spawn",
        "scout_unit",
        "scout_status",
        "scout_hand",
        "scout_tiles",
        "scout_exit",
        "lab_scout",
    )
)


def scan(path, record, *, frame=None, unit=None, scout=False, terminal=None, screen=False):
    """Read all rows even for a point query. Never return an unverified partial trace."""
    if unit and frame is None:
        raise ValueError("--unit requires --frame")
    require(("scout" in record) == scout, "Scout records cannot be independent cases")
    counts = Counter()
    reasons = Counter()
    callbacks = []
    unbound = Counter()
    writes = {}
    frame_only = Counter()
    life_changes = []
    exits, departed = [], []
    life = None
    units = {}
    first = last = selected = end = None
    hp_changes = 0
    # Screening only consumes integer counters, raw fixed-point HP and IDs.
    # Point queries still use the original decoder for all public coordinates.
    screening = screen and frame is None
    decode = from_json if screening else json.loads
    with path.open("rb") as stream:
        head = json.loads(stream.readline())
        require(
            head["kind"] == "start"
            and head["schema"] == "arkrogue-experiment-events-v1"
            and head["scale"] == 1 << 32
            and all(record[key] == head[key] for key in ("pid", "session", "snapshot_sha256")),
            "Event archive identity mismatch",
        )
        for line in stream:
            row = decode(line)
            kind = row["kind"]
            require(end is None and kind != "error", "Incomplete or trailing frame stream")
            counts[kind] += 1
            t = row["frame"]
            if kind == "frame":
                require(
                    type(t) is int and (t in (0, 1) if last is None else t == last + 1),
                    "Non-contiguous Player clock",
                )
                require(type(row.get("life")) is int, "Invalid frame life")
                if last is None:
                    first = t
                last = t
                if life is not None and life != row["life"]:
                    life_changes.append(dict(frame=t, before=life, after=row["life"]))
                life = row["life"]
                if t == frame:
                    selected = dict(frame=t, cost=row["cost"], life=row["life"])
            elif kind in ("appeared", "changed", "left"):
                key = (row["side"], row["uid"])
                require(
                    t == last and (kind == "appeared") == (key not in units),
                    "Invalid unit lifecycle or frame",
                )
                if kind == "appeared":
                    units[key] = (
                        row
                        if screening
                        else {k: v for k, v in row.items() if k not in ("frame", "kind")}
                    )
                    writes[key] = row["hp_raw"]
                elif kind == "left":
                    if screen and row["side"] == "character":
                        departed.append(dict(frame=t, target=units[key]["id"], uid=row["uid"]))
                    del units[key]
                    del writes[key]
                else:
                    if "hp_raw" in row:
                        require(row["hp_before_raw"] == units[key]["hp_raw"], "Broken HP chain")
                        hp_changes += 1
                        # Some native transitions bypass the setter (e.g. rebirth).
                        # Reconcile at frame boundaries, never count both as hits.
                        if writes[key] != row["hp_raw"]:
                            frame_only[units[key]["id"]] += 1
                        writes[key] = row["hp_raw"]
                    # Never expose this private accumulation as an observation.
                    if screening:
                        units[key].update(row)
                    else:
                        units[key].update(
                            {
                                k: v
                                for k, v in row.items()
                                if k not in ("frame", "kind", "hp_before_raw")
                            }
                        )
            elif kind == "end":
                end = row
            elif scout and kind in SCOUT_EVENTS:
                require(
                    type(t) is int
                    and t >= 0
                    and (kind in ("scout_spawn", "scout_exit") or t == last),
                    "Invalid scout event clock",
                )
            else:
                require(
                    kind
                    in ("wave_started", "enemy_born", "enemy_exit", "enemy_recycled", "hp_set"),
                    "Unknown event type",
                )
                if screen and kind == "enemy_exit":
                    enemy = units.get(("enemy", row["uid"]), {})
                    exits.append(
                        dict(
                            frame=t,
                            target=enemy.get("id"),
                            uid=row["uid"],
                            hp_raw=row.get("hp_raw"),
                        )
                    )
                if kind == "enemy_recycled":
                    reasons[str(row["finish_reason"])] += 1
                if row.get("uid") == 0:
                    unbound[kind] += 1
                if kind == "hp_set":
                    require(
                        all(
                            type(row[k]) is int
                            for k in ("hp_before_raw", "hp_raw", "requested_hp_raw")
                        )
                        and row["hp_before_raw"] != row["hp_raw"],
                        "Invalid HP write",
                    )
                    key = (row["side"], row["uid"])
                    if key in writes and row["uid"]:
                        writes[key] = row["hp_raw"]
                if frame is not None and t == frame:
                    callbacks.append(row)
            if (
                frame is not None
                and last == frame
                and kind in ("frame", "appeared", "changed", "left")
            ):
                selected["units"] = [
                    u.copy() for u in units.values() if not unit or u["id"] == unit
                ]
    require(
        end
        and end["complete"] is (not scout)
        and last is not None
        and (first, last, counts["frame"], record["outcome"])
        == (end["first_frame"], end["frame"], end["frames"], end["outcome"]),
        "Missing or inconsistent frame trailer",
    )
    if terminal is not None:
        # Use the final raw frame even for earlier point queries and runs with no life changes.
        require(
            type(terminal.get("frame")) is int and terminal["frame"] == last,
            "Observation and event clocks disagree",
        )
        require(
            type(terminal.get("life_point")) is int and terminal["life_point"] == life,
            "Final sample and frame life disagree",
        )
    if frame is not None and selected is None:
        raise AKMWError("DATA_INCOMPLETE", "Frame outside the observed window")
    if selected is not None:
        selected["callbacks"] = callbacks
    return dict(
        first=first,
        last=last,
        counts=dict(counts),
        hp_changes=hp_changes,
        recycle_reasons=dict(reasons),
        unbound_callbacks=dict(unbound),
        frame_only_hp_changes=dict(frame_only),
        life_changes=life_changes,
        scale=head["scale"],
        **({"exits": exits, "departed": departed} if screen else {}),
        **({"observation": selected} if selected else {}),
    )


def standard_observation(plan, record, opening, worker):
    """Bind the StageDB readback to the plan, table and live opening, not just the map."""
    client_clock = worker.get("client_clock", False)
    aligned_clock = worker.get("aligned_clock", False)
    require(
        type(client_clock) is bool
        and type(aligned_clock) is bool
        and not (client_clock and aligned_clock),
        "Invalid worker clock",
    )
    if plan.get("runes") != []:
        require(not client_clock, "Client clock requires a standard stage")
        require("standard" not in record, "Unexpected standard-mode receipt")
        if is_crisis(plan.get("stage", "")) or "crisis" in plan:
            verify_frozen(plan, record["input"])
            require(opening["life_point"] == plan["crisis"]["life"], "Crisis opening life mismatch")
        return None
    frozen = record["input"]
    stage = frozen["stage"]
    spec = stage["standard"]
    receipt = record.get("standard") or {}
    group = spec["diff_group"]
    final = 2 if stage["difficulty"] == 2 else {0: 1, 1: 4, 2: 1, 4: 2, 7: 1}.get(group)
    require(
        stage["id"] == plan["stage"] == opening["stage_id"] == receipt.get("stage_id")
        and stage["level_id"] == receipt.get("level_id")
        and stage["node_type"] == 0
        and receipt.get("mode") == "DEFAULT"
        and receipt.get("game_tag") == "default"
        and receipt.get("deterministic") is (not client_clock)
        and receipt.get("client_clock", False) is client_clock
        and receipt.get("aligned_clock", False) is aligned_clock
        and (not client_clock or (worker.get("batch") == 1 and worker.get("fast_opening") is True))
        and group in (0, 1, 2, 4, 7)
        and group == receipt.get("diff_group")
        and stage["difficulty"] in (1, 2)
        and stage["difficulty"] == receipt.get("difficulty")
        and final == receipt.get("final_difficulty")
        and re.fullmatch(r"[a-f0-9]{64}", spec["table_sha256"])
        and spec["table_sha256"] == worker.get("stage_table_sha256")
        and plan["seed"] == opening["observed_seed"] == frozen["roguelike"]["seed"]
        and not frozen.get("rune_packages")
        and not frozen["roguelike"].get("relics")
        and not frozen["roguelike"].get("entry"),
        "Invalid standard battle or difficulty receipt",
    )
    return dict(
        receipt,
        code=stage["code"],
        name=stage["name"],
        stage_type=spec["stage_type"],
        table_sha256=spec["table_sha256"],
        opening_life=opening["life_point"],
        opening_cost=opening["cost"],
        opening_limit=opening["character_limit"],
    )


def inspect_case(directory: Path, frame=None, unit=None):
    record = json.loads((directory / "record.json").read_bytes())
    summary = json.loads((directory / "summary.json").read_bytes())
    files = ["record.json", "frames.jsonl", "plan.json"]
    if "checkpoint.json" in summary["sha256"]:
        files.append("checkpoint.json")
    for name in files:
        require(sha256(directory / name) == summary["sha256"][name], "Case file changed")
    journal = (directory / "events.jsonl").read_bytes()
    require(
        hashlib.sha256(journal).hexdigest() == summary["sha256"]["events.jsonl"],
        "Case file changed",
    )
    lines = journal.splitlines()
    terminal = next(
        (
            r.get("state")
            for r in map(json.loads, reversed(lines))
            if r["kind"] in ("opening", "sample")
        ),
        None,
    )
    require(isinstance(terminal, dict), "Missing final Player sample")
    require(
        type(summary.get("life")) is int and summary["life"] == terminal.get("life_point"),
        "Summary and final sample life disagree",
    )
    plan = json.loads((directory / "plan.json").read_bytes())
    actions = plan.get("actions", [])
    first = json.loads(lines[0])
    if held_actions(first, summary) or len(actions) != len(by_frame(actions)):
        last = terminal["frame"]
        due = [a for a in actions if a["at"] < last]
        rows = list(map(json.loads, lines))
        effects = check_requests(due, rows, record["pid"], last, won=record["outcome"] == "win")
        require(
            rows[-1]["submitted"] == summary["submitted"] == len(due)
            and summary["witnessed"] == sum(bool(r["effect"]) for r in effects),
            "Changed operation count",
        )
    if "crisis" in summary or is_crisis(record.get("input", {}).get("stage", {}).get("id", "")):
        verify_frozen(plan, record["input"])
        require(
            plan.get("crisis")
            and summary.get("crisis") == crisis_receipt(plan["crisis"])
            and summary["stage"] == plan["stage"]
            and summary["seed"] == plan["seed"]
            and first["state"]["life_point"] == plan["crisis"]["life"],
            "Archived crisis selection mismatch",
        )
    if (
        "standard" in record
        or "standard" in summary
        or "standard" in record.get("input", {}).get("stage", {})
    ):
        opening = first["state"]
        observed = standard_observation(plan, record, opening, summary["runtime"])
        require(
            observed == summary.get("standard")
            and observed is not None
            and summary["stage"] == plan["stage"]
            and summary["seed"] == plan["seed"],
            "Archived stage receipt mismatch",
        )
    data = scan(directory / "frames.jsonl", record, frame=frame, unit=unit, terminal=terminal)
    require(
        summary["pid"] == record["pid"]
        and summary["session"] == record["session"]
        and summary["outcome"] == record["outcome"]
        and type(summary.get("frame")) is int
        and summary["frame"] == data["last"],
        "Summary identity mismatch",
    )
    return dict(summary, trace=data)


def archive(directory, plan, worker, state, horizon):
    """Bind the control journal to the native record and take a portable local copy."""
    rows = [json.loads(line) for line in (directory / "events.jsonl").read_bytes().splitlines()]
    require(
        len(rows) >= 3 and rows[0]["kind"] == "opening" and rows[-1]["kind"] == "finish",
        "Incomplete control journal",
    )
    finish = rows[-1]
    held = held_actions(rows[0], worker)
    path = Path(finish["record"]).resolve(strict=True)
    require(path.parent == (state / "records").resolve(), "Record outside worker slot")
    source = path.with_suffix(".events.jsonl")
    require(source.resolve(strict=True).parent == path.parent, "Frame file outside worker slot")
    copyfile(path, directory / "record.json")
    copyfile(source, directory / "frames.jsonl")
    write(directory / "plan.json", plan)
    record = json.loads(path.read_bytes())
    session = record["session"]
    pid = worker["pid"]
    samples = [r["state"] for r in rows if r["kind"] in ("opening", "sample")]
    require(
        pid == record["pid"]
        and record["outcome"] == finish["outcome"]
        and all(
            (s["pid"], s["session"], s["stage_id"], s["observed_seed"])
            == (pid, session, plan["stage"], plan["seed"])
            for s in samples
        ),
        "Control/session identity mismatch",
    )
    trace = scan(directory / "frames.jsonl", record, terminal=samples[-1])
    last = trace["last"]
    require(last <= horizon, "Observation and event clocks disagree")
    due = [a for a in plan["actions"] if a["at"] < last]
    require(len(due) == finish["submitted"], "Wrong number of actions")
    effects = check_requests(due, rows, pid, last, won=record["outcome"] == "win")
    restored = [r["before"] for r in rows if r["kind"] == "restored"]
    require(
        restored == ([plan["resume"]["before"]] if "resume" in plan else []),
        "Missing restore confirmation",
    )
    files = ["record.json", "frames.jsonl", "events.jsonl", "plan.json"]
    if "save_at" in plan:
        require(
            last >= plan["save_at"]
            and [r["before"] for r in rows if r["kind"] == "saved"] == [plan["save_at"]],
            "Missing checkpoint confirmation",
        )
        held_actions(rows[0], json.loads((directory / "checkpoint.json").read_bytes()))
        files.append("checkpoint.json")
    summary = dict(
        schema="akmw-arkrogue-case/1",
        runtime=runtime_identity(worker, standard=not plan["runes"]),
        backend="arkrogue",
        pid=pid,
        session=session,
        stage=plan["stage"],
        seed=plan["seed"],
        outcome=record["outcome"],
        frame=last,
        life=samples[-1]["life_point"],
        submitted=len(due),
        witnessed=sum(bool(r["effect"]) for r in effects),
        unwitnessed=[r["at"] for r in effects if not r["effect"]],
        unreached=len(plan["actions"]) - len(due),
        restored=restored,
        trace=trace,
        started_utc=record["started_utc"],
        ended_utc=record["ended_utc"],
        drive_seconds=round(finish["drive_seconds"], 3),
        sha256={name: sha256(directory / name) for name in files},
    )
    standard = standard_observation(plan, record, samples[0], worker)
    if held:
        summary["action_timing"] = "held"
    if plan.get("crisis"):
        summary["crisis"] = crisis_receipt(plan["crisis"])
    if standard is not None:
        summary["standard"] = standard
    write(directory / "summary.json", summary)
    return summary
