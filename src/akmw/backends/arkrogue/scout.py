"""One disposable, non-scoring branch after a verified independent defeat."""

import json
from pathlib import Path
from shutil import copyfile

from akmw.contracts.errors import AKMWError
from akmw.contracts.version import stable_digest
from akmw.infra.paths import within

from .comparison import digest_rows, frame_digests
from .plans import check_stages, prepare
from .quiet import quiet_mode
from .runtime import runtime_identity, sha256, write
from .trace import SCOUT_EVENTS, archive, require, scan, standard_observation

_RAW = (
    "prefix.json",
    "execution.json",
    "startup.log",
    "worker.json",
    "00-prefix/events.jsonl",
    "observation.jsonl",
    "result.json",
)


def read(path):
    return json.loads(path.read_bytes())


def _files(directory):
    return {name: sha256(within(directory, name)) for name in _RAW}


def _prefix(plan, defeat):
    """Do not issue requests which the independent control never reached."""
    prefix = prepare(plan, None, defeat, False)
    prefix["actions"] = [a for a in prefix["actions"] if a["at"] < defeat]
    prefix["checkpoints"] = [t for t in prefix["checkpoints"] if t <= defeat]
    return prefix


def check_control(summary, horizon, *, passive=False):
    trace = summary["trace"]
    require(
        trace["first"] == 0 and trace["last"] == summary["frame"] and not summary["unwitnessed"],
        "Scout needs a complete control prefix with all submitted actions witnessed",
    )
    if passive:
        require(
            summary["outcome"] in ("win", "lose", "user_ended") and 0 < summary["frame"] <= horizon,
            "Passive observation must include the control's final frame",
        )
        return
    if summary["outcome"] != "lose":
        raise AKMWError(
            "DATA_INCOMPLETE",
            "Scout needs a normal loss. Use --plan with --empty for an idle control "
            "or increase --horizon if the battle is still running.",
        )
    if (
        not trace["life_changes"]
        or trace["life_changes"][-1].get("after") != 0
        or trace["life_changes"][-1]["frame"] != summary["frame"]
        or trace["life_changes"][-1]["before"] <= 0
        or summary["life"] != 0
    ):
        raise AKMWError("DATA_INCOMPLETE", "Expected a defeat caused by a final durability debit")
    if not 0 < summary["frame"] < horizon:
        raise ValueError("Scout horizon must extend beyond the observed defeat")


def normal_control(player, directory, plan, *, slot, batch, horizon):
    """A new baseline is an ordinary archive, usable without the scout."""
    plan = prepare(plan, None, horizon, False)
    check_stages([plan], player, [slot])
    directory.mkdir()
    path = directory / "plan.json"
    write(path, plan)
    worker_dir = directory / f"slot-{slot}"
    worker = player.launch(slot, [path], worker_dir, horizon, batch)
    case = worker_dir / "00-plan"
    archive(case, plan, worker, player.state(slot), horizon)
    return case


def launch(player, folder, plan, through, *, slot, batch, horizon, passive, tile_at):
    prefix = _prefix(plan, through)
    check_stages([prefix], player, [slot])
    fn = folder / "prefix.json"
    write(fn, prefix)
    branch = folder / "observation"
    limit = through if passive else horizon
    worker = player.launch(
        slot,
        [fn],
        branch,
        limit,
        batch,
        scout_at=None if passive else through - 1,
        scout_passive=passive,
        tile_at=[t for t in tile_at if t <= limit],
    )
    # Keep the proof portable while leaving the standard record names out of
    # the scout tree. Independent planners enumerate only normal case archives.
    copyfile(fn, branch / "prefix.json")
    journal = (branch / "00-prefix/events.jsonl").read_bytes().splitlines()
    finish = json.loads(journal[-1])
    require(finish["kind"] == "finish", "No scout finish receipt")
    record = Path(finish["record"]).resolve(strict=True)
    frames = record.with_suffix(".events.jsonl").resolve(strict=True)
    require(
        record.parent == frames.parent == (player.state(slot) / "records").resolve(),
        "Outside scout worker",
    )
    copyfile(record, branch / "result.json")
    copyfile(frames, branch / "observation.jsonl")
    require(worker["muted"], "Missing quiet scout")
    return _files(branch)


def _boundary(rows, defeat, before):
    # No filtering of ordinary events, including within-frame order or HP
    # writes. Normalize just the protected life field on the terminal step.
    injected = False
    resource = None
    life = None
    terminated = False
    for row in rows:
        kind, t = row["kind"], row.get("frame")
        if kind in ("start", "end"):
            continue
        if t > defeat:
            continue
        require(not injected or t >= defeat, "Pre-defeat event after scout injection")
        if kind == "scout_status":
            resource = row["temporary"]
        elif kind == "lab_scout":
            require(
                not injected
                and t == defeat - 1
                and row["life"] == before == life
                and type(resource) is int
                and row["before"] == resource
                and row["after"] == resource + 4096,
                "Invalid pre-defeat reserve receipt",
            )
            injected = True
            resource = row["after"]
        elif kind not in SCOUT_EVENTS:
            if kind == "frame":
                life = row["life"]
                if t == defeat:
                    require(injected and life > 0, "Original loss was not protected")
                    row = dict(row, life=0)
                    terminated = True
            yield row
    require(terminated, "Did not reach control defeat")


