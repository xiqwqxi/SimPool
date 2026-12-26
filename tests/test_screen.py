"""Offline queue, guard, retry and evidence invariants. No Player required."""

import json
import sqlite3
import threading
from collections import Counter
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from akmw.backends.arkrogue import ScreenJob, SimPool, screen
from akmw.backends.arkrogue.screen.ledger import Ledger
from akmw.backends.arkrogue.screen.receipt import _journal, _retain, _status
from akmw.backends.arkrogue.screen.spec import (
    Options,
    Requests,
    at_frame,
    decide,
    first_leak,
    frame_gate,
    hp_below,
    unit_left,
)
from akmw.backends.arkrogue.screen.worker import PROTOCOL, verify_identity
from akmw.cli.screen import _candidates
from akmw.contracts.errors import AKMWError

# Synthetic inputs. No game files or Player are used by these tests.
TARGET = "test_operator"
PLAN = dict(
    stage="level_recalrune_01-01",
    runes=["test_a", "test_b"],
    seed=3,
    operators=[dict(id=TARGET)],
    actions=[dict(at=120, kind="deploy", target=TARGET, row=1, col=2, dir=0)],
    checkpoints=[150],
)


def queue(tmp_path, items, name="batch", retries=1, record="summary", runtime=None):
    validator = Requests(None, 1, dict(horizon=11000), None)
    ledger = Ledger(tmp_path / name)
    info = ledger.create(
        items,
        validator,
        dict(record=record, retries=retries, batch=64, runtime=runtime or {}, policy_id=None),
    )
    return ScreenJob(ledger, info)


def test_warm_plans_do_not_starve_the_head_or_bypass_retries(tmp_path):
    other = dict(PLAN, stage="level_recalrune_02-04")
    job = queue(tmp_path, [other, *[dict(PLAN, seed=i) for i in range(9)]])
    key = uuid4().hex
    previous = job.ledger.claim(1, key, previous=PLAN)
    assert previous["index"] == 1
    for index in range(2, 8):
        current = job.ledger.claim(1, key, previous=previous["task"]["plan"])
        assert current["index"] == index
    first = job.ledger.claim(1, key, previous=previous["task"]["plan"])
    assert first["index"] == 0
    job.ledger.fail(first, "retry", 1)
    assert job.ledger.claim(2, uuid4().hex, previous=PLAN)["index"] == 0
    assert job.ledger.claim(1, key)["index"] == 8
    assert job.ledger.claim(2, uuid4().hex)["index"] == 9
    assert job.ledger.claim(2, key, previous=PLAN) is None


def test_queue_creation_and_input_errors(tmp_path):
    invalid = dict(id="bad", plan=dict(PLAN, seed=-1))
    with pytest.raises(ValueError, match="Duplicate"):
        queue(tmp_path, [invalid, invalid])
    with pytest.raises(ValueError, match="id"):
        queue(tmp_path, [dict(plan=PLAN, id=True)])
    with pytest.raises(ValueError, match="No screen candidates"):
        queue(tmp_path, [])
    assert not (tmp_path / "batch").exists()
    path = tmp_path / "mixed.jsonl"
    path.write_bytes(b"\xef\xbb\xbf{\n\xff\n\n" + json.dumps(PLAN).encode())
    items = list(_candidates(tmp_path, SimpleNamespace(plans=[], input=path.name)))
    job = queue(tmp_path, [*items, invalid, dict(seed=float("nan"))])
    assert job.status()["counts"] == {"pending": 1, "invalid": 4}
    assert job.result("bad")["certification_eligible"] is False
    assert job.request(2)["plan"]["stage"] == PLAN["stage"]
    assert job.result("1")["error"].endswith("line 2")
    assert job.verify()["verified_battles"] == 0
    with pytest.raises(FileExistsError):
        queue(tmp_path, [PLAN])
    with pytest.raises(AKMWError):
        ScreenJob.open(tmp_path, "../escape")


def test_prepare_allows_same_frame_policy_and_rejects_spurious_conditions():
    validator = Requests(None, 1, dict(horizon=11000, observe=[89, 90]), lambda *_: None)
    source = dict(plan=PLAN, decide_at=[87, 86, 87])
    task = validator.prepare(0, source)
    assert task["decide_at"] == [86, 87]
    assert task["plan"]["checkpoints"][:2] == [89, 90]
    assert PLAN["checkpoints"][0] != 89
    same = validator.prepare(1, dict(plan=PLAN, decide_at=[PLAN["actions"][0]["at"]]))
    assert same["decide_at"] == [120] and same["plan"]["actions"] == PLAN["actions"]
    for data in [
        dict(stop_when=[dict(first_leak(), at=1)]),
        dict(stop_when=[dict(first_leak(), value=0)]),
        dict(stop_when=[unit_left("x"), unit_left("y")]),
        dict(stop_when=[at_frame(5, {"test": "absent"})]),
        dict(stop_when=[at_frame(9, hp_below(TARGET, 10))], horizon=8),
        dict(horizon=50, decide_at=[50]),
        dict(horizon=True),
        dict(observe=[False]),
    ]:
        with pytest.raises(ValueError):
            Options.model_validate(data)


