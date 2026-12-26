"""Private, serial JSON-lines worker for AKMW screening. No user code runs here."""

import argparse
from contextlib import ExitStack
from functools import lru_cache
from collections import OrderedDict
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

from arkrogue import ArkRogue
from arkrogue.assets.conversion.store import close_conversion_session
from arkrogue.assets.deploy.unity_runtime import resolve_unity_runtime
from arkrogue.assets.planning.planner import close_planning_cache
from arkrogue.core.errors import DomainError
from arkrogue.core.state_access import state_lease
from arkrogue.spec.resolution.models import encoded, identity

from .effects import ACTION_TIMING
from .replay import configure_scout, freeze_case, input_spec, preload
from .screen_case import run_screen
from .screen_pool import bind_output, publish
from .quiet import live_quiet
from .recalrune import _selector_enums
from .standard import StandardTable, verify_clock

PROTOCOL = "akmw-screen/1"


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def watch_owner():
    """The private worker owns a kill-on-close Player job. Do not orphan it on controller loss."""
    owner = os.environ.get("ARKROGUE_SCREEN_PARENT")
    if owner is None:
        return
    import ctypes
    from ctypes import wintypes
    import threading

    if int(owner) != os.getppid():
        raise RuntimeError("Expected the launching screen controller")
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    api.OpenProcess.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    api.WaitForSingleObject.restype = wintypes.DWORD
    handle = api.OpenProcess(0x00100000, False, int(owner))  # SYNCHRONIZE only
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())

    def observe():
        api.WaitForSingleObject(handle, 0xFFFFFFFF)
        # Only the worker exits. The OS releases its lease and owned Player.
        os._exit(3)

    threading.Thread(target=observe, daemon=True, name="screen-parent").start()


