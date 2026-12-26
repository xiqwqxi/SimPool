"""Turn verified screening hits into ordinary, independently witnessed Player battles."""

import json
import os
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4

from filelock import FileLock, Timeout

from akmw.backends.arkrogue import ArkRogueEvaluator, ScreenJob
from akmw.backends.arkrogue.deployments import by_frame
from akmw.backends.arkrogue.plans import prepare
from akmw.backends.arkrogue.runtime import runtime_identity, sha256
from akmw.backends.arkrogue.screen.spec import digest
from akmw.contracts.errors import AKMWError
from akmw.infra.paths import within

from .confirmation_evidence import compare_replay, inspect_replay


def _check(ok, reason):
    if not ok:
        raise AKMWError("DATA_INCOMPLETE", reason)


def _read(path):
    return json.loads(path.read_bytes())


def _publish(path, doc):
    """A killed writer cannot turn a prefix into a completed receipt."""
    tmp = within(path.parent, f".pending-{uuid4().hex}")
    with tmp.open("x", encoding="utf8", newline="\n") as file:
        json.dump(doc, file, ensure_ascii=False, allow_nan=False, indent=2)
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp, path)


def _ordinary_identity(install):
    install.check(1)
    versions = _read(install.state(1) / "game-versions.json")
    material = versions["installed"][versions["active"]]
    return dict(
        player_sha256=install.player_sha256,
        aligned_clock=True,
        material=material["material_version"],
        table_sha256=sha256(install.table),
        stage_table_sha256=sha256(install.table.with_name("stage_table.json")),
        manifest_sha256=material["manifest_sha256"],
    )


def _candidate(job, row):
    """Close the screening-to-replay gap: export must not silently drop an order."""
    task = job.request(row["id"])
    _check((job.info["record"] == "full") == ("directory" in row), "Screen recording mode changed")
    _check(
        digest(task) == row["request_sha256"] and row["certification_eligible"] is False,
        "Screen request/receipt mismatch",
    )
    _check(
        row["outcome"] == "win"
        and row["stop"] is None
        and (row["stage"], row["seed"]) == (task["plan"]["stage"], task["plan"]["seed"]),
        "Inconsistent screening victory",
    )
    if (
        row["submitted"] != row["witnessed"]
        or row["submitted"] != len(row["actions"])
        or not all(step.get("effect") for step in row["actions"])
    ):
        return None, "unwitnessed"
    if any("instance_uid" in step["action"] for step in row["actions"]):
        return None, "session_local_action"
    plan = job.replay_plan(row["id"])
    # Decisions append one operation or none. Preserve same-frame scripted orders.
    expected = by_frame(task["plan"]["actions"])
    policy = set(task["decide_at"])
    scripted = []
    for tick, group in by_frame(plan["actions"]).items():
        if tick in policy and len(group) == len(expected.get(tick, ())) + 1:
            group = group[:-1]
        scripted.extend(group)
    if scripted != task["plan"]["actions"]:
        if scripted == task["plan"]["actions"][: len(scripted)]:
            return None, "unreached_script"
        raise ValueError("Screen actions differ from their original requests")
    _check(
        prepare(plan, None, task["horizon"], False) == plan
        and all(a["at"] < row["frame"] for a in plan["actions"]),
        "Invalid exported axis",
    )
    return dict(plan=plan, horizon=task["horizon"]), None


def _groups(job):
    groups = {}
    excluded = []
    wins = sorted(
        (r for r in job.results(history=True) if r["status"] == "won"), key=lambda r: r["index"]
    )
    for row in wins:
        request, reason = _candidate(job, row)
        if reason:
            excluded.append(dict(id=row["id"], reason=reason))
            continue
        key = digest(request)[:24]
        saved, rows = groups.setdefault(key, (request, []))
        _check(saved == request, "Confirmation plan key collision")
        rows.append(row)
    return groups, excluded


def _identity(job, key, request, rows):
    return dict(
        schema="akmw-replay-order/1",
        job=job.info["job"],
        key=key,
        task=request,
        sources=[dict(id=r["id"], index=r["index"], screen_sha256=digest(r)) for r in rows],
    )