def test_ordered_gates_policy_and_copy():
    state = {
        "frame": 60,
        "life_point": 5,
        "cost": 4,
        "remaining_enemies": 70,
        "characters": [dict(id=TARGET, hp=50, skill_ready=True)],
    }
    conditions = [
        ({"test": "absent", "target": "missing"}, 0),
        ({"test": "not_ready", "target": "missing"}, False),
        (hp_below(TARGET, 51), 50),
        ({"test": "life_below", "value": 6}, 5),
        ({"test": "cost_below", "value": 5}, 4),
        ({"test": "remaining_above", "value": 69}, 70),
    ]
    for rule, value in conditions:
        gate = at_frame(60, rule)
        task = dict(decide_at=[60], stop_when=[gate, at_frame(60, hp_below(TARGET, 100))])
        assert decide(dict(task=task), state, None) == {
            "stop": dict(kind="gate", rule=gate, observed=value)
        }
    task = dict(
        decide_at=[60],
        stop_when=[at_frame(60, hp_below("missing", 999)), at_frame(60, hp_below(TARGET, 50))],
    )
    assert frame_gate(task, state) is None
    ticket = dict(id="p", task=task)

    def control(name, snapshot):
        assert name == "p"
        snapshot["characters"].clear()
        return dict(kind="retreat", target=TARGET, instance_uid=32)

    assert decide(ticket, state, control)["action"]["instance_uid"] == 32
    assert len(state["characters"]) == 1
    assert decide(ticket, state, lambda *_: None) == {}
    assert decide(ticket, state, lambda *_: {"stop": "done"})["stop"]["kind"] == "policy"
    for cmd in [
        "invalid",
        {"stop": ""},
        {"at": 61, "kind": "skill", "target": TARGET},
        {"kind": "skill", "target": TARGET, "instance_uid": 1},
        {"kind": "retreat", "target": TARGET, "instance_uid": True},
    ]:
        assert decide(ticket, state, lambda *_: cmd)["stop"]["kind"] == "policy_error"
    assert decide(ticket, state, lambda *_: 1 / 0)["stop"]["kind"] == "policy_error"


def test_first_event_is_exact_and_settlement_has_precedence():
    task = dict(stop_when=[first_leak(), unit_left(TARGET)])
    trace = dict(last=12, exits=[{"frame": 12}], departed=[{"frame": 12, "target": TARGET}])
    stop = dict(kind="enemy_exit", at=12)
    record = dict(outcome="user_ended")
    assert _status(stop, record, task, trace) == "stopped"
    assert _status(None, dict(outcome="lose"), task, trace) == "lost"
    with pytest.raises(AKMWError):
        _status(stop, dict(outcome="lose"), task, trace)
    with pytest.raises(AKMWError):
        _status(stop, record, task, dict(trace, last=13))
    with pytest.raises(AKMWError):
        _status(stop, record, task, dict(trace, exits=[]))
    with pytest.raises(AKMWError):
        _status(dict(kind="unit_left", target=TARGET, at=12), record, task, trace)


def test_summary_probe_can_only_be_elided_after_a_real_noop():
    state = dict(
        pid=7,
        session=4,
        stage_id="s",
        observed_seed=3,
        step_batch=64,
        diagnostics_enabled=False,
        is_playing=True,
        paused=True,
        stepping=False,
        pending_ops=0,
    )
    record = dict(pid=7, session=4, outcome="user_ended")
    worker = dict(pid=7, batch=64, selective_witness=True)
    task = dict(
        plan=dict(stage="s", seed=3, actions=[], checkpoints=[]),
        horizon=9,
        stop_when=[],
        decide_at=[5],
    )
    rows = [
        dict(kind="opening", state=dict(state, frame=5)),
        dict(kind="sample", target=5, state=dict(state, frame=5)),
        dict(kind="decision", at=5, decision={}),
        dict(kind="sample", target=9, state=dict(state, frame=9)),
        dict(kind="finish", frame=9, outcome="user_ended", stop=dict(kind="horizon", at=9)),
    ]
    assert _journal(rows, task, record, worker, summary=True)[1] == []
    with pytest.raises(AKMWError):
        _journal(rows, task, record, worker)
    with pytest.raises(AKMWError):
        _journal(rows, task, record, dict(pid=7, batch=64), summary=True)
    task["plan"]["checkpoints"] = [6]
    with pytest.raises(AKMWError):
        _journal(rows, task, record, worker, summary=True)
    task["plan"]["checkpoints"] = []
    action = dict(kind="retreat", target=TARGET, at=5)
    rows[2]["decision"] = dict(action=action)
    rows.insert(
        3, dict(kind="submit", action=action, receipt=dict(pid=7, queued=True, char_id=TARGET))
    )
    with pytest.raises(AKMWError):
        _journal(rows, task, record, worker, summary=True)
    rows[4:4] = [
        dict(kind="sample", target=6, state=dict(state, frame=6)),
        dict(kind="effect", at=5, frame=6, effect="removed"),
    ]
    assert _journal(rows, task, record, worker, summary=True)[1][0]["effect"] == "removed"


def test_witness_before_guard_and_lost_sample():
    action = dict(kind="retreat", target=TARGET, at=40)
    plan = dict(stage="s", seed=3, actions=[action], checkpoints=[41])
    task = dict(plan=plan, horizon=100, stop_when=[unit_left(TARGET)], decide_at=[])
    state = dict(
        pid=7,
        session=4,
        stage_id="s",
        observed_seed=3,
        step_batch=64,
        diagnostics_enabled=False,
        is_playing=True,
        paused=True,
        stepping=False,
        pending_ops=0,
    )
    record = dict(pid=7, session=4, outcome="user_ended")
    end = dict(state, frame=41, screen_hit="unit_left")
    rows = [
        dict(kind="opening", state=dict(state, frame=5)),
        dict(kind="sample", target=40, state=dict(state, frame=40)),
        dict(kind="submit", action=action, receipt=dict(pid=7, queued=True, char_id=TARGET)),
        dict(kind="sample", target=41, state=end),
        dict(kind="effect", at=40, frame=41, effect="departed"),
        dict(
            kind="finish",
            frame=41,
            outcome="user_ended",
            stop=dict(kind="unit_left", at=41, target=TARGET),
        ),
    ]
    worker = dict(pid=7, batch=64)
    terminal, actions, samples = _journal(rows, task, record, worker)
    assert actions[0]["effect"] == "departed" and samples == [end] and terminal == end
    for i in (1, 2, 3, 4):
        with pytest.raises(AKMWError):
            _journal(rows[:i] + rows[i + 1 :], task, record, worker)
    bad = deepcopy(rows)
    bad[3]["state"]["session"] = 5
    with pytest.raises(AKMWError):
        _journal(bad, task, record, worker)


