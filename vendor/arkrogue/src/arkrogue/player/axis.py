"""Strict authored battle-axis preflight and evidence-based verdicts."""

from hashlib import sha256
import json
import math
from pathlib import Path
import re
import uuid

from arkrogue.core.files import atomic_json
from arkrogue.core.wire_ids import INPUT_FILE_LIMIT
from .control_options import DIRECTIONS

AXIS_SCHEMA = "arkrogue-axis-v1"
ATTEMPT_SCHEMA = "arkrogue-axis-attempt-v1"
AUTO_SCHEMA = "arkrogue-native-auto-v1"
MODES = ("native-manual", "native-auto")
PHASES = ("queue", "paused_ui")
MAX_ACTIONS = 512
MAX_FRAME = 2**32 - 1
KEY = re.compile(r"[A-Za-z0-9_-]{1,64}")
ATTEMPT_ID = re.compile(r"[0-9a-f]{32}")
DIGEST = re.compile(r"[0-9a-f]{64}")
TERMINAL = {"finished", "unsupported", "interrupted"}
REJECTED = {
    "rejected",
    "late",
    "wrong_frame",
    "wrong_order",
    "not_representable",
    "not_executed",
}


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"重复 JSON 字段：{key}")
        obj[key] = value
    return obj


def _invalid_constant(token):
    raise ValueError(f"无效 JSON 数值：{token}")


def _decode(raw):
    return json.loads(
        raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid_constant
    )


def load_axis_json(path, limit=INPUT_FILE_LIMIT):
    with Path(path).open("rb") as file:
        raw = file.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("JSON 文件超过字节上限")
    return _decode(raw), sha256(raw).hexdigest()


def _shape(value, required, name, optional=()):
    if (
        not isinstance(value, dict)
        or not required <= value.keys()
        or not value.keys() <= required.union(optional)
    ):
        raise ValueError(f"{name} 字段不完整或包含未知字段")


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _real(value):
    return type(value) in {int, float} and 0 <= value <= 3.402823466e38


def validate_axis(plan, frozen, executor):
    """Return mode-specific payload without opening a Player."""
    if executor not in MODES:
        raise ValueError("未知执行模式")
    _shape(plan, {"schema", "actions"}, "作战轴", ("native_auto",))
    if plan["schema"] != AXIS_SCHEMA:
        raise ValueError(f"作战轴 schema 需为 {AXIS_SCHEMA}")
    if (
        not isinstance(frozen, dict)
        or frozen.get("schema") != "arkrogue-battle-input-v1"
    ):
        raise ValueError("需要 arkrogue-battle-input-v1 冻结输入")
    roster = frozen.get("operators")
    stage = frozen.get("stage")
    rogue = frozen.get("roguelike")
    if (
        not isinstance(roster, list)
        or not roster
        or not isinstance(stage, dict)
        or not isinstance(stage.get("id"), str)
        or not isinstance(rogue, dict)
        or not _integer(rogue.get("seed"), 0, 2147483646)
        or not isinstance(frozen.get("material_version"), str)
        or not _matches(DIGEST, frozen.get("source_manifest_sha256"))
    ):
        raise ValueError("冻结输入缺少有效关卡、阵容、材料身份或 seed")
    actions = plan["actions"]
    if not isinstance(actions, list) or not 1 <= len(actions) <= MAX_ACTIONS:
        raise ValueError(f"动作数量须在 1–{MAX_ACTIONS} 之间")
    seen = set()
    prev = None
    for action in actions:
        _shape(
            action,
            {
                "action_id",
                "frame",
                "phase",
                "seq",
                "kind",
                "slot",
                "x",
                "y",
                "direction",
            },
            "动作",
        )
        key = action["action_id"]
        if not _matches(KEY, key) or key in seen:
            raise ValueError("action_id 无效或重复")
        seen.add(key)
        if action["kind"] != "deploy":
            raise ValueError(f"{key}: 首版只接受 deploy")
        if action["phase"] not in PHASES or action["direction"] not in DIRECTIONS:
            raise ValueError(f"{key}: 阶段或方向无效")
        if not (
            _integer(action["frame"], 0, MAX_FRAME)
            and _integer(action["seq"], 0, MAX_ACTIONS - 1)
            and _integer(action["slot"], 0, len(roster) - 1)
            and _integer(action["x"], 0, 2147483647)
            and _integer(action["y"], 0, 2147483647)
        ):
            raise ValueError(f"{key}: 帧、序号、阵容下标或坐标无效")
        coord = (action["frame"], action["seq"])
        if prev and coord <= (prev["frame"], prev["seq"]):
            raise ValueError(f"{key}: 必须按 frame、seq 严格递增")
        if (
            prev
            and action["frame"] == prev["frame"]
            and action["phase"] != prev["phase"]
        ):
            raise ValueError(f"{key}: 不允许同帧混用未定义顺序的阶段")
        prev = action

    payload = {"executor": executor, "actions": actions}
    if executor == "native-auto":
        if detail := validate_auto(plan.get("native_auto"), actions, frozen):
            return {"valid": False, "reason": "not_representable", "detail": detail}
        payload["native_auto"] = plan["native_auto"]
    return {"valid": True, "payload": payload}


