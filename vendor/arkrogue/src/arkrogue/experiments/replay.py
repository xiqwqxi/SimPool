"""Re-run a native request timeline in an isolated Player, with state witnesses."""

import argparse
from contextlib import ExitStack
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import time

from arkrogue import ArkRogue
from arkrogue.assets.deploy.unity_runtime import resolve_unity_runtime
from arkrogue.core.errors import DomainError
from arkrogue.core.state_access import state_lease
from arkrogue.player.session_client import BattleSessionClient
from .checkpoint import checkpoint, state_digest, verify_checkpoint
from .effects import ACTION_TIMING, DIRECTIONS, action_groups, observe_immediate
from .recalrune import build_recalrune
from .quiet import live_quiet, quiet_mode
from .standard import StandardTable, verify_clock, verify_standard


def configure_scout(
    cases, boundary, horizon, rewind_through, *, passive=False, tiles=()
):
    """Only a fresh, single-plan observation may change temporary durability."""
    os.environ.pop("ARKROGUE_SCOUT_AT", None)
    os.environ.pop("ARKROGUE_SCOUT_TILES", None)
    if boundary is None and not passive:
        if tiles:
            raise ValueError("Tile queries require a scout")
        return
    if (
        type(passive) is not bool
        or type(horizon) is not int
        or not 1 <= horizon <= 2147483647
        or (passive and boundary is not None)
        or (
            not passive
            and (type(boundary) is not int or not 0 <= boundary < horizon - 1)
        )
        or len(cases) != 1
        or rewind_through is not None
        or any(k in cases[0] for k in ("save_at", "resume"))
        or any(
            a["at"] >= (horizon if passive else boundary + 1)
            for a in cases[0]["actions"]
        )
        or any(type(t) is not int or not 0 <= t <= horizon for t in tiles)
        or len(set(tiles)) > 512
    ):
        raise ValueError("Invalid scout prefix, horizon or tile request")
    os.environ["ARKROGUE_SCOUT_AT"] = "passive" if passive else str(boundary)
    if tiles:
        os.environ["ARKROGUE_SCOUT_TILES"] = ",".join(map(str, sorted(set(tiles))))


def freeze_case(app, case, client, table, standard=None, *, selectors=None):
    operators = []
    for op in case["operators"]:
        row = {
            k: v
            for k, v in op.items()
            if k not in ("phase", "skill_index", "template_id")
        }
        row.update(elite=op["phase"], skill=op["skill_index"])
        if op.get("template_id"):
            raise ValueError("Operator templates not supported")
        operators.append(row)
    spec = {
        "schema": "arkrogue-spec-v1",
        "stage": "ro6_n_1_2",
        "topic_id": "rogue_6",
        "seed": case["seed"],
        "operators": operators,
    }
    report = app.validate(spec)
    if not report["valid"]:
        raise ValueError(report["errors"])
    if not case["runes"]:
        if standard is None:
            standard = StandardTable(table.with_name("stage_table.json"))
        return standard.compile(report["battle_input"], case)
    return build_recalrune(
        report["battle_input"],
        stage_id=case["stage"],
        runes=case["runes"],
        seed=case["seed"],
        table_path=table,
        crisis=case.get("crisis"),
        client=client,
        selectors=selectors,
    )


def submit(client, action):
    target = action["target"]
    tick = action["at"]
    match action["kind"]:
        case "deploy":
            return client.deploy(
                target,
                action["row"],
                action["col"],
                DIRECTIONS[action["dir"]],
                immediate_frame=tick,
            )
        case "skill":
            return client.skill(target, immediate_frame=tick)
        case "retreat":
            return client.withdraw(
                action.get("instance_uid", target), immediate_frame=tick
            )
        case _:
            raise ValueError(action)


def wait_ready(host, client, session, *, opening):
    deadline = time.monotonic() + 90
    # Map loading or scene teardown can occupy the Unity thread beyond the host's initial three
    # seconds of grace. Retry only a busy read, never a game command or a
    # previous snapshot. Neither the overall deadline nor the frame gate moves.
    grace = None
    key = "waiting"
    while time.monotonic() < deadline:
        try:
            status = host.refresh(confirm_failure=False)
        except DomainError as exc:
            if not (
                os.environ.get("ARKROGUE_SCREEN_FAST") == "1"
                and exc.code == "player.communication_failed"
                and exc.phase == "status"
                and isinstance(exc.__cause__, OSError)
                and getattr(exc.__cause__, "winerror", None) == 231
            ):
                raise
            if grace is None:
                grace = time.monotonic() + 12
            if time.monotonic() >= grace:
                raise
            time.sleep(0.05)
            continue
        grace = None
        key = status["state_name"]
        if key in ("Failed", "stopped"):
            raise RuntimeError(str(status))
        if opening and key == "Running" and client.state()["is_playing"]:
            client.pause()
            return client.state()
        if (
            not opening
            and key == "EnvironmentReady"
            and status.get("last_record_session") == session
        ):
            return Path(status["last_record"])
        time.sleep(0.025)
    raise TimeoutError(f"session {session}, opening={opening}, state={key}")


