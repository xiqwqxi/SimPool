"""Query crisis boards and bind a squad/axis to an ordered selection."""

import json
from pathlib import Path

from akmw.infra.paths import within


def add_parser(actions):
    query = actions.add_parser("crisis", help="list free-play maps, inspect nodes or build a plan")
    query.add_argument("map_id", nargs="?", help="board ID, e.g. crisis_v2_05-01")
    query.add_argument("--legacy", action="store_true", help="list pre-V2 and training boards")
    query.add_argument("--node", dest="nodes", action="append", default=[], help="repeat in order")
    query.add_argument("--plan", type=Path, help="team, seed and axis template")
    query.add_argument("--output", type=Path, help="write a new runnable plan from --plan")


def run(args, root):
    from akmw.backends.arkrogue.crisis import CrisisCatalog, receipt
    from akmw.backends.arkrogue.runtime import write

    config = args.config
    if config is None and (root / ".akmw.local/arkrogue-screen.json").is_file():
        config = ".akmw.local/arkrogue-screen.json"
    catalog = CrisisCatalog.from_project(root, config=config)
    if args.map_id is None:
        if args.nodes or args.plan or args.output:
            raise ValueError("Select a crisis map before choosing nodes or a template")
        maps = catalog.legacy if args.legacy else catalog.maps
        return dict(
            scope="free_play",
            boards=[
                dict(
                    **{k: entry[k] for k in ("stage", "name", "season", "stage_type", "level_id")},
                    node_count=len(entry["nodes"]),
                )
                for entry in maps.values()
            ],
        )
    if args.legacy:
        raise ValueError("--legacy filters the map listing only. Use the board ID directly")
    entry = catalog.board(args.map_id)
    if args.plan:
        template = json.loads((root / args.plan).read_bytes())
        if not isinstance(template, dict):
            raise ValueError("Expected a single team and axis plan")
        plan = catalog.plan(template, args.map_id, args.nodes)
        result = receipt(plan["crisis"])
        if args.output:
            path = within(root, (root / args.output).relative_to(root).as_posix())
            path.parent.mkdir(parents=True, exist_ok=True)
            write(path, plan)
            result["plan"] = path.relative_to(root).as_posix()
        return result
    if args.output:
        raise ValueError("--output requires a --plan template")
    if args.nodes:
        return receipt(catalog.select(args.map_id, args.nodes))
    return {k: v for k, v in entry.items() if k != "packs"}
