"""Offline queuing, control and review for ArkRogue screening jobs."""

import json
from pathlib import Path

from akmw.backends.arkrogue.screen.spec import InvalidSource
from akmw.infra.paths import within
from akmw.sim import ScreenJob, SimPool, confirm_wins, first_leak, unit_left


def add_parser(subs, name="screen"):
    command = subs.add_parser(name, help="run, resume and audit SimPool battles")
    command.set_defaults(operation="screen")
    actions = command.add_subparsers(dest="screen_action", required=True)
    from . import crisis

    crisis.add_parser(actions)
    start = actions.add_parser("start", help="create a fresh job and run it")
    start.add_argument("plans", type=Path, nargs="*", help="ordinary JSON plans or case envelopes")
    start.add_argument("--input", type=Path, help="a UTF-8 JSONL file, one candidate per line")
    start.add_argument("--out", type=Path, required=True)
    start.add_argument(
        "--batch",
        type=int,
        help="frame cap per update (fast 256, normal opening 64, client clock 1)",
    )
    opening = start.add_mutually_exclusive_group()
    opening.add_argument(
        "--normal-opening",
        action="store_true",
        help="preserve the normal opening presentation and external pause",
    )
    opening.add_argument(
        "--client-clock",
        action="store_true",
        help="use the full Unity loop for standard stages (batch 1, no --confirm)",
    )
    start.add_argument("--horizon", type=int, default=11000)
    start.add_argument("--retries", type=int, default=1, help="extra attempts after a worker fault")
    start.add_argument("--record", choices=("summary", "full"), default="summary")
    start.add_argument("--observe", type=int, action="append", default=[])
    start.add_argument("--first-leak", action="store_true")
    start.add_argument(
        "--prune",
        action="store_true",
        help="exclude later variants of a failed prefix and mark them pruned",
    )
    start.add_argument("--unit-left", metavar="UNIT_ID")
    start.add_argument("--rules", type=Path, help="JSON list of stop conditions")
    resume = actions.add_parser("resume", help="reconcile receipts and take remaining cases")
    confirm = actions.add_parser(
        "confirm", help="replay existing SimPool wins or audit their ordinary evidence"
    )
    confirm.add_argument("job", type=Path)
    confirm.add_argument(
        "--id", dest="ids", action="append", help="select a winning case ID, repeatable"
    )
    confirm.add_argument(
        "--audit-only",
        action="store_true",
        help="verify existing evidence without launching a Player",
    )
    confirm.add_argument(
        "--retry-incomplete",
        action="store_true",
        help="allow a new attempt after an interrupted run",
    )
    for parser in (start, resume, confirm):
        parser.add_argument(
            "--confirm-limit", type=int, help="maximum new ordinary runs in this invocation"
        )
        parser.add_argument("--confirm-config", type=Path, help="ordinary Player configuration")
    for parser in (start, resume):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="independently replay wins once screening completes",
        )
        parser.add_argument("--workers", type=int, default=1)
        parser.add_argument(
            "--timeout", type=int, default=300, help="seconds per attempt including cold start"
        )
        parser.add_argument(
            "--recycle", type=int, default=250, help="refresh a worker after N cases"
        )
        parser.add_argument("--stream", action="store_true", help="emit JSON lines as cases commit")
    status = actions.add_parser("status", help="read live counts and attempts")
    stats = actions.add_parser("stats", help="show measured timings by stage and active throughput")
    stop = actions.add_parser("stop", help="finish active cases and stop taking pending work")
    verify = actions.add_parser(
        "verify", help="audit receipts and retained full recordings offline"
    )
    window = actions.add_parser("window", help="estimate a rewind window from retained frames")
    window.add_argument("--at", type=int, nargs="+", required=True)
    window.add_argument("--id", help="case ID for a full job, omit for an independent case")
    results = actions.add_parser("results", help="write committed results as JSON lines")
    results.add_argument("--status", action="append", help="filter by status, repeatable")
    export = actions.add_parser("export", help="export a concrete axis for an independent run")
    export.add_argument(
        "--id", required=True, help="case id, defaults to zero-based index in the input"
    )
    for parser in (results, export):
        parser.add_argument("--output", type=Path, required=True)
    for parser in (resume, status, stats, stop, verify, results, export, window):
        parser.add_argument("job", type=Path)
    return actions