def test_recover_published_once_and_requeue_incomplete(tmp_path, monkeypatch):
    job = queue(tmp_path, [PLAN, PLAN])
    one, two = [job.ledger.claim(i, uuid4().hex) for i in (1, 2)]
    for t in (one, two):
        screen.folder(job.path, t).mkdir()
    (screen.folder(job.path, one) / "done.json").write_text("{}")
    seen = []

    def commit(pool, ticket, identity=None):
        seen.append(ticket["token"])
        job.ledger.commit(ticket, dict(status="lost"))

    monkeypatch.setattr(job, "_commit", commit)
    job._recover(None)
    job._recover(None)
    assert seen == [one["token"]]
    assert job.status()["attempts"] == {"committed": 1, "interrupted": 1}
    assert job.result("0")["attempt"] == one["token"]
    assert job.status()["counts"] == {"pending": 1, "lost": 1}
    with pytest.raises(ValueError, match="Stale"):
        job.ledger.commit(two, dict(status="lost"))
    retry = job.ledger.claim(1, uuid4().hex)
    assert retry["index"] == two["index"] and retry["token"] != two["token"]
    job.ledger.fail(retry, "timeout", 0)
    assert job.result("1")["status"] == "error" and job.result("1")["failures"] == 1
    job.ledger.validate(job.info)
    assert list(job.ledger.results(job.ledger.watermark())) == []


@pytest.mark.parametrize("missing", ["execution", "record"])
def test_recover_damaged_receipt_isolated_and_retry_limited(tmp_path, monkeypatch, missing):
    pool = fake_pool(tmp_path, monkeypatch)
    runtime = dict(material="m", player_sha256="p", table_sha256="t", stage_table_sha256="s")
    job = queue(tmp_path, [PLAN, PLAN], runtime=runtime)
    worker = dict(runtime, pid=7, muted=True, batch=64)

    def publish(slot, *, execution=True, **result):
        ticket = job.ledger.claim(slot, uuid4().hex)
        attempt = screen.folder(job.path, ticket)
        attempt.mkdir()
        done = attempt / "done.json"
        if not result:
            done.write_bytes(b"{")
        else:
            directory = job.path / "workers" / ticket["worker"]
            directory.mkdir()
            if execution:
                (directory / "execution.json").write_text(json.dumps(worker))
            receipt = dict(
                schema=PROTOCOL,
                token=ticket["token"],
                digest=ticket["digest"],
                worker=worker,
                **result,
            )
            done.write_text(json.dumps(receipt))
        return done

    broken = publish(1)
    publish(2, invalid="bad input")
    job._recover(pool)
    assert job.status()["counts"] == {"pending": 1, "invalid": 1}
    assert job.result("1")["error"] == "bad input"
    retry = publish(
        1,
        execution=missing != "execution",
        record="player-7-1-1.json",
        sha256={"record.json": "abc"},
    )
    job._recover(pool)
    job._recover(pool)
    assert job.status()["attempts"] == {"failed": 2, "committed": 1}
    assert job.result("0")["status"] == "error" and job.result("0")["failures"] == 2
    code = "FileNotFoundError" if missing == "execution" else "TRACE_GAP"
    assert code in job.result("0")["error"]
    assert broken.read_bytes() == b"{" and retry.exists()
    assert job.verify()["verified_worker_receipts"] == 1


@pytest.mark.parametrize(
    "error",
    [
        AKMWError("VERSION_MISMATCH", "changed build"),
        AKMWError("CAPABILITY_UNAVAILABLE", "missing guard"),
        AKMWError("PATH_UNSAFE", "unsafe path"),
        PermissionError("unreadable slot"),
        sqlite3.OperationalError("read-only ledger"),
    ],
)
def test_recover_preserves_claim_on_environment_or_ledger_error(tmp_path, monkeypatch, error):
    job = queue(tmp_path, [PLAN], retries=0)
    ticket = job.ledger.claim(1, uuid4().hex)
    path = screen.folder(job.path, ticket)
    path.mkdir()
    (path / "done.json").write_bytes(b"{}")

    def fail(*args, **kwargs):
        raise error

    if isinstance(error, sqlite3.Error):
        monkeypatch.setattr(screen, "verify", lambda *a, **k: ({"status": "lost"}, []))
        monkeypatch.setattr(job.ledger, "commit", fail)
    else:
        monkeypatch.setattr(screen, "verify", fail)
    with pytest.raises(type(error)) as caught:
        job._recover(SimpleNamespace(install=None))
    assert caught.value is error
    assert job.status()["attempts"] == {"running": 1}
    assert job.ledger.outstanding() == [ticket]


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM attempts",
        "DELETE FROM receipts",
        "UPDATE tasks SET name='changed'",
        "UPDATE tasks SET task='{}'",
        "UPDATE receipts SET result='{}'",
        "UPDATE attempts SET state='running'",
        "UPDATE attempts SET slot=2",
        "UPDATE job SET info='{}'",
    ],
)
def test_detect_ledger_damage(tmp_path, sql):
    job = queue(tmp_path, [PLAN])
    job.ledger.commit(job.ledger.claim(1, uuid4().hex), dict(status="lost"))
    job.ledger.validate(job.info)
    with job.ledger.transaction(write=True) as db:
        db.execute(sql)
    with pytest.raises((ValueError, KeyError)):
        job.ledger.validate(job.info)


