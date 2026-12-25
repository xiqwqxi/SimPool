"""Pair a normal Player archive with an isolated diagnostic replay."""

import json
from pathlib import Path

from akmw.backends.arkrogue import ArkRogueEvaluator, inspect_case
from akmw.backends.arkrogue import scout as backend
from akmw.backends.arkrogue.comparison import compare_cases
from akmw.backends.arkrogue.plans import Plan, check_stages, prepare
from akmw.backends.arkrogue.runtime import runtime_identity, write
from akmw.backends.arkrogue.stages import query
from akmw.backends.arkrogue.trace import require
from akmw.contracts.errors import AKMWError
from akmw.contracts.version import stable_digest
from akmw.infra.paths import within

from .scout_evidence import _load, _verify_actions


def _plan(control):
    return control["plan"].model_dump(exclude_none=True)


def _source(root, name, horizon, passive):
    path = within(root, name)
    plan, frozen = _load(path)
    summary = inspect_case(path)
    backend.check_control(summary, horizon, passive=passive)
    _verify_actions(path, summary, plan, 0, require_placement=True)
    runtime = runtime_identity(summary.get("runtime"), standard=not plan.runes)
    require(all(runtime.values()), "Incomplete Player identity on scout control")
    source = dict(
        plan=plan,
        frozen=frozen,
        summary=summary,
        runtime=runtime,
        evidence=stable_digest(summary["sha256"], domain="arkrogue-case/1"),
    )
    return path, source


def _replayed(root, original, path, control, horizon, passive):
    if not original:
        return
    old, previous = _source(root, original["case"], horizon, passive)
    require(
        previous["evidence"] == original["evidence"]
        and _plan(previous) == _plan(control)
        and previous["summary"]["frame"] == control["summary"]["frame"]
        and previous["summary"]["outcome"] == control["summary"]["outcome"]
        and compare_cases(old, path)["matching_window"],
        "New Player did not reproduce the archived control",
    )


def _key(manifest):
    return stable_digest(
        {k: v for k, v in manifest.items() if k != "digest"}, domain="scout-manifest/1"
    )


def _valid_tiles(frames, horizon):
    return (
        isinstance(frames, (tuple, list))
        and all(type(t) is int and 0 <= t <= horizon for t in frames)
        and len(set(frames)) <= 512
    )


def collect(
    root,
    *,
    out,
    case=None,
    plan=None,
    empty=False,
    stage=None,
    difficulty=None,
    group=None,
    slot=1,
    batch=None,
    passive=False,
    tile_at=(),
    horizon=30000,
    config=None,
):
    """A plan gets its own normal run. A current-build archive needs only one new run."""
    root = Path(root).resolve()
    if (
        (case is None) == (plan is None)
        or type(slot) is not int
        or not 1 <= slot <= 64
        or (batch is not None and (type(batch) is not int or not 1 <= batch <= 64))
        or type(horizon) is not int
        or not 2 <= horizon <= 2147483647
        or type(empty) is not bool
        or type(passive) is not bool
        or not _valid_tiles(tile_at, horizon)
    ):
        raise ValueError("Invalid scout input, slot, batch, horizon or tile frames")
    folder = within(root, Path(out).as_posix())
    if folder.exists():
        raise FileExistsError(folder)
    path = source = original = None
    if case is not None:
        if empty or stage or difficulty or group:
            raise ValueError("An archived case must keep its exact stage and actions")
        path, source = _source(root, Path(case).as_posix(), horizon, passive)
        candidate = _plan(source)
        if batch is None:
            with (path / "events.jsonl").open("rb") as stream:
                batch = json.loads(stream.readline())["state"].get("step_batch", 64)
            require(type(batch) is int and 1 <= batch <= 64, "Invalid control step batch")
    else:
        candidate = backend.read(within(root, Path(plan).as_posix()))
        if not stage and (difficulty or group):
            raise ValueError("Supply --stage with difficulty and group")
        if empty:
            candidate = dict(candidate, actions=[], checkpoints=[])
    batch = batch or 64
    player = ArkRogueEvaluator.from_project(root, config).installation
    if stage:
        if candidate.get("runes"):
            raise ValueError("RecalRune cannot be combined with a standard stage")
        row = query(
            player.table.with_name("stage_table.json"), stage, difficulty=difficulty, group=group
        )
        candidate = dict(candidate, stage=row["id"])
    plan = prepare(candidate, None, horizon, False)
    tile_at = sorted(set(tile_at) | {a["at"] for a in plan["actions"] if a["at"] <= horizon})
    if not _valid_tiles(tile_at, horizon):
        raise ValueError("At most 512 distinct tile queries including action boundaries")
    player.check(slot)
    advisories = check_stages([plan], player, [slot])
    folder.mkdir(parents=True)
    limit = horizon
    if source and source["runtime"]["player_sha256"] != player.player_sha256:
        if passive:
            limit = source["summary"]["frame"]
        original = dict(case=path.relative_to(root).as_posix(), evidence=source["evidence"])
        source = None
    if source is None:
        path = backend.normal_control(
            player, folder / "control", plan, slot=slot, batch=batch, horizon=limit
        )
        path, source = _source(root, path.relative_to(root).as_posix(), horizon, passive)
        _replayed(root, original, path, source, horizon, passive)
    through = source["summary"]["frame"]
    hashes = backend.launch(
        player,
        folder,
        plan,
        through,
        slot=slot,
        batch=batch,
        horizon=horizon,
        passive=passive,
        tile_at=tile_at,
    )
    manifest = dict(
        schema="akmw-scout/1",
        certification_eligible=False,
        passive=passive,
        tile_at=tile_at,
        control=path.relative_to(root).as_posix(),
        evidence=source["evidence"],
        replayed_from=original,
        slot=slot,
        batch=batch,
        horizon=horizon,
        empty=not plan["actions"],
        advisories=advisories,
        sha256=hashes,
    )
    manifest["digest"] = _key(manifest)
    write(folder / "scout.json", manifest)
    return folder


