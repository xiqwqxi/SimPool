"""Immediate groups use synthetic states. No Player or client is required."""

import json
from copy import deepcopy

import pytest

from akmw.backends.arkrogue.deployments import check_steps
from akmw.backends.arkrogue.plans import prepare
from akmw.backends.arkrogue.rewind import _check_plans
from akmw.backends.arkrogue.screen.prefix import PrefixIndex
from akmw.backends.arkrogue.screen.receipt import _journal
from akmw.backends.arkrogue.screen.spec import Requests
from akmw.contracts.errors import AKMWError

A = dict(at=7, kind="deploy", target="owner", row=3, col=1, dir=1)
B = dict(A, target="token", row=2, dir=0)
S = dict(at=7, kind="skill", target="owner", skill="burst")
PLAN = dict(
    stage="sample",
    seed=31,
    runes=[],
    operators=[{"id": "owner"}],
    actions=[A, B, S],
    checkpoints=[],
)


@pytest.mark.parametrize(
    "actions", [[A, B], [B, A], [A, B, S], [A, S], [A, dict(A, target="other")]]
)
def test_group_preserves_order_and_leaves_tile_rules_to_player(actions):
    assert prepare(dict(PLAN, actions=actions), None, 30, False)["actions"] == actions


@pytest.mark.parametrize(
    "actions",
    [
        [A, dict(A, row=1)],
        [S, A],
        [S, S],
        [A, S, B],
        [A, B, S, S],
        [A, dict(at=7, kind="retreat", target="x")],
        [dict(at=7, kind="retreat", target="x"), A],
        [A, dict(B, at=6)],
    ],
)
def test_other_simultaneous_actions_remain_invalid(actions):
    with pytest.raises(ValueError):
        prepare(dict(PLAN, actions=actions), None, 30, False)


def test_checkpoint_and_rewind_never_split_a_group():
    early = prepare(PLAN, None, 7, True)
    assert early["actions"] == []
    late = prepare(PLAN, None, 8, True)
    assert late["actions"] == [A, B, S]
    for before, prefix, suffix in [(7, [], [A, B, S]), (8, [A, B, S], [])]:
        checkpoint = dict(
            schema="arkrogue-replay-checkpoint-v1",
            before=before,
            prefix={k: v for k, v in dict(PLAN, actions=prefix).items() if k != "checkpoints"},
        )
        result = prepare(dict(suffix=suffix), checkpoint, 30, False)
        assert result["actions"] == [A, B, S]
    with pytest.raises(AKMWError):
        prepare(dict(PLAN, actions=[B, A, S]), checkpoint, 30, False)
    assert _check_plans([PLAN], 8, 10, None) == {}
    with pytest.raises(AKMWError):
        _check_plans([PLAN], 7, 10, None)
    with pytest.raises(ValueError, match="conflicts"):
        Requests(None, 1, dict(horizon=30, decide_at=[7]), lambda *_: None).prepare(0, PLAN)


