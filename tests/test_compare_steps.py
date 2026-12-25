import json
import runpy
import sys
from pathlib import Path

import pytest

from akmw.backends.arkrogue.runtime import sha256

tool = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/compare_steps.py"))


def record(path, *, offset=0, hp=10, reverse=False):
    events = [
        dict(kind="sample", state=dict(cost=12, remaining_character_cnt=4)),
        dict(
            kind="submit",
            action=dict(at=0, kind="retreat", target="unit"),
            receipt=dict(queued=True, pending_ops=1),
        ),
        dict(kind="sample", state=dict(cost=18, remaining_character_cnt=5)),
        dict(kind="effect", frame=1, effect="removed"),
    ]
    enemy = dict(side="enemy", uid=offset + 1)
    changes = [
        dict(
            kind="hp_set",
            frame=1,
            source_uid=offset + 2,
            source_side="character",
            context=offset + 3,
            ability_uid=offset + 4,
            hp_raw=9,
            **enemy,
        ),
        dict(kind="changed", frame=1, hp_raw=hp, **enemy),
    ]
    frames = [
        dict(kind="frame", frame=0, cost=12),
        dict(kind="enemy_born", frame=0, **enemy),
        dict(kind="appeared", frame=0, id="enemy", **enemy),
        dict(kind="frame", frame=1, cost=18),
        *(reversed(changes) if reverse else changes),
    ]
    path.mkdir()
    hashes = {}
    for name, entries in (("events.jsonl", events), ("frames.jsonl", frames)):
        (path / name).write_text("".join(json.dumps(e) + "\n" for e in entries), "utf8")
        hashes[name] = sha256(path / name)
    return dict(
        frame=1,
        status="won",
        outcome="win",
        life=3,
        remaining=0,
        stop=None,
        opening_frame=0,
        submitted=1,
        witnessed=1,
        drive_seconds=1,
        sha256=hashes,
        trace=dict(
            first=0, counts=dict(hp_set=1, changed=1), hp_changes=1, frame_only_hp_changes={"x": 1}
        ),
    )


def trial(path, **options):
    return tool["collect"](path, record(path, **options))


def test_only_process_identities_normalized(tmp_path):
    reference = trial(tmp_path / "a")
    other = trial(tmp_path / "b", offset=80)
    assert tool["compare"](reference, other)["equal"]
    assert other["summary"]["changed_hp"] == 1
    assert other["summary"]["counts"]["hp_set"] == 1
    assert other["summary"]["first_enemy_born"] == 0
    (action,) = other["actions"]
    assert action["applied_frame"] is None and action["observed_frame"] == 1
    assert (action["before"]["cost"], action["after"]["cost"]) == (12, 18)
    action["observed_frame"] = 0
    result = tool["compare"](reference, other)
    assert not result["equal"] and result["first_action"]["index"] == 0
    assert result["changed_frames"] == 0


@pytest.mark.parametrize(("options", "index"), [({"hp": 11}, 2), ({"reverse": True}, 1)])
def test_first_difference_keeps_callback_and_snapshot_order(tmp_path, options, index):
    reference = trial(tmp_path / "a")
    other = trial(tmp_path / "b", offset=50, **options)
    result = tool["compare"](reference, other)
    assert not result["equal"] and result["terminal_equal"]
    assert result["changed_frames"] == 1 and result["first_difference"] == 1
    assert result["first_event"]["index"] == index


def test_input_mismatch_rejected_and_terminal_checked(tmp_path, monkeypatch):
    reference = trial(tmp_path / "a")
    other = trial(tmp_path / "b")
    other["summary"]["terminal"]["life"] = 2
    result = tool["compare"](reference, other)
    assert not result["equal"] and not result["terminal_equal"]
    sweep = tool["sweep"]
    runs = iter([("a", reference), ("b", other)])
    monkeypatch.setitem(sweep.__globals__, "run", lambda *_: next(runs))
    with pytest.raises(ValueError, match="Mismatch"):
        sweep({}, [1, 2], tmp_path, 100)


def test_cli_fixed_plan_default_sweep_and_cleanup(tmp_path, monkeypatch):
    calls = []

    def fake(plan, directory, batch, horizon):
        calls.append((plan, batch, horizon))
        case = trial(directory)
        if batch == 2:
            case["summary"]["witnessed"] = 0
        return {}, case

    plan = tmp_path / "plan.json"
    plan.write_text('{"seed": 17}', "utf8")
    main = tool["main"]
    monkeypatch.setitem(main.__globals__, "ROOT", tmp_path)
    monkeypatch.setitem(main.__globals__, "run", fake)
    monkeypatch.setattr(sys, "argv", ["compare_steps", str(plan), "--out", "check"])
    assert main() == 1
    assert calls == [({"seed": 17}, n, 11000) for n in (1, 2, 8, 32, 64, 256)]
    (result,) = (tmp_path / "check").iterdir()
    assert result.name == "report.json" and not json.loads(result.read_bytes())["ok"]