def _result(root, attempt, key, request, ordinary):
    """Use only the exact, local one-plan ordinary batch for this order."""
    report = _read(within(attempt, "report.json"))
    case = within(attempt, "slot-1/00-plan-000")
    rows = report["cases"]
    workers = report["workers"]
    _check(
        report["schema"] == "akmw-arkrogue-batch/1"
        and len(rows) == len(workers) == 1
        and rows[0]["name"] == key
        and rows[0]["directory"] == case.relative_to(root).as_posix()
        and workers[0]["slot"] == 1
        and workers[0]["return_code"] == 0
        and workers[0]["muted"] is True,
        "Unrelated ordinary batch or worker",
    )
    _check(
        _read(within(attempt, "plan-000.json")) == request["plan"]
        and _read(within(attempt, "request.json"))
        == dict(names=[key], workers=1, batch=64, horizon=request["horizon"]),
        "Ordinary request differs from selected axis",
    )
    standard = not request["plan"]["runes"]
    expected = runtime_identity(ordinary, standard=standard)
    _check(runtime_identity(workers[0], standard=standard) == expected, "Ordinary worker changed")
    checked = inspect_replay(
        case, request["plan"], dict(expected, manifest_sha256=ordinary["manifest_sha256"])
    )
    _check(
        checked["pid"] == workers[0]["pid"]
        and checked["frame"] <= request["horizon"]
        and all(
            checked[k] == rows[0][k]
            for k in (
                "seed",
                "stage",
                "outcome",
                "frame",
                "life",
                "pid",
                "session",
                "submitted",
                "witnessed",
            )
        ),
        "Ordinary worker or report contradicts case",
    )
    return case, checked


def _read_attempt(root, folder, order, ordinary, *, audit):
    """Never retry a damaged archive. Adopt completed reports after a crash."""
    key = order["key"]
    numbers = sorted(int(p.name[4:]) for p in folder.glob("run-*") if p.name[4:].isdigit())
    _check(numbers == list(range(1, len(numbers) + 1)), "Missing earlier replay attempt")
    seal = within(folder, "receipt.json")
    if not numbers:
        _check(not seal.exists(), "Receipt lost its replay")
        return None, 0
    attempt = within(folder, f"run-{numbers[-1]:04d}")
    if not within(attempt, "report.json").is_file():
        _check(not seal.exists(), "Completed replay lost its report")
        return None, len(numbers)
    case, checked = _result(root, attempt, key, order["task"], ordinary)
    record = dict(
        order_sha256=digest(order),
        directory=case.relative_to(root).as_posix(),
        report_sha256=sha256(attempt / "report.json"),
        ordinary=checked,
    )
    if seal.exists():
        _check(_read(seal) == record, "Ordinary confirmation receipt changed")
    else:
        _check(not audit, "Unsealed ordinary report, run confirm to recover")
        _publish(seal, record)
    return (case, checked), len(numbers)


def _verdict(ordinary, comparison):
    if ordinary["outcome"] != "win":
        return "not_reproduced"
    if not ordinary["complete"]:
        return "incomplete_axis"
    if not comparison["matches"] or not comparison["independent"]:
        return "different"
    return "confirmed" if ordinary["clean"] else "won_with_loss"


def _check_material(runtime, source):
    _check(
        runtime["material"] == source["material"]
        and runtime["table_sha256"] == source["table_sha256"]
        and runtime["manifest_sha256"] == source["materials"]["manifest_sha256"]
        and runtime["stage_table_sha256"] == source["stage_table_sha256"],
        "Ordinary installation must use matching game data",
    )


