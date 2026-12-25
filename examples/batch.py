"""Sweep seeds from a local plan. Emit JSONL and keep the job in its own directory."""

import argparse
import json
import sys
from pathlib import Path


def candidates(template, count):
    # The first case keeps the seed supplied by the plan. Never mutate the template.
    seed = template["seed"]
    if type(seed) is not int or not 0 <= seed < 2147483647:
        raise ValueError("Expected a valid nonnegative seed")
    for i in range(count):
        value = (seed + i) % 2147483647
        yield {"id": f"seed-{value}", "plan": {**template, "seed": value}}


def emit(row):
    print(json.dumps(row, ensure_ascii=False, allow_nan=False), flush=True)


def execute(args):
    from akmw.sim import SimPool

    root = args.project_root.resolve()
    confirmation = {"confirm": args.confirm, "confirm_limit": args.confirm_limit}
    with SimPool(root, workers=args.workers) as pool:
        if args.resume:
            job = pool.resume(args.out, **confirmation)
        else:
            plan = json.loads((root / (args.plan or "examples/1-7.json")).read_bytes())
            job = pool.submit(
                candidates(plan, args.count or 8),
                out=args.out,
                record=args.record or "summary",
                **confirmation,
            )
        try:
            for row in job.results():
                keys = (
                    "id",
                    "index",
                    "status",
                    "stage",
                    "seed",
                    "frame",
                    "life",
                    "remaining",
                    "submitted",
                    "witnessed",
                    "certification_eligible",
                    "error",
                )
                emit({"type": "case", **{key: row[key] for key in keys if key in row}})
            summary = job.wait()
        except KeyboardInterrupt:
            job.stop()
            emit({"type": "summary", **job.wait()})
            return 130
    emit({"type": "summary", **summary})
    counts = summary["counts"]
    if summary["finished"] != summary["total"] or any(
        counts.get(key) for key in ("invalid", "error", "policy_error")
    ):
        return 1
    if args.confirm:
        replay = summary.get("confirmation")
        if replay is None or set(replay["counts"]) - {"confirmed", "pending"}:
            return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path("."))
    parser.add_argument("--workers", type=int, default=1, help="number of prepared slots to use")
    parser.add_argument("--out", type=Path, help="job directory under the project root")
    parser.add_argument("--plan", type=Path, help="template JSON, defaults to examples/1-7.json")
    parser.add_argument("--count", type=int, help="number of seeds, defaults to 8")
    parser.add_argument("--record", choices=("summary", "full"), help="default: summary")
    parser.add_argument("--confirm", action="store_true", help="independently replay screen wins")
    parser.add_argument("--confirm-limit", type=int, help="maximum new independent replays")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resume", action="store_true", help="resume the existing job at --out")
    mode.add_argument("--dry-run", action="store_true", help="emit candidate JSONL only")
    args = parser.parse_args(argv)
    if args.workers < 1 or (args.count is not None and not 1 <= args.count <= 2147483647):
        parser.error("use positive workers and a count in 1..2147483647")
    if args.resume and any((args.plan, args.count, args.record)):
        parser.error("--resume uses the archived plans and recording mode")
    if not args.dry_run and args.out is None:
        parser.error("--out is required for execution")
    if args.dry_run and (args.out or args.confirm):
        parser.error("--dry-run only prints inputs, omit --out and --confirm")
    if args.confirm_limit is not None and (not args.confirm or args.confirm_limit < 1):
        parser.error("--confirm-limit needs --confirm and a positive number")
    if args.dry_run:
        plan = json.loads((args.project_root / (args.plan or "examples/1-7.json")).read_bytes())
        for row in candidates(plan, args.count or 8):
            emit(row)
        return 0
    return execute(args)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        raise SystemExit(main())
    except (OSError, KeyError, TypeError, ValueError, ImportError) as error:
        emit(
            {
                "type": "error",
                "code": type(error).__name__,
                "message": "Check setup, plan and output path",
            }
        )
        raise SystemExit(2) from None
    except Exception as error:
        emit(
            {
                "type": "error",
                "code": getattr(error, "code", type(error).__name__),
                "message": str(error),
            }
        )
        raise SystemExit(2) from None
