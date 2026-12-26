"""Synthetic regular archives and screen receipts. No installation is required."""

import json
from pathlib import Path

import pytest

from akmw.application.confirmation_evidence import compare_replay, inspect_replay
from akmw.backends.arkrogue.runtime import sha256
from akmw.backends.arkrogue.trace import archive
from akmw.contracts.errors import AKMWError


def _dump(file, data):
    file.write_bytes(json.dumps(data).encode())


def _stream(file, rows):
    file.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in rows))


def _read(file):
    return json.loads(file.read_bytes())


def _case(
    root: Path,
    *,
    standard=False,
    outcome="win",
    leak=False,
    suffix=False,
    group=False,
    held=False,
    aligned=False,
):
    case = root / "slot-1" / "00-plan-000"
    case.mkdir(parents=True)
    records = root / "records"
    records.mkdir()
    runtime = dict(player_sha256="1" * 64, table_sha256="2" * 64, material="version")
    actor = dict(
        id="char_x", level=90, phase=2, potential=5, skill_index=2, skill_level=7, mastery=3
    )
    action = dict(kind="deploy", at=1, target="char_x", row=3, col=6, dir=1)
    actions = [action]
    if suffix:
        actions.append(dict(kind="skill", at=5, target="char_x"))
    plan = dict(
        seed=7,
        stage="stage_a" if standard else "level_recalrune_01-01",
        operators=[actor],
        actions=actions,
        runes=[] if standard else ["sample"],
        checkpoints=[],
    )
    stage = dict(id=plan["stage"])
    data = dict(
        stage=stage,
        roguelike=dict(seed=7),
        material_version="version",
        operators=[
            dict(id="char_x", level=90, phase=2, potential_rank=4, skill_index=1, skill_level=10)
        ],
    )
    identity = dict(pid=17, session=1, snapshot_sha256="3" * 64)
    record = dict(**identity, outcome=outcome, input=data, started_utc="start", ended_utc="end")
    if standard:
        runtime["stage_table_sha256"] = "4" * 64
        stage.update(
            code="A",
            name="sample",
            difficulty=2,
            node_type=0,
            level_id="level_a",
            standard=dict(diff_group=0, stage_type="ACTIVITY", table_sha256="4" * 64),
        )
        record["standard"] = dict(
            mode="DEFAULT",
            game_tag="default",
            deterministic=True,
            stage_id=stage["id"],
            level_id=stage["level_id"],
            diff_group=0,
            difficulty=2,
            final_difficulty=2,
            max_life=3,
        )
    else:
        data["rune_packages"] = [dict(id="sample")]
    start = 1 if standard or outcome == "lose" else 3
    end = start - int(leak)
    file = records / "test.json"
    _dump(file, record)
    trace = [dict(kind="start", schema="arkrogue-experiment-events-v1", scale=1 << 32, **identity)]
    for t in range(4):
        if t == 3 and leak:
            trace.append(
                dict(kind="enemy_exit", side="enemy", frame=3, uid=9, finish_reason=1, hp_raw=5)
            )
        trace.append(dict(kind="frame", frame=t, life=end if t == 3 else start, cost=10))
        if t == 2:
            trace.append(
                dict(kind="appeared", frame=2, side="character", uid=8, id="char_x", hp_raw=1 << 32)
            )
    trace.append(dict(kind="end", complete=True, first_frame=0, frame=3, frames=4, outcome=outcome))
    _stream(file.with_suffix(".events.jsonl"), trace)
    unit = dict(
        id="char_x", direction="right", instance_uid=8, card_uid=11, grid_pos=dict(row=3, col=6)
    )
    state = dict(
        pid=17,
        session=1,
        stage_id=stage["id"],
        observed_seed=7,
        life_point=start,
        characters=[],
        diagnostics_enabled=False,
        pending_ops=0,
        character_limit=8,
        cost=10,
        is_playing=True,
        state="Running",
    )
    journal = [
        dict(kind="opening", state=dict(state, frame=0), actions=actions, runes=plan["runes"]),
        dict(kind="sample", state=dict(state, frame=1)),
        dict(
            kind="submit",
            action=action,
            receipt=dict(
                pid=17,
                cmd="deploy",
                char_id="char_x",
                ok=True,
                queued=True,
                card_uid=11,
                row=3,
                col=6,
                direction="right",
            ),
        ),
        dict(kind="sample", state=dict(state, frame=2, characters=[unit])),
        dict(kind="effect", at=1, frame=2, effect="landed"),
        dict(
            kind="sample",
            state=dict(
                state,
                frame=3,
                characters=[unit],
                life_point=end,
                state="Finished",
                is_playing=False,
                remaining_enemies=int(outcome == "lose"),
            ),
        ),
        dict(kind="finish", record=str(file), submitted=1, drive_seconds=1, outcome=outcome),
    ]
    worker = dict(runtime, pid=17)
    if aligned:
        worker["aligned_clock"] = True
        if standard:
            runtime["aligned_clock"] = record["standard"]["aligned_clock"] = True
            _dump(file, record)
    if held:
        journal[0]["action_timing"] = worker["action_timing"] = "held"
        journal[1]["state"].update(paused=True, stepping=False, step_batch=64)
        journal[2]["receipt"].update(queued=False, immediate=True, applied_frame=1, pending_ops=0)
        journal[4].update(
            frame=1, action=action, state=dict(journal[1]["state"], characters=[unit])
        )
        journal[3], journal[4] = journal[4], journal[3]
    elif group:
        skill = dict(kind="skill", at=1, target="char_x", skill="burst")
        actions.append(skill)
        journal[2]["receipt"].update(queued=False, immediate=True, applied_frame=1, pending_ops=0)
        ready = dict(unit, skill_id="burst", in_skill=False, sp=10)
        active = dict(ready, in_skill=True, sp=0)
        held = dict(state, frame=1, paused=True, stepping=False, step_batch=64)
        journal[1]["state"] = held
        journal[3]["state"]["characters"] = [active]
        journal[5]["state"]["characters"] = [active]
        journal[-1]["submitted"] = 2
        journal[3:5] = [
            dict(
                kind="effect",
                action=action,
                at=1,
                frame=1,
                effect="landed",
                state=dict(held, characters=[ready]),
            ),
            dict(
                kind="submit",
                action=skill,
                receipt=dict(
                    pid=17,
                    cmd="skill",
                    char_id="char_x",
                    ok=True,
                    queued=False,
                    immediate=True,
                    applied_frame=1,
                    pending_ops=0,
                    instance_uid=8,
                ),
            ),
            dict(
                kind="effect",
                action=skill,
                at=1,
                frame=1,
                effect="skill_state",
                state=dict(held, characters=[active]),
            ),
            journal[3],
        ]
    _stream(case / "events.jsonl", journal)
    archive(case, plan, worker, root, 8)
    return case, plan, runtime