def check_prefix(control_path, observation, summary, *, passive=False):
    through = summary["frame"]
    expected = frame_digests(control_path / "frames.jsonl", through)
    with observation.open("rb") as stream:
        rows = map(json.loads, stream)
        if passive:
            events = (r for r in rows if r["kind"] not in SCOUT_EVENTS)
        else:
            previous = summary["trace"]["life_changes"][-1]["before"]
            events = _boundary(rows, through, previous)
        actual = digest_rows(events, through)
    changed = [t for t in range(through + 1) if t not in expected or expected[t] != actual.get(t)]
    if changed:
        raise AKMWError(
            "SNAPSHOT_INCOMPATIBLE",
            f"Scout differs from control on {len(changed)} frames, first {changed[:5]}",
        )
    return stable_digest(list(expected.values()), domain="scout-prefix/1")


def _journal(folder, worker, result, prefix, end, at, standard):
    rows = [
        json.loads(line) for line in (folder / "00-prefix/events.jsonl").read_bytes().splitlines()
    ]
    opening, finish = rows[0], rows[-1]
    states = [row["state"] for row in rows if row["kind"] in ("opening", "sample")]
    samples = {s["frame"]: s for s in states}
    stage, seed = prefix["stage"], prefix["seed"]
    pid, session = worker["pid"], result["session"]
    require(
        result["pid"] == pid
        and result["outcome"] == "user_ended"
        and opening["kind"] == "opening"
        and opening["actions"] == prefix["actions"]
        and opening["runes"] == prefix["runes"]
        and all(
            (s["pid"], s["session"], s["stage_id"], s["observed_seed"])
            == (pid, session, stage, seed)
            for s in states
        )
        and states[-1]["frame"] == end
        and finish["kind"] == "finish"
        and finish["outcome"] == "user_ended"
        and finish["submitted"] == len(prefix["actions"])
        and all(
            r["kind"] in ("opening", "scout_map", "step", "sample", "submit", "effect", "finish")
            for r in rows
        ),
        "Unverified scout input or terminal",
    )
    if at is not None:
        require(
            at in samples
            and at + 1 in samples
            and samples[at]["paused"]
            and samples[at]["is_playing"]
            and samples[at + 1]["temp_life_point"] + samples[at + 1]["life_point"] <= 4096,
            "Missing lethal debit at the intervention boundary",
        )
    receipt = result["scout"]
    require(
        "at" in receipt
        and receipt["at"] == at
        and receipt.get("applied") is (at is not None)
        and receipt.get("certification_eligible") is False
        and receipt.get("engine_stop") in ("interrupted", "lost", "finished")
        and (receipt["engine_stop"] == "interrupted") == states[-1]["is_playing"]
        and standard_observation(prefix, result, states[0], worker) == standard,
        "Unexpected scout receipt or native stage",
    )
    maps = [r for r in rows if r["kind"] == "scout_map"]
    require(
        len(maps) == 1 and maps[0]["at"] == at and maps[0]["frame"] == states[0]["frame"],
        "Missing scout opening map",
    )
    board = maps[0]["map"]
    require(
        board["ok"] is True and (board["pid"], board["session"]) == (pid, session),
        "Map belongs to another session",
    )
    return board, states[0]["frame"], states[-1]


def verify(folder, control_path, plan, summary, manifest):
    """Offline revalidation with no Player installation, account or network."""
    horizon = manifest["horizon"]
    passive = manifest["passive"]
    check_control(summary, horizon, passive=passive)
    through = summary["frame"]
    submitted = read(within(folder, "prefix.json"))
    folder = within(folder, "observation")
    require(_files(folder) == manifest["sha256"], "Scout files changed")
    prefix = read(folder / "prefix.json")
    worker = read(folder / "execution.json")
    startup = (folder / "startup.log").read_text(encoding="utf8", errors="replace")
    require(
        prefix == submitted == _prefix(plan, through)
        and manifest["empty"] is (not plan["actions"])
        and worker["plans"] == ["prefix"]
        and worker["batch"] == manifest["batch"]
        and read(folder / "worker.json")["return_code"] == 0
        and quiet_mode(startup, worker["pid"], legacy=True) is not None
        and runtime_identity(worker, standard=not plan["runes"]) == summary["runtime"],
        "Scout plan, build, worker or mute confirmation changed",
    )
    result = read(folder / "result.json")
    control = read(control_path / "record.json")
    require(
        result["input"] == control["input"]
        and result["snapshot_sha256"] == control["snapshot_sha256"]
        and result.get("standard") == control.get("standard")
        and "scout" in result
        and "scout" not in control,
        "Scout and control have different frozen inputs",
    )
    path = folder / "observation.jsonl"
    trace = scan(path, result, scout=True)
    end = trace["last"]
    stop = result["scout"]["engine_stop"]
    if passive:
        require(
            end == through
            and stop
            == {"win": "finished", "lose": "lost", "user_ended": "interrupted"}[summary["outcome"]],
            "Passive diagnostic did not reproduce the control terminal",
        )
    require(
        trace["first"] == 0
        and through <= end <= horizon
        and trace["counts"].get("lab_scout", 0) == int(not passive)
        and trace["counts"].get("scout_schedule") == 1
        and (passive or stop != "interrupted" or end == horizon),
        "Interrupted scout clock",
    )
    board, board_frame, final = _journal(
        folder,
        worker,
        result,
        prefix,
        end,
        None if passive else through - 1,
        summary.get("standard"),
    )
    verified = check_prefix(control_path, path, summary, passive=passive)
    return dict(
        end=end,
        board=board,
        board_frame=board_frame,
        stop=stop,
        passive=passive,
        tile_at=manifest["tile_at"],
        final=final,
        prefix_digest=verified,
        directory=folder / "00-prefix",
        path=path,
        prefix=prefix,
        pid=result["pid"],
        session=result["session"],
        trace=trace,
    )
