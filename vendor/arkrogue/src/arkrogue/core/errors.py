"""Shared diagnostics for product tasks, transports and command-line entry points."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
import json
import os
import re
import sys
import threading
import traceback
import uuid


@dataclass(frozen=True)
class Diagnostic:
    domain: str
    code: str
    phase: str
    message: str
    recovery: str = "按原因说明处理后重新执行本次操作；仍失败时，提供错误编号和日志。"
    error_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    path: str | None = None
    request_id: str | int | None = None
    session: int | None = None
    context: str | None = None
    schema: str = "arkrogue-diagnostic-v1"
    impact: str = "本次操作未完成。"
    recovery_scope: str | None = None

    def to_dict(self):
        return asdict(self)


class DomainError(ValueError):
    """A business failure with a stable code independent of its display text."""

    def __init__(
        self,
        message,
        *,
        code="operation.rejected",
        path=None,
        phase=None,
        recovery=None,
        context=None,
        impact=None,
        recovery_scope=None,
    ):
        super().__init__(message)
        self.code, self.path, self.phase = code, path, phase
        self.recovery, self.context = recovery, context
        self.impact, self.recovery_scope = impact, recovery_scope


class TaskCancelled(Exception):
    """A task was explicitly cancelled; it is not an error diagnostic."""


class RemoteError(DomainError):
    def __init__(self, value, *, remote_traceback=None):
        if remote_traceback is not None and type(remote_traceback) is not str:
            raise DomainError(
                "远端异常堆栈格式无效", code="transport.diagnostic_invalid"
            )
        if (
            not isinstance(value, dict)
            or value.get("schema") != "arkrogue-diagnostic-v1"
        ):
            raise DomainError("错误响应格式无效", code="transport.diagnostic_invalid")
        from arkrogue.core.contracts import validate

        validate("diagnostic.schema.json", value, code="transport.diagnostic_invalid")
        self.diagnostic = Diagnostic(**value)
        self.remote_traceback = remote_traceback
        super().__init__(
            self.diagnostic.message,
            code=self.diagnostic.code,
            path=self.diagnostic.path,
            phase=self.diagnostic.phase,
        )


_WIN_PATH_RE = re.compile(r"[A-Za-z]:(?:\\\\|\\)[^\r\n'\"]+")


def _deep_path_hint(error, message):
    if os.name != "nt":
        return None
    lengths = []
    for attr in ("filename", "filename2", "path"):
        value = getattr(error, attr, None)
        if value:
            lengths.append(len(os.fspath(value)))
    if isinstance(error, OSError) or any(
        token in message
        for token in (
            "FileNotFoundError",
            "[Errno 2]",
            "[WinError 3]",
            "[WinError 206]",
        )
    ):
        for match in _WIN_PATH_RE.findall(message):
            lengths.append(len(match.replace("\\\\", "\\")))
    if max(lengths, default=0) < 245:
        return None
    return (
        "检测到文件路径长度接近或超过 Windows 260 字符限制；"
        "请将用户数据目录或游戏目录放到更短路径（例如 D:\\ArkRoguePlayerData），"
        "或开启 Windows 长路径支持后重试。"
    )


def diagnostic(
    error,
    *,
    domain="application",
    phase="task",
    request_id=None,
    session=None,
    impact=None,
    recovery=None,
):
    if isinstance(error, RemoteError):
        changes = {}
        if request_id is not None and error.diagnostic.request_id is None:
            changes["request_id"] = request_id
        if session is not None:
            changes["session"] = session
        return replace(error.diagnostic, **changes)
    code = getattr(error, "code", None)
    if code is None:
        if isinstance(error, FileNotFoundError):
            code = domain + ".file_missing"
        elif isinstance(error, PermissionError):
            code = domain + ".access_denied"
        elif isinstance(error, TimeoutError):
            code = domain + ".timeout"
        elif isinstance(error, OSError):
            code = domain + ".io_failed"
        elif isinstance(error, ValueError):
            code = domain + ".invalid_input"
        else:
            code = domain + ".internal_error"
    if domain == "application" and code.split(".")[0] in {
        "configuration",
        "source",
        "content",
        "player",
        "storage",
        "transport",
        "frontend",
    }:
        domain = code.split(".")[0]
    phase = getattr(error, "phase", None) or phase
    message = str(error) or type(error).__name__
    resolved_recovery = (
        getattr(error, "recovery", None) or recovery or Diagnostic.recovery
    )
    deep_hint = _deep_path_hint(error, message)
    if deep_hint:
        resolved_recovery = (
            deep_hint
            if resolved_recovery == Diagnostic.recovery
            else f"{deep_hint} {resolved_recovery}"
        )
    return Diagnostic(
        domain=domain,
        code=code,
        phase=phase,
        message=message,
        path=getattr(error, "path", None),
        request_id=request_id,
        session=session,
        recovery=resolved_recovery,
        context=getattr(error, "context", None),
        impact=getattr(error, "impact", None) or impact or Diagnostic.impact,
        recovery_scope=getattr(error, "recovery_scope", None),
    )


_lock = threading.Lock()
_recorded = set()


def report(
    error,
    *,
    state=None,
    domain="application",
    phase="task",
    request_id=None,
    session=None,
    impact=None,
    recovery=None,
    recovery_scope=None,
):
    """Record a task failure once; preserve the original error if logging fails."""
    value = diagnostic(
        error,
        domain=domain,
        phase=phase,
        request_id=request_id,
        session=session,
        impact=impact,
        recovery=recovery,
    )
    if recovery_scope is not None:
        value = replace(value, recovery_scope=recovery_scope)
    record = {
        **value.to_dict(),
        "time": datetime.now(timezone.utc).isoformat(),
        "traceback": "".join(traceback.format_exception(error)),
    }
    if isinstance(error, RemoteError) and error.remote_traceback:
        record["remote_traceback"] = error.remote_traceback
    with _lock:
        if value.error_id not in _recorded:
            try:
                if state is None:
                    print(json.dumps(record, ensure_ascii=False), file=sys.stderr)
                else:
                    from arkrogue.core.state_access import state_lease

                    with state_lease(state):
                        directory = state / "records"
                        directory.mkdir(parents=True, exist_ok=True)
                        with (directory / "errors.jsonl").open(
                            "a", encoding="utf-8"
                        ) as stream:
                            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                _recorded.add(value.error_id)
            except (OSError, ValueError):
                print(json.dumps(record, ensure_ascii=False), file=sys.stderr)
                _recorded.add(value.error_id)
    return value.to_dict()


def failure(
    error,
    *,
    request_id=None,
    state=None,
    domain="application",
    phase="task",
    session=None,
    impact=None,
    recovery=None,
):
    if isinstance(error, TaskCancelled):
        return {"id": request_id, "ok": True, "result": {"cancelled": True}}
    return {
        "id": request_id,
        "ok": False,
        "error": report(
            error,
            state=state,
            domain=domain,
            phase=phase,
            request_id=request_id,
            session=session,
            impact=impact,
            recovery=recovery,
        ),
    }


def run_cli(action, *, domain, state=None):
    try:
        return action()
    except TaskCancelled:
        print(json.dumps({"cancelled": True}))
        return 0
    except Exception as error:
        print(
            json.dumps(
                failure(error, state=state, domain=domain, phase="command"),
                ensure_ascii=False,
            )
        )
        return 1