def _journal_data(*, reject=None, deployments_only=False):
    group = [A, B] if deployments_only else [A, B, S]
    task = dict(plan=dict(PLAN, actions=group), horizon=20, stop_when=[], decide_at=[])
    worker = dict(pid=13, batch=64, fast_opening=True, selective_witness=True)
    record = dict(pid=13, session=1, outcome="user_ended" if reject is not None else "win")
    state = dict(
        frame=7,
        pid=13,
        session=1,
        stage_id="sample",
        observed_seed=31,
        step_batch=64,
        diagnostics_enabled=False,
        is_playing=True,
        state="Running",
        paused=True,
        stepping=False,
        pending_ops=0,
        characters=[],
    )
    rows = [
        dict(kind="opening", state=dict(state, frame=0)),
        dict(kind="sample", target=7, state=state),
    ]
    stop = None
    for i, action in enumerate(group):
        if i == reject:
            error = dict(code="not_ready")
            rows.append(dict(kind="rejected", action=action, error=error))
            stop = dict(kind="rejected", at=7, action=action, **error)
            break
        receipt = dict(
            pid=13,
            ok=True,
            cmd=action["kind"],
            queued=False,
            immediate=True,
            applied_frame=7,
            pending_ops=0,
            char_id=action["target"],
        )
        if action["kind"] == "deploy":
            receipt.update(
                card_uid=i, row=action["row"], col=action["col"], direction=("right", "up")[i]
            )
            unit = dict(
                id=action["target"],
                card_uid=i,
                instance_uid=i + 101,
                grid_pos=dict(row=action["row"], col=action["col"]),
                direction=receipt["direction"],
                skill_id="burst",
                in_skill=False,
                sp=10,
            )
            state = dict(state, characters=[*state["characters"], unit])
            effect = "landed"
        else:
            receipt.update(instance_uid=101)
            state = dict(
                state,
                characters=[dict(state["characters"][0], in_skill=True), state["characters"][1]],
            )
            effect = "skill_state"
        rows.extend(
            [
                dict(kind="submit", action=deepcopy(action), receipt=receipt),
                dict(
                    kind="effect",
                    at=7,
                    frame=7,
                    action=deepcopy(action),
                    effect=effect,
                    state=deepcopy(state),
                ),
            ]
        )
    if stop is None:
        state = dict(state, frame=8, is_playing=False, state="Finished")
        rows.append(dict(kind="sample", target=8, state=state))
    rows.append(dict(kind="finish", stop=stop, frame=state["frame"], outcome=record["outcome"]))
    return rows, task, record, worker


@pytest.mark.parametrize("summary", [True, False])
@pytest.mark.parametrize("deployments_only", [True, False])
def test_every_immediate_step_has_its_own_witness(summary, deployments_only):
    data = _journal_data(deployments_only=deployments_only)
    terminal, steps, _ = _journal(*data, summary=summary)
    assert terminal["frame"] == 8
    expected = ["landed", "landed"] + ([] if deployments_only else ["skill_state"])
    assert [step["effect"] for step in steps] == expected
    assert [step["action"] for step in steps] == data[1]["plan"]["actions"]
    check_steps(data[1]["plan"]["actions"], steps, 13, won=True)
    with pytest.raises(AKMWError):
        check_steps(data[1]["plan"]["actions"], steps[:-1], 13, won=True)


@pytest.mark.parametrize("index", [0, 1, 2])
def test_partial_rejection_keeps_prior_receipts_but_cannot_prune(index):
    rows, task, record, worker = _journal_data(reject=index)
    state, steps, _ = _journal(rows, task, record, worker)
    assert state["frame"] == 7 and len(state["characters"]) == index
    assert [s["action"] for s in steps] == [A, B, S][:index]
    assert all(s["effect"] == "landed" for s in steps)
    ticket = dict(id="trial", index=0, token="t", task=task)
    table = PrefixIndex()
    result = dict(
        status="rejected", submitted=index, witnessed=index, frame=7, stop=rows[-1]["stop"]
    )
    assert table.add(ticket, result) is None
    assert table.match(task) is None


def test_loss_after_whole_group_only_prunes_an_exact_ordered_prefix():
    _, task, _, _ = _journal_data()
    table = PrefixIndex()
    ticket = dict(id="trial", index=0, token="t", task=task)
    table.add(ticket, dict(status="lost", submitted=3, witnessed=3, frame=8))
    assert table.match(task)
    for changed in ([A, B], [B, A, S], [A, S], [A, B, dict(S, at=8)]):
        assert not table.match(dict(task, plan=dict(PLAN, actions=changed)))


