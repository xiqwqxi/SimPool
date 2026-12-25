from typing import Literal

ErrorCode = Literal[
    "SCHEMA_MISMATCH",
    "DATA_INCOMPLETE",
    "VERSION_MISMATCH",
    "CAPABILITY_UNAVAILABLE",
    "UNSUPPORTED_MECHANIC",
    "ACTION_LATE",
    "ACTION_REJECTED",
    "ACTION_STATUS_UNKNOWN",
    "TRACE_GAP",
    "IDENTITY_AMBIGUOUS",
    "SNAPSHOT_INCOMPATIBLE",
    "TIMEOUT",
    "BACKEND_LOST",
    "PATH_UNSAFE",
    "LEASE_BUSY",
    "RECONCILIATION_REQUIRED",
    "ARTIFACT_CONFLICT",
    "ARTIFACT_CORRUPT",
    "CONFIG_MISSING",
    "PROFILE_INVALID",
    "ENDPOINT_UNAVAILABLE",
]


class AKMWError(Exception):
    def __init__(self, code: ErrorCode, message: str):
        self.code = code
        super().__init__(message)
