"""CLI for authored battle-axis preflight, attempts, and comparison."""

from pathlib import Path
import sys

from arkrogue.core.files import atomic_json
from arkrogue.core.runtime_paths import resolve_runtime_paths
from arkrogue.player.axis import (
    ATTEMPT_SCHEMA,
    MODES,
    compare_attempts,
    load_axis_json,
    new_attempt,
    read_receipts,
    validate_axis,
    validate_timeout,
    verdict,
)


def add_axis_commands(commands):
    parser = commands.add_parser("axis", help="检查、回放与比较离线独立 Player 作战轴")
    operations = parser.add_subparsers(dest="axis_command", required=True)
    for name, label in (("validate", "战前检查"), ("replay", "发起并归档回放")):
        entry = operations.add_parser(name, help=label)
        entry.add_argument("plan", type=Path)
        entry.add_argument("--frozen", type=Path, required=True)
        entry.add_argument("--executor", choices=MODES, required=True)
        entry.add_argument("--json", action="store_true", help="以 JSON 输出")
        if name == "replay":
            entry.add_argument(
                "--timeout", type=float, default=600, help="提交后超时秒数"
            )
    compare = operations.add_parser("compare", help="比较两次具备可比身份的尝试")
    compare.add_argument("left", type=Path)
    compare.add_argument("right", type=Path)
    compare.add_argument("--json", action="store_true", help="以 JSON 输出")


def axis_command(args, *, state, service_factory, publish):
    if args.axis_command == "compare":
        left, _ = load_axis_json(args.left)
        right, _ = load_axis_json(args.right)
        result = compare_attempts(left, right)
        publish(result)
        return int(not result["comparable"])

    from arkrogue.spec.resolution import ValidatedConfiguration

    plan, digest = load_axis_json(args.plan)
    frozen, input_digest = load_axis_json(args.frozen)
    ValidatedConfiguration.from_frozen(frozen)
    preflight = validate_axis(plan, frozen, args.executor)
    if args.axis_command == "validate":
        publish(
            {
                "executor": args.executor,
                "axis_sha256": digest,
                "frozen_file_sha256": input_digest,
                "preflight": "syntax_only",
                **{key: value for key, value in preflight.items() if key != "payload"},
            }
        )
        return int(not preflight["valid"])

    timeout = validate_timeout(args.timeout)
    paths = resolve_runtime_paths(state=state)
    directory, identity, request = new_attempt(
        paths.state,
        frozen,
        digest,
        input_digest,
        preflight.get("payload")
        or {
            "executor": args.executor,
            "actions": plan["actions"],
            "native_auto": plan.get("native_auto"),
        },
    )
    if not preflight["valid"]:
        report = {
            "schema": ATTEMPT_SCHEMA,
            **identity,
            **verdict(request["actions"], [], "unknown", issue=preflight["reason"]),
            "attempt_status": "preflight_rejected",
            "detail": preflight["detail"],
            "receipt_count": 0,
        }
        atomic_json(directory / "report.json", report)
        publish({**report, "report": str(directory / "report.json")})
        return 1
    outcome = "unknown"
    issue = None
    record = None
    attempt_status = "finished"
    return_code = None

    def capture(value):
        nonlocal record
        if value.get("event") == "finished" and value.get("session") == identity.get(
            "session"
        ):
            record = value["record"]

    try:
        if sys.platform != "win32":
            raise RuntimeError("真实轴回放需要 Windows 独立 Player 和兼容材料")
        service = service_factory()
        try:
            service.replay_axis(
                frozen,
                {"identity": identity, "request": request},
                publish=capture,
                timeout=timeout,
            )
        finally:
            service.close()
    except KeyboardInterrupt:
        issue, attempt_status, return_code = "interrupted", "interrupted", 130
    except TimeoutError as error:
        issue, attempt_status = str(error), "timeout"
    except (OSError, RuntimeError, ValueError) as error:
        issue, attempt_status = str(error), "runtime_error"

    archive = None
    if record:
        try:
            result, _ = load_axis_json(record, 4 * 1024 * 1024)
            if (
                isinstance(result, dict)
                and result.get("schema") == "arkrogue-session-result-v1"
                and result.get("pid") == identity.get("pid")
                and result.get("session") == identity.get("session")
                and result.get("snapshot_sha256")
                == identity.get("prepared_input_sha256")
                and result.get("outcome") in ("win", "lose", "user_ended")
                and (
                    result.get("presentation_complete") is True
                    or result.get("outcome") == "user_ended"
                )
            ):
                outcome = result["outcome"]
                archive = record
            else:
                issue = issue or "session_result_identity_or_presentation"
        except (OSError, ValueError):
            issue = issue or "session_result_unreadable"
    elif issue is None:
        issue = "session_result_missing"

    events, stream_issue = read_receipts(
        directory / "native.jsonl",
        attempt_id=identity["attempt_id"],
        executor=args.executor,
    )
    confirmed = []
    for event in events:
        if (
            event.get("axis_sha256") != identity["axis_sha256"]
            or not identity.get("prepared_input_sha256")
            or event.get("input_sha256") != identity["prepared_input_sha256"]
            or event.get("pid") != identity.get("pid")
            or event.get("session") != identity.get("session")
        ):
            stream_issue = "native_receipt_identity_mismatch"
            break
        confirmed.append(event)
    check = verdict(
        request["actions"],
        confirmed,
        outcome,
        issue=issue or stream_issue,
        expected_seed=identity["requested_seed"],
    )
    if attempt_status in {"finished", "runtime_error"} and check["native_status"] in {
        "unsupported",
        "interrupted",
    }:
        attempt_status = check["native_status"]
    report = {
        "schema": ATTEMPT_SCHEMA,
        **identity,
        **check,
        "attempt_status": attempt_status,
        "receipt_count": len(confirmed),
        "session_result": archive,
    }
    atomic_json(directory / "report.json", report)
    publish({**report, "report": str(directory / "report.json")})
    return (
        return_code if return_code is not None else int(check["axis_verdict"] != "pass")
    )
