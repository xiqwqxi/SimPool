"""Exercise offline fork verification with tiny on-disk Player archives."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from akmw.backends.arkrogue.rewind import fork, observation_digest, verify_fork
from akmw.backends.arkrogue.runtime import sha256, write
from akmw.cli.main import main
from akmw.contracts.errors import AKMWError

VERSION = dict(player_sha256="a" * 64, material="fixture", table_sha256="b" * 64)
PLAN = dict(
    stage="level_recalrune_02-04", seed=17, runes=["base"], operators=[{"id": "caster"}], actions=[]
)


def _lines(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")


def _replace(path, change):
    data = json.loads(path.read_bytes())
    change(data)
    path.write_text(json.dumps(data), encoding="utf8")


@pytest.fixture
def pair(tmp_path):
    trial, ref = tmp_path / "trial", tmp_path / "ref"
    slot = trial / "slot-1"
    case = slot / "00-plan-000"
    case.mkdir(parents=True)
    ref.mkdir()
    worker = dict(pid=17, plans=["plan-000"], **VERSION)
    write(trial / "plan-000.json", PLAN)
    write(trial / "request.json", dict(slot=1, at=1, through=2))
    write(slot / "execution.json", worker)
    (slot / "startup.log").write_text("quiet_active_verified pid=17\n", encoding="utf8")
    frames = [dict(kind="frame", frame=t, life=1, cost=t) for t in range(3)]
    start = dict(
        kind="start",
        schema="arkrogue-experiment-events-v1",
        scale=1 << 32,
        snapshot_sha256="c" * 64,
        pid=17,
        session=1,
    )
    end = dict(kind="end", outcome="user_ended", frame=2, frames=4, complete=False)
    write(case / "record.json", dict(start, outcome="user_ended"))
    _lines(
        case / "branches.jsonl",
        [
            start,
            *frames[:2],
            dict(kind="lab_save", frame=1),
            frames[2],
            {"kind": "lab_restore", "frame": 1, "from": 2},
            frames[2],
            end,
        ],
    )
    origin = dict(
        pid=17,
        session=1,
        stage_id=PLAN["stage"],
        observed_seed=17,
        frame=1,
        cost=1,
        max_cost=99,
        cost_timer_progress=0,
        life_point=1,
        temp_life_point=0,
        remaining_character_cnt=0,
        remaining_enemies=3,
        character_limit=8,
        pending_ops=0,
        hand=[],
        characters=[],
        enemies=[],
    )
    endpoint = dict(origin, frame=2, life_point=1, cost=2)

    def lab(kind, **data):
        return dict(kind=kind, receipt=dict(pid=17, cmd=kind, ok=True, roundtrip_ms=1), **data)

    journal = [
        dict(kind="opening", seconds=0, state=origin),
        lab("lab_save", seconds=1, at=1, state_sha256=observation_digest(origin)),
    ]
    for i in range(2):
        if i:
            journal.append(
                lab("lab_restore", arm=i, state=origin, state_sha256=observation_digest(origin))
            )
        journal.extend(
            [
                dict(kind="lab_arm", arm=i, actions=[]),
                dict(
                    kind="lab_result",
                    arm=i,
                    state=endpoint,
                    state_sha256=observation_digest(endpoint),
                    seconds=2 + i,
                    seconds_in_arm=1,
                ),
            ]
        )
    journal.extend([lab("lab_release"), dict(kind="finish", submitted=0, outcome="user_ended")])
    _lines(case / "events.jsonl", journal)
    hashes = {f.name: sha256(f) for f in case.iterdir()}
    write(trial / "report.json", dict(worker, at=1, through=2, sha256=hashes))

    write(ref / "record.json", dict(start, pid=29, outcome="user_ended"))
    write(ref / "plan.json", PLAN)
    _lines(ref / "events.jsonl", [dict(kind="sample", state=dict(endpoint, pid=29))])
    _lines(
        ref / "frames.jsonl",
        [dict(start, pid=29), *frames, dict(end, first_frame=0, frames=3, complete=True)],
    )
    hashes = {f.name: sha256(f) for f in ref.iterdir()}
    write(
        ref / "summary.json",
        dict(
            pid=29, session=1, frame=2, life=1, outcome="user_ended", runtime=VERSION, sha256=hashes
        ),
    )
    return trial, ref


def _cli(pair, capsys, expected):
    trial, ref = pair
    status = main(
        [
            "--project-root",
            str(trial.parent),
            "arkrogue",
            "verify-fork",
            trial.name,
            "--against",
            ref.name,
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert status == expected
    assert report["verification_passed"] is (expected == 0)
    assert report["certification_eligible"] is False
    return report


def test_same_build_passes_with_matching_control_and_independent_trace(pair, capsys):
    result = _cli(pair, capsys, 0)
    assert result["control_passed"] and result["independent_match"]
    assert result["reference_endpoints_match"]
    assert result["reference_runtime_match"] and result["reference_events_match"]
    assert all(r["reference_runtime"] == VERSION for r in result["branches"])


def test_rewind_session_cannot_claim_aligned_clock(pair):
    trial, _ = pair
    _replace(trial / "slot-1/execution.json", lambda r: r.update(aligned_clock=True))
    with pytest.raises(AKMWError, match="Trial identity"):
        verify_fork(trial, None)


def test_repeat_control_alone_does_not_verify_fork(pair):
    trial, _ = pair
    result = verify_fork(trial, None)
    assert result["control_passed"] and not result["verification_passed"]
    assert result["reference_runtime_match"] is None
    assert result["reference_events_match"] is None
    assert result["independent_match"] is None


def test_matching_hash_prefixes_are_not_a_complete_identity(pair, capsys):
    trial, ref = pair
    short = VERSION["player_sha256"][:8]
    for file in (trial / "report.json", trial / "slot-1/execution.json"):
        _replace(file, lambda r: r.update(player_sha256=short))
    _replace(ref / "summary.json", lambda r: r["runtime"].update(player_sha256=short))
    result = _cli(pair, capsys, 1)
    assert result["reference_events_match"] and not result["reference_runtime_match"]
    assert result["branches"][0]["runtime_missing"] == ["player_sha256"]


@pytest.mark.parametrize("field", VERSION)
def test_cross_build_retains_diff_but_matching_frames_do_not_verify(pair, capsys, field):
    _, ref = pair
    _replace(ref / "summary.json", lambda r: r["runtime"].update({field: "d" * 64}))
    result = _cli(pair, capsys, 1)
    assert result["control_passed"] and result["reference_events_match"]
    assert not result["reference_runtime_match"] and not result["independent_match"]
    for arm in result["branches"]:
        assert arm["runtime_mismatches"] == [field]
        assert arm["reference_prefix"]["equal"] and arm["reference_suffix"]["equal"]


@pytest.mark.parametrize("missing", ["summary", "report", "execution", "both", "blank"])
def test_partial_legacy_identity_never_matches(pair, capsys, missing):
    trial, ref = pair
    if missing in ("summary", "both"):
        _replace(ref / "summary.json", lambda r: r.pop("runtime"))
    if missing in ("report", "both"):
        _replace(trial / "report.json", lambda r: r.pop("material"))
    if missing == "execution":
        _replace(trial / "slot-1/execution.json", lambda r: r.pop("material"))
    if missing == "blank":
        _replace(ref / "summary.json", lambda r: r["runtime"].update(material=""))
    result = _cli(pair, capsys, 1)
    assert result["reference_events_match"] and not result["independent_match"]
    assert "material" in result["branches"][0]["runtime_missing"]


def test_conflicting_trial_metadata_is_still_corruption(pair):
    trial, ref = pair
    _replace(trial / "report.json", lambda r: r.update(player_sha256="1" * 64))
    with pytest.raises(AKMWError, match="identity mismatch"):
        verify_fork(trial, [ref])


def test_same_build_changed_history_reports_frame_diff_and_fails(pair, capsys):
    _, ref = pair
    frames = ref / "frames.jsonl"
    rows = [json.loads(line) for line in frames.read_bytes().splitlines()]
    rows[-2]["cost"] = 99
    _lines(frames, rows)
    _replace(ref / "summary.json", lambda r: r["sha256"].update({frames.name: sha256(frames)}))
    result = _cli(pair, capsys, 1)
    assert result["reference_runtime_match"] and not result["reference_events_match"]
    assert result["branches"][0]["reference_suffix"]["first_differences"] == [2]


@pytest.mark.parametrize("change", ["hand", "cost", "missing"])
def test_independent_observation_is_needed_even_when_frames_match(pair, capsys, change):
    _, ref = pair
    path = ref / "events.jsonl"
    row = json.loads(path.read_bytes())
    if change == "hand":
        row["state"]["hand"].append({"id": "caster", "cost": 12})
    elif change == "cost":
        row["state"]["cost_timer_progress"] = 0.5
    else:
        # A longer replay can have a valid terminal but no sample at the fork endpoint.
        row["state"]["frame"] = 3
        frames = ref / "frames.jsonl"
        trace = [json.loads(line) for line in frames.read_bytes().splitlines()]
        trace[-1].update(frame=3, frames=4)
        trace.insert(-1, dict(kind="frame", frame=3, life=1, cost=2))
        _lines(frames, trace)
        _replace(
            ref / "summary.json",
            lambda r: r.update(frame=3, sha256={**r["sha256"], frames.name: sha256(frames)}),
        )
    _lines(path, [row])
    _replace(ref / "summary.json", lambda r: r["sha256"].update({path.name: sha256(path)}))
    result = _cli(pair, capsys, 1)
    assert result["control_passed"] and result["reference_events_match"]
    assert not result["reference_endpoints_match"]
    assert result["branches"][0]["reference_endpoint_match"] is (
        None if change == "missing" else False
    )


def test_matching_events_cannot_hide_control_state_drift(pair, capsys):
    trial, _ = pair
    journal = trial / "slot-1/00-plan-000/events.jsonl"
    rows = [json.loads(line) for line in journal.read_bytes().splitlines()]
    rows[-3]["state_sha256"] = "different"
    _lines(journal, rows)
    _replace(trial / "report.json", lambda r: r["sha256"].update({journal.name: sha256(journal)}))
    result = _cli(pair, capsys, 1)
    assert result["independent_match"] and not result["control_passed"]


def test_live_fork_preserves_failed_report_without_starting_player(pair, monkeypatch):
    trial, ref = pair
    _replace(ref / "summary.json", lambda r: r.pop("runtime"))
    report = verify_fork(trial, [ref])
    installation = Mock()
    installation.launch.return_value = dict(started=0, finished=1)
    monkeypatch.setattr("akmw.backends.arkrogue.rewind.review", lambda *args: report)
    evaluator = SimpleNamespace(root=trial.parent, installation=installation)
    with pytest.raises(AKMWError) as error:
        fork(evaluator, [PLAN], at=1, through=2, out="new", references=[ref])
    assert error.value.code == "SNAPSHOT_INCOMPATIBLE"
    saved = json.loads((trial.parent / "new/report.json").read_bytes())
    assert not saved["verification_passed"] and not saved["certification_eligible"]


def test_repeated_reference_is_verified_once_per_review_and_bound_to_each_plan(pair, monkeypatch):
    from akmw.backends.arkrogue import rewind

    _, ref = pair
    check = Mock(wraps=rewind.inspect_case)
    monkeypatch.setattr(rewind, "inspect_case", check)
    rewind._check_plans([PLAN, PLAN], 1, 2, [ref, ref])
    check.assert_called_once_with(ref)
    altered = dict(PLAN, actions=[dict(at=1, kind="skill", target="caster")])
    with pytest.raises(AKMWError, match="Invalid reference plan"):
        rewind._check_plans([PLAN, altered], 1, 2, [ref, ref])
    assert check.call_count == 2


@pytest.mark.parametrize("key", ["at", "through", "batch", "slot"])
def test_live_probe_rejects_non_integer_boundaries_before_launch(key):
    options = dict(at=1, through=2, batch=1, slot=1)
    options[key] = float(options[key])
    with pytest.raises(ValueError, match="Invalid rewind"):
        fork(None, [PLAN], out="unused", **options)


def _insert_lifecycle(path, frame=2):
    output = []
    for event in map(json.loads, path.read_bytes().splitlines()):
        output.append(event)
        if event["kind"] == "frame" and event["frame"] == frame:
            unit = dict(frame=frame, side="enemy", uid=17)
            output.append(dict(kind="appeared", id="transient", hp_raw=1, **unit))
            output.append(dict(kind="left", **unit))
    _lines(path, output)


def test_window_advises_from_complete_recording_and_detects_tampering(pair, capsys):
    from akmw.sim import rewind_window

    trial, ref = pair
    args = ["--project-root", str(trial.parent), "sim", "window", ref.name, "--at", "1"]
    assert main(args) == 0
    observed = json.loads(capsys.readouterr().out)
    assert observed == rewind_window(ref, 1)
    assert observed["through"] == 2 and observed["frames"] == 1
    assert observed["advisory"] and not observed["certification_eligible"]
    assert observed["barrier"] == {"frame": 2, "kind": "recording_end"}
    with pytest.raises(ValueError):
        rewind_window(ref, 2)
    _insert_lifecycle(ref / "frames.jsonl")
    with pytest.raises(AKMWError, match="Case file changed"):
        rewind_window(ref, 1)


def test_even_a_transient_unit_invalidates_restore_and_preflight_avoids_launch(pair):
    from akmw.sim import rewind_window

    trial, ref = pair
    archive = trial / "slot-1/00-plan-000/branches.jsonl"
    for path, report in (
        (ref / "frames.jsonl", ref / "summary.json"),
        (archive, trial / "report.json"),
    ):
        _insert_lifecycle(path)
        _replace(report, lambda data, p=path: data["sha256"].update({p.name: sha256(p)}))
    result = rewind_window(ref, 1)
    assert result["through"] is None and result["frames"] == 0
    assert result["barrier"]["kind"] == "appeared"
    # Same transient on both repetitions and the independent reference.
    checked = verify_fork(trial, [ref])
    assert checked["reference_events_match"] and checked["control"]["state_equal"]
    assert not checked["control"]["roster_stable"] and not checked["control_passed"]
    assert not checked["verification_passed"]
    assert all(r["roster_change"] == result["barrier"] for r in checked["branches"])
    evaluator = SimpleNamespace(root=trial.parent, installation=Mock())
    with pytest.raises(AKMWError, match="hits appeared at frame 2"):
        fork(evaluator, [PLAN], at=1, through=2, out="new", references=[ref])
    evaluator.installation.launch.assert_not_called()
    assert not (trial.parent / "new").exists()


def test_window_allows_changes_already_in_the_save_and_excludes_terminals(pair):
    from akmw.sim import rewind_window

    _, ref = pair
    frames = ref / "frames.jsonl"
    _insert_lifecycle(frames, frame=1)
    _replace(
        ref / "summary.json", lambda data: data["sha256"].update({frames.name: sha256(frames)})
    )
    assert rewind_window(ref, 1)["through"] == 2
    record = ref / "record.json"
    _replace(record, lambda data: data.update(outcome="lose"))
    rows = list(map(json.loads, frames.read_bytes().splitlines()))
    rows[-1]["outcome"] = "lose"
    _lines(frames, rows)

    def settle(data):
        data["outcome"] = "lose"
        data["sha256"].update({p.name: sha256(p) for p in (record, frames)})

    _replace(ref / "summary.json", settle)
    bounds = rewind_window(ref, 1)
    assert bounds["through"] is None and bounds["barrier"]["kind"] == "terminal"


@pytest.fixture
def screen_reference(pair):
    """An independently played, full SimPool case with its real ledger and proof format."""
    from shutil import copyfile
    from uuid import uuid4

    from akmw.backends.arkrogue.screen import ScreenJob
    from akmw.backends.arkrogue.screen.ledger import Ledger
    from akmw.backends.arkrogue.screen.receipt import folder
    from akmw.backends.arkrogue.screen.spec import Requests
    from akmw.backends.arkrogue.screen.worker import PROTOCOL

    trial, ref = pair
    version = dict(VERSION, stage_table_sha256="e" * 64)
    runtime = dict(version, materials={"manifest_sha256": "d" * 64})
    ledger = Ledger(trial.parent / "cases")
    info = ledger.create(
        [dict(id="right", plan=PLAN), dict(id="bad", plan=dict(PLAN, seed=-1))],
        Requests(None, 1, dict(horizon=2), None),
        dict(record="full", retries=1, batch=64, runtime=runtime, policy_id=None),
    )
    job = ScreenJob(ledger, info)
    ticket = ledger.claim(1, uuid4().hex)
    work = folder(job.path, ticket)
    work.mkdir(parents=True)
    worker = dict(version, pid=29, batch=64, muted=True, fast_opening=True)
    execution = job.path / "workers" / ticket["worker"] / "execution.json"
    execution.parent.mkdir(parents=True)
    write(execution, worker)
    record = json.loads((ref / "record.json").read_bytes())
    record["input"] = dict(
        stage=dict(id=PLAN["stage"]),
        operators=PLAN["operators"],
        rune_packages=[dict(id="base")],
        roguelike=dict(seed=17),
        material_version=VERSION["material"],
        source_manifest_sha256="d" * 64,
    )
    write(work / "record.json", record)
    copyfile(ref / "frames.jsonl", work / "frames.jsonl")
    state = json.loads((ref / "events.jsonl").read_bytes())["state"]
    state.update(
        step_batch=64, diagnostics_enabled=False, is_playing=True, paused=True, stepping=False
    )
    name = "player-29-387-1.json"
    _lines(
        work / "events.jsonl",
        [
            dict(kind="opening", state=dict(state, frame=0, cost=0)),
            dict(kind="sample", target=2, state=state),
            dict(
                kind="finish",
                stop=dict(kind="horizon", at=2),
                frame=2,
                outcome="user_ended",
                record=name,
                drive_seconds=0.5,
            ),
        ],
    )
    write(
        work / "done.json",
        dict(
            worker=worker,
            schema=PROTOCOL,
            token=ticket["token"],
            digest=ticket["digest"],
            record=name,
            seconds=1,
            sha256={p.name: sha256(p) for p in work.iterdir()},
        ),
    )
    job._commit(SimpleNamespace(install=None), ticket)
    return job, work


def test_screen_fork_uses_archived_proof_without_export(pair, screen_reference, capsys):
    trial, _ = pair
    job, work = screen_reference
    report = job.verify_fork(trial, ["right"])
    assert report["verification_passed"] and report["independent_match"]
    assert report["certification_eligible"] is False
    assert report["screen_references"]["attempts"] == [work.name]
    assert not (work / "summary.json").exists()
    args = ["--project-root", str(trial.parent), "sim", "verify-fork", "trial"]
    assert main([*args, "--job", "cases", "--ids", "right"]) == 0
    assert json.loads(capsys.readouterr().out) == report
    assert main([*args, "--job", "cases"]) == 2
    assert main([*args, "--against", "ref", "--ids", "right"]) == 2


def test_screen_fork_rejects_missing_or_unplayed_ids(pair, screen_reference):
    trial, _ = pair
    job, _ = screen_reference
    for ids in ([], ["right", "missing"], ["bad"], ["right", "right"]):
        with pytest.raises(ValueError):
            job.verify_fork(trial, ids)
    job.info["record"] = "summary"
    with pytest.raises(ValueError, match="full"):
        job.verify_fork(trial, "right")


@pytest.mark.parametrize("name", ["frames.jsonl", "events.jsonl", "record.json"])
def test_screen_fork_rechecks_selected_files(pair, screen_reference, name):
    trial, _ = pair
    job, work = screen_reference
    assert job.verify_fork(trial, "right")["verification_passed"]
    path = work / name
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(AKMWError, match="evidence changed"):
        job.verify_fork(trial, "right")


def test_screen_fork_requires_matching_worker(pair, screen_reference):
    trial, _ = pair
    job, _ = screen_reference
    for file in (trial / "report.json", trial / "slot-1/execution.json"):
        _replace(file, lambda r: r.update(player_sha256="f" * 64))
    report = job.verify_fork(trial, "right")
    assert report["reference_events_match"] and report["reference_endpoints_match"]
    assert not report["verification_passed"] and not report["reference_runtime_match"]
    assert report["branches"][0]["runtime_mismatches"] == ["player_sha256"]


def test_screen_fork_reuses_one_case_and_binds_actual_actions(screen_reference):
    from akmw.backends.arkrogue.rewind import _check_plans, _screen_controls

    job, work = screen_reference
    paths, controls, names = _screen_controls(job, ["right", "right"])
    assert paths == [work, work] and len(controls) == 1 and names == ["right", "right"]
    _check_plans([PLAN, PLAN], 1, 2, paths, controls=controls)
    changed = dict(PLAN, actions=[dict(at=1, kind="skill", target="caster")])
    with pytest.raises(AKMWError, match="Invalid reference plan"):
        _check_plans([PLAN, changed], 1, 2, paths, controls=controls)


def test_standard_references_also_bind_the_stage_database():
    from pathlib import Path

    from akmw.backends.arkrogue.rewind import _check_plans

    plan = dict(PLAN, runes=[])
    case = Path("ordinary")
    for table in ("f" * 64, None):
        summary = dict(frame=2, runtime=dict(VERSION, stage_table_sha256=table))
        controls = {case: (summary, plan)}
        versions = _check_plans([plan], 1, 2, [case], controls=controls)
        assert versions[case]["stage_table_sha256"] == table