def validate_auto(native, actions, frozen):
    if native is None:
        return "缺少与材料匹配的原版时间戳和原版 Journal 元数据"
    if frozen["stage"].get("node_type") == 262144:
        return "首版不支持需要原版选敌确认的关卡"
    if any(action["phase"] != "queue" for action in actions):
        return "原版代理不能表示 paused_ui"
    _shape(
        native,
        {
            "schema",
            "source_manifest_sha256",
            "random_seed",
            "journal_metadata",
            "timestamps",
        },
        "native_auto",
    )
    seed = native["random_seed"]
    if (
        native["schema"] != AUTO_SCHEMA
        or native["source_manifest_sha256"] != frozen["source_manifest_sha256"]
        or not _integer(seed, 0, 2147483646)
        or seed != frozen["roguelike"]["seed"]
    ):
        return "原版代理元数据的材料身份或 seed 与冻结输入不一致"
    metadata = native["journal_metadata"]
    _shape(
        metadata,
        {"standardPlayTime", "gameResult", "remainingLifePoint"},
        "Journal 元数据",
    )
    if (
        not _real(metadata["standardPlayTime"])
        or not _integer(metadata["gameResult"], 0, 2147483647)
        or not _integer(metadata["remainingLifePoint"], 0, 2147483647)
    ):
        raise ValueError("Journal 元数据数值无效")
    timestamps = native["timestamps"]
    if (
        not isinstance(timestamps, list)
        or len(timestamps) != len(actions)
        or not all(map(_real, timestamps))
        or any(a > b for a, b in zip(timestamps, timestamps[1:]))
    ):
        raise ValueError("Journal 时间戳须逐动作提供、有限且非递减")
    if timestamps[-1] > metadata["standardPlayTime"]:
        return "native_auto_timestamp_beyond_reference"
    return None


def new_attempt(state, frozen, sha, raw_input_sha, payload):
    attempt_id = uuid.uuid4().hex
    directory = Path(state) / "records/axis" / attempt_id
    directory.mkdir(parents=True, exist_ok=False)
    identity = {
        "attempt_id": attempt_id,
        "executor": payload["executor"],
        "axis_sha256": sha,
        "frozen_file_sha256": raw_input_sha,
        "material_version": frozen["material_version"],
        "source_manifest_sha256": frozen["source_manifest_sha256"],
        "stage_id": frozen["stage"]["id"],
        "requested_seed": frozen["roguelike"]["seed"],
    }
    plan = {**identity, **payload}
    atomic_json(directory / "plan.json", plan)
    request = {**payload, "attempt_id": attempt_id, "axis_sha256": sha}
    return directory, identity, request


def read_receipts(path, *, attempt_id, executor):
    """Keep the valid prefix, but never mark a truncated or foreign stream complete."""
    events = []
    try:
        with path.open("rb") as file:
            for _ in range(MAX_ACTIONS * 8 + 32):
                line = file.readline(8193)
                if line == b"":
                    return events, None
                if len(line) > 8192 or not line.endswith(b"\n"):
                    break
                row = _decode(line)
                if (
                    not isinstance(row, dict)
                    or row.get("attempt_id") != attempt_id
                    or row.get("executor") != executor
                    or not isinstance(row.get("status"), str)
                ):
                    break
                events.append(row)
    except FileNotFoundError:
        return events, "no_native_receipts"
    except (OSError, ValueError):
        pass
    return events, "receipt_stream_incomplete"