def verify(root, folder):
    """Read-only and usable on a machine without the simulation runtime."""
    root = Path(root).resolve()
    folder = within(root, Path(folder).as_posix())
    manifest = backend.read(within(folder, "scout.json"))
    require(
        isinstance(manifest, dict)
        and manifest.get("schema") == "akmw-scout/1"
        and type(manifest.get("passive")) is bool
        and type(manifest.get("horizon")) is int
        and 2 <= manifest["horizon"] <= 2147483647
        and _valid_tiles(manifest.get("tile_at"), manifest["horizon"])
        and manifest.get("certification_eligible") is False
        and manifest.get("digest") == _key(manifest),
        "Invalid scout manifest",
    )
    path, source = _source(root, manifest["control"], manifest["horizon"], manifest["passive"])
    require(source["evidence"] == manifest["evidence"], "Changed control archive")
    _replayed(
        root, manifest["replayed_from"], path, source, manifest["horizon"], manifest["passive"]
    )
    result = backend.verify(folder, path, _plan(source), source["summary"], manifest)
    plan = Plan.model_validate(result["prefix"])
    expected = len(plan.actions)
    _verify_actions(
        result["directory"],
        dict(
            stage=plan.stage,
            seed=plan.seed,
            pid=result["pid"],
            session=result["session"],
            trace=result["trace"],
            submitted=expected,
            witnessed=expected,
            unwitnessed=[],
        ),
        plan,
        0,
        require_placement=True,
    )
    return manifest, source, result


def load_scout(root, folder):
    """Verify once, then seek arbitrary frames and event windows without a running Player."""
    return verified_scout(root, folder)[0]