def _group_result(root, job, key, request, rows, count, stored):
    item = dict(
        key=key,
        attempts=count,
        ids=[r["id"] for r in rows],
        plan_sha256=digest(request["plan"]),
        horizon=request["horizon"],
        seed=request["plan"]["seed"],
        status="interrupted" if count else "pending",
    )
    if stored:
        case, summary = stored
        comparisons = []
        for r in rows:
            diff = compare_replay(case, summary, job.path, r)
            comparisons.append(dict(id=r["id"], status=_verdict(summary, diff), **diff))
        statuses = {v["status"] for v in comparisons}
        item.update(
            case=case.relative_to(root).as_posix(),
            ordinary=summary,
            status=next(iter(statuses)) if len(statuses) == 1 else "different",
            comparisons=comparisons,
        )
    return item


def _history(root, job, groups, base, prior, ordinary, *, audit_only):
    """Check every existing replay before spending any new Player launches."""
    results = []
    for key, (request, rows) in groups.items():
        folder = within(base, key)
        ticket = within(folder, "order.json")
        order = _identity(job, key, request, rows)
        stored = None
        count = 0
        if folder.exists():
            _check(
                ordinary is not None and ticket.exists() and _read(ticket) == order,
                "Unbound replay directory or changed candidate",
            )
            if prior.get(key, {}).get("case"):
                _check(
                    within(folder, "receipt.json").is_file(), "Previously sealed receipt missing"
                )
            stored, count = _read_attempt(root, folder, order, ordinary, audit=audit_only)
        _check(count >= prior.get(key, {}).get("attempts", 0), "Recorded replay attempt is missing")
        if key in prior and prior[key].get("case"):
            _check(stored is not None, "A previously accepted replay is missing")
        item = _group_result(root, job, key, request, rows, count, stored)
        if prior.get(key, {}).get("case"):
            _check(prior[key] == item, "Confirmation archive or comparison changed")
        results.append(item)
    return results


def _run(root, job, *, ids, config, limit, audit_only, retry_incomplete, dispatch=None):
    if job.info.get("client_clock"):
        raise ValueError("Client clock results cannot use ordinary confirmation")
    verification = job.verify()
    if verification["phase"] != "complete" or verification["finished"] != verification["total"]:
        raise ValueError("Resume the screening job to completion first")
    groups, excluded = _groups(job)
    won_ids = {s["id"] for _, rows in groups.values() for s in rows} | {x["id"] for x in excluded}
    if ids is not None and not ids <= won_ids:
        raise ValueError(
            f"Expected winning screen IDs, unknown or not won: {sorted(ids - won_ids)}"
        )
    base = within(job.path, "confirmation")
    index = within(base, "index.json")
    binding = within(base, "runtime.json")
    old = _read(index) if index.exists() else None
    prior = {a["key"]: a for a in old["groups"]} if old else {}
    if old is not None:
        _check(
            old["schema"] == "akmw-screen-confirmations/1"
            and old["job"] == job.info["job"]
            and old["screening"] == verification
            and old["screen_runtime"] == job.info["runtime"]
            and old["excluded"] == excluded
            and list(prior) == list(groups)
            and len(prior) == len(old["groups"]),
            "Confirmation population changed",
        )
    if not audit_only:
        base.mkdir(exist_ok=True)
    ordinary = _read(binding) if binding.exists() else None
    if old and old["ordinary_runtime"] is not None:
        _check(old["ordinary_runtime"] == ordinary, "Bound ordinary runtime changed")
    if ordinary is not None:
        _check_material(ordinary, job.info["runtime"])
    evaluator = None
    if ordinary is not None and config is not None:
        evaluator = ArkRogueEvaluator.from_project(root, config=config)
        _check(
            _ordinary_identity(evaluator.installation) == ordinary,
            "Requested ordinary runtime differs from the archived build",
        )
    results = _history(root, job, groups, base, prior, ordinary, audit_only=audit_only)
    launches = 0
    for i, item in enumerate(results):
        if audit_only or (limit is not None and launches >= limit):
            break
        if "case" in item or (item["attempts"] and not retry_incomplete):
            continue
        selected = next((name for name in item["ids"] if ids is None or name in ids), None)
        if selected is None:
            continue
        if dispatch is not None and not dispatch(selected):
            break
        key = item["key"]
        request, rows = groups[key]
        order = _identity(job, key, request, rows)
        folder = within(base, key)
        ticket = within(folder, "order.json")
        count = item["attempts"]
        if evaluator is None:
            evaluator = ArkRogueEvaluator.from_project(root, config=config)
        slot = evaluator.installation.state(1)
        with FileLock(within(slot, ".screen.lock"), timeout=0.15):
            current = _ordinary_identity(evaluator.installation)
            _check_material(current, job.info["runtime"])
            if ordinary is None:
                _publish(binding, current)
                ordinary = current
            _check(ordinary == current, "A different ordinary runtime is already bound to this job")
            if not ticket.exists():
                folder.mkdir()
                _publish(ticket, order)
            out = within(folder, f"run-{count + 1:04d}")
            evaluator.evaluate_many(
                [request["plan"]],
                names=[key],
                out=out.relative_to(root),
                workers=1,
                batch=64,
                horizon=request["horizon"],
            )
            launches += 1
        stored, count = _read_attempt(root, folder, order, ordinary, audit=False)
        _check(stored is not None, "Ordinary worker left no report")
        results[i] = _group_result(root, job, key, request, rows, count, stored)
    counts = dict(Counter(x["status"] for x in results))
    report = dict(
        schema="akmw-screen-confirmations/1",
        job=job.info["job"],
        screening=verification,
        screen_runtime=job.info["runtime"],
        ordinary_runtime=ordinary,
        screen_wins=len(won_ids),
        unique_plans=len(groups),
        counts=counts,
        ordinary_wins=sum(x.get("ordinary", {}).get("outcome") == "win" for x in results),
        confirmed=counts.get("confirmed", 0),
        natural_seed_verified=False,
        excluded=excluded,
        groups=results,
    )
    if audit_only:
        _check(old == report, "Missing or changed confirmation index")
    elif old != report:
        _publish(index, report)
    return dict(
        index=index.relative_to(root).as_posix(),
        launched=launches,
        record=verification["record"],
        ordinary_player_sha256=ordinary["player_sha256"] if ordinary else None,
        confirmed_cases=[x["case"] for x in results if x["status"] == "confirmed"],
        **{
            k: v
            for k, v in report.items()
            if k not in ("groups", "screen_runtime", "screening", "ordinary_runtime")
        },
    )