def run_case(
    app,
    host,
    resources,
    version,
    case,
    frozen,
    out,
    *,
    horizon,
    batch,
    identity,
    rewind=None,
    scout_at=None,
    scout_passive=False,
    caches=None,
):
    out.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()

    def log(kind, **data):
        with (out / "events.jsonl").open("a", encoding="utf-8") as stream:
            print(
                json.dumps(
                    dict(kind=kind, seconds=round(time.monotonic() - start, 4), **data),
                    ensure_ascii=False,
                ),
                file=stream,
            )

    actions = action_groups(case["actions"])
    requested = list(actions)
    resume = case.get("resume")
    if resume is not None and resume.get("action_timing") != ACTION_TIMING:
        raise ValueError(
            "Incompatible checkpoint action timing. Create a new checkpoint."
        )
    save_at = case.get("save_at")
    focus = {resume["before"]} if resume else set()
    if scout_at is not None:
        focus.update((scout_at, scout_at + 1))
    if save_at is not None:
        focus.add(save_at)
    if any(t > horizon or t < 0 for t in focus):
        raise ValueError("Checkpoint outside requested range")
    ticks = sorted(
        {
            *requested,
            *(i + 1 for i in requested),
            *case.get("checkpoints", []),
            *range(18000, horizon, 18000),
            *focus,
            horizon,
        }
    )
    session = app._start(
        host,
        resources,
        version,
        {"kind": "frozen", "value": frozen},
        "rogue_6",
        **(caches or {}),
    )["session"]
    client = BattleSessionClient(host.snapshot()["pid"])
    state = wait_ready(host, client, session, opening=True)
    log(
        "opening",
        state=state,
        runes=case["runes"],
        actions=case["actions"],
        action_timing=ACTION_TIMING,
    )
    if scout_at is not None or scout_passive:
        log("scout_map", at=scout_at, frame=state["frame"], map=client.map())
    print(
        out.name,
        "open",
        state["stage_id"],
        session,
        state["frame"],
        state["observed_seed"],
        state["step_batch"],
        state["life_point"],
        state["cost"],
        flush=True,
    )
    if (
        state["session"],
        state["stage_id"],
        state["observed_seed"],
        state["step_batch"],
    ) != (session, case["stage"], case["seed"], batch):
        raise RuntimeError("Opening identity or accelerator mismatch")
    if state["frame"] > min([horizon, *requested, *focus]) or not state["paused"]:
        raise RuntimeError("Missed opening")
    if (
        "standard" not in frozen["stage"]
        and state["life_point"] != frozen["roguelike"]["hp"]
    ):
        raise RuntimeError("Unexpected opening life")
    submitted = 0
    witnesses = []
    post_actions = {t + 1 for t in requested}
    drive = time.monotonic()
    for tick in ticks:
        if tick > horizon:
            break
        if tick < state["frame"]:
            continue
        if tick != state["frame"]:
            reply = client.step(
                frames=tick - state["frame"], timeout=180, poll_interval=0.01
            )
            state = reply.pop("state")
            log("step", response=reply)
            if reply["target_frame"] != tick:
                raise RuntimeError("Player advanced outside the requested step")
        log("sample", target=tick, state=state)
        if state["session"] != session:
            raise RuntimeError("Session changed")
        if not state["is_playing"] or state["state"] != "Running":
            break
        if not state["paused"] or state["frame"] != tick or state["pending_ops"]:
            raise RuntimeError(f"Unstable boundary at {tick}")
        if tick in post_actions:
            witnesses.append([tick, state_digest(state)])
        if tick in focus:
            actual = checkpoint(case, frozen, identity, state)
            actual["after_actions"] = witnesses.copy()
            if resume and tick == resume["before"]:
                verify_checkpoint(resume, actual)
                log("restored", before=tick, state_sha256=actual["state_sha256"])
                resume = None
            if tick == save_at:
                with (out / "checkpoint.json").open("x", encoding="utf-8") as sink:
                    json.dump(actual, sink, indent=2)
                log("saved", before=tick, state_sha256=actual["state_sha256"])
                save_at = None
        if tick == horizon:
            if rewind is not None:
                from .rewind import probe

                probe(client, state, rewind, log, submit)
            break
        for a in actions.get(tick, ()):
            try:
                if a.get("skill") and [
                    u.get("skill_id")
                    for u in state["characters"]
                    if u["id"] == a["target"]
                ] != [a["skill"]]:
                    raise ValueError("Equipped skill or target mismatch")
                result = submit(client, a)
            except Exception as error:
                log("rejected", action=a, error=str(error))
                print(out.name, "rejected", a, error, flush=True)
                raise
            log("submit", action=a, receipt=result)
            state = observe_immediate(client, a, result, state, log)
            submitted += 1
    elapsed = time.monotonic() - drive
    print(
        out.name,
        "stop",
        state["state"],
        state["frame"],
        state["is_playing"],
        state["life_point"],
        submitted,
        round(elapsed, 2),
        flush=True,
    )
    if not state["is_playing"] and state["state"] == "Running":
        deadline = time.monotonic() + 5
        while host.refresh()["state_name"] != "Finished":
            if time.monotonic() > deadline:
                raise TimeoutError("No native terminal result")
            time.sleep(0.02)
    host.control("end")
    record = wait_ready(host, client, session, opening=False)
    result = json.loads(record.read_bytes())
    if (
        result["session"] != session
        or result["pid"] != client.control.pid
        or result["input"] != frozen
    ):
        raise RuntimeError("Archive does not match the requested session")
    if "standard" in frozen["stage"]:
        verify_standard(
            frozen["stage"],
            result.get("standard"),
            aligned_clock=identity["aligned_clock"],
        )
    if scout_at is not None or scout_passive:
        receipt = result.get("scout") or {}
        if (
            result["outcome"] != "user_ended"
            or "at" not in receipt
            or receipt.get("at") != scout_at
            or receipt.get("applied") is not (not scout_passive)
            or receipt.get("certification_eligible") is not False
        ):
            raise RuntimeError("Missing isolated scout receipt")
    elif "scout" in result:
        raise RuntimeError("Unexpected scout in an ordinary run")
    log(
        "finish",
        record=str(record),
        outcome=result["outcome"],
        submitted=submitted,
        drive_seconds=elapsed,
    )
    if rewind is not None and not state["is_playing"]:
        raise RuntimeError("Battle ended before managed checkpoint")
    if resume or save_at is not None:
        raise RuntimeError("Battle ended before the requested checkpoint")
    print(
        out.name,
        "record",
        record.name,
        result["outcome"],
        round(time.monotonic() - start, 2),
        flush=True,
    )


