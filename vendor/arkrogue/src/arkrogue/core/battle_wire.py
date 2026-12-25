"""Encode the frozen battle document consumed by the native Player."""

import json
import os

from arkrogue.core.errors import DomainError
from arkrogue.core.wire_ids import INPUT_FILE_LIMIT


def check_input_file_size(size):
    if size > INPUT_FILE_LIMIT:
        raise DomainError(
            f"战斗输入为 {size} 字节，超过 Player 的 {INPUT_FILE_LIMIT} 字节上限",
            code="player.input_too_large",
            phase="contract",
            path="/",
        )


def encode_battle_input(snapshot):
    """Keep the existing disk format when possible and check actual UTF-8 bytes."""
    try:
        pretty = json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False)
        raw = (pretty.replace("\n", os.linesep) + os.linesep).encode("utf-8")
        if len(raw) <= INPUT_FILE_LIMIT:
            return raw
        compact = json.dumps(
            snapshot, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        raw = (compact + os.linesep).encode("utf-8")
    except ValueError as error:
        raise DomainError(
            "战斗输入无法编码为 UTF-8 JSON",
            code="player.input_encoding_invalid",
            phase="contract",
            path="/",
        ) from error
    check_input_file_size(len(raw))
    return raw
