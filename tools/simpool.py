"""Small Windows entry point for SimPool. Commands return UTF-8 JSON."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARK = ROOT / "vendor/arkrogue"
STATE = ARK / ".local"
LOCAL = ROOT / ".akmw.local"
CONFIG = LOCAL / "arkrogue.json"
TABLES = LOCAL / "tables"
PY = [sys.executable, "-I", "-B", "-X", "utf8"]
HELP = """SimPool 0.1.6 | Windows x64 | offline battle screening
  sim.cmd setup --client "D:\\Games\\GameClient" [--workers 2] [--unity-runtime PATH]
  sim.cmd doctor [--workers N]              Check the installation without playing
  sim.cmd demo                              Run examples/1-7.json once
  sim.cmd stages 7-18                       Resolve a stage from your local tables
  sim.cmd start PLAN.json --out runs/test   Screen plans (use start --help for flags)
  sim.cmd sim --help                        All screening commands
  sim.cmd arkrogue --help                   Replay, observe and compare
  sim.cmd python examples/batch.py --help   Use the bundled interpreter
Paths are relative to the SimPool directory. See README.md and docs/API.md.
"""


def emit(data):
    print(json.dumps(data, ensure_ascii=False, allow_nan=False))


def load(path):
    return json.loads(path.read_bytes())


def check_native():
    lock = load(ROOT / "tools/runtime.lock.json")
    for name, expected in lock["native"].items():
        path = STATE / "installation" / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(
                f"Missing or changed binary: {name}. Install the matching release in a fresh folder."
            )
    return lock["native"]["player/ArkRoguePlayer.exe"]


def version(state):
    path = state / "game-versions.json"
    if not path.is_file():
        raise ValueError(f"Uninitialized slot: {state.name}. Run sim.cmd setup.")
    return load(path)["active"]


def doctor(workers):
    from akmw.sim import SimPool

    if not CONFIG.is_file():
        raise ValueError("Run sim.cmd setup --client DIR first.")
    check_native()
    pool = SimPool(ROOT, workers=workers)
    pool.install.check(workers)
    active = version(STATE)
    for slot in range(2, workers + 1):
        if version(pool.install.state(slot)) != active:
            raise ValueError(
                f"Slot {slot} belongs to another client version. Use a fresh directory."
            )
    if not (pool.install.table.parent / "stage_table.json").is_file():
        raise ValueError("Stage index missing. Run sim.cmd setup again.")
    return dict(ok=True, version=active, workers_checked=workers, silent=True)


def setup(args):
    from filelock import FileLock

    client = args.client.resolve()
    if not (client / "GameAssembly.dll").is_file() or not (client / "Arknights_Data").is_dir():
        raise ValueError(
            "Choose the game folder containing GameAssembly.dll and its *_Data directory."
        )
    digest = check_native()
    LOCAL.mkdir(exist_ok=True)
    if CONFIG.is_file() and Path(load(CONFIG)["client"]).resolve() != client:
        raise ValueError(
            "This directory is already configured for another client. Use a fresh copy."
        )
    with FileLock(str(LOCAL / "setup.lock"), timeout=0):
        if args.workers_only:
            if not CONFIG.is_file():
                raise ValueError("Run setup without --workers-only first.")
        else:
            command = [*PY, "-m", "arkrogue", "setup", "--client", str(client)]
            if args.unity_runtime:
                command.extend(["--unity-runtime", str(args.unity_runtime.resolve(strict=True))])
            if args.no_download:
                command.append("--no-download")
            print("Preparing the local client and blank Unity runtime...", file=sys.stderr)
            # Keep user paths and the per-file progress log out of stdout.
            result = subprocess.run(
                command,
                cwd=ARK,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding="utf8",
                errors="replace",
            )
            if result.returncode:
                print("\n".join(result.stdout.splitlines()[-12:]), file=sys.stderr)
                raise ValueError("ArkRogue setup failed. See stderr for details.")
        active = version(STATE)
        counts = {}
        if not args.workers_only:
            counts = json.loads(
                subprocess.check_output(
                    [
                        *PY,
                        "tools/prepare_tables.py",
                        "--client",
                        str(client),
                        "--out",
                        str(TABLES),
                        "--state",
                        str(STATE),
                    ]
                )
            )
        for slot in range(2, args.workers + 1):
            target = STATE / "workers" / f"slot-{slot}"
            if not target.exists():
                print(f"Preparing slot {slot}...", file=sys.stderr)
                subprocess.run(
                    [*PY, "tools/prepare_worker.py", "--slot", str(slot)],
                    cwd=ARK,
                    stdout=sys.stderr,
                    check=True,
                )
            if version(target) != active:
                raise ValueError(f"Slot {slot} belongs to another version. Use a fresh copy.")
        if not args.workers_only:
            config = load(CONFIG) if CONFIG.exists() else {}
            config.update(
                repo="vendor/arkrogue",
                client=str(client),
                player_sha256=digest,
                table=".akmw.local/tables/crisis_v2_table.json",
            )
            temp = CONFIG.with_suffix(".tmp")
            temp.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", "utf8")
            temp.replace(CONFIG)
        return {**doctor(args.workers), **counts}


def main(argv):
    os.chdir(ROOT)
    for key in list(os.environ):
        if key.startswith("ARKROGUE_"):
            del os.environ[key]
    os.environ.update(ARKROGUE_HEADLESS="1", ARKROGUE_QUIET="1", PYTHONUTF8="1")
    if not argv or argv[0] in ("help", "--help", "-h"):
        print(HELP)
        return 0
    cmd, *args = argv
    if cmd == "python":
        return subprocess.call([*PY, *args])
    if cmd in {"setup", "doctor"}:
        parser = argparse.ArgumentParser(prog="sim.cmd " + cmd)
        parser.add_argument("--workers", type=int, default=1, help="Total slots, including slot 1")
        if cmd == "setup":
            parser.add_argument("--client", type=Path, required=True, help="PC client directory")
            parser.add_argument("--unity-runtime", type=Path, help="Blank Unity directory or zip")
            parser.add_argument("--no-download", action="store_true", help="Use cached/local Unity")
            parser.add_argument("--workers-only", action="store_true", help="Only add extra slots")
        opts = parser.parse_args(args)
        if opts.workers < 1:
            parser.error("--workers must be positive")
        emit(setup(opts) if cmd == "setup" else doctor(opts.workers))
        return 0

    from akmw.cli.main import main as cli

    if cmd == "demo":
        argparse.ArgumentParser(prog="sim.cmd demo").parse_args(args)
        doctor(1)
        job = "runs/demo-" + uuid.uuid4().hex[:10]
        print(job, file=sys.stderr)
        from akmw.sim import SimPool

        with SimPool(ROOT) as pool:
            task = pool.submit([load(ROOT / "examples/1-7.json")], out=job)
            rows = list(task.results())
            result = task.wait()
        emit({"job": job, **result})
        return 0 if len(rows) == 1 and rows[0]["status"] in ("won", "lost") else 1
    elif cmd not in ("sim", "arkrogue"):
        replay = {
            "stages",
            "run",
            "save",
            "restore",
            "scout",
            "review-scout",
            "inspect",
            "compare",
            "attribution",
        }
        argv = ["arkrogue" if cmd in replay else "sim", *argv]
    return cli(["--project-root", str(ROOT), *argv])


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError, ImportError, subprocess.SubprocessError) as error:
        emit(dict(ok=False, code="LOCAL_SETUP", message=str(error)))
        sys.exit(2)
    except Exception as error:
        emit(dict(ok=False, code=type(error).__name__, message=str(error)))
        sys.exit(2)
