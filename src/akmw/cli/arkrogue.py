"""AKMW interface for the isolated ArkRogue experiment backend."""

from pathlib import Path


def _fork_parsers(subs, selection):
    verify = subs.add_parser(
        "verify-fork", help="compare saved branches to independent cases offline"
    )
    verify.add_argument("trial", type=Path)
    source = verify.add_mutually_exclusive_group(required=True)
    source.add_argument("--against", type=Path, nargs="+", help="independent case directories")
    source.add_argument("--job", type=Path, help="full SimPool screening job")
    verify.add_argument("--ids", nargs="+", help="case IDs from --job in plan order")
    fork = subs.add_parser("fork", help="experimental same-session rewind with a repeated control")
    verify.set_defaults(operation="verify-fork")
    fork.set_defaults(operation="fork")
    selection(fork)
    fork.add_argument("--stage", help="select a standard stage by code or ID")
    fork.add_argument("plans", type=Path, nargs="+")
    fork.add_argument("--at", type=int, required=True)
    fork.add_argument("--through", type=int, required=True)
    fork.add_argument("--out", type=Path, required=True)
    fork.add_argument("--slot", type=int, default=1)
    fork.add_argument("--batch", type=int, default=64)
    fork.add_argument(
        "--skill-times",
        type=int,
        nargs="+",
        help="sweep the skill at --at, starting with its original frame",
    )
    fork.add_argument(
        "--against", type=Path, nargs="+", help="independent run directories in plan order"
    )


def add_parsers(commands):
    parser = commands.add_parser("arkrogue", help="isolated Player experiments and trace queries")
    subs = parser.add_subparsers(dest="operation", required=True)
    from . import screen

    screen.add_parser(subs)
    stages = subs.add_parser("stages", help="resolve a code or inspect local StageDB eligibility")
    stages.add_argument("key", nargs="?", help="stageId or display code such as 7-18")
    stages.add_argument("--table", type=Path, help="stage_table.json, overrides local installation")
    stages.add_argument("--type", dest="stage_type", help="list rows of this stage type")
    stages.add_argument("--include-unavailable", action="store_true")

    def selection(command):
        command.add_argument("--difficulty", type=str.upper, choices=("NORMAL", "FOUR_STAR"))
        command.add_argument(
            "--group", type=str.upper, choices=("NONE", "EASY", "NORMAL", "TOUGH", "ALL")
        )

    selection(stages)
    scout = subs.add_parser("scout", help="inspect a battle or follow waves after a real loss")
    source = scout.add_mutually_exclusive_group(required=True)
    source.add_argument("--case", type=Path, help="verified regular case")
    source.add_argument("--plan", type=Path, help="run an independent control first")
    scout.add_argument("--empty", action="store_true", help="remove all actions from --plan")
    scout.add_argument("--stage", help="select a standard stage for --plan")
    selection(scout)
    scout.add_argument("--out", type=Path, required=True)
    scout.add_argument("--slot", type=int, default=1)
    scout.add_argument("--batch", type=int, help="defaults to the archived batch, else 64")
    scout.add_argument(
        "--passive", action="store_true", help="observe only, even for wins or a partial trace"
    )
    scout.add_argument(
        "--tile-at",
        type=int,
        action="append",
        default=[],
        help="additional exact card tile sample, repeatable",
    )
    scout.add_argument(
        "--horizon", type=int, default=30000, help="absolute last frame for both runs"
    )
    review = subs.add_parser("review-scout", help="verify and inspect a scout offline")
    review.add_argument("scout", type=Path)
    mode = review.add_mutually_exclusive_group()
    mode.add_argument("--full", action="store_true")
    mode.add_argument("--timeline", action="store_true", help="all actual appearances and fates")
    mode.add_argument(
        "--leaks", action="store_true", help="exit callbacks and actual durability changes"
    )
    mode.add_argument(
        "--schedule", action="store_true", help="enabled waves, actions and creation frames"
    )
    mode.add_argument("--frame", type=int, help="tiles, cards, blocks and observed readiness")
    mode.add_argument("--unit", help="enemy or character resource id")
    mode.add_argument(
        "--cell", type=int, nargs=2, metavar=("ROW", "COL"), help="observed visits to a map cell"
    )
    mode.add_argument(
        "--events",
        type=int,
        nargs=2,
        metavar=("FIRST", "LAST"),
        help="inclusive native event window",
    )
    review.add_argument("--ordinal", type=int, help="one-based occurrence of --unit")
    review.add_argument(
        "--kind", action="append", help="event kind filter for --events, repeatable"
    )
    _fork_parsers(subs, selection)
    _fork_parsers(screen.add_parser(commands, name="sim"), selection)
    for name, help_text in (
        ("run", "execute one or more plans in isolated slots"),
        ("save", "stop at a pre-request boundary and save a replay checkpoint"),
        ("restore", "replay a verified prefix and execute one or more branches"),
    ):
        command = subs.add_parser(name, help=help_text)
        if name == "restore":
            command.add_argument("checkpoint", type=Path)
        else:
            selection(command)
            command.add_argument("--stage", help="select a standard stage by code or ID")
        command.add_argument("plans", type=Path, nargs="+")
        command.add_argument("--out", type=Path, required=True)
        command.add_argument("--workers", type=int, default=1)
        command.add_argument("--batch", type=int, default=64)
        if name == "save":
            command.add_argument("--at", type=int, required=True)
        else:
            command.add_argument("--horizon", type=int, default=11000)
        if name == "run":
            command.add_argument("--save-at", type=int, help="also save a checkpoint and continue")
    attribution = subs.add_parser("attribution", help="review direct HP sources in a verified case")
    attribution.add_argument("case", type=Path)
    attribution.add_argument("--start", type=int)
    attribution.add_argument("--end", type=int)
    attribution.add_argument("--unit", help="target resource ID")
    attribution.add_argument(
        "--ordinal", type=int, help="one-based enemy appearance in this resource"
    )
    compare = subs.add_parser("compare", help="compare frame histories of two verified cases")
    compare.add_argument("left", type=Path)
    compare.add_argument("right", type=Path)
    compare.add_argument("--through", type=int)
    inspect = subs.add_parser("inspect", help="verify archived events and reconstruct one frame")
    inspect.add_argument("case", type=Path, help="case directory containing record.json")
    inspect.add_argument("--frame", type=int)
    inspect.add_argument("--unit", help="unit resource ID at the selected frame")


