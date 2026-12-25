"""Exercise an entire confirmation queue without an installed Player or a live slot."""

import json
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace

import pytest
from filelock import FileLock, Timeout

from akmw.application import confirmation as flow
from akmw.backends.arkrogue import ScreenJob
from akmw.backends.arkrogue.screen.spec import digest
from akmw.contracts.errors import AKMWError


def _read(path):
    return json.loads(path.read_bytes())


def _write(path, obj):
    path.write_bytes(json.dumps(obj).encode())


class Job:
    """The methods of a verified ScreenJob that are consumed by the flow."""

    replay_plan = ScreenJob.replay_plan

    def __init__(self, root, record="summary"):
        self.path = root / "screen"
        self.path.mkdir()
        self.info = dict(
            job="a" * 32,
            record=record,
            runtime=dict(
                material="v",
                player_sha256="1" * 64,
                table_sha256="2" * 64,
                stage_table_sha256="3" * 64,
                materials=dict(manifest_sha256="4" * 64),
            ),
        )
        self.phase = "complete"
        self.rows = {}
        self.tasks = {}

    def add(self, name, *, seed=10, horizon=50, status="won", actions=None, decide_at=()):
        orders = [dict(kind="skill", at=10, target="char_a")] if actions is None else actions
        plan = dict(
            stage="stage_x",
            seed=seed,
            runes=[],
            operators=[dict(id="char_a")],
            checkpoints=[],
            actions=orders,
        )
        task = dict(
            plan=plan, horizon=horizon, decide_at=list(decide_at), stop_when=[], advisories=[]
        )
        self.tasks[name] = task
        row = dict(
            id=name,
            index=len(self.rows),
            stage=plan["stage"],
            seed=seed,
            request_sha256=digest(task),
            certification_eligible=False,
            status=status,
            outcome="win" if status == "won" else "lose",
            stop=None,
            frame=30,
            submitted=len(orders),
            witnessed=len(orders),
            actions=[dict(action=deepcopy(a), effect="skill_state") for a in orders],
        )
        if self.info["record"] == "full":
            row["attempt"] = f"{len(self.rows) + 1:032x}"
            row["directory"] = "attempts/" + row["attempt"]
        self.rows[name] = row
        return row

    def request(self, name):
        return deepcopy(self.tasks[name])

    def result(self, name):
        return deepcopy(self.rows[name])

    def results(self, *, history):
        assert history
        # Workers may finish out of order. Budget selection must follow the input order.
        yield from reversed(deepcopy(list(self.rows.values())))

    def verify(self):
        return dict(
            phase=self.phase,
            finished=len(self.rows),
            total=len(self.rows),
            record=self.info["record"],
        )


class Ordinary:
    """A single local slot. Only the batch writer and battle evidence readers are doubles."""

    def __init__(self, root, job):
        self.root = root
        self.slot = root / "slot"
        self.slot.mkdir()
        self.installation = SimpleNamespace(state=lambda number: self.slot)
        self.runtime = {k: v for k, v in job.info["runtime"].items() if k != "materials"}
        self.runtime.update(player_sha256="5" * 64, manifest_sha256="4" * 64)
        self.calls = []
        self.interrupt = None
        self.outcome = "win"
        self.complete = self.clean = True

    def evaluate_many(self, plans, *, names, out, workers, batch, horizon):
        (plan,), (key,) = plans, names
        assert (workers, batch) == (1, 64)
        assert not out.is_absolute() and out.parent.name == key
        # The screen and ordinary backends must never race for this same slot.
        with pytest.raises(Timeout):
            with FileLock(self.slot / ".screen.lock", timeout=0):
                pytest.fail("ordinary launch did not reserve the slot")
        self.calls.append((plan["seed"], horizon, out))
        attempt = self.root / out
        attempt.mkdir()
        if self.interrupt == "before_report":
            raise InterruptedError("interrupted before report")
        case = attempt / "slot-1" / "00-plan-000"
        case.mkdir(parents=True)
        _write(
            attempt / "report.json",
            dict(
                plan=plan,
                key=key,
                horizon=horizon,
                ordinary=dict(outcome=self.outcome, complete=self.complete, clean=self.clean),
            ),
        )
        if self.interrupt == "after_report":
            raise InterruptedError("interrupted after report")

    def result(self, root, attempt, key, request, ordinary):
        assert root == self.root and ordinary == self.runtime
        data = _read(attempt / "report.json")
        assert data["plan"] == request["plan"] and data["horizon"] == request["horizon"]
        assert data["key"] == key
        return attempt / "slot-1" / "00-plan-000", data["ordinary"]


