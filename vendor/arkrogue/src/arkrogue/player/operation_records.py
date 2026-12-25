"""Identify and validate Player operation records for a battle session."""

import hashlib
import json
import math
from pathlib import Path


def record_key(run, stage_id):
    return hashlib.sha256(
        f"{run['theme']}\n{run['account_id']}\n{run['start']}\n{stage_id}".encode(
            "utf-8"
        )
    ).hexdigest()


def record_status(
    state, run, stage_id, source_manifest_sha256, *, duel=False, records_directory=None
):
    key = record_key(run, stage_id)
    result = {"available": False, "key": key, "stage_id": stage_id}
    root = (
        Path(records_directory)
        if records_directory is not None
        else Path(state) / "records"
    )
    path = root / "operations" / (key + ".json")
    try:
        record = read_operation_record(path)
        if record is None:
            return result
        if (
            record["run"] != run
            or record["stage_id"] != stage_id
            or record["source_manifest_sha256"] != source_manifest_sha256
        ):
            raise ValueError("作战记录与本局、关卡或材料版本不匹配")
        if "duel_confirmation" in record:
            if not duel:
                raise ValueError("当前战斗模式无法重放选敌确认")
        elif duel:
            raise ValueError("这份狭路相逢记录缺少选敌确认，请手动作战后重新保存")
        result.update(available=True, saved_utc=record["saved_utc"])
    except (OSError, ValueError) as error:
        result["issue"] = "作战记录不可用：" + str(error)
    return result


def read_operation_record(path):
    try:
        with path.open("rb") as stream:
            limit = 1048576
            raw = stream.read(limit + 1)
    except FileNotFoundError:
        return None
    if len(raw) > limit:
        raise ValueError("作战记录超过 1 MiB")
    record = json.loads(raw)
    if not isinstance(record, dict):
        raise ValueError("作战记录格式无效")
    schema = record.get("schema")
    fields = {
        "schema",
        "run",
        "stage_id",
        "source_manifest_sha256",
        "saved_utc",
        "journal",
    }
    if "duel_confirmation" in record:
        fields.add("duel_confirmation")
    if (
        set(record) != fields
        or schema != "arkrogue-operation-record-v1"
        or not isinstance(record["saved_utc"], str)
        or not isinstance(record["journal"], dict)
    ):
        raise ValueError("作战记录格式无效")
    if "duel_confirmation" in record:
        confirmation = record["duel_confirmation"]
        if (
            not isinstance(confirmation, dict)
            or set(confirmation) != {"frame"}
            or type(confirmation.get("frame")) is not int
            or not 0 <= confirmation["frame"] <= 2**32 - 1
        ):
            raise ValueError("作战记录的选敌确认帧无效")
    validate_journal(record["journal"])
    return record


def validate_journal(journal):
    def integer(value, low=-(2**31), high=2**31 - 1):
        return type(value) is int and low <= value <= high

    def time_value(value):
        return (
            type(value) in (int, float)
            and 0 <= value <= 3.4028235e38
            and math.isfinite(value)
        )

    logs = journal.get("logs")
    metadata = journal.get("metadata")
    if (
        set(journal) != {"logs", "metadata", "randomSeed"}
        or not integer(journal.get("randomSeed"))
        or not isinstance(logs, list)
        or len(logs) > 16384
        or not isinstance(metadata, dict)
        or not time_value(metadata.get("standardPlayTime"))
        or not integer(metadata.get("gameResult"))
        or not integer(metadata.get("remainingLifePoint"))
    ):
        raise ValueError("作战记录的原版日志结构无效")
    for log in logs:
        if not isinstance(log, dict):
            raise ValueError("作战记录的操作条目无效")
        signature = log.get("signiture")
        position = log.get("pos")
        if (
            set(log)
            != {"timestamp", "signiture", "op", "direction", "pos", "extraInfo"}
            or not time_value(log.get("timestamp"))
            or not integer(log.get("op"))
            or not integer(log.get("direction"))
            or not isinstance(signature, dict)
            or set(signature) != {"uniqueId", "charId"}
            or not integer(signature.get("uniqueId"), 0, 2**32 - 1)
            or not isinstance(signature.get("charId"), str)
            or not signature["charId"]
            or not isinstance(position, dict)
            or set(position) != {"row", "col"}
            or not integer(position.get("row"))
            or not integer(position.get("col"))
            or "extraInfo" not in log
            or (log["extraInfo"] is not None and not isinstance(log["extraInfo"], str))
        ):
            raise ValueError("作战记录的操作条目字段无效")