def confirm_handoff(root, path, *, dispatch, limit, config):
    """The queue owns its lock. Open a separate reader to avoid waiting on our own thread."""
    try:
        return _run(
            root,
            ScreenJob.open(root, path),
            ids=None,
            config=config,
            limit=limit,
            audit_only=False,
            retry_incomplete=False,
            dispatch=dispatch,
        )
    except Timeout as exc:
        raise AKMWError("LEASE_BUSY", "Ordinary Player slot is busy") from exc


def confirm_wins(
    root, job, *, config=None, ids=None, limit=None, audit_only=False, retry_incomplete=False
):
    """Confirm a completed SimPool job. Offline audits never start a Player."""
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("Use a positive confirmation limit")
    if type(audit_only) is not bool or type(retry_incomplete) is not bool:
        raise ValueError("Expected boolean audit_only and retry_incomplete")
    if audit_only and (
        limit is not None or ids is not None or retry_incomplete or config is not None
    ):
        raise ValueError("Audit the whole archive without execution options")
    if ids is not None:
        ids = {str(i) for i in ([ids] if isinstance(ids, (int, str)) else ids)}
        if not ids or "" in ids:
            raise ValueError("Pass at least one nonempty case ID")
    root = Path(root).resolve()
    job = ScreenJob.open(root, job.path if isinstance(job, ScreenJob) else job)
    try:
        with job.ledger.lock:
            control = nullcontext() if audit_only else job.ledger.confirming()
            with control as dispatch:
                return _run(
                    root,
                    job,
                    config=config,
                    ids=ids,
                    limit=limit,
                    audit_only=audit_only,
                    retry_incomplete=retry_incomplete,
                    dispatch=dispatch,
                )
    except Timeout as exc:
        raise AKMWError("LEASE_BUSY", "SimPool job or ordinary Player slot is busy") from exc
