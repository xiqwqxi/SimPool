"""Canonical JSON encoding and identity for configuration values."""

import hashlib
import json


def encoded(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def identity(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()