@pytest.mark.parametrize("standard", [True, False])
def test_ordinary_group_requires_independent_intermediate_effects(tmp_path, standard):
    case, plan, runtime = _case(tmp_path, standard=standard, group=True)
    result = inspect_replay(case, plan, runtime)
    assert result["submitted"] == result["witnessed"] == 2
    assert result["clean"] and result["complete"]
    events = list(map(json.loads, (case / "events.jsonl").read_bytes().splitlines()))
    events[3]["state"]["characters"][0]["in_skill"] = True
    _stream(case / "events.jsonl", events)
    summary = _read(case / "summary.json")
    summary["sha256"]["events.jsonl"] = sha256(case / "events.jsonl")
    _dump(case / "summary.json", summary)
    with pytest.raises(AKMWError):
        inspect_replay(case, plan, runtime)


def _screen(root, case, runtime, *, different=False):
    p = _read(case / "plan.json")
    src = dict(_read(case / "record.json"), pid=31)
    folder = "attempts/" + "a" * 32
    path = root / folder
    path.mkdir(parents=True)
    trace = list(map(json.loads, (case / "frames.jsonl").read_bytes().splitlines()))
    trace[0]["pid"] = 31
    for r in trace:
        if r["kind"] == "appeared":
            r["uid"] = 18
        if different and r["kind"] == "frame" and r["frame"] == 2:
            r["cost"] = 9
    _stream(path / "frames.jsonl", trace)
    _dump(path / "record.json", src)
    _stream(path / "events.jsonl", [])
    return dict(
        directory=folder,
        attempt="a" * 32,
        certification_eligible=False,
        status="won",
        outcome="win",
        frame=3,
        life=3,
        remaining=0,
        seed=7,
        stage=p["stage"],
        session=1,
        worker=dict(runtime, pid=31),
        snapshot_sha256="3" * 64,
        stop=None,
        submitted=1,
        witnessed=1,
        actions=[dict(action=p["actions"][0], effect="landed")],
        sha256={file.name: sha256(file) for file in path.iterdir()},
    )