def test_lost_ack_adopts_completed_case_and_never_reuses_the_worker(tmp_path, monkeypatch):
    job = queue(tmp_path, [PLAN])
    ticket = job.ledger.claim(1, uuid4().hex)
    directory = screen.folder(job.path, ticket)
    directory.mkdir()
    events = []

    def broken(ticket):
        raise BrokenPipeError

    worker = SimpleNamespace(
        run=broken, identity={"pid": 5}, close=lambda force: events.append(force)
    )
    with pytest.raises(BrokenPipeError):
        job._attempt(None, worker, ticket)
    (directory / "done.json").write_text("{}")
    monkeypatch.setattr(job, "_commit", lambda p, t, i: events.append((t, i)))
    assert job._attempt(None, worker, ticket) is False
    assert events == [True, True, (ticket, worker.identity)]


def fake_pool(tmp_path, monkeypatch, count=2):
    monkeypatch.setattr(screen, "runtime", lambda *_: {})
    pool = object.__new__(SimPool)
    pool._submission = threading.Lock()
    pool.install = SimpleNamespace(state=lambda n: tmp_path / f"slot-{n}")
    pool.root = tmp_path
    pool.workers = count
    pool.recycle = 3
    pool.batch = 64
    pool._current = None
    return pool


def test_automatic_step_limit_keeps_normal_sessions_and_archived_limits(tmp_path, monkeypatch):
    from akmw.backends.arkrogue import ArkRogueEvaluator

    monkeypatch.setattr(
        ArkRogueEvaluator,
        "from_project",
        lambda *args, **kwargs: SimpleNamespace(installation=None),
    )
    monkeypatch.setattr(screen, "runtime", lambda *_: {})
    monkeypatch.setattr(SimPool, "_start", lambda self, job, **kwargs: job)
    pool = SimPool(tmp_path)
    assert pool.submit([PLAN], out="fast").info["batch"] == 256
    assert pool.submit([PLAN], out="normal", fast_opening=False).info["batch"] == 64
    assert pool._batch_for(False) == 64
    custom = SimPool(tmp_path, batch=32)
    assert custom.submit([PLAN], out="explicit").info["batch"] == 32
    assert pool.resume("explicit").info["batch"] == 32
    with pytest.raises(AKMWError, match="original Player"):
        custom.resume("fast")
    with pytest.raises(ValueError, match="above 64"):
        SimPool(tmp_path, batch=256).submit([PLAN], out="bad", fast_opening=False)


def test_concurrent_stop_leases_retries_and_resume(tmp_path, monkeypatch):
    started = threading.Barrier(3, timeout=10)
    release = threading.Event()
    attempts = Counter()
    instances = Counter()

    class FakeWorker:
        def __init__(self, pool, job, slot):
            self.key = uuid4().hex
            self.identity = {"pid": slot}
            self.count = 0

        def run(self, ticket):
            i = ticket["index"]
            attempts[i] += 1
            if i in (0, 1):
                started.wait()
                assert release.wait(10)
            if i == 5 and attempts[i] == 1 or i == 8:
                raise TimeoutError("injected")
            self.count += 1
            instances[self.key] += 1
            return self.identity

        def close(self, force=False):
            pass

    def commit(job, pool, ticket, identity):
        job.ledger.commit(ticket, dict(status="lost"))

    monkeypatch.setattr(screen, "Worker", FakeWorker)
    monkeypatch.setattr(ScreenJob, "_commit", commit)
    plans = [PLAN] * 145
    with fake_pool(tmp_path, monkeypatch) as pool:
        job = pool.submit(plans, out="live")
        try:
            started.wait()
            monitor = ScreenJob.open(tmp_path, "live")
            assert monitor.status()["counts"]["running"] == 2
            assert monitor.status()["phase"] == "running"
            with pytest.raises(AKMWError) as error:
                fake_pool(tmp_path, monkeypatch).resume("live")
            assert error.value.code == "LEASE_BUSY"
            monitor.stop()
        finally:
            release.set()
        assert job.wait()["phase"] == "paused"
        assert job.status()["finished"] == 2
        resumed = pool.resume("live")
        cases = list(resumed.results())
        assert len(cases) == 143
        assert resumed.wait()["counts"] == {"lost": 144, "error": 1}
        assert resumed.result("8")["failures"] == 2
        assert {k: v for k, v in attempts.items() if v != 1} == {5: 2, 8: 2}
        assert max(instances.values()) == 3
        again = pool.resume("live")
        assert list(again.results()) == []
        assert len(list(again.results(history=True))) == 145
        assert again.wait()["attempts"] == {"committed": 144, "failed": 3}
        pool.batch = 16
        with pytest.raises(AKMWError, match="original Player"):
            pool.resume("live")