@pytest.fixture
def flow_case(tmp_path_factory, monkeypatch):
    # Keep even the temporary atomic writes below Windows' path length limit.
    tmp_path = tmp_path_factory.mktemp("q")
    job = Job(tmp_path)
    engine = Ordinary(tmp_path, job)
    monkeypatch.setattr(
        flow, "ArkRogueEvaluator", SimpleNamespace(from_project=lambda root, config: engine)
    )
    monkeypatch.setattr(flow, "_ordinary_identity", lambda installation: engine.runtime)
    monkeypatch.setattr(flow, "_result", engine.result)
    monkeypatch.setattr(
        flow,
        "compare_replay",
        lambda case, replay, path, row: dict(matches=row.get("agree", True), independent=True),
    )

    def run(**options):
        defaults = dict(ids=None, config=None, limit=None, audit_only=False, retry_incomplete=False)
        return flow._run(tmp_path, job, **(defaults | options))

    return job, engine, run


@pytest.mark.parametrize("record", ["full", "summary"])
def test_group_by_executed_plan_and_horizon(tmp_path, record):
    job = Job(tmp_path, record)
    job.add("first")
    job.add("copy")
    job.add("longer", horizon=60)
    job.add("policy", actions=[], decide_at=[10]).update(
        actions=job.result("first")["actions"], submitted=1, witnessed=1
    )
    job.add("lost", status="lost")
    job.add("invalid", status="invalid")
    job.add("short", actions=[dict(kind="skill", at=40, target="char_a")]).update(
        submitted=0, witnessed=0, actions=[]
    )
    job.add("uncertain")["witnessed"] = 0
    job.add("missing-effect")["actions"][0]["effect"] = None
    job.add("session", actions=[dict(kind="retreat", target="char_a", at=10)])["actions"][0][
        "action"
    ]["instance_uid"] = 7
    groups, excluded = flow._groups(job)
    assert [[r["id"] for r in rows] for _, rows in groups.values()] == [
        ["first", "copy", "policy"],
        ["longer"],
    ]
    assert excluded == [
        dict(id="short", reason="unreached_script"),
        dict(id="uncertain", reason="unwitnessed"),
        dict(id="missing-effect", reason="unwitnessed"),
        dict(id="session", reason="session_local_action"),
    ]


def test_confirmation_retains_script_and_same_frame_decision_in_order(tmp_path):
    job = Job(tmp_path)
    row = job.add("combo", decide_at=[10])
    request, reason = flow._candidate(job, row)
    assert reason is None and request["plan"]["actions"] == [row["actions"][0]["action"]]
    row["actions"].append(
        dict(action=dict(kind="retreat", at=10, target="char_a"), effect="removed")
    )
    row.update(submitted=2, witnessed=2)
    request, reason = flow._candidate(job, row)
    assert reason is None
    assert [a["kind"] for a in request["plan"]["actions"]] == ["skill", "retreat"]
    row["actions"].reverse()
    with pytest.raises(ValueError, match="original requests"):
        flow._candidate(job, row)


@pytest.mark.parametrize("fault", ["request", "stage", "replacement", "certification", "mode"])
def test_inconsistent_winner_stops_before_launch(flow_case, fault):
    job, engine, run = flow_case
    row = job.add("winner")
    if fault == "request":
        job.tasks["winner"]["horizon"] += 1
    if fault == "stage":
        row["stage"] = "wrong"
    if fault == "replacement":
        row["actions"][0]["action"]["at"] += 1
    if fault == "certification":
        row["certification_eligible"] = True
    if fault == "mode":
        job.info["record"] = "full"
    with pytest.raises((AKMWError, ValueError)):
        run()
    assert not engine.calls


def test_only_completed_jobs_and_winning_ids(flow_case):
    job, engine, run = flow_case
    job.add("loss", status="lost")
    job.phase = "paused"
    with pytest.raises(ValueError):
        run()
    job.phase = "complete"
    with pytest.raises(ValueError):
        run(ids={"loss"})
    assert not engine.calls
    result = run()
    assert result["screen_wins"] == result["confirmed"] == result["launched"] == 0