def input_spec(case):
    # Only these fields affect freeze_case. Keep rune and operator order.
    return json.dumps(
        {
            k: case[k]
            for k in ("stage", "seed", "operators", "runes", "crisis")
            if k in case
        },
        sort_keys=True,
    )


def preload(app, resources, version, specs, freeze, caches):
    """Use a bounded part of cold startup. Never connect to a starting Player."""
    from arkrogue.app import prepare_battle_input
    from arkrogue.core.battle_wire import encode_battle_input
    from arkrogue.core.errors import DomainError, RemoteError

    prepared = {}
    # On first launch the Player publishes the scene map only after initialization.
    if resources.needs_scene_pairs(version):
        return prepared
    deadline = time.monotonic() + 6
    for spec in dict.fromkeys(specs):
        if len(prepared) >= 6 or time.monotonic() >= deadline:
            break
        try:
            snapshot = app._frozen({"kind": "frozen", "value": freeze(spec)})
            key = hashlib.sha256(encode_battle_input(snapshot)).hexdigest()
            if key in prepared:
                continue
            record = prepare_battle_input(
                resources, version, snapshot, progress=app.progress, **caches
            )
        except (KeyError, TypeError, ValueError, DomainError, RemoteError):
            # Report a later invalid plan in order, after earlier cases are archived.
            if not prepared:
                raise
            break
        prepared[key] = record, hashlib.sha256(record.read_bytes()).digest()
    return prepared


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plans", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--table", type=Path, required=True)
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--horizon", type=int, default=11000)
    parser.add_argument("--rewind-through", type=int)
    scout = parser.add_mutually_exclusive_group()
    scout.add_argument("--scout-at", type=int, help="isolated pre-defeat boundary")
    scout.add_argument(
        "--scout-passive", action="store_true", help="observe without granting life"
    )
    parser.add_argument("--tile-at", type=int, action="append", default=[])
    args = parser.parse_args()
    cases = [json.loads(p.read_bytes()) for p in args.plans]
    configure_scout(
        cases,
        args.scout_at,
        args.horizon,
        args.rewind_through,
        passive=args.scout_passive,
        tiles=args.tile_at,
    )
    standard = None
    for case in cases:
        if not case["runes"]:
            if standard is None:
                standard = StandardTable(args.table.with_name("stage_table.json"))
            standard.stage(case)
    rewind = None
    if args.rewind_through is not None:
        from .rewind import branches

        rewind = branches(
            cases,
            args.horizon,
            args.rewind_through,
        )
        os.environ["ARKROGUE_REWIND_LAB"] = "1"
    else:
        os.environ.pop("ARKROGUE_REWIND_LAB", None)
    os.environ.update(
        ARKROGUE_HEADLESS="1",
        ARKROGUE_QUIET="1",
        ARKROGUE_EXPERIMENT="1",
        ARKROGUE_STEP_BATCH=str(args.batch),
    )
    started = time.monotonic()
    from arkrogue.assets.conversion.store import close_conversion_session
    from arkrogue.assets.planning.planner import close_planning_cache

    with ArkRogue() as app, state_lease(app.state), ExitStack() as cleanup:
        version = app._version()
        resources = app._resources(
            resolve_unity_runtime(app.state, allow_download=False)
        )
        cleanup.callback(resources.close)
        caches = {"planning_cache": {}, "conversion_session": {}}
        cleanup.callback(close_planning_cache, caches["planning_cache"])
        cleanup.callback(close_conversion_session, caches["conversion_session"])
        specs = [input_spec(case) for case in cases]
        table_digest = hashlib.sha256(args.table.read_bytes()).hexdigest()

        @lru_cache(maxsize=16)
        def freeze(spec):
            return freeze_case(app, json.loads(spec), args.client, args.table, standard)

        def prepare_first():
            caches["preloaded"] = preload(
                app, resources, version, specs, freeze, caches
            )

        with app._host(
            resources,
            version,
            topic_id="rogue_6",
            control=True,
            on_launched=prepare_first,
        ) as host:
            print(
                "Player ready",
                host.snapshot()["pid"],
                round(time.monotonic() - started, 2),
                flush=True,
            )
            runtime = app.state / "runtime/player"
            startup = (runtime / "arkrogue-startup.log").read_text(
                encoding="utf-8", errors="replace"
            )
            engine = (runtime / "engine.log").read_text(
                encoding="utf-8", errors="replace"
            )
            pid = host.snapshot()["pid"]
            mode = live_quiet(startup, pid)
            if mode is None or "Renderer: Null Device" in engine:
                raise RuntimeError("Silent headless startup not confirmed")
            binary = runtime / "ArkRoguePlayer.exe"
            identity = {
                "aligned_clock": verify_clock(startup, rewind=rewind is not None),
                "player_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                "material": version.material_version,
                "table_sha256": table_digest,
            }
            if standard is not None:
                identity["stage_table_sha256"] = standard.sha256
            args.out.mkdir(parents=True, exist_ok=True)
            with (args.out / "execution.json").open("x", encoding="utf-8") as meta:
                json.dump(
                    {
                        "pid": host.snapshot()["pid"],
                        "batch": args.batch,
                        "action_timing": ACTION_TIMING,
                        **identity,
                        "plans": [path.stem for path in args.plans],
                    },
                    meta,
                    indent=2,
                )
            for i, path in enumerate(args.plans):
                if rewind is not None and i:
                    break
                current = (runtime / "arkrogue-startup.log").read_text(
                    encoding="utf-8", errors="replace"
                )
                if host.snapshot()["pid"] != pid or live_quiet(current, pid) != mode:
                    raise RuntimeError("Player audio session is no longer muted")
                case = cases[i]
                if hashlib.sha256(args.table.read_bytes()).hexdigest() != table_digest:
                    raise RuntimeError("RecalRune table changed during batch")
                frozen = freeze(specs[i])
                run_case(
                    app,
                    host,
                    resources,
                    version,
                    case,
                    frozen,
                    args.out / f"{i:02}-{path.stem}",
                    horizon=args.horizon,
                    batch=args.batch,
                    identity=identity,
                    rewind=rewind,
                    scout_at=args.scout_at,
                    scout_passive=args.scout_passive,
                    caches=caches,
                )
                current = (runtime / "arkrogue-startup.log").read_text(
                    encoding="utf-8", errors="replace"
                )
                if host.snapshot()["pid"] != pid or live_quiet(current, pid) != mode:
                    raise RuntimeError("Player audio verification failed after battle")
        final = (runtime / "arkrogue-startup.log").read_bytes()
        (args.out / "startup.log").write_bytes(final)
        if quiet_mode(final.decode("utf8", "replace"), pid) != mode:
            raise RuntimeError("Player audio verification failed on shutdown")


if __name__ == "__main__":
    main()
