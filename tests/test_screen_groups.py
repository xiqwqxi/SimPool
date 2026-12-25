"""Immediate groups use synthetic states. No Player or client is required."""

import json
from copy import deepcopy

import pytest

from akmw.backends.arkrogue.deployments import check_requests, check_steps
from akmw.backends.arkrogue.plans import prepare
from akmw.backends.arkrogue.rewind import _check_arm_effects, _check_plans, skill_times
from akmw.backends.arkrogue.screen.prefix import PrefixIndex
from akmw.backends.arkrogue.screen.receipt import _journal
from akmw.contracts.errors import AKMWError

A = dict(at=7, kind="deploy", target="owner", row=3, col=1, dir=1)
B = dict(A, target="token", row=2, dir=0)
S = dict(at=7, kind="skill", target="owner", skill="burst")
R = dict(at=7, kind="retreat", target="owner")
PLAN = dict(
    stage="sample",
    seed=31,
    runes=[],
    operators=[{"id": "owner"}],
    actions=[A, B, S],
    checkpoints=[],
)


@pytest.mark.parametrize(
    "actions",
    [
        [A, B],
        [B, A],
        [A, B, S],
        [A, S],
        [A, dict(A, target="other")],
        [A, dict(A, row=1)],
        [S, A],
        [S, S],
        [A, S, B],
        [A, B, S, S],
        [A, R],
        [R, A],
        [R, R],
        [S, R, A, S, R],
    ],
)
def test_group_preserves_order_and_leaves_action_rules_to_player(actions):
    assert prepare(dict(PLAN, actions=actions), None, 30, False)["actions"] == actions


def test_request_frames_cannot_go_backwards():
    with pytest.raises(ValueError, match="ordered"):
        prepare(dict(PLAN, actions=[A, S, R, dict(B, at=6)]), None, 30, False)


def test_checkpoint_and_rewind_never_split_a_group():
    early = prepare(PLAN, None, 7, True)
    assert early["actions"] == []
    late = prepare(PLAN, None, 8, True)
    assert late["actions"] == [A, B, S]
    for before, prefix, suffix in [(7, [], [A, B, S]), (8, [A, B, S], [])]:
        checkpoint = dict(
            schema="arkrogue-replay-checkpoint-v1",
            action_timing="held",
            before=before,
            prefix={k: v for k, v in dict(PLAN, actions=prefix).items() if k != "checkpoints"},
        )
        result = prepare(dict(suffix=suffix), checkpoint, 30, False)
        assert result["actions"] == [A, B, S]
        legacy = dict(checkpoint)
        legacy.pop("action_timing")
        with pytest.raises(AKMWError, match="action timing"):
            prepare(dict(suffix=suffix), legacy, 30, False)
    with pytest.raises(AKMWError):
        prepare(dict(PLAN, actions=[B, A, S]), checkpoint, 30, False)
    assert _check_plans([PLAN], 8, 10, None) == {}
    assert _check_plans([PLAN], 7, 10, None) == {}
    plan = dict(PLAN, actions=[S, dict(R, at=8)])
    variants = skill_times([plan], 7, 10, [7, 8])
    assert variants[-1]["actions"] == [dict(S, at=8), dict(R, at=8)]
    with pytest.raises(ValueError):
        skill_times([plan], 7, 10, [7, 9])