@pytest.mark.parametrize("standard", [True, False])
def test_aligned_replay_binds_clock_only_for_standard_stages(tmp_path, standard):
    case, plan, runtime = _case(tmp_path, standard=standard, aligned=True)
    result = inspect_replay(case, plan, runtime)
    assert result["runtime"].get("aligned_clock", False) is standard
    row = _screen(tmp_path, case, runtime)
    row["life"] = result["life"]
    for mode in ("full", "summary"):
        if mode == "summary":
            del row["directory"]
        row["worker"]["aligned_clock"] = True
        comparison = compare_replay(case, result, tmp_path, row)
        assert comparison["matches"] and comparison["runtime_match"]
        del row["worker"]["aligned_clock"]
        comparison = compare_replay(case, result, tmp_path, row)
        assert comparison["matches"] is not standard
        if standard:
            assert not comparison["clock_match"] and not comparison["runtime_match"]
    if standard:
        with pytest.raises(ValueError, match="runtime"):
            inspect_replay(case, plan, dict(runtime, aligned_clock=False))


@pytest.mark.parametrize("standard", [True, False])
def test_fresh_ordinary_win(tmp_path, standard):
    case, plan, runtime = _case(tmp_path, standard=standard)
    result = inspect_replay(case, plan, runtime)
    assert result["runtime"] == runtime
    assert result["clean"] and result["complete"]
    assert result["opening_life"] == result["life"] == (1 if standard else 3)
    assert result["submitted"] == result["witnessed"] == 1
    assert result["unreached"] == result["leaks"] == result["remaining"] == 0
    assert json.loads(json.dumps(result)) == result
    with pytest.raises(ValueError, match="runtime"):
        inspect_replay(case, plan, dict(runtime, player_sha256="c" * 64))
    with pytest.raises(ValueError, match="requested"):
        inspect_replay(case, dict(plan, seed=10), runtime)


@pytest.mark.parametrize("outcome", ["win", "lose"])
def test_natural_terminal_and_unreached_suffix(tmp_path, outcome):
    case, plan, runtime = _case(tmp_path, outcome=outcome, leak=True, suffix=True)
    result = inspect_replay(case, plan, runtime)
    assert result["outcome"] == outcome
    assert not result["complete"] and not result["clean"]
    assert result["leaks"] == result["unreached"] == 1