def _candidates(root, args):
    if bool(args.plans) == bool(args.input):
        raise ValueError("Choose positional plans or a JSONL file")
    if args.input:
        with (root / args.input).open("rb") as stream:
            for number, line in enumerate(stream, 1):
                if line.strip():
                    try:
                        yield json.loads(line.decode("utf-8-sig"))
                    except (ValueError, RecursionError):
                        yield InvalidSource(f"Invalid UTF-8 JSON on line {number}")
    else:
        for index, path in enumerate(args.plans):
            try:
                yield json.loads((root / path).read_bytes())
            except (ValueError, RecursionError, FileNotFoundError, IsADirectoryError):
                yield InvalidSource(f"Unreadable JSON plan at index {index}")


def run(args, root):
    operation = args.screen_action
    if operation == "crisis":
        from . import crisis

        return crisis.run(args, root)
    if operation == "confirm":
        if args.config is not None:
            raise ValueError("Use --confirm-config for the ordinary Player")
        return confirm_wins(
            root,
            args.job,
            ids=args.ids,
            config=args.confirm_config,
            limit=args.confirm_limit,
            audit_only=args.audit_only,
            retry_incomplete=args.retry_incomplete,
        )
    if operation != "start":
        if operation == "window":
            from akmw.sim import rewind_windows

            if args.id is None:
                limits = rewind_windows(root / args.job, args.at)
            else:
                limits = ScreenJob.open(root, args.job).rewind_windows(args.id, args.at)
            return limits[0] if len(limits) == 1 else limits
        job = ScreenJob.open(root, args.job)
        if operation == "stop":
            job.stop()
        if operation in ("status", "stop"):
            return job.status()
        if operation == "stats":
            return job.stats()
        if operation == "verify":
            return job.verify()
        if operation in ("results", "export"):
            path = within(root, (root / args.output).relative_to(root).as_posix())
            path.parent.mkdir(parents=True, exist_ok=True)
            if operation == "export":
                plan = job.replay_plan(args.id)
                with path.open("x", encoding="utf8") as stream:
                    json.dump(plan, stream, indent=2, ensure_ascii=False, allow_nan=False)
                    stream.write("\n")
                return dict(plan=str(args.output), id=args.id, certification_eligible=False)
            count = 0
            with path.open("x", encoding="utf8") as stream:
                for item in job.results():
                    if not args.status or item["status"] in args.status:
                        print(json.dumps(item, ensure_ascii=False, allow_nan=False), file=stream)
                        count += 1
            return dict(count=count, output=str(args.output), certification_eligible=False)
    confirmation = dict(
        confirm=args.confirm, confirm_limit=args.confirm_limit, confirm_config=args.confirm_config
    )
    batch = args.batch if operation == "start" else job.info["batch"]
    with SimPool(
        root,
        config=args.config,
        workers=args.workers,
        batch=batch,
        timeout=args.timeout,
        recycle=args.recycle,
    ) as pool:
        if operation == "start":
            rules = json.loads((root / args.rules).read_bytes()) if args.rules else []
            if not isinstance(rules, list):
                raise ValueError("Expected a list of screen conditions")
            if args.first_leak:
                rules.append(first_leak())
            if args.unit_left:
                rules.append(unit_left(args.unit_left))
            job = pool.submit(
                _candidates(root, args),
                out=args.out,
                horizon=args.horizon,
                stop_when=rules,
                observe=args.observe,
                record=args.record,
                retries=args.retries,
                fast_opening=not args.normal_opening,
                client_clock=args.client_clock,
                prune=args.prune,
                **confirmation,
            )
        else:
            job = pool.resume(args.job, **confirmation)
        try:
            if args.stream:
                for item in job.results():
                    print(json.dumps(item, ensure_ascii=False, allow_nan=False), flush=True)
            return job.wait()
        except KeyboardInterrupt:
            job.stop()
            return job.wait()