def verified_scout(root, folder):
    """Return the paired control too, so planning need not rescan its complete trace."""
    from akmw.backends.arkrogue.scout_observation import ScoutTimeline

    manifest, control, scout = verify(root, folder)
    summary = control["summary"]
    plan = _plan(control)
    defeat = summary["frame"] if summary["outcome"] == "lose" else None
    timeline = ScoutTimeline(scout, defeat)
    report = dict(
        schema="akmw-scout-report/1",
        certification_eligible=False,
        scout=manifest["digest"],
        passive=manifest["passive"],
        requested_tiles=manifest["tile_at"],
        unreached_tiles=[t for t in manifest["tile_at"] if t > scout["end"]],
        stage=plan["stage"],
        seed=plan["seed"],
        runes=plan["runes"],
        control=manifest["control"],
        control_evidence=control["evidence"],
        runtime=control["runtime"],
        replayed_from=manifest["replayed_from"],
        empty=manifest["empty"],
        horizon=manifest["horizon"],
        defeat=defeat,
        control_outcome=summary["outcome"],
        control_life=summary["life"],
        actions=scout["prefix"]["actions"],
        ignored_actions=plan["actions"][len(scout["prefix"]["actions"]) :],
        matched_through=summary["frame"],
        prefix_digest=scout["prefix_digest"],
        intervention_after=None if manifest["passive"] else defeat - 1,
        reserve=0 if manifest["passive"] else 4096,
        engine_stop=scout["stop"],
        end=scout["end"],
        scale=1 << 32,
        standard=summary.get("standard"),
        **timeline.report,
    )
    report["digest"] = stable_digest(report, domain="scout-report/1")
    timeline.report = report
    return timeline, control


def brief(report):
    coverage = report["coverage"]
    leaks = [r for r in report["leaks"] if r["phase"] == "later"]
    return dict(
        stage=report["stage"],
        seed=report["seed"],
        control=report["control"],
        outcome=report["control_outcome"],
        passive=report["passive"],
        defeat=report["defeat"],
        end=report["end"],
        certification_eligible=False,
        engine_stop=report["engine_stop"],
        matched_through=report["matched_through"],
        unreached_tiles=report["unreached_tiles"],
        skipped_actions=len(report["ignored_actions"]),
        coverage={
            k: coverage[k]
            for k in (
                "main_planned",
                "main_observed",
                "summoned",
                "other",
                "appeared",
                "births_after_defeat",
                "last_spawn",
                "pending",
                "remaining_at_end",
                "main_complete",
                "bindings_complete",
                "settled",
                "complete",
            )
        },
        later_leaks=len(leaks),
        from_already_present=sum(
            r["born"] is not None and r["born"] <= report["defeat"] for r in leaks
        ),
        next_spawn=next(
            (s["frame"] for s in report["spawns"] if s["frame"] > report["matched_through"]), None
        ),
        next_exit=leaks[0] if leaks else None,
    )


def view(timeline, args):
    report = timeline.report
    if args.ordinal is not None and not args.unit:
        raise ValueError("--ordinal requires --unit")
    if args.kind and args.events is None:
        raise ValueError("--kind requires --events")
    result = {
        k: report[k]
        for k in ("stage", "seed", "scout", "defeat", "end", "certification_eligible", "passive")
    }
    if args.frame is not None:
        result.update(timeline.frame(args.frame))
    elif args.full:
        return report
    elif args.unit:
        units = timeline.unit(args.unit, args.ordinal)
        if not units:
            raise AKMWError("DATA_INCOMPLETE", "Unit not observed in this scout")
        ids = {u["uid"] for u in units if u["side"] == "enemy"}
        result.update(
            units=units,
            spawns=[s for s in report["spawns"] if s["uid"] in ids],
            leaks=[s for s in report["leaks"] if s["uid"] in ids],
        )
    elif args.cell:
        result.update(cell=args.cell, visits=timeline.cell(*args.cell))
    elif args.events:
        result.update(events=list(timeline.events(*args.events, kinds=args.kind or ())))
    elif args.timeline:
        result.update(
            waves=report["schedule"]["waves"], spawns=report["spawns"], coverage=report["coverage"]
        )
    elif args.leaks:
        result.update(leaks=report["leaks"])
    elif args.schedule:
        result.update(schedule=report["schedule"], coverage=report["coverage"])
    else:
        return brief(report)
    return result


def scout_command(root, args):
    if args.operation == "scout":
        folder = collect(
            root,
            **{
                k: getattr(args, k)
                for k in (
                    "out",
                    "case",
                    "plan",
                    "empty",
                    "stage",
                    "difficulty",
                    "group",
                    "batch",
                    "horizon",
                    "config",
                    "slot",
                    "passive",
                    "tile_at",
                )
            },
        )
        report = load_scout(root, folder.relative_to(root)).report
        write(folder / "report.json", report)
        return dict(brief(report), directory=args.out.as_posix())
    return view(load_scout(root, args.scout), args)