@pytest.mark.parametrize(
    "tamper",
    [
        lambda rows: rows[2]["receipt"].update(queued=True),
        lambda rows: rows[2]["receipt"].update(applied_frame=8),
        lambda rows: rows[4]["receipt"].update(card_uid=0),
        lambda rows: rows[4]["receipt"].update(direction="down"),
        lambda rows: rows[4].update(action=A),
        lambda rows: rows[5].update(action=A),
        lambda rows: rows[5].update(effect=None),
        lambda rows: rows[5]["state"].update(session=2),
        lambda rows: rows[5]["state"].update(frame=8),
        lambda rows: rows[5]["state"]["characters"][1].update(instance_uid=101),
        lambda rows: rows[6]["receipt"].update(instance_uid=102),
        lambda rows: rows[7]["state"]["characters"][0].update(in_skill=False),
        lambda rows: rows[7].update(effect="landed"),
        lambda rows: rows.pop(3),
        lambda rows: rows.pop(8),
    ],
)
def test_forged_or_missing_group_evidence_is_not_a_win(tamper):
    rows, task, record, worker = _journal_data()
    tamper(rows)
    with pytest.raises(AKMWError):
        _journal(rows, task, record, worker, summary=True)


def test_rejected_wave_uses_the_last_immediate_state(tmp_path):
    from akmw.backends.arkrogue.wave import read_rejection

    rows, task, _, _ = _journal_data(reject=1)
    plan = dict(task["plan"], stage="level_recalrune_01-01", runes=["fixture"])
    for row in rows:
        if "state" in row:
            row["state"]["stage_id"] = plan["stage"]
    rows[0].update(actions=plan["actions"], runes=plan["runes"])
    rows[3]["state"].update(cost=2, hand=[dict(char_id="token", cost=4)])
    rows[-2]["error"] = "insufficient_cost: token"
    slot = tmp_path / "slot-1"
    case = slot / "00-plan-000"
    case.mkdir(parents=True)
    files = {
        tmp_path / "plan-000.json": plan,
        tmp_path / "request.json": dict(workers=1, horizon=20),
        slot / "execution.json": dict(
            pid=13,
            plans=["plan-000"],
            player_sha256="a" * 64,
            table_sha256="b" * 64,
            material="fixture",
        ),
        slot / "worker.json": dict(return_code=1),
    }
    for path, data in files.items():
        path.write_text(json.dumps(data))
    (slot / "worker.log").write_text(
        "arkrogue.player.dev_control.DevCommandError: insufficient_cost: token"
    )
    (case / "events.jsonl").write_text("\n".join(map(json.dumps, rows[:-1])))
    rejection = read_rejection(case, plan)
    assert rejection["action"] == B and rejection["deployment"]["balance"] == 2


@pytest.mark.parametrize("reject", [None, 0, 1, 2])
def test_summary_rechecks_the_order_and_the_rejected_boundary(tmp_path, reject):
    from akmw.backends.arkrogue.screen.receipt import verify_summary
    from akmw.backends.arkrogue.screen.worker import PROTOCOL

    data = _journal_data(reject=reject)
    rows, task, record, worker = data
    state, steps, _ = _journal(*data, summary=True)
    ticket = dict(task=task, token="a" * 32, worker="worker", digest="hash")
    path = tmp_path / "attempts" / ticket["token"]
    path.mkdir(parents=True)
    done = dict(
        schema=PROTOCOL,
        token=ticket["token"],
        digest="hash",
        worker=worker,
        sha256={},
        seconds=1,
        record="player-13-1-1.json",
    )
    (path / "done.json").write_text(json.dumps(done))
    entry = dict(
        actions=steps,
        submitted=len(steps),
        witnessed=len(steps),
        frame=state["frame"],
        stage="sample",
        seed=31,
        worker=worker,
        status="rejected" if reject is not None else "won",
        outcome=record["outcome"],
        stop=rows[-1]["stop"],
        sha256={},
        seconds=1,
        session=1,
        trace=dict(first=0, last=state["frame"], counts=dict(frame=state["frame"] + 1)),
    )
    verify_summary(tmp_path, {}, ticket, entry, dict(worker=worker))
    if reject is None:
        entry["actions"].reverse()
    else:
        entry["stop"]["action"] = dict(A, target="different")
    with pytest.raises(AKMWError):
        verify_summary(tmp_path, {}, ticket, entry, dict(worker=worker))