@pytest.mark.parametrize("mode", ["full", "summary", "recovery", "failed", "damaged"])
def test_live_cleanup_requires_durable_receipt_and_intact_full_archive(tmp_path, monkeypatch, mode):
    from akmw.backends.arkrogue.runtime import sha256
    from akmw.backends.arkrogue.screen import receipt

    pool = fake_pool(tmp_path, monkeypatch)
    runtime = dict(
        material="m",
        player_sha256="p",
        table_sha256="t",
        stage_table_sha256="s",
        materials=dict(manifest_sha256="a"),
    )
    full = mode != "summary"
    job = queue(tmp_path, [PLAN], runtime=runtime, record="full" if full else "summary")
    ticket = job.ledger.claim(1, uuid4().hex)
    work = screen.folder(job.path, ticket)
    execution = job.path / "workers" / ticket["worker"]
    records = pool.install.state(1) / "records"
    for directory in (work, execution, records):
        directory.mkdir(parents=True)
    worker = dict(runtime, pid=7, muted=True, batch=64)
    (execution / "execution.json").write_text(json.dumps(worker))
    frozen = dict(
        stage=dict(id=PLAN["stage"]),
        roguelike=dict(seed=PLAN["seed"]),
        rune_packages=[dict(id=rune) for rune in PLAN["runes"]],
        operators=PLAN["operators"],
        material_version="m",
        source_manifest_sha256="a",
    )
    native = records / "player-7-8-1.json"
    frames = native.with_suffix(".events.jsonl")
    events = work / "events.jsonl"
    native.write_text(
        json.dumps(dict(input=frozen, pid=7, session=1, outcome="lose", snapshot_sha256="s"))
    )
    frames.write_bytes(b"frames")
    events.write_text(
        json.dumps(dict(state=dict(frame=0), stop=None, record=native.name, drive_seconds=1))
    )
    digests = {
        key: sha256(path)
        for key, path in (
            ("record.json", native),
            ("frames.jsonl", frames),
            ("events.jsonl", events),
        )
    }
    done = dict(
        schema=PROTOCOL,
        token=ticket["token"],
        digest=ticket["digest"],
        worker=worker,
        seconds=1,
        record=native.name,
        sha256=digests,
    )
    (work / "done.json").write_text(json.dumps(done))
    terminal = dict(life_point=0, remaining_enemies=1)
    monkeypatch.setattr(receipt, "_journal", lambda *a, **kw: (terminal, [], []))
    monkeypatch.setattr(receipt, "standard_observation", lambda *a: {})
    monkeypatch.setattr(
        receipt, "scan", lambda *a, **kw: dict(first=0, last=1, counts=dict(frame=2))
    )
    commit = job.ledger.commit

    def checked_commit(ticket, result):
        assert native.exists() and frames.exists() and events.exists()
        if mode == "failed":
            raise sqlite3.OperationalError("interrupted")
        commit(ticket, result)
        if mode == "damaged":
            (work / "frames.jsonl").write_bytes(b"changed")

    monkeypatch.setattr(job.ledger, "commit", checked_commit)
    if mode == "failed":
        with pytest.raises(sqlite3.OperationalError):
            job._commit(pool, ticket, worker)
        assert native.exists() and frames.exists() and events.exists()
        return
    job._commit(pool, ticket, None if mode == "recovery" else worker)
    keep = mode in ("damaged", "recovery")
    assert native.exists() == frames.exists() == keep
    assert (
        (work / "record.json").exists()
        == (work / "frames.jsonl").exists()
        == events.exists()
        == full
    )
    if mode == "damaged":
        with pytest.raises(AKMWError, match="Screen evidence changed"):
            job.verify()
    else:
        assert job.verify()["verified_battles"] == int(full)


def test_worker_identity_file_digest_and_export(tmp_path):
    runtime = dict(
        material="m", player_sha256="p", table_sha256="t", stage_table_sha256="s", driver_sha256="d"
    )
    info = dict(runtime=runtime, batch=64, guards=True)
    good = dict(runtime, batch=64, pid=1, muted=True, guards=True)
    verify_identity(good, info)
    for key in good:
        with pytest.raises(AKMWError):
            verify_identity(dict(good, **{key: None}), info)
    source = tmp_path / "record"
    target = tmp_path / "archive"
    source.write_bytes(b"test")
    from akmw.backends.arkrogue.runtime import sha256

    _retain(source, target, sha256(source))
    target.write_bytes(b"changed")
    with pytest.raises(AKMWError):
        _retain(source, target, sha256(source))
    job = queue(tmp_path, [PLAN] * 4)
    for status, uid, effect in (
        ("won", None, 1),
        ("stopped", None, 1),
        ("won", 5, 1),
        ("lost", None, 0),
    ):
        ticket = job.ledger.claim(1, uuid4().hex)
        action = dict(kind="retreat", target=TARGET, at=123)
        if uid:
            action["instance_uid"] = uid
        job.ledger.commit(
            ticket,
            dict(status=status, submitted=1, witnessed=effect, actions=[dict(action=action)]),
        )
    assert job.replay_plan("0")["actions"] == [dict(kind="retreat", target=TARGET, at=123)]
    for name in ("1", "2", "3"):
        with pytest.raises(ValueError):
            job.replay_plan(name)


def test_pruning_is_opt_in_and_preserves_the_exact_boundary(tmp_path, monkeypatch):
    plan = dict(PLAN, actions=[], checkpoints=[])

    def case(at, **extra):
        return dict(plan=dict(plan, actions=[dict(PLAN["actions"][0], at=at)]), **extra)

    items = [
        case(700),
        *(case(i) for i in range(701, 825)),
        case(500),
        case(499),
        dict(plan=dict(plan, seed=31)),
        case(700, observe=[500]),
        case(700, horizon=9000),
        case(700, stop_when=[first_leak()]),
    ]
    pool = fake_pool(tmp_path, monkeypatch, 1)
    with pytest.raises(ValueError, match="static plans"):
        pool.submit([], out="unused", prune=True, policy=lambda *_: None, policy_id="1")

    def run(job, pool, slot):
        while ticket := job.ledger.claim(slot, uuid4().hex, job.prefixes):
            result = dict(status="lost", frame=500, submitted=0, witnessed=0)
            job.ledger.commit(ticket, result)
            if job.prefixes is not None:
                job.prefixes.add(ticket, result)
            if ticket["index"] == 0:
                job.stop()

    monkeypatch.setattr(ScreenJob, "_run_slot", run)
    with pool:
        job = pool.submit(items, out="prune", prune=True)
        assert job.wait()["finished"] == 1
        resumed = pool.resume("prune")
        assert resumed.wait()["counts"] == {"lost": 7, "pruned": 124}
        assert resumed.status()["attempts"] == {"committed": 7}
        assert all(
            "outcome" not in item and "attempt" not in item and item["source"]["index"] == 0
            for item in resumed.results()
            if item["status"] == "pruned"
        )
        with pytest.raises(ValueError):
            resumed.replay_plan(1)
        no = pool.resume("prune")
        assert list(no.results()) == []
        ordinary = pool.submit(items[:4], out="fresh")
        assert ordinary.wait()["finished"] == 1
        assert pool.resume("fresh").wait()["attempts"] == {"committed": 4}
    from akmw.backends.arkrogue.screen.spec import digest, encode

    bad = resumed.result(1)
    bad["source"]["through"] -= 1
    with resumed.ledger.transaction(write=True) as db:
        db.execute("UPDATE receipts SET result=?,hash=? WHERE idx=1", (encode(bad), digest(bad)))
    with pytest.raises(ValueError, match="prefix"):
        resumed.ledger.validate(resumed.info)