def test_budget_duplicates_and_read_only_audit(flow_case):
    job, engine, run = flow_case
    job.add("../../not-a-path")
    job.add("copy")
    job.add("second", seed=20)
    job.add("third", seed=30)
    first = run(limit=1)
    assert (first["screen_wins"], first["unique_plans"], first["confirmed"]) == (4, 3, 1)
    assert first["counts"] == {"confirmed": 1, "pending": 2}
    assert run(ids={"copy", "third"})["launched"] == 1
    final = run(limit=1)
    assert final["confirmed"] == 3 and final["natural_seed_verified"] is False
    assert [seed for seed, _, _ in engine.calls] == [10, 30, 20]
    assert all(path.is_relative_to("screen/confirmation") for _, _, path in engine.calls)
    assert run()["launched"] == 0
    folder = job.path / "confirmation"

    def stamps():
        return {f: (f.stat().st_mtime_ns, f.read_bytes()) for f in folder.rglob("*") if f.is_file()}

    before = stamps()
    assert run(audit_only=True)["launched"] == 0
    assert stamps() == before and len(engine.calls) == 3


def test_interruption_requires_explicit_retry_and_new_folder(flow_case):
    job, engine, run = flow_case
    job.add("winner")
    engine.interrupt = "before_report"
    with pytest.raises(InterruptedError):
        run()
    engine.interrupt = None
    waiting = run()
    assert waiting["counts"] == {"interrupted": 1} and waiting["launched"] == 0
    assert run(retry_incomplete=True)["confirmed"] == 1
    assert [path.name for _, _, path in engine.calls] == ["run-0001", "run-0002"]
    assert run(retry_incomplete=True)["launched"] == 0


def test_finished_report_recovered_without_a_second_launch(flow_case):
    job, engine, run = flow_case
    job.add("winner")
    engine.interrupt = "after_report"
    with pytest.raises(InterruptedError):
        run()
    seal = (engine.root / engine.calls[0][-1]).parent / "receipt.json"
    with pytest.raises(AKMWError):
        run(audit_only=True)
    assert not seal.exists()
    restored = run()
    assert restored["launched"] == 0 and restored["confirmed"] == 1
    assert seal.is_file() and len(engine.calls) == 1


@pytest.mark.parametrize("fault", ["order", "report", "receipt", "source", "population", "index"])
def test_damaged_history_never_replayed_or_resealed(flow_case, fault):
    job, engine, run = flow_case
    row = job.add("winner")
    first = run()
    attempt = engine.root / engine.calls[0][-1]
    seal = attempt.parent / "receipt.json"
    index = engine.root / first["index"]
    if fault == "order":
        _write(attempt.parent / "order.json", {})
    if fault == "report":
        path = attempt / "report.json"
        path.write_bytes(path.read_bytes() + b"\n")
    if fault == "receipt":
        _write(seal, {})
    if fault == "source":
        row["frame"] += 1
    if fault == "population":
        job.add("new", seed=27)
    if fault == "index":
        value = _read(index)
        value["groups"][0]["status"] = "pending"
        _write(index, value)
    before = (seal.read_bytes(), index.read_bytes())
    with pytest.raises(AKMWError):
        run(retry_incomplete=True)
    assert before == (seal.read_bytes(), index.read_bytes()) and len(engine.calls) == 1


@pytest.mark.parametrize(
    ("outcome", "complete", "clean", "agree", "status"),
    [
        ("lose", False, False, False, "not_reproduced"),
        ("win", False, True, True, "incomplete_axis"),
        ("win", True, False, True, "won_with_loss"),
        ("win", True, True, False, "different"),
    ],
)
def test_screen_win_cannot_certify_an_ordinary_result(
    flow_case, outcome, complete, clean, agree, status
):
    job, engine, run = flow_case
    job.add("winner")["agree"] = agree
    engine.outcome, engine.complete, engine.clean = outcome, complete, clean
    result = run()
    assert result["counts"] == {status: 1} and result["confirmed"] == 0
    assert run(retry_incomplete=True)["launched"] == 0


def test_one_ordinary_verdict_per_distinct_source(flow_case):
    job, engine, run = flow_case
    job.add("a")
    job.add("b")["agree"] = False
    result = run()
    assert result["counts"] == {"different": 1}
    (group,) = _read(engine.root / result["index"])["groups"]
    assert [row["status"] for row in group["comparisons"]] == ["confirmed", "different"]
    assert len(engine.calls) == 1


def test_wrong_game_data_rejected_before_execution(flow_case):
    job, engine, run = flow_case
    job.add("candidate")
    engine.runtime["manifest_sha256"] = "b" * 64
    with pytest.raises(AKMWError, match="matching game data"):
        run()
    assert not engine.calls and not (job.path / "confirmation/runtime.json").exists()


