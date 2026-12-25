"""向已运行的本机 Player 查询状态或提交单场生命周期请求。"""

from .protocol import PROTOCOL_VERSION, PlayerState, COMMANDS, RESULTS, RESPONSE_FIELDS
import ctypes
import json
from ctypes import wintypes
from pathlib import Path


def _call_pipe(pipe: str, message: str) -> dict:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    call = kernel.CallNamedPipeW
    call.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.DWORD,
    ]
    call.restype = wintypes.BOOL
    payload = message.encode("utf-8")
    if len(payload) > 16384:
        raise ValueError("Player 请求超过 16 KiB")
    output = ctypes.create_string_buffer(32768)
    count = wintypes.DWORD()
    if not call(
        pipe,
        ctypes.c_char_p(payload),
        len(payload),
        output,
        len(output),
        ctypes.byref(count),
        3000,
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return json.loads(output.raw[: count.value])


def _transport(pid: int, message: str) -> dict:
    return _call_pipe(rf"\\.\pipe\ArkRogue.{pid}", message)


def encode_request(
    command: str,
    session: int | None = None,
    sequence: int | None = None,
    record: Path | None = None,
) -> str:
    if command not in COMMANDS:
        raise ValueError("不支持的 Player 命令")
    if command == "status":
        if session is not None or sequence is not None or record is not None:
            raise ValueError("status 不接受参数")
        return "status\n"
    if (
        type(session) is not int
        or type(sequence) is not int
        or not 0 <= session < 2**64
        or not 0 < sequence < 2**64
    ):
        raise ValueError("状态变更需要非负整数会话和正整数序号")
    message = f"{command} {session} {sequence}"
    if record is not None:
        if command not in ("start", "resources") or not record.is_absolute():
            raise ValueError("准备记录必须是 start/resources 的绝对路径")
        value = str(record)
        if any(c in value for c in "\r\n\0"):
            raise ValueError("准备记录路径包含非法字符")
        message += " " + value
    elif command == "resources":
        raise ValueError("resources 必须提供准备记录")
    message += "\n"
    if len(message.encode("utf-8")) > 16384:
        raise ValueError("Player 请求超过 16 KiB")
    return message


def validate_response(value: dict) -> dict:
    if (
        type(value.get("protocol_version")) is not int
        or value["protocol_version"] != PROTOCOL_VERSION
    ):
        raise ValueError("Player 控制协议版本不匹配，请使用配套程序")
    if not set(RESPONSE_FIELDS) <= value.keys() or value.get("result") not in RESULTS:
        raise ValueError("Player 响应字段或结果无效")
    if type(value["state"]) is not int:
        raise ValueError("Player 状态编号无效")
    state = PlayerState(value["state"])
    if value["state_name"] != state.name:
        raise ValueError("Player 状态名称与编号不一致")
    for name in ("pid", "session", "next_sequence", "last_record_session"):
        if type(value[name]) is not int or value[name] < 0:
            raise ValueError("Player 响应编号无效：" + name)
    for name in (
        "phase",
        "stage_id",
        "snapshot_sha256",
        "last_record",
        "request_error",
        "record_error",
        "operation_record",
    ):
        if type(value[name]) is not str:
            raise ValueError("Player 响应文字无效：" + name)
    if any(
        type(value[field]) is not bool
        for field in ("presentation_complete", "failure_confirmation_ready")
    ) or (
        value["failure_confirmation_ready"]
        and (state != PlayerState.Finished or value["presentation_complete"])
    ):
        raise ValueError("Player 终局状态无效")
    if value["phase"] == "await_result_confirmation" and (
        state != PlayerState.Finished
        or not value["presentation_complete"]
        or value["record_decision"] not in ("unavailable", "saved", "discarded")
    ):
        raise ValueError("Player 结算等待状态无效")
    if value["record_decision"] not in (
        "unavailable",
        "playing",
        "pending",
        "saved",
        "discarded",
    ):
        raise ValueError("Player 作战记录保存状态无效")
    return value


class PlayerClient:
    """One local Player; mutations check its protocol first and never retry."""

    def __init__(self, pid: int, transport=_transport, *, pipe_token=None):
        if type(pid) is not int or pid <= 0:
            raise ValueError("Player pid 必须为正整数")
        if pipe_token is not None and (
            not isinstance(pipe_token, str)
            or len(pipe_token) != 64
            or any(c not in "0123456789abcdef" for c in pipe_token)
        ):
            raise ValueError("Player 管道令牌无效")
        self.pid = pid
        self.transport = (
            (
                lambda pid, message: _call_pipe(
                    rf"\\.\pipe\ArkRogue.{pid}.{pipe_token}", message
                )
            )
            if pipe_token is not None and transport is _transport
            else transport
        )

    def get_status(self) -> dict:
        return validate_response(self.transport(self.pid, encode_request("status")))

    def send(
        self,
        command: str,
        session: int | None = None,
        sequence: int | None = None,
        record: Path | None = None,
    ) -> dict:
        if command == "status":
            return self.get_status()
        self.get_status()
        return validate_response(
            self.transport(self.pid, encode_request(command, session, sequence, record))
        )

    def start_battle(
        self, session: int, sequence: int, prepared: Path | None = None
    ) -> dict:
        return self.send("start", session, sequence, prepared)

    def end_battle(self, session: int, sequence: int) -> dict:
        return self.send("end", session, sequence)

    def restart_battle(self, session: int, sequence: int) -> dict:
        return self.send("restart", session, sequence)

    def quit(self, session: int, sequence: int) -> dict:
        return self.send("quit", session, sequence)

    def add_resources(self, session: int, sequence: int, record: Path) -> dict:
        return self.send("resources", session, sequence, record)