def test_no_pruning_from_win_error_policy_or_ambiguous_effect():
    from akmw.backends.arkrogue.screen.prefix import PrefixIndex

    task = Requests(None, 1, dict(horizon=11000), None).prepare(0, PLAN)
    ticket = dict(task=task, id="1", index=1, token="t")
    index = PrefixIndex()
    entry = dict(frame=500, submitted=1, witnessed=1)
    for status in (
        "won",
        "horizon",
        "policy_error",
        "error",
        "invalid",
        "pruned",
        "missed_opening",
    ):
        assert index.add(ticket, dict(entry, status=status)) is None
    assert index.add(ticket, dict(entry, status="stopped", stop=dict(kind="policy"))) is None
    assert index.add(ticket, dict(entry, status="lost", witnessed=0)) is None
    assert index.match(task) is None
    index.add(ticket, dict(entry, status="rejected"))
    assert index.match(task)["through"] == 500
    assert index.match(dict(task, decide_at=[800])) is None
    changed = deepcopy(task)
    changed["plan"]["actions"][0]["at"] += 1
    assert index.match(changed) is None
    changed = deepcopy(task)
    changed["plan"]["runes"].reverse()
    assert index.match(changed) is None


def test_policy_deadline_is_bounded_and_a_late_answer_is_ignored():
    import time

    from akmw.backends.arkrogue.screen.worker import run_policy

    release = threading.Event()
    limit = threading.BoundedSemaphore()
    try:
        with pytest.raises(TimeoutError):
            run_policy(lambda *_: release.wait(5), limit, time.monotonic() + 0.02, "a", {})
        with pytest.raises(RuntimeError, match="Previous"):
            run_policy(lambda *_: None, limit, time.monotonic() + 1, "b", {})
    finally:
        release.set()
    assert limit.acquire(timeout=2)
    limit.release()
    assert run_policy(lambda *_: "c", limit, time.monotonic() + 2, "c", {}) == "c"


def test_failed_cases_do_not_disable_a_healthy_slot(tmp_path, monkeypatch):
    class WorkerWithBadInputs:
        def __init__(self, pool, job, slot):
            self.key = uuid4().hex
            self.identity = None
            self.count = 0

        def run(self, ticket):
            self.identity = {"pid": 1}
            if ticket["index"] < 4:
                raise RuntimeError("case failed after handshake")
            self.count += 1
            return self.identity

        def close(self, force=False):
            pass

    def accept(job, pool, ticket, identity):
        job.ledger.commit(ticket, dict(status="horizon"))

    monkeypatch.setattr(screen, "Worker", WorkerWithBadInputs)
    monkeypatch.setattr(ScreenJob, "_commit", accept)
    with fake_pool(tmp_path, monkeypatch, count=1) as pool:
        job = pool.submit([PLAN] * 6, out="bad-cases", retries=1)
        assert [row["status"] for row in job.results()] == ["error"] * 4 + ["horizon"] * 2
        assert job.wait()["attempts"] == {"failed": 8, "committed": 2}
        assert job.status()["phase"] == "complete"


def test_persistent_boot_failure_preserves_remaining_work(tmp_path, monkeypatch):
    def unavailable(worker, ticket):
        assert worker.identity is None
        raise TimeoutError("engine failed to start")

    monkeypatch.setattr(screen.Worker, "run", unavailable)
    with pytest.raises(AKMWError) as failure:
        with fake_pool(tmp_path, monkeypatch, count=1) as pool:
            job = pool.submit([PLAN] * 4, out="boot", retries=1)
            job.wait()
    assert failure.value.code == "BACKEND_LOST"
    job = ScreenJob.open(tmp_path, "boot")
    assert job.status()["phase"] == "paused"
    assert job.status()["counts"] == {"pending": 4}
    assert job.status()["attempts"] == {"failed": 1, "interrupted": 1}
    assert list(job.results(history=True)) == []


def test_window_uses_one_retained_case_and_requires_the_original_frames(tmp_path, capsys):
    from akmw.backends.arkrogue.runtime import sha256
    from akmw.cli.main import main

    job = queue(tmp_path, [PLAN, PLAN], record="full")
    ticket = job.ledger.claim(1, uuid4().hex)
    directory = "attempts/" + ticket["token"]
    path = job.path / directory / "frames.jsonl"
    path.parent.mkdir()
    path.write_text(
        '{"kind":"frame","frame":1}\n{"kind":"enemy_born","frame":6}\n',
        encoding="utf8",
    )
    job.ledger.commit(
        ticket,
        dict(
            status="lost",
            frame=19,
            outcome="lose",
            directory=directory,
            sha256={path.name: sha256(path)},
        ),
    )
    job.ledger.commit(job.ledger.claim(1, uuid4().hex), dict(status="invalid", error="input"))
    args = ["--project-root", str(tmp_path), "sim", "window", "batch", "--at", "2", "--id", "0"]
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == job.rewind_window(0, at=2)
    assert result["through"] == 5 and result["frames"] == 3
    assert result["barrier"] == dict(kind="enemy_born", frame=6)
    assert main(args[:-2] + ["6", "2", "5"] + args[-2:]) == 0
    batch = json.loads(capsys.readouterr().out)
    assert batch == job.rewind_windows(0, iter([2, 6, 2, 5]))
    assert [r["through"] for r in batch] == [5, 18, 5, None]
    assert batch[0] == result == batch[2]
    with pytest.raises(ValueError, match="positive"):
        job.rewind_windows(0, [2, True])
    with pytest.raises(ValueError, match="played case"):
        job.rewind_window(1, at=2)
    path.write_bytes(b"")
    with pytest.raises(AKMWError, match="archive changed"):
        job.rewind_window(0, at=2)
    other = queue(tmp_path, [PLAN], name="short")
    other.ledger.commit(other.ledger.claim(1, uuid4().hex), dict(status="horizon"))
    with pytest.raises(ValueError, match="recorded in full"):
        other.rewind_window(0, at=2)