def test_busy_slot_does_not_consume_an_attempt(flow_case):
    job, engine, run = flow_case
    job.add("candidate")
    with FileLock(engine.slot / ".screen.lock", timeout=0):
        with pytest.raises(Timeout):
            run()
    assert not engine.calls
    assert run()["confirmed"] == 1
    assert engine.calls[0][-1].name == "run-0001"


def test_public_wrapper_reopens_and_reserves_job(flow_case, monkeypatch):
    job, engine, _ = flow_case
    job.add("7")
    path = job.path / "owner.lock"
    job.ledger = SimpleNamespace(lock=FileLock(path, timeout=0), confirming=nullcontext)
    opened = []

    def load(root, name):
        opened.append((root, name))
        return job

    monkeypatch.setattr(ScreenJob, "open", staticmethod(load))
    with FileLock(path, timeout=0):
        with pytest.raises(AKMWError) as exc:
            flow.confirm_wins(engine.root, "screen")
    assert exc.value.code == "LEASE_BUSY"
    assert not engine.calls
    assert flow.confirm_wins(engine.root, "screen", ids=7)["confirmed"] == 1
    assert flow.confirm_wins(engine.root, "screen", audit_only=True)["launched"] == 0
    assert opened == [(engine.root, "screen")] * 3
    assert len(engine.calls) == 1


@pytest.mark.parametrize(
    "options",
    [
        dict(limit=True),
        dict(limit=0),
        dict(ids=[]),
        dict(audit_only=True, retry_incomplete=True),
        dict(audit_only=True, ids=["x"]),
    ],
)
def test_bad_options_never_open_a_job(tmp_path, options):
    with pytest.raises(ValueError):
        flow.confirm_wins(tmp_path, "not-created", **options)


def test_missing_published_seal_is_not_recovered_as_a_crash(flow_case):
    job, engine, run = flow_case
    job.add("winner")
    result = run()
    assert len(result["confirmed_cases"]) == 1
    seal = (engine.root / engine.calls[0][-1]).parent / "receipt.json"
    seal.rename(seal.with_suffix(".moved"))
    with pytest.raises(AKMWError, match="receipt missing"):
        run(retry_incomplete=True)
    assert not seal.exists() and len(engine.calls) == 1


def test_interrupted_attempt_missing_must_not_relaunch(flow_case):
    job, engine, run = flow_case
    job.add("winner")
    engine.interrupt = "before_report"
    with pytest.raises(InterruptedError):
        run()
    engine.interrupt = None
    assert run()["counts"] == {"interrupted": 1}
    attempt = engine.root / engine.calls[0][-1]
    attempt.rename(attempt.with_name("moved"))
    for retry in [False, True]:
        with pytest.raises(AKMWError, match="attempt is missing"):
            run(retry_incomplete=retry)
    assert len(engine.calls) == 1


def test_explicit_config_cannot_claim_another_build(flow_case):
    job, engine, run = flow_case
    job.add("winner")
    assert run()["confirmed"] == 1
    original = engine.runtime["player_sha256"]
    engine.runtime["player_sha256"] = "6" * 64
    with pytest.raises(AKMWError, match="archived build"):
        run(config="other.json")
    engine.runtime["player_sha256"] = original
    assert run(config="original.json")["ordinary_player_sha256"] == original
    assert len(engine.calls) == 1


def test_damaged_later_group_blocks_earlier_pending_dispatch(flow_case):
    job, engine, run = flow_case
    job.add("first")
    job.add("second", seed=20)
    assert run(ids={"second"})["launched"] == 1
    seal = (engine.root / engine.calls[0][-1]).parent / "receipt.json"
    _write(seal, {})
    with pytest.raises(AKMWError, match="receipt changed"):
        run()
    assert len(engine.calls) == 1


def test_handoff_stop_prevents_dispatch_of_every_pending_group(flow_case, monkeypatch):
    job, engine, _ = flow_case
    job.add("first")
    job.add("second", seed=20)
    monkeypatch.setattr(ScreenJob, "open", staticmethod(lambda root, path: job))
    calls = []
    report = flow.confirm_handoff(
        engine.root,
        job.path,
        config=None,
        limit=None,
        dispatch=lambda name: calls.append(name) or False,
    )
    assert calls == ["first"] and not engine.calls
    assert report["counts"] == {"pending": 2}
