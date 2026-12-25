"""Canonical JSON encoding and versioned evidence digests."""

import hashlib
import json
from typing import Any

from pydantic import BaseModel


def canonical_bytes(value: Any) -> bytes:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")


def content_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def stable_digest(value: Any, *, domain: str) -> str:
    return content_digest(
        canonical_bytes(
            {
                "domain": domain,
                "schema_version": "akmw/0.1",
                "value": value.model_dump(mode="json") if isinstance(value, BaseModel) else value,
            }
        )
    )