def test_screen_stats_overlap_pause_and_non_battles(tmp_path, monkeypatch):
    from akmw.backends.arkrogue.screen.timing import coverage

    assert coverage([]) is None
    assert coverage([(50, 49)]) is None
    assert coverage([(5, 8), (1, 3), (2, 4), (1, 2)]) == 6
    job = queue(tmp_path, [PLAN, PLAN, PLAN, PLAN, PLAN])
    assert job.stats()["battles"] == 0
    assert job.stats()["worker_time"]["other_pct"] is None
    a, b = uuid4().hex, uuid4().hex
    for i, (start, finish) in enumerate(((1, 5), (2, 6), (50, 55), (80, 100), (102, 120))):
        monkeypatch.setattr(screen.ledger.time, "time", lambda: start)
        ticket = job.ledger.claim(1 + i % 2, a if i % 2 == 0 else b)
        monkeypatch.setattr(screen.ledger.time, "time", lambda: finish)
        if i == 3:
            job.ledger.commit(ticket, dict(status="invalid", error="input"))
        elif i == 4:
            job.ledger.fail(ticket, "worker timeout", 0)
        else:
            job.ledger.commit(
                ticket,
                dict(
                    status="horizon",
                    stage="s",
                    seconds=2 + i,
                    drive_seconds=1 + i,
                    trace={"counts": {"frame": 100}},
                ),
            )
    result = job.stats()
    assert result["battles"] == 3
    assert result["workers"] == result["slots"] == 2
    assert result["active_seconds"] == 10
    assert result["battles_per_active_minute"] == 18
    assert result["frames"] == 300
    times = dict(total_s=9, drive_s=6, other_s=3, other_pct=33.33)
    assert result["worker_time"] == times
    assert result["stages"]["s"] == dict(
        battles=3,
        frames=300,
        worker_time=times,
        worker_p50_s=3,
        worker_p95_s=4,
        drive_p50_s=2,
        other_p50_s=1,
    )


def test_screen_worker_time_weights_seconds_across_stages():
    from akmw.backends.arkrogue.screen.timing import report

    def case(stage, seconds, drive):
        ticket = dict(token=stage, slot=1, worker="a", started=1, finished=2)
        result = dict(
            stage=stage,
            status="won",
            slot=1,
            attempt=stage,
            seconds=seconds,
            drive_seconds=drive,
            trace={"counts": {"frame": 10}},
        )
        return ticket, result

    result = report([case("short", 1, 0), case("long", 9, 8), case("zero", 0, 0)])
    assert result["worker_time"] == dict(total_s=10, drive_s=8, other_s=2, other_pct=20)
    assert result["stages"]["long"]["worker_time"]["other_pct"] == 11.11
    assert result["stages"]["zero"]["worker_time"]["other_pct"] is None
    for duration in (-1, 0.9, float("inf")):
        with pytest.raises(ValueError, match="Invalid battle timing"):
            report([case("bad", duration, 1)])


def test_resident_pool_reuses_compatible_processes_and_releases_leases(tmp_path, monkeypatch):
    from akmw.cli.main import main

    pool = fake_pool(tmp_path, monkeypatch, count=1)
    pool.keep_alive = True
    pool.install.repo = tmp_path
    keys = ("player_sha256", "material", "table_sha256", "stage_table_sha256")
    materials = {k: k for k in keys}
    monkeypatch.setattr(screen, "runtime", lambda *_: materials)
    with pytest.raises(ValueError, match="with block"):
        pool.submit([PLAN], out="outside")
    with pool, pytest.raises(AKMWError) as error:
        pool.submit([PLAN], out="no-support")
    assert error.value.code == "CAPABILITY_UNAVAILABLE"
    assert not (tmp_path / "no-support").exists()

    marker = tmp_path / "src/arkrogue/experiments/screen_pool.py"
    marker.parent.mkdir(parents=True)
    marker.touch()
    starts, closes = [], []

    def launch(worker, ticket):
        if worker.process is None:
            starts.append(worker)
            worker.process = SimpleNamespace(poll=lambda: None)
            worker.identity = dict(
                materials,
                pid=len(starts),
                batch=64,
                muted=True,
                guards=True,
                fast_opening=worker.job.info["fast_opening"],
                aligned_clock=worker.job.info["aligned_clock"],
            )
            worker.started = 1
        worker.directory.mkdir()
        worker.bound = True
        worker.count += 1
        return worker.identity

    def close(worker, *, force=False):
        if worker.process:
            closes.append((worker.identity["pid"], force))
            worker.process = None

    def accept(job, pool, ticket, identity):
        job.ledger.commit(ticket, dict(status="horizon", pid=identity["pid"]))

    monkeypatch.setattr(screen.Worker, "run", launch)
    monkeypatch.setattr(screen.Worker, "close", close)
    monkeypatch.setattr(ScreenJob, "_commit", accept)

    def one(name, fast=True):
        job = pool.submit([PLAN], out=name, fast_opening=fast)
        assert job.wait()["phase"] == "complete"
        return job.result("0")["pid"]

    with pool:
        assert one("first") == 1
        first = next((tmp_path / "first/workers").glob("*/worker.json"))
        receipt = first.read_bytes()
        assert json.loads(receipt)["returned_to_pool"] is True
        assert starts[0].job is starts[0].directory is None
        starts[0]._log(b"idle")
        assert not (first.parent / "worker.log").exists()
        assert main(["--project-root", str(tmp_path), "sim", "status", "first"]) == 0
        with pytest.raises(AKMWError) as error:
            other = fake_pool(tmp_path, monkeypatch, count=1)
            other.submit([PLAN], out="conflict")
        assert error.value.code == "LEASE_BUSY"
        monkeypatch.setattr(screen, "runtime", lambda *_: materials)
        assert one("second") == 1
        second = next((tmp_path / "second/workers").glob("*/worker.json"))
        assert first.parent.name != second.parent.name
        assert first.read_bytes() == receipt
        assert json.loads(second.read_bytes())["cases"] == 1
        assert json.loads(second.read_bytes())["process_cases"] == 2
        assert one("third") == 1 and closes == [(1, False)]
        assert one("fourth") == 2
        assert one("normal", False) == 3 and closes[-1] == (2, False)
        starts[2].process.poll = lambda: 123
        assert one("stale", False) == 4 and closes[-1] == (3, True)
    assert closes[-1] == (4, False)
    assert pool._resident is pool._current is None
    with pool:
        assert one("reopened") == 5
    assert closes[-1] == (5, False)