def driver_sha256():
    root = Path(__file__).resolve().parents[1]
    sources = {p.relative_to(root).as_posix(): digest(p) for p in root.rglob("*.py")}
    return hashlib.sha256(
        json.dumps(sources, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def send(event, **fields):
    data = json.dumps(dict(event=event, **fields), allow_nan=False, ensure_ascii=True)
    print(PROTOCOL, data, flush=True)


def read():
    line = sys.stdin.buffer.readline()
    if not line:
        return {"cmd": "close"}
    return json.loads(line)


def verify(runtime, pid, *, evidence=None):
    startup = (runtime / "arkrogue-startup.log").read_text("utf8", errors="replace")
    mode = live_quiet(startup, pid)
    if mode is None:
        raise RuntimeError("Silent Player session could not be verified")
    if mode == "no_outputs" and evidence is not None:
        rows = [line for line in startup.splitlines() if line.startswith("quiet_")]
        # Preserve the actual native records separately from the sealed worker identity.
        with evidence.open("x", encoding="utf8", newline="\n") as stream:
            stream.write("\n".join(rows[:2] + rows[-2:]) + "\n")
    return "experiment_screen_step_v1" in startup.splitlines()


def process(request, *, args, app, host, resources, version, caches, freeze, identity):
    token = request["token"]
    task = request["task"]
    if request["cmd"] != "run" or not re.fullmatch(r"[a-f0-9]{32}", token):
        raise ValueError("Invalid screen ticket")
    if (
        not 0 < task["horizon"] <= 2147483647
        or {"resume", "save_at"} & task["plan"].keys()
    ):
        raise ValueError("Screen jobs require fresh inputs")
    hashed = hashlib.sha256(
        json.dumps(
            task,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode()
    ).hexdigest()
    if hashed != request["digest"]:
        raise ValueError("Ticket does not match task")
    work = args.out.parent.parent / "attempts" / token
    if work.resolve() != work or not work.is_dir():
        raise ValueError("Unexpected trial directory")
    started = time.monotonic()
    detail = dict(schema=PROTOCOL, token=token, digest=hashed, worker=identity)
    scripted = (
        {a["at"] for a in task["plan"]["actions"]} if task["decide_at"] else set()
    )

    def decide(state):
        send("decision", token=token, state=state)
        reply = read()
        if (reply["cmd"], reply.get("token"), reply.get("frame")) != (
            "decision",
            token,
            state["frame"],
        ):
            raise RuntimeError("Unrelated screening decision")
        decision = reply["decision"]
        if "action" in decision and state["frame"] in scripted:
            # Preserve intent even if an earlier scripted action is rejected.
            detail.setdefault("appended", []).append(decision["action"])
        return decision

    try:
        frozen = freeze(input_spec(task["plan"]))
        if identity.get("client_clock") and "standard" not in frozen["stage"]:
            raise ValueError("Client clock requires a standard stage")
    except (DomainError, ValueError, TypeError, KeyError, IndexError) as exc:
        # No battle command has been issued. Leave an input error, not a loss.
        detail["invalid"] = f"{type(exc).__name__}: {exc}"
    else:
        record = run_screen(
            app,
            host,
            resources,
            version,
            task,
            frozen,
            caches,
            args.batch,
            work,
            decide,
            reply_state=identity["step_reply"],
            aligned_clock=identity["aligned_clock"],
            client_clock=identity["client_clock"],
            selective=request.get("selective_witness") is True,
        )
        detail["record"] = record.name
        detail["sha256"] = {
            "events.jsonl": digest(work / "events.jsonl"),
            "record.json": digest(record),
            "frames.jsonl": digest(record.with_suffix(".events.jsonl")),
        }
    if host.snapshot()["pid"] != identity["pid"]:
        raise RuntimeError("Resident Player changed")
    verify(app.state / "runtime/player", identity["pid"], evidence=work / "quiet.log")
    detail["seconds"] = round(time.monotonic() - started, 5)
    publish(work / "done.json", detail)
    send("done", token=token)


def seed_cache(compile_case):
    """Cache the immutable compiler output per ordered team, map and rune selection."""
    templates = OrderedDict()

    def freeze(spec):
        case = json.loads(spec)
        seed = case["seed"]
        if type(seed) is not int or not 0 <= seed <= 2147483646:
            raise ValueError("Seed outside the Player v1 range")
        shape = encoded({k: v for k, v in case.items() if k != "seed"})
        if shape not in templates:
            original = compile_case(case)
            if original["roguelike"]["seed"] != seed:
                raise ValueError("Compiler did not preserve the requested seed")
            templates[shape] = json.dumps(original, ensure_ascii=False, allow_nan=False)
            if len(templates) > 16:
                templates.popitem(last=False)
            return original
        templates.move_to_end(shape)
        result = json.loads(templates[shape])
        del result["config_sha256"]
        result["roguelike"]["seed"] = seed
        result["config_sha256"] = identity(result)
        return result

    return freeze


# Only the December 16 installation has full-axis comparisons. The native
# Player checks the stage and mode anew on every battle in a resident pool.
_POSE_MATERIAL = (
    "26-12-16-17-03-02-23582173",
    "814b3bc4344cc46df5d1e0b5817acb41510f46d22e611c509688e9829e660c81",
    "b441c2bcee7b8fd309894239156ebff019d36cf76180901f45a8a231e99b0084",
    "f756d4f23320572172c3c5997bf9a30660f9f549df2041a80c563d1c7d45b8e4",
    "409d0577e4e31d5a6e4a18de4e6074aa9467b45dc72fd27664ee96c352f5f486",
)


def configure_screen_pose(version, *, fast):
    """Ignore inherited overrides. A different installation keeps full animation."""
    os.environ.pop("ARKROGUE_SCREEN_POSE", None)
    if (
        fast
        and (
            version.material_version,
            version.binary_sha256,
            version.metadata_sha256,
            version.manifest_sha256,
            version.catalog_sha256,
        )
        == _POSE_MATERIAL
    ):
        os.environ["ARKROGUE_SCREEN_POSE"] = "bound"
        return True
    return False


def run(args, request):
    if any(
        os.environ.get(k) != "1"
        for k in ("ARKROGUE_QUIET", "ARKROGUE_HEADLESS", "ARKROGUE_EXPERIMENT")
    ):
        raise ValueError("Only isolated, muted screen workers are supported")
    fast = os.environ.get("ARKROGUE_SCREEN_FAST") == "1"
    client_clock = os.environ.get("ARKROGUE_CLIENT_CLOCK") == "1"
    if client_clock and (not fast or args.batch != 1):
        raise ValueError("Client clock requires a held opening and batch 1")
    if not 1 <= args.batch <= (256 if fast else 64):
        raise ValueError("Unsupported screen step batch")
    os.environ["ARKROGUE_STEP_BATCH"] = str(args.batch)
    os.environ.pop("ARKROGUE_REWIND_LAB", None)
    configure_scout([], None, 1, None)
    standard = StandardTable(args.table.with_name("stage_table.json"))
    table_digest = digest(args.table)
    with ArkRogue() as app, state_lease(app.state), ExitStack() as cleanup:
        version = app._version()
        pose_enabled = configure_screen_pose(version, fast=fast and not client_clock)
        resources = app._resources(
            resolve_unity_runtime(app.state, allow_download=False)
        )
        cleanup.callback(resources.close)
        caches = {"planning_cache": {}, "conversion_session": {}}
        cleanup.callback(close_planning_cache, caches["planning_cache"])
        cleanup.callback(close_conversion_session, caches["conversion_session"])

        @lru_cache(maxsize=1)
        def selectors(client):
            # Keep just the small enum maps. They are valid for one immutable material set.
            if (
                digest(client / "GameAssembly.dll") != version.binary_sha256
                or digest(
                    client / "Arknights_Data/il2cpp_data/Metadata/global-metadata.dat"
                )
                != version.metadata_sha256
            ):
                raise RuntimeError(
                    "RecalRune selector sources do not match the installed materials"
                )
            return _selector_enums(client)

        freeze = seed_cache(
            lambda case: freeze_case(
                app, case, args.client, args.table, standard, selectors=selectors
            )
        )

        def prepare_first():
            spec = input_spec(request["task"]["plan"])
            try:
                freeze(spec)
            except (DomainError, ValueError, TypeError, KeyError, IndexError):
                return
            caches["preloaded"] = preload(
                app, resources, version, [spec], freeze, caches
            )

        with app._host(
            resources,
            version,
            topic_id="rogue_6",
            control=True,
            on_launched=prepare_first,
        ) as host:
            caches["bindings"] = {}
            runtime = app.state / "runtime/player"
            pid = host.snapshot()["pid"]
            guards = verify(runtime, pid)
            startup = (runtime / "arkrogue-startup.log").read_text(
                "utf8", errors="replace"
            )
            if fast != ("experiment_screen_opening_v1" in startup.splitlines()):
                raise RuntimeError("Unconfirmed screening opening mode")
            aligned_clock = verify_clock(startup, client_clock=client_clock)
            if "Renderer: Null Device" in (runtime / "engine.log").read_text(
                "utf8", errors="replace"
            ):
                raise RuntimeError("Expected the independent Player graphics device")
            identity = dict(
                pid=pid,
                batch=args.batch,
                action_timing=ACTION_TIMING,
                muted=True,
                guards=guards,
                fast_opening=fast,
                client_clock=client_clock,
                aligned_clock=aligned_clock,
                pose_eligible=pose_enabled,
                step_reply=fast and "experiment_step_reply_v1" in startup.splitlines(),
                selective_witness=True,
                player_sha256=digest(runtime / "ArkRoguePlayer.exe"),
                material=version.material_version,
                table_sha256=table_digest,
                stage_table_sha256=standard.sha256,
                driver_sha256=driver_sha256(),
            )
            publish(args.out / "execution.json", identity)
            send("ready", worker=identity)
            if read() != {"cmd": "accept", "pid": pid}:
                raise RuntimeError("Unapproved screen session")
            while request["cmd"] != "close":
                verify(runtime, pid)
                if digest(args.table) != table_digest:
                    raise RuntimeError("RecalRune table changed during screening")
                if request["cmd"] == "bind":
                    if (
                        request.get("pid") != pid
                        or host.snapshot()["pid"] != pid
                        or driver_sha256() != identity["driver_sha256"]
                        or digest(args.table.with_name("stage_table.json"))
                        != identity["stage_table_sha256"]
                    ):
                        raise RuntimeError("Pooled Player or driver identity changed")
                    bind_output(args, request["directory"], identity)
                    send("bound", worker=identity, key=args.out.name)
                    request = read()
                    continue
                process(
                    request,
                    args=args,
                    app=app,
                    host=host,
                    resources=resources,
                    version=version,
                    caches=caches,
                    freeze=freeze,
                    identity=identity,
                )
                request = read()
            verify(runtime, pid)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("out", "client", "table"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--batch", type=int, required=True)
    parser.add_argument("--pool-root", type=Path)
    args = parser.parse_args()
    if args.pool_root is not None:
        args.pool_root = args.pool_root.resolve(strict=True)
        if not args.out.resolve(strict=True).is_relative_to(args.pool_root):
            raise ValueError("Initial screen worker outside pool root")
    watch_owner()
    request = read()
    if request["cmd"] != "close":
        run(args, request)
        send("closed")


if __name__ == "__main__":
    main()
