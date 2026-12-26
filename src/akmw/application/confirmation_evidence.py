"""A regular case is the sole evidence for an independent replay.

The caller holds the job lock and supplies a receipt from ScreenJob.verify().
Recheck the full files at their point of use without reopening the ledger.
"""

import json
import re
from pathlib import Path

from akmw.backends.arkrogue.comparison import frame_digests
from akmw.backends.arkrogue.crisis import verify_frozen
from akmw.backends.arkrogue.plans import Plan
from akmw.backends.arkrogue.runtime import runtime_identity, sha256
from akmw.contracts.version import canonical_bytes
from akmw.infra.paths import within

_FILES = {"plan.json", "events.jsonl", "frames.jsonl", "record.json"}


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _read(folder, name):
    return json.loads(within(folder, name).read_bytes())


def _members(folder, hashes, names):
    _require(set(hashes) == names, "Unexpected archive members")
    for name, expected in hashes.items():
        path = within(folder, name)
        _require(path.is_file() and sha256(path) == expected, f"Changed evidence in {name}")


def _frozen(data, plan, runtime):
    if plan.crisis is not None:
        verify_frozen(plan.model_dump(), data)
    _require(
        data["stage"]["id"] == plan.stage
        and data["roguelike"]["seed"] == plan.seed
        and data["material_version"] == runtime["material"]
        and (
            plan.crisis is not None
            or [r["id"] for r in data.get("rune_packages", [])] == plan.runes
        )
        and len(plan.operators) == len(data["operators"]),
        "Wrong frozen battle input",
    )
    if not plan.runes:
        rogue = data["roguelike"]
        _require(
            not any(rogue.get(k) for k in ("relics", "squad", "shield", "entry")),
            "Modifiers in standard battle",
        )
    for actor, frozen in zip(plan.operators, data["operators"], strict=True):
        # Compare directly encoded fields. Trust and favor_battle_phase have
        # different units. Do not infer their conversion without game tables.
        fields = ("id", "module", "level", "phase", "template_id")
        expected = {k: actor[k] for k in fields if k in actor}
        if "potential" in actor:
            expected["potential_rank"] = actor["potential"] - 1
        if actor.get("skill_index") is not None:
            expected["skill_index"] = actor["skill_index"] - 1
            if "skill_level" in actor:
                expected["skill_level"] = actor["skill_level"] + actor.get("mastery", 0)
        _require(
            actor["id"] == frozen["id"]
            and canonical_bytes(expected) == canonical_bytes({k: frozen.get(k) for k in expected}),
            "Different frozen operator",
        )


def _journal(case, s, record):
    events = list(map(json.loads, within(case, "events.jsonl").read_bytes().splitlines()))
    _require(
        all(e["kind"] in {"step", "sample", "submit", "effect"} for e in events[1:-1])
        and events[-1]["outcome"] == record["outcome"] == s["outcome"]
        and s["outcome"] in {"win", "lose"},
        "Not an independent natural settlement",
    )
    states = [e["state"] for e in events if e["kind"] in ("opening", "sample")]
    previous = -1
    for state in states:
        _require(
            (state["pid"], state["session"], state["stage_id"], state["observed_seed"])
            == (s["pid"], s["session"], s["stage"], s["seed"])
            and state["diagnostics_enabled"] is False
            and type(state["frame"]) is int
            and previous <= state["frame"] <= s["frame"]
            and not state["pending_ops"]
            and not state.get("stepping"),
            "Unrelated or unstable observation",
        )
        previous = state["frame"]
    last = states[-1]
    _require(
        len(states) >= 2
        and states[0]["is_playing"] is True
        and last["is_playing"] is False
        and last["state"] == "Finished"
        and last["frame"] == s["frame"]
        and last["life_point"] == s["life"]
        and type(last["remaining_enemies"]) is int
        and last["remaining_enemies"] >= 0
        and (s["outcome"] != "win" or (last["remaining_enemies"] == 0 and s["life"] > 0)),
        "Missing or inconsistent terminal sample",
    )
    # The control opening may be held several Player frames after frame zero.
    changes = s["trace"]["life_changes"]
    opening = changes[0]["before"] if changes else s["life"]
    life = opening
    cursor = iter(changes)
    change = next(cursor, None)
    for state in states:
        while change is not None and change["frame"] <= state["frame"]:
            life = change["after"]
            change = next(cursor, None)
        _require(
            type(state["life_point"]) is int and state["life_point"] == life,
            "Sample life differs from frame stream",
        )
    return opening, last["remaining_enemies"]


