"""Synthetic wave journals. No installation, Player, or saved run is needed."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from akmw.backends.arkrogue.runtime import sha256, write
from akmw.backends.arkrogue.wave import read_rejection, run_wave
from akmw.contracts.errors import AKMWError

VERSION = dict(player_sha256="a" * 64, material="build", table_sha256="b" * 64)
ACTIONS = [
    dict(at=2, kind="skill", target="caster"),
    dict(at=3, kind="deploy", target="guard", row=1, col=2, dir=3),
]
PLAN = dict(
    stage="level_recalrune_02-04",
    seed=8,
    runes=["base"],
    operators=[{"id": "guard"}],
    actions=ACTIONS,
)


def _lines(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")


def _slot(wave, index, plan, rejected):
    stem = f"plan-{index:03}"
    slot = wave / f"slot-{index + 1}"
    case = slot / f"00-{stem}"
    case.mkdir(parents=True)
    pid = 17 + index
    write(wave / f"{stem}.json", dict(plan, checkpoints=[]))
    write(slot / "execution.json", dict(pid=pid, plans=[stem], **VERSION))
    write(slot / "worker.json", dict(return_code=int(rejected)))
    if rejected:
        state = dict(
            paused=True,
            is_playing=True,
            state="Running",
            pid=pid,
            session=1,
            observed_seed=plan["seed"],
            stage_id=plan["stage"],
            pending_ops=0,
        )
        message = "insufficient_cost: Not enough deployment cost for guard"
        rows = [
            dict(kind="opening", runes=["base"], actions=ACTIONS, state=dict(state, frame=1)),
            dict(kind="sample", target=2, state=dict(state, frame=2)),
            dict(kind="submit", action=ACTIONS[0], receipt=dict(queued=True)),
            dict(kind="sample", target=3, state=dict(state, frame=3)),
            dict(kind="effect", at=2, frame=3, effect="skill"),
            dict(kind="rejected", action=ACTIONS[1], error=message),
        ]
        _lines(case / "events.jsonl", rows)
        (slot / "worker.log").write_text(
            f"arkrogue.player.dev_control.DevCommandError: {message}\n", encoding="utf8"
        )
    else:
        identity = dict(pid=pid, session=1, snapshot_sha256="c" * 64)
        write(case / "plan.json", dict(plan, checkpoints=[]))
        write(case / "record.json", dict(identity, outcome="win"))
        _lines(
            case / "events.jsonl",
            [
                dict(kind="sample", state=dict(frame=1, life_point=1)),
                dict(kind="finish", outcome="win"),
            ],
        )
        _lines(
            case / "frames.jsonl",
            [
                dict(identity, kind="start", schema="arkrogue-experiment-events-v1", scale=1 << 32),
                dict(kind="frame", frame=1, life=1, cost=0),
                dict(kind="end", first_frame=1, frame=1, frames=1, complete=True, outcome="win"),
            ],
        )
        hashes = {p.name: sha256(p) for p in case.iterdir()}
        write(
            case / "summary.json",
            dict(
                runtime=VERSION,
                pid=pid,
                session=1,
                outcome="win",
                frame=1,
                life=1,
                sha256=hashes,
            ),
        )
    return case


@pytest.fixture
def mixed(tmp_path):
    root = tmp_path / "trial"
    plans = [PLAN, dict(PLAN, seed=10, actions=[])]
    failed = _slot(root, 0, plans[0], True)
    success = _slot(root, 1, plans[1], False)
    write(root / "request.json", dict(workers=2, horizon=6))
    lost = AKMWError("BACKEND_LOST", "See worker.log")
    player = SimpleNamespace(root=tmp_path, evaluate_many=Mock(side_effect=lost))
    return player, plans, failed, success


def test_one_worker_per_plan(mixed):
    player, plans, *_ = mixed
    player.evaluate_many.side_effect = None
    player.evaluate_many.return_value = dict(cases=[dict(directory=k) for k in ("a", "b")])
    assert run_wave(player, plans, out="trial", horizon=6) == [
        dict(directory="a", rejected=None),
        dict(directory="b", rejected=None),
    ]
    player.evaluate_many.assert_called_once_with(plans, out="trial", horizon=6, workers=2)
    for size in (0, 65):
        with pytest.raises(ValueError):
            run_wave(player, [PLAN] * size, out="trial", horizon=6)


def test_rejection_keeps_completed_sibling(mixed):
    player, plans, failed, _ = mixed
    rejection = dict(frame=3, action=ACTIONS[1], error="insufficient_cost")
    assert read_rejection(failed, PLAN) == rejection
    assert run_wave(player, plans, out="trial", horizon=6) == [
        dict(directory="trial/slot-1/00-plan-000", rejected=rejection),
        dict(directory="trial/slot-2/00-plan-001", rejected=None),
    ]
    with pytest.raises(AKMWError):
        read_rejection(failed, dict(PLAN, operators=[{"id": "different"}]))


def test_rejection_exposes_only_the_single_matching_card_at_the_request(mixed):
    _, _, failed, _ = mixed
    path = failed / "events.jsonl"
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    card = dict(cost=19, state="READY", ready_to_spawn=False, respawn_remaining=0)
    sample = rows[-3]["state"]
    sample.update(cost=18, hand=[dict(char_id="other"), dict(char_id="guard", **card)])
    _lines(path, rows)
    assert read_rejection(failed, PLAN)["deployment"] == dict(balance=18, card=card)
    sample["hand"].append(dict(char_id="guard", **card))
    _lines(path, rows)
    assert "deployment" not in read_rejection(failed, PLAN)


def test_driver_skill_check_requires_the_exact_error_and_conflicting_observation(mixed):
    _, _, failed, _ = mixed
    journal = failed / "events.jsonl"
    rows = [json.loads(line) for line in journal.read_bytes().splitlines()]
    action = dict(at=3, kind="skill", target="guard", skill="guard_1")
    plan = dict(PLAN, actions=[ACTIONS[0], action])
    (failed.parent.parent / "plan-000.json").write_text(
        json.dumps(dict(plan, checkpoints=[])), encoding="utf8"
    )
    rows[0]["actions"] = plan["actions"]
    message = "Equipped skill or target mismatch"
    rows[-1].update(action=action, error=message)
    state = rows[-3]["state"]
    state["characters"] = []
    _lines(journal, rows)
    with pytest.raises(AKMWError):
        read_rejection(failed, plan)
    (failed.parent / "worker.log").write_text(f"ValueError: {message}\n", encoding="utf8")
    assert read_rejection(failed, plan) == dict(
        action=action,
        frame=3,
        error="skill_or_target_mismatch",
        origin="driver",
        observed_skills=[],
    )
    state["characters"] = [dict(id="guard", skill_id="guard_1")]
    _lines(journal, rows)
    with pytest.raises(AKMWError):
        read_rejection(failed, plan)
    del state["characters"]
    _lines(journal, rows)
    with pytest.raises(AKMWError):
        read_rejection(failed, plan)


@pytest.mark.parametrize("failed", [True, False])
def test_backend_loss_requires_at_least_one_rejection(tmp_path, failed):
    wave = tmp_path / "wave"
    plans = [dict(PLAN, seed=i, actions=ACTIONS if failed else []) for i in range(2)]
    for i, plan in enumerate(plans):
        _slot(wave, i, plan, failed)
    write(wave / "request.json", dict(workers=2, horizon=6))
    lost = AKMWError("BACKEND_LOST", "See worker.log")
    player = SimpleNamespace(root=tmp_path, evaluate_many=Mock(side_effect=lost))
    if failed:
        result = run_wave(player, plans, out=wave, horizon=6)
        assert [r["rejected"]["frame"] for r in result] == [3, 3]
    else:
        with pytest.raises(AKMWError) as caught:
            run_wave(player, plans, out=wave, horizon=6)
        assert caught.value is lost


@pytest.mark.parametrize(
    "fault",
    [
        "clock",
        "session",
        "pending",
        "opening",
        "action",
        "prefix",
        "partial",
        "transport",
        "sibling",
        "code",
    ],
)
def test_other_faults_propagate_original_failure(mixed, fault):
    player, plans, failed, success = mixed
    events = failed / "events.jsonl"
    rows = [json.loads(line) for line in events.read_bytes().splitlines()]
    if fault == "clock":
        rows[-3]["state"]["frame"] = 2
    elif fault == "session":
        rows[-3]["state"]["session"] = 11
    elif fault == "pending":
        rows[-3]["state"]["pending_ops"] = 1
    elif fault == "opening":
        rows[0]["runes"] = ["other"]
    elif fault == "action":
        rows[-1]["action"]["row"] = 0
    elif fault == "prefix":
        del rows[2]
    elif fault == "partial":
        rows.pop()
    elif fault == "transport":
        (failed.parent / "worker.log").write_text("TimeoutError: pipe lost", encoding="utf8")
    elif fault == "sibling":
        (success / "frames.jsonl").write_bytes(b"")
    elif fault == "code":
        player.evaluate_many.side_effect = AKMWError("VERSION_MISMATCH", "Different Players")
    _lines(events, rows)
    with pytest.raises(AKMWError) as caught:
        run_wave(player, plans, out="trial", horizon=6)
    assert caught.value is player.evaluate_many.side_effect