def _journal_data(*, reject=None, group=None, decision=None, initial=None):
    group = [A, B, S] if group is None else list(group)
    task = dict(plan=dict(PLAN, actions=group), horizon=20, stop_when=[], decide_at=[])
    worker = dict(pid=13, batch=64, fast_opening=True, selective_witness=True, action_timing="held")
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
        characters=initial or [],
        enemies=[],
    )
    rows = [
        dict(kind="opening", state=dict(state, frame=0), action_timing="held"),
        dict(kind="sample", target=7, state=state),
    ]
    if decision is not None:
        task["decide_at"] = [7]
        rows.append(dict(kind="decision", at=7, decision=decision))
        if "action" in decision:
            group = [*group, decision["action"]]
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
            cmd="withdraw" if action["kind"] == "retreat" else action["kind"],
            queued=False,
            immediate=True,
            applied_frame=7,
            pending_ops=0,
            char_id=action["target"],
        )
        if action["kind"] == "deploy":
            receipt.update(
                card_uid=0 if action["target"] == "owner" else 1,
                row=action["row"],
                col=action["col"],
                direction=("up", "right", "down", "left")[action["dir"]],
            )
            unit = dict(
                id=action["target"],
                card_uid=receipt["card_uid"],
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
            units = list(state["characters"])
            old = next(u for u in units if u["id"] == action["target"])
            receipt.update(instance_uid=old["instance_uid"])
            if action["kind"] == "retreat":
                if action["target"] == "token_10066_closur_ourbase":
                    units[units.index(old)] = dict(old, withdrawable=False, hp=1)
                    effect = "base_disabled"
                else:
                    units.remove(old)
                    effect = "removed"
            else:
                units[units.index(old)] = dict(old, in_skill=not old["in_skill"])
                effect = "skill_state"
            state = dict(state, characters=units)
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
    data = _journal_data(group=[A, B] if deployments_only else [A, B, S])
    terminal, steps, _ = _journal(*data, summary=summary)
    assert terminal["frame"] == 8
    expected = ["landed", "landed"] + ([] if deployments_only else ["skill_state"])
    assert [step["effect"] for step in steps] == expected
    assert [step["action"] for step in steps] == data[1]["plan"]["actions"]
    check_steps(data[1]["plan"]["actions"], steps, 13, won=True)
    with pytest.raises(AKMWError):
        check_steps(data[1]["plan"]["actions"], steps[:-1], 13, won=True)


@pytest.mark.parametrize(
    ("group", "observed"),
    [
        ([R, A], ["removed", "landed"]),
        ([S, S, R], ["skill_state", "skill_state", "removed"]),
        ([R, A, R, A], ["removed", "landed", "removed", "landed"]),
        ([B, R, dict(R, target="token")], ["landed", "removed", "removed"]),
        ([S, R, A, S], ["skill_state", "removed", "landed", "skill_state"]),
    ],
)
def test_each_step_uses_only_its_immediate_predecessor(group, observed):
    owner = dict(id="owner", instance_uid=33, skill_id="burst", in_skill=False, sp=10)
    data = _journal_data(group=group, initial=[owner])
    _, steps, _ = _journal(*data)
    assert [s["effect"] for s in steps] == observed
    effects = check_requests(group, data[0], 13, 8, won=True)
    assert [e["effect"] for e in effects] == observed


def test_base_can_be_disabled_without_leaving_the_tile():
    base = dict(id="token_10066_closur_ourbase", instance_uid=33, withdrawable=True, hp=100)
    group = [dict(R, target=base["id"]), A]
    data = _journal_data(group=group, initial=[base])
    assert _journal(*data)[1][0]["effect"] == "base_disabled"
    data[0][3]["state"]["characters"][0]["hp"] = 2
    with pytest.raises(AKMWError):
        _journal(*data)


def test_same_frame_rejection_keeps_withdrawal_and_skips_later_requests():
    data = _journal_data(group=[A, R, A, S], reject=2)
    state, steps, _ = _journal(*data)
    assert state["characters"] == []
    assert [s["effect"] for s in steps] == ["landed", "removed"]
    assert data[0][-1]["stop"]["action"] == A


@pytest.mark.parametrize("summary", [True, False])
@pytest.mark.parametrize("decision", [None, {}, {"action": R}])
def test_single_withdrawal_requires_a_held_witness_and_a_following_probe(summary, decision):
    owner = dict(id="owner", instance_uid=45)
    data = _journal_data(group=[] if decision else [R], initial=[owner], decision=decision)
    rows, _, _, worker = data
    _, steps, _ = _journal(*data, summary=summary)
    assert steps[0]["effect"] == "removed" and steps[0]["receipt"]["applied_frame"] == 7
    check_requests([R], rows, worker["pid"], 8, won=True)
    if decision:
        with pytest.raises(AKMWError):
            _journal([*rows[:-2], rows[-1]], *data[1:], summary=summary)
    steps[0]["receipt"].update(queued=True, immediate=False)
    with pytest.raises(AKMWError):
        _journal(*data, summary=summary)
    with pytest.raises(AKMWError):
        check_requests([R], rows, worker["pid"], 8, won=True)


def test_held_timing_cannot_be_inferred_from_a_receipt_or_mixed_with_legacy():
    data = _journal_data(group=[A])
    rows, _, _, worker = data
    rows[0].pop("action_timing")
    with pytest.raises(AKMWError):
        _journal(*data)
    worker.pop("action_timing")
    with pytest.raises(AKMWError):
        _journal(*data)
    with pytest.raises(AKMWError):
        check_requests([A], rows, worker["pid"], 8)


def test_fork_held_single_checks_same_frame_and_roster():
    owner = dict(id="owner", instance_uid=33, skill_id="burst", in_skill=False, sp=10)
    rows, _, _, _ = _journal_data(group=[S], initial=[owner])
    step = dict(rows[3], receipt=rows[2]["receipt"], before=rows[1]["state"])
    _check_arm_effects([S], [step], rows[0]["state"], held=True)
    with pytest.raises(AKMWError):
        _check_arm_effects([S], [step], rows[0]["state"], held=False)
    step["receipt"]["applied_frame"] = 8
    with pytest.raises(AKMWError):
        _check_arm_effects([S], [step], rows[0]["state"], held=True)


@pytest.mark.parametrize(
    "tamper",
    [
        lambda rows: rows[5]["receipt"].update(cmd="retreat"),
        lambda rows: rows[5]["receipt"].update(instance_uid=45),
        lambda rows: rows[6].update(state=rows[4]["state"]),
        lambda rows: rows[6].update(effect="base_disabled"),
        lambda rows: rows[6].update(effect="skill_state"),
        lambda rows: rows[2]["decision"]["action"].update(instance_uid=45),
    ],
)
def test_policy_withdrawal_after_deploy_uses_the_selected_instance(tamper):
    decision = dict(action=dict(R, instance_uid=101))
    data = _journal_data(group=[A], decision=decision)
    _, steps, samples = _journal(*data, summary=True)
    assert samples[0]["characters"] == []
    assert [s["effect"] for s in steps] == ["landed", "removed"]
    tamper(data[0])
    with pytest.raises(AKMWError):
        _journal(*data, summary=True)


def test_fork_verifies_held_skill_chain_between_queued_actions():
    owner = dict(id="owner", instance_uid=33, skill_id="burst", in_skill=False, sp=10)
    rows, _, _, _ = _journal_data(group=[S, S], initial=[owner])
    before = rows[1]["state"]
    actions = [dict(S, at=5), S, S, dict(S, at=8)]
    effects = [
        dict(action=actions[0], receipt={"queued": True}, effect="skill_state"),
        dict(rows[3], receipt=rows[2]["receipt"], before=before),
        dict(rows[5], receipt=rows[4]["receipt"]),
        dict(action=actions[-1], receipt={"queued": True}, effect="skill_state"),
    ]
    _check_arm_effects(actions, effects, rows[0]["state"], held=False)
    with pytest.raises(AKMWError):
        _check_arm_effects(actions, effects, rows[0]["state"], held=True)
    effects[2]["state"] = effects[1]["state"]
    with pytest.raises(AKMWError):
        _check_arm_effects(actions, effects, rows[0]["state"], held=False)


def test_fork_detects_object_pool_change_even_if_end_roster_matches():
    rows, _, _, _ = _journal_data(group=[A, R])
    before = rows[1]["state"]
    effects = [
        dict(rows[3], receipt=rows[2]["receipt"], before=before),
        dict(rows[5], receipt=rows[4]["receipt"]),
    ]
    assert before["characters"] == effects[-1]["state"]["characters"]
    with pytest.raises(AKMWError, match="saved generation"):
        _check_arm_effects([A, R], effects, before, held=True)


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
            action_timing="held",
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


@pytest.mark.parametrize(
    ("group", "decision", "reject"),
    [
        (group, decision, reject)
        for group, decision in (
            ([A], None),
            ([A], {}),
            ([], {"action": A}),
            ([A, B, S], None),
            ([A, B, S], {}),
            ([A, B], {"action": S}),
            ([A], {"action": R}),
        )
        for reject in [None, *range(len(group) + int(bool(decision)))]
    ],
)
def test_summary_rechecks_the_order_and_the_rejected_boundary(tmp_path, group, decision, reject):
    from akmw.backends.arkrogue.screen.receipt import verify_summary
    from akmw.backends.arkrogue.screen.worker import PROTOCOL

    data = _journal_data(reject=reject, group=group, decision=decision)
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
    if decision and group:
        done["appended"] = [decision["action"]]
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
    if decision and group and reject is None:
        done.pop("appended")
        (path / "done.json").write_text(json.dumps(done))
        with pytest.raises(AKMWError):
            verify_summary(tmp_path, {}, ticket, entry, dict(worker=worker))
        done["appended"] = [decision["action"]]
        (path / "done.json").write_text(json.dumps(done))
    if reject is None and len(steps) == 1:
        entry["actions"][0]["receipt"].update(queued=True, immediate=False)
    elif reject is None:
        entry["actions"].reverse()
    elif not group:
        entry["stop"]["action"] = dict(A, at=8)
    else:
        entry["stop"]["action"] = dict(A, target="different")
    with pytest.raises(AKMWError):
        verify_summary(tmp_path, {}, ticket, entry, dict(worker=worker))