def verdict(actions, receipts, outcome, *, issue=None, expected_seed=None):
    """A win or a queued action is not proof of axis fidelity."""
    ids = {a["action_id"] for a in actions}
    known = {}
    terminal = None
    integrity_gap = issue
    for event in receipts:
        status, key = event["status"], event.get("action_id")
        if terminal is not None:
            integrity_gap = integrity_gap or "receipt_after_terminal"
            break
        if status in TERMINAL and key is None:
            terminal = event
        elif (
            isinstance(key, str)
            and key in ids
            and (status in REJECTED or status == "applied")
        ):
            if key in known:
                integrity_gap = integrity_gap or "duplicate_terminal_receipt"
            else:
                known[key] = (event, len(known))
        elif key is not None and (not isinstance(key, str) or key not in ids):
            integrity_gap = integrity_gap or "unknown_action_receipt"
        elif not (
            (key is None and status in {"started", "auto_active"})
            or (
                key is not None
                and status in {"journal_bound", "requested", "accepted", "queued"}
            )
        ):
            integrity_gap = integrity_gap or "unknown_receipt_status"
    seed = terminal.get("effective_seed") if terminal is not None else None
    if not _integer(seed, 0, 2147483646):
        seed = None
    first = None
    incomplete = False
    prior = -1
    for action in actions:
        key = action["action_id"]
        pair = known.get(key)
        event = pair[0] if pair else None
        frame = action["frame"]
        if event is None:
            incomplete = True
            continue
        if event["status"] in REJECTED:
            reason = event.get("reason") or event["status"]
        elif not all(
            _integer(event.get(f), 0, MAX_FRAME)
            for f in (
                "requested_frame",
                "consumed_frame",
                "effect_frame",
            )
        ):
            incomplete = True
            continue
        elif any(
            event[f] != frame
            for f in (
                "requested_frame",
                "consumed_frame",
                "effect_frame",
            )
        ):
            reason = "wrong_frame"
        elif pair[1] < prior:
            reason = "wrong_order"
        else:
            prior = pair[1]
            continue
        if first is None:
            first = {
                "action_id": key,
                "frame": frame,
                "phase": action["phase"],
                "reason": reason,
            }
    if first is not None or outcome in {"lose", "user_ended"}:
        result = "fail"
    elif (
        incomplete
        or integrity_gap
        or terminal is None
        or terminal["status"] != "finished"
        or seed != expected_seed
        or seed is None
        or outcome != "win"
    ):
        result = "unknown"
    else:
        result = "pass"
    evidence = []
    for action in actions:
        key = action["action_id"]
        event, order = known.get(key, ({}, None))
        evidence.append(
            {
                "action_id": key,
                "frame": action["frame"],
                "phase": action["phase"],
                "status": event.get("status", "unknown"),
                "consumed_frame": event.get("consumed_frame"),
                "effect_frame": event.get("effect_frame"),
                "order": order,
            }
        )
    return {
        "axis_verdict": result,
        "action_evidence": evidence,
        "battle_outcome": outcome,
        "effective_seed": seed,
        "first_known_divergence": first,
        "evidence_gap": integrity_gap
        or ("missing_action_evidence" if incomplete else None),
        "native_status": terminal["status"] if terminal is not None else None,
        "native_reason": terminal.get("reason") if terminal is not None else None,
    }


def compare_attempts(left, right):
    """Compare two independently verified reports, never two different inputs."""
    if any(
        not isinstance(item, dict) or item.get("schema") != ATTEMPT_SCHEMA
        for item in (left, right)
    ):
        raise ValueError("需要两个 arkrogue-axis-attempt-v1 报告")
    if left.get("attempt_id") == right.get("attempt_id"):
        raise ValueError("不能将一次尝试与自身比较")
    for key in (
        "axis_sha256",
        "frozen_file_sha256",
        "prepared_input_sha256",
        "source_manifest_sha256",
        "player_build_sha256",
    ):
        if not _matches(DIGEST, left.get(key)) or left[key] != right.get(key):
            return {"comparable": False, "reason": key}
    for key in ("material_version", "stage_id", "effective_seed"):
        if left.get(key) is None or left[key] != right.get(key):
            return {"comparable": False, "reason": key}
    if not _integer(left["effective_seed"], 0, 2147483646):
        return {"comparable": False, "reason": "effective_seed"}
    action_diff = None
    lrows = left.get("action_evidence")
    rrows = right.get("action_evidence")
    keys = ("action_id", "frame", "phase")
    if not (
        isinstance(lrows, list)
        and isinstance(rrows, list)
        and len(lrows) == len(rrows)
        and 0 < len(lrows) <= MAX_ACTIONS
        and all(
            isinstance(a, dict)
            and isinstance(b, dict)
            and tuple(a.get(k) for k in keys) == tuple(b.get(k) for k in keys)
            for a, b in zip(lrows, rrows)
        )
    ):
        return {"comparable": False, "reason": "action_identity"}
    gap = False
    for a, b in zip(lrows, rrows):

        def signature(row):
            status = row.get("status")
            if status == "applied" and all(
                _integer(row.get(field), 0, MAX_FRAME)
                for field in ("consumed_frame", "effect_frame", "order")
            ):
                return (
                    status,
                    row["consumed_frame"],
                    row["effect_frame"],
                    row["order"],
                )
            return (status,) if isinstance(status, str) and status in REJECTED else None

        left_value, right_value = signature(a), signature(b)
        if left_value is None or right_value is None:
            gap = True
        elif left_value != right_value:
            action_diff = {k: a[k] for k in keys} | {"left": a, "right": b}
            break
    return {
        "comparable": True,
        "first_known_action_difference": action_diff,
        "action_evidence_incomplete": gap,
        "left": {
            k: left.get(k)
            for k in (
                "executor",
                "axis_verdict",
                "battle_outcome",
                "first_known_divergence",
            )
        },
        "right": {
            k: right.get(k)
            for k in (
                "executor",
                "axis_verdict",
                "battle_outcome",
                "first_known_divergence",
            )
        },
    }


def validate_timeout(value):
    if not math.isfinite(value) or not 1 <= value <= 3600:
        raise ValueError("回放超时必须为 1–3600 秒")
    return value
