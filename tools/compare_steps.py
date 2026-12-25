"""Compare one fixed plan across Player step caps. No tuning or plan rewriting."""

import argparse
import json
import sys
from contextlib import nullcontext
from itertools import zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory

from akmw.backends.arkrogue.comparison import digest_rows
from akmw.backends.arkrogue.runtime import sha256
from akmw.contracts.errors import AKMWError
from akmw.infra.paths import within
from akmw.sim import SimPool

ROOT = Path(__file__).resolve().parents[1]
STEPS = (1, 2, 8, 32, 64, 256)


def rows(path):
    with path.open(encoding="utf-8-sig") as stream:
        yield from map(json.loads, stream)


def actions(events):
    """Use observed effects. A queued receipt alone is not an application timestamp."""
    result = []
    for item in rows(events):
        if "state" in item:
            state = item["state"]
            resources = {key: state[key] for key in ("cost", "remaining_character_cnt")}
        if item["kind"] == "submit":
            receipt = item["receipt"]
            result.append(
                dict(
                    action=item["action"],
                    queued=receipt["queued"],
                    pending_ops=receipt["pending_ops"],
                    applied_frame=receipt.get("applied_frame"),
                    before=resources,
                )
            )
        elif item["kind"] == "effect":
            result[-1].update(observed_frame=item["frame"], effect=item["effect"], after=resources)
    return result


def collect(path, record):
    """ScreenJob already validates the event clock, unit lifecycle and HP chains."""
    trace = record["trace"]
    frames = within(path, "frames.jsonl")
    events = within(path, "events.jsonl")
    for source in (frames, events):
        if sha256(source) != record["sha256"][source.name]:
            raise ValueError(f"Changed evidence in {source.name}")
    evidence = actions(events)
    if len(evidence) != record["submitted"] or any("effect" not in e for e in evidence):
        raise ValueError("Incomplete action journal")
    summary = {
        key: record[key] for key in ("submitted", "witnessed", "drive_seconds", "opening_frame")
    }
    summary["terminal"] = {
        key: record[key] for key in ("status", "frame", "outcome", "life", "remaining", "stop")
    }
    # Frame deltas and callbacks overlap. Do not add them together as damage or healing.
    summary.update(
        counts=trace["counts"],
        changed_hp=trace["hp_changes"],
        frame_only_hp_changes=trace["frame_only_hp_changes"],
    )

    def stream():
        for event in rows(frames):
            kind = event["kind"]
            if kind == "enemy_born":
                summary.setdefault("first_enemy_born", event["frame"])
            if kind == "appeared" and event["side"] == "enemy":
                summary.setdefault("first_enemy_appeared", [event["frame"], event["id"]])
            if kind == "frame" and event["cost"] < 0:
                summary.setdefault("first_negative_cost", event["frame"])
            yield event

    # Reuse the same first-seen UID namespaces and within-frame order as 'compare'.
    mappings = ({}, {}, {})
    hashes = digest_rows(stream(), record["frame"], mappings=mappings)
    if set(hashes) != set(range(trace["first"], record["frame"] + 1)):
        raise ValueError("Incomplete or out-of-bounds frame stream")
    return dict(summary=summary, actions=evidence, hashes=hashes, path=frames, mappings=mappings)


def first_difference(left, right):
    for i, (a, b) in enumerate(zip_longest(left, right)):
        if a != b:
            return dict(index=i, reference=a, candidate=b)
    return None


def at_frame(trial, frame):
    """Only rescan a trace on a mismatch. IDs in displayed rows are raw."""
    for item in rows(trial["path"]):
        if item["kind"] not in ("start", "end") and item["frame"] == frame:
            key = digest_rows([item], frame, mappings=trial["mappings"])[frame]
            yield key, item


def compare(reference, candidate):
    a, b = reference["hashes"], candidate["hashes"]
    changed = sorted(i for i in a.keys() | b.keys() if a.get(i) != b.get(i))
    event = None
    if changed:
        streams = (at_frame(trial, changed[0]) for trial in (reference, candidate))
        for index, (x, y) in enumerate(zip_longest(*streams, fillvalue=(None, None))):
            if x[0] != y[0]:
                event = dict(index=index, reference=x[1], candidate=y[1])
                break
    action = first_difference(reference["actions"], candidate["actions"])
    terminal = reference["summary"]["terminal"] == candidate["summary"]["terminal"]
    return dict(
        equal=not changed and action is None and terminal,
        changed_frames=len(changed),
        first_difference=changed[0] if changed else None,
        first_event=event,
        first_action=action,
        terminal_equal=terminal,
    )


def run(plan, directory, batch, horizon):
    with SimPool(ROOT, workers=1, batch=batch) as pool:
        job = pool.submit(
            [plan], out=directory, record="full", horizon=horizon, fast_opening=True, retries=0
        )
        (record,) = job.results()
        if job.wait()["phase"] != "complete" or "directory" not in record:
            raise ValueError(f"Step {batch}: {record['status']} {record.get('error', '')}")
    identity = dict(
        stage=record["stage"],
        seed=record["seed"],
        request_sha256=record["request_sha256"],
        snapshot_sha256=record["snapshot_sha256"],
        runtime=job.info["runtime"],
    )
    trial = collect(within(job.path, record["directory"]), record)
    return identity, trial


def sweep(plan, steps, directory, horizon):
    report = dict(reference=steps[0], horizon=horizon, runs=[], ok=True)
    for batch in steps:
        print(f"Running step cap {batch}", file=sys.stderr, flush=True)
        identity, trial = run(plan, directory / f"step-{batch}", batch, horizon)
        summary = trial["summary"]
        if not report["runs"]:
            report.update(input=identity, reference_actions=trial["actions"])
            reference = trial
        else:
            if identity != report["input"]:
                raise ValueError("Mismatch in plan, frozen battle input or runtime")
            summary["comparison"] = compare(reference, trial)
            report["ok"] &= summary["comparison"]["equal"]
        report["runs"].append(dict(batch=batch, **summary))
        report["ok"] &= (
            summary["terminal"]["status"] in ("won", "lost", "horizon")
            and summary["submitted"] == summary["witnessed"]
        )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="One static plan JSON")
    parser.add_argument(
        "--steps", type=int, nargs="+", default=STEPS, help="First cap is reference"
    )
    parser.add_argument("--horizon", type=int, default=11000)
    parser.add_argument("--out", required=True, type=Path, help="Fresh directory under the project")
    parser.add_argument("--keep", action="store_true", help="Retain full screening jobs")
    args = parser.parse_args()
    if (
        len(set(args.steps)) != len(args.steps)
        or len(args.steps) < 2
        or not all(1 <= n <= 256 for n in args.steps)
    ):
        parser.error("Specify two or more distinct step caps in 1..256")
    try:
        plan = json.loads(args.plan.read_bytes())
        if not isinstance(plan, dict) or "plan" in plan:
            raise ValueError("Expected one static plan without a request wrapper")
        out = within(ROOT, (ROOT / args.out).relative_to(ROOT).as_posix())
        out.mkdir(parents=True, exist_ok=False)
        with nullcontext(out) if args.keep else TemporaryDirectory(dir=out) as work:
            report = sweep(plan, args.steps, Path(work), args.horizon)
        data = json.dumps(report, ensure_ascii=False, allow_nan=False)
        (out / "report.json").write_text(data + "\n", encoding="utf8")
        print(data)
        return 0 if report["ok"] else 1
    except (AKMWError, OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
