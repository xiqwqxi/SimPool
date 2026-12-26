"""The full Unity loop has a distinct queue, Player and evidence identity."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from akmw.application.confirmation import confirm_wins
from akmw.backends.arkrogue import ArkRogueEvaluator, SimPool, screen
from akmw.backends.arkrogue.rewind import _screen_controls
from akmw.backends.arkrogue.runtime import write
from akmw.backends.arkrogue.screen import spec, worker
from akmw.backends.arkrogue.trace import standard_observation
from akmw.cli.main import parser
from akmw.contracts.errors import AKMWError

PLAN = dict(stage="main_a", seed=3, operators=[dict(id="actor")], actions=[])
RUNTIME = dict(material="m", player_sha256="p", table_sha256="t", stage_table_sha256="s")


@pytest.fixture
def pool(tmp_path, monkeypatch):
    install = SimpleNamespace(
        state=lambda _: tmp_path, repo=tmp_path, table=tmp_path / "table", client="", interpreter=""
    )
    monkeypatch.setattr(
        ArkRogueEvaluator, "from_project", lambda *a, **kw: SimpleNamespace(installation=install)
    )
    monkeypatch.setattr(screen, "runtime", lambda *_: RUNTIME)
    monkeypatch.setattr(SimPool, "_start", lambda self, job, **kwargs: job)
    monkeypatch.setattr(spec, "load_catalog", lambda _: {})
    monkeypatch.setattr(spec, "level_index", lambda _: {})
    monkeypatch.setattr(spec, "validate_indexed", lambda *_: [])
    return SimPool(tmp_path)


def test_client_clock_submission_and_recovery(pool):
    other = dict(PLAN, stage="level_recalrune_01-01", runes=["r"])
    job = pool.submit([PLAN, other], out="check", client_clock=True)
    assert job.info["client_clock"] is job.info["fast_opening"] is True
    assert job.info["aligned_clock"] is False
    assert job.info["batch"] == 1
    assert job.request("0")["plan"]["stage"] == PLAN["stage"]
    assert job.result("1")["status"] == "invalid"
    assert "standard stages only" in job.result("1")["error"]
    assert pool.resume("check").info == job.info
    assert SimPool(pool.root, batch=1).resume("check").info == job.info
    with pytest.raises(AKMWError, match="original Player"):
        SimPool(pool.root, batch=2).resume("check")
    with pytest.raises(ValueError, match="Client clock"):
        pool.resume("check", confirm=True)
    with pytest.raises(ValueError, match="Client clock"):
        confirm_wins(pool.root, job, audit_only=True)
    with pytest.raises(ValueError, match="Client clock"):
        _screen_controls(job, ["0"])
    assert pool.submit([PLAN], out="ordinary").info["batch"] == 256


@pytest.mark.parametrize(("fast", "batch"), [(True, 256), (False, 64)])
def test_default_clock_handles_mixed_jobs_and_confirmation(pool, fast, batch):
    special = dict(PLAN, stage="level_recalrune_01-01", runes=["r"])
    job = pool.submit([PLAN, special], fast_opening=fast, out="mix", confirm=True)
    assert job.info["aligned_clock"] and not job.info["client_clock"]
    assert job.info["batch"] == batch
    assert job.status()["counts"] == {"pending": 2}
    assert pool.resume("mix", confirm=True).info == job.info
    current = dict(RUNTIME, pid=1, batch=batch, fast_opening=fast, muted=True, aligned_clock=True)
    worker.verify_identity(current, job.info)
    with pytest.raises(AKMWError, match="aligned clock"):
        worker.verify_identity(dict(current, aligned_clock=False), job.info)
    assert standard_observation(special, {}, {}, current) is None
    with pytest.raises(AKMWError, match="Unexpected standard"):
        standard_observation(special, {"standard": {}}, {}, current)


@pytest.mark.parametrize("fields", [{}, {"aligned_clock": False}])
def test_legacy_jobs_remain_readable_without_mixing_clocks(pool, monkeypatch, fields):
    job = pool.submit([PLAN], out="legacy")
    settings = {k: v for k, v in job.info.items() if k != "aligned_clock"}
    old = screen.ScreenJob(job.ledger, dict(settings, **fields))
    identity = dict(RUNTIME, pid=9, batch=256, fast_opening=True, muted=True)
    worker.verify_identity(identity, old.info)
    monkeypatch.setattr(screen.ScreenJob, "open", lambda *args: old)
    with pytest.raises(AKMWError, match="original Player"):
        pool.resume("legacy")


def test_native_process_clock_and_standard_receipt(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "vendor/arkrogue/src"))
    from arkrogue.experiments.standard import verify_clock, verify_standard

    aligned = "experiment_aligned_clock_v1\n"
    client = "experiment_client_clock_v1\n"
    assert verify_clock(aligned) is True
    assert verify_clock(client, client_clock=True) is False
    assert verify_clock("", rewind=True) is False
    for log, options in (
        ("", {}),
        (client, {}),
        (aligned, {"rewind": True}),
        (aligned + client, {"client_clock": True}),
    ):
        with pytest.raises(RuntimeError, match="clock"):
            verify_clock(log, **options)
    stage = dict(id="a", level_id="l", standard={"diff_group": 0}, difficulty=1)
    receipt = dict(
        stage_id="a",
        level_id="l",
        diff_group=0,
        difficulty=1,
        final_difficulty=1,
        mode="DEFAULT",
        game_tag="default",
        aligned_clock=True,
        deterministic=True,
    )
    verify_standard(stage, receipt, aligned_clock=True)
    for change in (dict(aligned_clock=False), dict(client_clock=True), dict(deterministic=False)):
        with pytest.raises(RuntimeError):
            verify_standard(stage, dict(receipt, **change), aligned_clock=True)
    with pytest.raises(RuntimeError):
        verify_standard(stage, receipt)


def test_summary_cannot_drop_aligned_clock_or_determinism(pool):
    job = pool.submit([PLAN], out="small")
    ticket = job.ledger.claim(1, "a" * 32)
    work = screen.folder(job.path, ticket)
    execution = job.path / "workers" / ticket["worker"]
    work.mkdir(parents=True)
    execution.mkdir(parents=True)
    identity = dict(RUNTIME, pid=7, muted=True, batch=256, fast_opening=True, aligned_clock=True)
    write(execution / "execution.json", identity)
    common = dict(worker=identity, seconds=1, sha256={})
    write(
        work / "done.json",
        dict(
            common,
            schema=worker.PROTOCOL,
            token=ticket["token"],
            digest=ticket["digest"],
            record="player-7-8-1.json",
        ),
    )
    entry = dict(
        common,
        stage=PLAN["stage"],
        seed=PLAN["seed"],
        session=1,
        status="won",
        outcome="win",
        stop=None,
        frame=1,
        actions=[],
        submitted=0,
        witnessed=0,
        trace=dict(first=0, last=1, counts=dict(frame=2)),
        standard=dict(aligned_clock=True, deterministic=True),
    )
    screen.verify_summary(job.path, job.info, ticket, entry, {})
    for key in ("aligned_clock", "deterministic"):
        altered = dict(entry, standard={k: v for k, v in entry["standard"].items() if k != key})
        with pytest.raises(AKMWError, match="clock"):
            screen.verify_summary(job.path, job.info, ticket, altered, {})


def test_reject_conflicting_clock_options_before_creating_queue(pool):
    command = ["--project-root", ".", "sim", "start", "plan.json", "--out", "out", "--client-clock"]
    assert parser().parse_args(command).client_clock is True
    with pytest.raises(SystemExit):
        parser().parse_args([*command, "--normal-opening"])
    for settings in (dict(fast_opening=False), dict(confirm=True)):
        with pytest.raises(ValueError, match="Client clock"):
            pool.submit([PLAN], out="bad", client_clock=True, **settings)
    with pytest.raises(ValueError, match="batch=1"):
        SimPool(pool.root, batch=32).submit([PLAN], out="bad", client_clock=True)
    assert not (pool.root / "bad").exists()


def test_worker_clock_is_not_inherited_or_reused_across_modes(pool, monkeypatch):
    job = pool.submit([PLAN], out="loop", client_clock=True)
    current = dict(RUNTIME, pid=12, batch=1, muted=True, fast_opening=True, client_clock=True)
    legacy = {k: v for k, v in current.items() if k != "client_clock"}
    old_job = {k: v for k, v in job.info.items() if k != "client_clock"}
    worker.verify_identity(legacy, old_job)
    worker.verify_identity(current, job.info)
    for player, info in ((legacy, job.info), (current, old_job)):
        with pytest.raises(AKMWError, match="client clock"):
            worker.verify_identity(player, info)

    def capture(*args, env, **kwargs):
        captured.append(env.get("ARKROGUE_CLIENT_CLOCK"))
        raise InterruptedError

    captured = []
    monkeypatch.setattr(worker.subprocess, "Popen", capture)
    monkeypatch.setenv("ARKROGUE_CLIENT_CLOCK", "unexpected")
    for item in (job, pool.submit([PLAN], out="default")):
        with pytest.raises(InterruptedError):
            worker.Worker(pool, item, 1).start()
    assert captured == ["1", None]


def test_client_clock_requires_native_stage_readback():
    table = "1" * 64
    stage = dict(
        id="main_a",
        level_id="level_a",
        node_type=0,
        difficulty=1,
        code="A",
        name="test",
        standard=dict(diff_group=0, stage_type="MAIN", table_sha256=table),
    )
    receipt = dict(
        stage_id="main_a",
        level_id="level_a",
        mode="DEFAULT",
        game_tag="default",
        diff_group=0,
        difficulty=1,
        final_difficulty=1,
        deterministic=False,
        client_clock=True,
    )
    plan = dict(PLAN, runes=[])
    opening = dict(stage_id="main_a", observed_seed=3, life_point=3, cost=10, character_limit=7)
    record = dict(input=dict(stage=stage, roguelike=dict(seed=3)), standard=receipt)
    identity = dict(stage_table_sha256=table, client_clock=True, batch=1, fast_opening=True)
    assert standard_observation(plan, record, opening, identity)["client_clock"] is True
    for changed in (dict(client_clock=False), dict(batch=2), dict(fast_opening=False)):
        with pytest.raises(AKMWError):
            standard_observation(plan, record, opening, dict(identity, **changed))
    with pytest.raises(AKMWError):
        standard_observation(
            plan, dict(record, standard=dict(receipt, deterministic=True)), opening, identity
        )
    receipt.pop("client_clock")
    with pytest.raises(AKMWError):
        standard_observation(plan, record, opening, identity)