def run(args, root):
    import json

    from akmw.backends.arkrogue import ArkRogueEvaluator, inspect_case
    from akmw.contracts.errors import AKMWError

    if args.operation == "screen":
        from . import screen

        return screen.run(args, root)
    if args.operation in ("scout", "review-scout"):
        from akmw.application.scout import scout_command

        return scout_command(root, args)
    if args.operation == "stages":
        from akmw.backends.arkrogue.stages import query

        if args.table:
            table, state = root / args.table, None
        else:
            installation = ArkRogueEvaluator.from_project(root, args.config).installation
            table, state = installation.table.with_name("stage_table.json"), installation.state(1)
        try:
            return query(
                table,
                args.key,
                difficulty=args.difficulty,
                group=args.group,
                stage_type=args.stage_type,
                include_unavailable=args.include_unavailable,
                state=state,
            )
        except ValueError as exc:
            raise AKMWError("SCHEMA_MISMATCH", str(exc)) from exc

    if args.operation == "verify-fork":
        from akmw.backends.arkrogue.rewind import verify_fork

        if (args.job is None) != (args.ids is None):
            raise ValueError("Use --job and --ids together for screening references")
        if args.job is not None:
            from akmw.sim import ScreenJob

            return ScreenJob.open(root, args.job).verify_fork(root / args.trial, args.ids)
        return verify_fork(root / args.trial, [root / p for p in args.against])
    if args.operation == "inspect":
        return inspect_case(root / args.case, args.frame, args.unit)
    if args.operation == "attribution":
        from akmw.application.attribution import attribute_hp

        return attribute_hp(
            root / args.case, start=args.start, end=args.end, unit=args.unit, ordinal=args.ordinal
        )
    if args.operation == "compare":
        from akmw.backends.arkrogue.comparison import compare_cases

        return compare_cases(root / args.left, root / args.right, args.through)
    checkpoint = None
    if args.operation == "restore":
        checkpoint = json.loads((root / args.checkpoint).read_bytes())
        if not isinstance(checkpoint, dict):
            raise AKMWError("SNAPSHOT_INCOMPATIBLE", "A replay checkpoint is required")
    pool = None
    if args.command == "sim" and args.operation == "fork":
        from akmw.sim import SimPool

        pool = SimPool(root, config=args.config, workers=args.slot, batch=args.batch)
        evaluator = ArkRogueEvaluator(root, pool.install)
    else:
        evaluator = ArkRogueEvaluator.from_project(root, args.config)
    plans = [json.loads((root / path).read_bytes()) for path in args.plans]
    if getattr(args, "stage", None) is not None:
        from akmw.backends.arkrogue.stages import query

        if any(not isinstance(p, dict) or p.get("runes") for p in plans):
            raise AKMWError("SCHEMA_MISMATCH", "--stage expects standard plans without runes")
        try:
            stage = query(
                evaluator.installation.table.with_name("stage_table.json"),
                args.stage,
                difficulty=args.difficulty,
                group=args.group,
            )
        except ValueError as exc:
            raise AKMWError("SCHEMA_MISMATCH", str(exc)) from exc
        plans = [dict(plan, stage=stage["id"]) for plan in plans]
    elif getattr(args, "difficulty", None) or getattr(args, "group", None):
        raise AKMWError("SCHEMA_MISMATCH", "Specify --stage with --group or --difficulty")
    if args.operation == "fork":
        from akmw.backends.arkrogue.rewind import fork, skill_times

        if args.skill_times is not None:
            plans = skill_times(plans, args.at, args.through, args.skill_times)
        options = dict(
            at=args.at,
            through=args.through,
            slot=args.slot,
            out=args.out,
            references=[root / p for p in args.against] if args.against else None,
        )
        if pool is not None:
            return pool.fork(plans, **options)
        return fork(evaluator, plans, batch=args.batch, **options)
    return evaluator.evaluate_many(
        plans,
        out=args.out,
        names=[p.stem for p in args.plans],
        workers=args.workers,
        batch=args.batch,
        horizon=args.at if args.operation == "save" else args.horizon,
        save=args.operation == "save",
        save_at=getattr(args, "save_at", None),
        checkpoint=checkpoint,
    )