def inspect_replay(case: Path, plan: dict, runtime: dict) -> dict:
    """Verify the fresh ordinary archive. Keep losses and unreachable suffixes visible."""
    from .scout_evidence import checked

    case = Path(case)
    _require(not case.is_symlink() and not case.is_junction(), "Linked case directory")
    within(case.parent, "execution.json")
    for name in (*_FILES, "summary.json", "checkpoint.json"):
        within(case, name)
    before = sha256(case / "summary.json")
    requested = Plan.model_validate(plan)
    standard = not requested.runes
    version = runtime_identity(runtime, standard=standard)
    _require(all(version.values()), "Incomplete replay runtime")
    data = checked(case, require_placement=True)
    s = data["summary"]
    _require(
        s["schema"] == "akmw-arkrogue-case/1"
        and s["backend"] == "arkrogue"
        and not s["restored"]
        and "checkpoint.json" not in s["sha256"]
        and not (case / "checkpoint.json").exists()
        and bool(s.get("standard")) == standard
        and data["runtime"] == version
        and canonical_bytes(data["plan"]) == canonical_bytes(requested)
        and not {"resume", "save_at"}.intersection(_read(case, "plan.json")),
        "Expected a fresh case of the requested ordinary plan and runtime",
    )
    record = _read(case, "record.json")
    _require(
        "scout" not in record
        and re.fullmatch("[a-f0-9]{64}", record["snapshot_sha256"])
        and type(s["pid"]) is int
        and s["pid"] > 0
        and type(s["session"]) is int
        and s["session"] > 0,
        "Invalid case identity",
    )
    if "manifest_sha256" in runtime:
        _require(
            record["input"]["source_manifest_sha256"] == runtime["manifest_sha256"],
            "Different ordinary material manifest",
        )
    _frozen(record["input"], requested, version)
    opening, remaining = _journal(case, s, record)
    _require(
        all(type(s[k]) is int for k in ("submitted", "witnessed", "unreached"))
        and s["unreached"] == len(requested.actions) - s["submitted"],
        "Incorrect count of unreached actions",
    )
    leaks = s["trace"]["counts"].get("enemy_exit", 0)
    _members(case, s["sha256"], _FILES)
    _require(before == sha256(case / "summary.json"), "Replay summary changed during inspection")
    return dict(
        **({"action_timing": s["action_timing"]} if "action_timing" in s else {}),
        **{
            k: s[k]
            for k in (
                "stage",
                "seed",
                "pid",
                "session",
                "frame",
                "life",
                "outcome",
                "submitted",
                "witnessed",
                "unreached",
                "sha256",
            )
        },
        snapshot_sha256=record["snapshot_sha256"],
        opening_life=opening,
        remaining=remaining,
        leaks=leaks,
        clean=s["outcome"] == "win"
        and s["life"] == opening
        and not leaks
        and not s["trace"]["life_changes"],
        complete=s["witnessed"] == s["submitted"] == len(requested.actions),
        evidence=data["evidence"],
        runtime=version,
        summary_sha256=before,
    )


def compare_replay(case: Path, inspected: dict, job_path: Path, row: dict) -> dict:
    """Report agreement separately from the outcome of the ordinary run.

    Compare frame digests through the common terminal, retaining the length
    difference separately. Summary mode only compares the reported fields.
    """
    case, job_path = Path(case), Path(job_path).resolve()
    mode = "full" if "directory" in row else "summary"
    _require(
        row["certification_eligible"] is False
        and row["status"] == "won"
        and row["outcome"] == "win"
        and row["stop"] is None
        and row["submitted"] == row["witnessed"] == len(row["actions"])
        and all(a["effect"] for a in row["actions"]),
        "Invalid screen win receipt",
    )
    _require(
        not case.is_symlink()
        and not case.is_junction()
        and sha256(within(case, "summary.json")) == inspected["summary_sha256"],
        "Changed replay summary",
    )
    _members(case, inspected["sha256"], _FILES)
    replay = _read(case, "record.json")
    _require(
        all(replay[k] == inspected[k] for k in ("pid", "session", "outcome", "snapshot_sha256")),
        "Different replay identity",
    )
    _require(row["worker"]["pid"] != inspected["pid"], "Replay is not an independent process")
    identity = all(row[k] == inspected[k] for k in ("stage", "seed"))
    snapshot = row["snapshot_sha256"] == inspected["snapshot_sha256"]
    terminal = all(row[k] == inspected[k] for k in ("frame", "life", "outcome", "remaining"))
    plan = _read(case, "plan.json")
    actions = canonical_bytes([x["action"] for x in row["actions"]]) == canonical_bytes(
        plan["actions"]
    )
    same_timing = row["worker"].get("action_timing") == inspected.get("action_timing")
    version = runtime_identity(row["worker"], standard=not plan["runes"])
    aligned = version.get("aligned_clock", False)
    replay_aligned = inspected["runtime"].get("aligned_clock", False)
    changed = first = through = inputs = None
    if mode == "full":
        _require(
            re.fullmatch("[a-f0-9]{32}", row["attempt"])
            and row["directory"] == "attempts/" + row["attempt"],
            "Unexpected attempt path",
        )
        path = within(job_path, row["directory"])
        _members(path, row["sha256"], _FILES - {"plan.json"})
        source = _read(path, "record.json")
        _require(
            source["pid"] == row["worker"]["pid"]
            and all(source[k] == row[k] for k in ("session", "outcome", "snapshot_sha256"))
            and source["input"]["stage"]["id"] == row["stage"]
            and source["input"]["roguelike"]["seed"] == row["seed"],
            "Screen record does not match receipt",
        )
        inputs = canonical_bytes(source["input"]) == canonical_bytes(replay["input"])
        through = min(inspected["frame"], row["frame"])
        left = frame_digests(within(path, "frames.jsonl"), through)
        right = frame_digests(within(case, "frames.jsonl"), through)
        diff = [t for t in left.keys() | right.keys() if left.get(t) != right.get(t)]
        changed, first = len(diff), min(diff, default=None)
    return dict(
        mode=mode,
        independent=True,
        identity_match=identity,
        actions_match=actions,
        **(
            {"action_timing_match": same_timing}
            if "action_timing" in row["worker"] or "action_timing" in inspected
            else {}
        ),
        runtime_match=version == inspected["runtime"],
        **({"clock_match": aligned == replay_aligned} if aligned or replay_aligned else {}),
        snapshot_match=snapshot,
        input_match=inputs,
        terminal_match=terminal,
        changed_frames=changed,
        first_difference=first,
        through=through,
        frame_delta=inspected["frame"] - row["frame"],
        matches=identity
        and actions
        and same_timing
        and aligned == replay_aligned
        and snapshot
        and terminal
        and inputs is not False
        and not changed,
    )