@pytest.mark.parametrize(
    "fault", ["frozen", "facing", "diagnostics", "restored", "remaining", "unreached", "stopped"]
)
def test_rehashed_inconsistent_case(tmp_path, fault):
    case, plan, runtime = _case(tmp_path)
    summary = _read(case / "summary.json")
    record = _read(case / "record.json")
    events = list(map(json.loads, (case / "events.jsonl").read_bytes().splitlines()))
    if fault == "frozen":
        record["input"]["operators"][0]["potential_rank"] = 0
    if fault == "facing":
        events[3]["state"]["characters"][0]["direction"] = "up"
    if fault == "diagnostics":
        events[1]["state"]["diagnostics_enabled"] = True
    if fault == "restored":
        events.insert(1, dict(kind="restored", before=1))
    if fault == "remaining":
        events[-2]["state"]["remaining_enemies"] = 1
    if fault == "unreached":
        summary["unreached"] = 1
    if fault == "stopped":
        events[-1]["outcome"] = "user_ended"
    _dump(case / "record.json", record)
    _stream(case / "events.jsonl", events)
    for key in summary["sha256"]:
        summary["sha256"][key] = sha256(case / key)
    _dump(case / "summary.json", summary)
    with pytest.raises((ValueError, AKMWError)):
        inspect_replay(case, plan, runtime)


@pytest.mark.parametrize("different", [True, False])
def test_ordinary_screen_comparison(tmp_path, different):
    case, plan, runtime = _case(tmp_path)
    result = inspect_replay(case, plan, runtime)
    row = _screen(tmp_path, case, runtime, different=different)
    row["worker"]["player_sha256"] = "e" * 64
    comparison = compare_replay(case, result, tmp_path, row)
    assert comparison["matches"] is not different
    assert not comparison["runtime_match"]
    assert comparison["changed_frames"] == int(different)
    assert comparison["first_difference"] == (2 if different else None)
    assert comparison["through"] == 3
    (tmp_path / row["directory"] / "frames.jsonl").write_bytes(b"")
    with pytest.raises(ValueError, match="Changed evidence"):
        compare_replay(case, result, tmp_path, row)


def test_revision_timing_must_match_for_confirmation_and_cannot_be_downgraded(tmp_path):
    case, plan, runtime = _case(tmp_path, held=True)
    result = inspect_replay(case, plan, runtime)
    assert result["action_timing"] == "held" and result["witnessed"] == 1
    row = _screen(tmp_path, case, runtime)
    diff = compare_replay(case, result, tmp_path, row)
    assert not diff["matches"] and not diff["action_timing_match"]
    row["worker"]["action_timing"] = "held"
    assert compare_replay(case, result, tmp_path, row)["matches"]
    events = list(map(json.loads, (case / "events.jsonl").read_bytes().splitlines()))
    events[2]["receipt"].update(queued=True, immediate=False)
    _stream(case / "events.jsonl", events)
    summary = _read(case / "summary.json")
    summary["sha256"]["events.jsonl"] = sha256(case / "events.jsonl")
    _dump(case / "summary.json", summary)
    with pytest.raises(AKMWError):
        inspect_replay(case, plan, runtime)


def test_receipt_only_and_same_process(tmp_path):
    case, plan, runtime = _case(tmp_path)
    result = inspect_replay(case, plan, runtime)
    row = _screen(tmp_path, case, runtime)
    del row["directory"]
    report = compare_replay(case, result, tmp_path, row)
    assert report["matches"] and report["mode"] == "summary"
    assert report["first_difference"] is report["changed_frames"] is report["input_match"] is None
    for field, value in [("frame", 4), ("life", 1), ("seed", 77), ("snapshot_sha256", "f" * 64)]:
        assert not compare_replay(case, result, tmp_path, dict(row, **{field: value}))["matches"]
    row["worker"]["pid"] = result["pid"]
    with pytest.raises(ValueError, match="independent"):
        compare_replay(case, result, tmp_path, row)


def test_invalid_attempt_and_changed_replay(tmp_path):
    case, plan, runtime = _case(tmp_path)
    result = inspect_replay(case, plan, runtime)
    row = _screen(tmp_path, case, runtime)
    with pytest.raises(ValueError, match="attempt"):
        compare_replay(case, result, tmp_path, dict(row, directory="../escape"))
    (case / "frames.jsonl").write_bytes(b"")
    with pytest.raises(ValueError, match="Changed evidence"):
        compare_replay(case, result, tmp_path, row)
