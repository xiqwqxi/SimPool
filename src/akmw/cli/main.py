"""CLI for SimPool and standalone Player commands."""

import argparse
import json
import sys
from pathlib import Path

from filelock import Timeout as FileLockTimeout
from pydantic import ValidationError

from akmw.cli import arkrogue
from akmw.contracts.errors import AKMWError


def parser():
    root = argparse.ArgumentParser(
        prog="akmw", description="Run and review offline SimPool battles"
    )
    root.add_argument(
        "--project-root",
        type=Path,
        required=True,
        help="workspace containing .akmw.local configuration and job directories",
    )
    root.add_argument("--config", type=Path, help="override the installation JSON")
    arkrogue.add_parsers(root.add_subparsers(dest="command", required=True))
    return root


def main(argv=None) -> int:
    if sys.stdout is sys.__stdout__ and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parser().parse_args(argv)
    root = args.project_root.resolve()
    try:
        result = arkrogue.run(args, root)
        indent = None if getattr(args, "stream", False) else 2
        print(json.dumps(result, ensure_ascii=False, indent=indent))
        if args.operation == "screen" and args.screen_action in ("start", "resume", "confirm"):
            if result["counts"].get("error"):
                return 1
            replay = result if args.screen_action == "confirm" else result.get("confirmation")
            if replay and set(replay["counts"]) - {"confirmed", "pending"}:
                return 1
        if args.operation == "verify-fork" and result["verification_passed"] is not True:
            return 1
        return 0
    except AKMWError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "message": str(exc)}, ensure_ascii=False))
    except FileLockTimeout:
        print(
            json.dumps(
                {"ok": False, "code": "LEASE_BUSY", "message": "file lock acquisition timed out"}
            )
        )
    except FileExistsError:
        print(
            json.dumps(
                {"ok": False, "code": "ARTIFACT_CONFLICT", "message": "target already exists"}
            )
        )
    except (ValidationError, ValueError, KeyError):
        # Validation errors can contain entire credential-bearing inputs; never print them.
        print(json.dumps({"ok": False, "code": "SCHEMA_MISMATCH", "message": "invalid input"}))
    except OSError:
        print(
            json.dumps(
                {
                    "ok": False,
                    "code": "DATA_INCOMPLETE",
                    "message": "file unavailable or I/O failed",
                }
            )
        )
    return 2