def test_resident_worker_rejects_wrong_receipt_or_acknowledgement(tmp_path, monkeypatch):
    pool = fake_pool(tmp_path, monkeypatch)
    job = queue(tmp_path, [PLAN])
    worker = screen.Worker(pool, job, 1)
    worker.identity = {"pid": 7}
    calls = []

    def send(**message):
        calls.append(message)
        (worker.directory / "execution.json").write_text('{"pid":8}', encoding="utf8")

    monkeypatch.setattr(worker, "send", send)
    monkeypatch.setattr(
        worker, "read", lambda _: dict(event="bound", key=worker.key, worker=worker.identity)
    )
    with pytest.raises(RuntimeError, match="acknowledgement"):
        worker._bind(0)
    assert calls == [dict(cmd="bind", pid=7, directory=str(worker.directory))]
    assert not worker.bound


def test_worker_rejects_non_object_protocol_messages(tmp_path, monkeypatch):
    worker = screen.Worker(fake_pool(tmp_path, monkeypatch), queue(tmp_path, [PLAN]), 1)
    for line in (b"null", b"[]", b'"unexpected"', b"42"):
        worker.inbox.put(line)
        with pytest.raises(RuntimeError, match="JSON object"):
            worker.read(0)
    worker.inbox.put(b'{"event":"closed"}')
    assert worker.read(0) == {"event": "closed"}


def test_simpool_fork_isolates_trial_and_reserves_only_selected_slot(tmp_path, monkeypatch):
    from akmw.cli.main import parser
    from akmw.sim import skill_times, verify_fork

    assert callable(skill_times) and callable(verify_fork)
    cli = parser()
    opts = ["fork", "plan", "--at", "12", "--through", "30", "--out", "trial"]
    for prefix in (["sim"], ["arkrogue"]):
        parsed = cli.parse_args(["--project-root", str(tmp_path), *prefix, *opts])
        assert parsed.operation == "fork" and parsed.slot == 1
    args = cli.parse_args(
        ["--project-root", ".", "sim", "verify-fork", "trial", "--against", "ref"]
    )
    assert args.operation == "verify-fork" and args.against == [Path("ref")]

    pool = fake_pool(tmp_path, monkeypatch)
    other = fake_pool(tmp_path, monkeypatch)

    def experiment(evaluator, plans, **options):
        assert evaluator.root == tmp_path and evaluator.installation is pool.install
        assert plans == [PLAN] and options["slot"] == 2 and options["batch"] == 64
        assert options["references"] == [tmp_path / "ref"]
        with pytest.raises(ValueError, match="busy"):
            pool.submit([PLAN], out="reentrant")
        with other._slot_lock(1):
            with pytest.raises(AKMWError) as conflict:
                other.fork([PLAN], out="conflict", at=12, through=30, slot=2)
        assert conflict.value.code == "LEASE_BUSY"
        return dict(control_passed=True, certification_eligible=False)

    monkeypatch.setattr("akmw.backends.arkrogue.rewind.fork", experiment)
    with pytest.raises(ValueError):
        pool.fork([PLAN], out="bad", at=12, through=30, slot=3)
    result = pool.fork(iter([PLAN]), out="test", at=12, through=30, slot=2, references=["ref"])
    assert result["control_passed"] and not result["certification_eligible"]
    assert not (tmp_path / "reentrant").exists()
    with other._slot_lock(2):
        pass


def test_resident_pool_fork_keeps_other_slot_warm(tmp_path, monkeypatch):
    from contextlib import ExitStack
    from unittest.mock import Mock

    pool = fake_pool(tmp_path, monkeypatch)
    pool.keep_alive = True
    pool.install.repo = tmp_path
    marker = tmp_path / "src/arkrogue/experiments/screen_pool.py"
    marker.parent.mkdir(parents=True)
    marker.touch()
    first, second = Mock(), Mock()
    first.process.poll.return_value = None

    def reject(*args, **kwargs):
        raise AKMWError("SNAPSHOT_INCOMPATIBLE", "Unsupported window")

    monkeypatch.setattr("akmw.backends.arkrogue.rewind.fork", reject)
    with pool, ExitStack() as locks:
        pool._lock_slots(2, locks)
        pool._resident.update({1: first, 2: second})
        with pytest.raises(AKMWError, match="Unsupported window"):
            pool.fork([PLAN], out="trial", at=12, through=30)
        first.close.assert_called_once_with(force=False)
        second.close.assert_not_called()
        assert pool._resident == {2: second}
    second.close.assert_called_once_with()
