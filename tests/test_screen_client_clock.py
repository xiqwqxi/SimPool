"""The full Unity loop has a distinct queue, Player and evidence identity."""

from types import SimpleNamespace

import pytest

from akmw.application.confirmation import confirm_wins
from akmw.backends.arkrogue import ArkRogueEvaluator, SimPool, screen
from akmw.backends.arkrogue.rewind import _screen_controls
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
