"""Own the Player process handles, restricted environment and launch cleanup."""

from __future__ import annotations

from arkrogue.core.runtime_paths import STATE

import ctypes as c
from ctypes import wintypes as w
import os
import secrets
from pathlib import Path
import subprocess
import time
import uuid

from arkrogue.core.state_access import inherited_lease


class StartupInfo(c.Structure):
    _fields_ = [
        ("cb", w.DWORD),
        ("reserved", w.LPWSTR),
        ("desktop", w.LPWSTR),
        ("title", w.LPWSTR),
        ("x", w.DWORD),
        ("y", w.DWORD),
        ("xsize", w.DWORD),
        ("ysize", w.DWORD),
        ("xchars", w.DWORD),
        ("ychars", w.DWORD),
        ("fill", w.DWORD),
        ("flags", w.DWORD),
        ("show", w.WORD),
        ("reserved2size", w.WORD),
        ("reserved2", c.c_void_p),
        ("input", w.HANDLE),
        ("output", w.HANDLE),
        ("error", w.HANDLE),
    ]


class StartupInfoEx(c.Structure):
    _fields_ = [("startup", StartupInfo), ("attributes", c.c_void_p)]


class ProcessInfo(c.Structure):
    _fields_ = [
        ("process", w.HANDLE),
        ("thread", w.HANDLE),
        ("pid", w.DWORD),
        ("thread_id", w.DWORD),
    ]


class JobBasic(c.Structure):
    _fields_ = [
        ("process_time", c.c_int64),
        ("job_time", c.c_int64),
        ("flags", w.DWORD),
        ("min_working", c.c_size_t),
        ("max_working", c.c_size_t),
        ("active_limit", w.DWORD),
        ("affinity", c.c_size_t),
        ("priority", w.DWORD),
        ("scheduling", w.DWORD),
    ]


class JobLimits(c.Structure):
    _fields_ = [
        ("basic", JobBasic),
        ("io", c.c_uint64 * 6),
        ("process_memory", c.c_size_t),
        ("job_memory", c.c_size_t),
        ("peak_process", c.c_size_t),
        ("peak_job", c.c_size_t),
    ]


def _apis():
    kernel = c.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([c.c_void_p, w.LPCWSTR], w.HANDLE),
        "SetInformationJobObject": ([w.HANDLE, c.c_int, c.c_void_p, w.DWORD], w.BOOL),
        "AssignProcessToJobObject": ([w.HANDLE, w.HANDLE], w.BOOL),
        "CreateProcessW": (
            [
                w.LPCWSTR,
                w.LPWSTR,
                c.c_void_p,
                c.c_void_p,
                w.BOOL,
                w.DWORD,
                c.c_void_p,
                w.LPCWSTR,
                c.c_void_p,
                c.POINTER(ProcessInfo),
            ],
            w.BOOL,
        ),
        "ResumeThread": ([w.HANDLE], w.DWORD),
        "WaitForSingleObject": ([w.HANDLE, w.DWORD], w.DWORD),
        "GetExitCodeProcess": ([w.HANDLE, c.POINTER(w.DWORD)], w.BOOL),
        "TerminateProcess": ([w.HANDLE, w.UINT], w.BOOL),
        "CloseHandle": ([w.HANDLE], w.BOOL),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(kernel, name)
        function.argtypes, function.restype = arguments, result
    return kernel


def _check(value):
    if not value:
        raise c.WinError(c.get_last_error())
    return value


def environment(directory, extra=None):
    inherited = (
        "SystemRoot",
        "WINDIR",
        "ProgramData",
        "ALLUSERSPROFILE",
        "SystemDrive",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "CommonProgramFiles",
        "CommonProgramFiles(x86)",
        "CommonProgramW6432",
        "ProgramW6432",
        "OS",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "PROCESSOR_LEVEL",
        "PROCESSOR_REVISION",
        "USERNAME",
        "USERDOMAIN",
        "COMPUTERNAME",
        "COMSPEC",
        "SESSIONNAME",
        "PUBLIC",
    )
    values = {key: os.environ[key] for key in inherited if key in os.environ}
    profile = directory / "profile"
    for key, path in {
        "USERPROFILE": profile,
        "APPDATA": profile / "AppData/Roaming",
        "LOCALAPPDATA": profile / "AppData/Local",
        "TEMP": directory / "temp",
        "TMP": directory / "temp",
    }.items():
        path.mkdir(parents=True, exist_ok=True)
        values[key] = str(path)
    values.update(extra or {})
    values["HOMEDRIVE"], values["HOMEPATH"] = os.path.splitdrive(str(profile))
    values["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32")
    return c.create_unicode_buffer(
        "\0".join(f"{k}={v}" for k, v in sorted(values.items())) + "\0\0"
    )


class PlayerProcess:
    def __init__(
        self,
        state=STATE,
        *,
        runtime_directory=None,
        launches_directory=None,
        records_directory=None,
        enable_battle_commands: bool = False,
        enable_diagnostics: bool = False,
        authenticate_host: bool = True,
    ):
        self.state = Path(state)
        self.runtime_directory = (
            Path(runtime_directory)
            if runtime_directory is not None
            else self.state / "runtime/player"
        )
        self.launches_directory = (
            Path(launches_directory)
            if launches_directory is not None
            else self.state / "runtime/launcher"
        )
        self.records_directory = (
            Path(records_directory)
            if records_directory is not None
            else Path(state) / "records"
        )
        self.enable_battle_commands = bool(enable_battle_commands)
        self.enable_diagnostics = bool(enable_diagnostics)
        self.authenticate_host = bool(authenticate_host)
        self.kernel = _apis()
        self.process = None
        self.job = None
        self.directory = None
        self.started_ns = None
        self.pipe_token = None

    @property
    def running(self):
        return self.process is not None

    @property
    def pid(self):
        return self.process.pid if self.process is not None else None

    def launch(self, snapshot, progress, checkpoint):
        if self.running:
            raise RuntimeError("Player 已运行，请在当前进程中提交下一场")
        checkpoint()
        executable = self.runtime_directory / "ArkRoguePlayer.exe"
        if not executable.is_file():
            raise FileNotFoundError("Player 尚未安装，请先完成 Player 构建与材料准备")
        self.directory = self.launches_directory / uuid.uuid4().hex
        self.directory.mkdir(parents=True)
        progress("正在启动 Player")
        self.started_ns = time.time_ns()
        try:
            self._spawn(executable, snapshot, checkpoint)
        except BaseException:
            self.release()
            raise

    def exit_code(self):
        if not self.running or not self.wait(0):
            return None
        code = w.DWORD()
        _check(self.kernel.GetExitCodeProcess(self.process.process, c.byref(code)))
        return code.value

    def wait(self, milliseconds):
        return (
            not self.running
            or self.kernel.WaitForSingleObject(self.process.process, milliseconds) == 0
        )

    def release(self):
        if self.job is not None:
            self.kernel.CloseHandle(self.job)
            self.job = None
        if self.process is not None:
            if not self.wait(5000):
                _check(self.kernel.TerminateProcess(self.process.process, 1))
                self.wait(5000)
            self.kernel.CloseHandle(self.process.process)
            self.process = None

    def _spawn(self, executable, snapshot, checkpoint):
        self.pipe_token = secrets.token_hex(32) if self.authenticate_host else None
        checkpoint()
        self.job = _check(self.kernel.CreateJobObjectW(None, None))
        limits = JobLimits()
        limits.basic.flags = 0x2000 | 8
        limits.basic.active_limit = 1
        _check(
            self.kernel.SetInformationJobObject(
                self.job, 9, c.byref(limits), c.sizeof(limits)
            )
        )
        startup = StartupInfo()
        startup.cb = c.sizeof(startup)
        startup.flags = 1
        process = ProcessInfo()
        headless = os.environ.get("ARKROGUE_HEADLESS") == "1"
        batch = int(os.environ.get("ARKROGUE_STEP_BATCH", "1"))
        fast_screen = (
            headless
            and self.enable_battle_commands
            and os.environ.get("ARKROGUE_EXPERIMENT") == "1"
            and os.environ.get("ARKROGUE_SCREEN_FAST") == "1"
        )
        limit = 256 if fast_screen else 64
        client_clock = os.environ.get("ARKROGUE_CLIENT_CLOCK") == "1"
        if client_clock and (not fast_screen or batch != 1):
            raise ValueError("Client clock requires a held opening and batch 1")
        if not 1 <= batch <= limit:
            raise ValueError(f"ARKROGUE_STEP_BATCH must be in 1..{limit}")
        command = c.create_unicode_buffer(
            subprocess.list2cmdline(
                [
                    str(executable),
                    "-logFile",
                    str(executable.parent / "engine.log"),
                    # Keep the graphics device for the game's end-of-battle UI.
                    *(["-batchmode"] if headless else []),
                    # Each isolated screening Player already runs its own Unity job system.
                    # Keep the original worker count for ordinary playback and verification.
                    *(["-job-worker-count", "1"] if fast_screen else []),
                    *(
                        ["--battle-config", str(snapshot)]
                        if snapshot is not None
                        else ["--environment-only"]
                    ),
                    "--records",
                    str(self.records_directory),
                    "-screen-width",
                    "640" if headless else "1600",
                    "-screen-height",
                    "360" if headless else "900",
                    "-screen-fullscreen",
                    "0",
                    *(
                        ["--enable-battle-commands"]
                        if self.enable_battle_commands
                        else []
                    ),
                    *(["--enable-diagnostics"] if self.enable_diagnostics else []),
                ]
            )
        )
        with inherited_lease(self.state) as (inherited_startup, lease_environment):
            api = c.WinDLL("kernel32", use_last_error=True)
            api.InitializeProcThreadAttributeList.argtypes = [
                c.c_void_p,
                w.DWORD,
                w.DWORD,
                c.POINTER(c.c_size_t),
            ]
            api.UpdateProcThreadAttribute.argtypes = [
                c.c_void_p,
                w.DWORD,
                c.c_size_t,
                c.c_void_p,
                c.c_size_t,
                c.c_void_p,
                c.c_void_p,
            ]
            api.DeleteProcThreadAttributeList.argtypes = [c.c_void_p]
            length = c.c_size_t()
            api.InitializeProcThreadAttributeList(None, 1, 0, c.byref(length))
            attributes = c.create_string_buffer(length.value)
            _check(
                api.InitializeProcThreadAttributeList(attributes, 1, 0, c.byref(length))
            )
            extended = StartupInfoEx(startup, c.cast(attributes, c.c_void_p))
            extended.startup.cb = c.sizeof(extended)
            handles = (w.HANDLE * 1)(
                inherited_startup.lpAttributeList["handle_list"][0]
            )
            try:
                _check(
                    api.UpdateProcThreadAttribute(
                        attributes,
                        0,
                        0x20002,
                        handles,
                        c.sizeof(handles),
                        None,
                        None,
                    )
                )
                _check(
                    self.kernel.CreateProcessW(
                        str(executable),
                        command,
                        None,
                        None,
                        True,
                        4 | 0x400 | 0x80000,
                        environment(
                            self.directory,
                            {
                                **lease_environment,
                                "ARKROGUE_STEP_BATCH": str(batch),
                                **(
                                    {"ARKROGUE_QUIET": "1", "ARKROGUE_HEADLESS": "1"}
                                    if headless
                                    else {}
                                ),
                                **(
                                    {
                                        name: os.environ[name]
                                        for name in (
                                            "ARKROGUE_SCOUT_AT",
                                            "ARKROGUE_SCOUT_TILES",
                                        )
                                        if name in os.environ
                                    }
                                    if headless
                                    and self.enable_battle_commands
                                    and os.environ.get("ARKROGUE_EXPERIMENT") == "1"
                                    and "ARKROGUE_SCOUT_AT" in os.environ
                                    else {}
                                ),
                                **(
                                    {"ARKROGUE_REWIND_LAB": "1"}
                                    if headless
                                    and self.enable_battle_commands
                                    and os.environ.get("ARKROGUE_REWIND_LAB") == "1"
                                    else {}
                                ),
                                **(
                                    {"ARKROGUE_EXPERIMENT": "1"}
                                    if headless
                                    and self.enable_battle_commands
                                    and os.environ.get("ARKROGUE_EXPERIMENT") == "1"
                                    else {}
                                ),
                                **(
                                    {"ARKROGUE_SCREEN_FAST": "1"} if fast_screen else {}
                                ),
                                **({"ARKROGUE_CLIENT_CLOCK": "1"} if client_clock else {}),
                                **(
                                    {
                                        "ARKROGUE_SCREEN_CPU": os.environ[
                                            "ARKROGUE_SCREEN_CPU"
                                        ]
                                    }
                                    if fast_screen
                                    and "ARKROGUE_SCREEN_CPU" in os.environ
                                    else {}
                                ),
                                **(
                                    {"ARKROGUE_SCREEN_POSE": "bound"}
                                    if fast_screen
                                    and os.environ.get("ARKROGUE_SCREEN_POSE")
                                    == "bound"
                                    and "ARKROGUE_SCOUT_AT" not in os.environ
                                    and "ARKROGUE_REWIND_LAB" not in os.environ
                                    else {}
                                ),
                                "ARKROGUE_PLAYER_LAUNCH_ID": self.directory.name,
                                **(
                                    {
                                        "ARKROGUE_HOST_PID": str(os.getpid()),
                                        "ARKROGUE_PIPE_TOKEN": self.pipe_token,
                                    }
                                    if self.pipe_token is not None
                                    else {}
                                ),
                            },
                        ),
                        str(executable.parent),
                        c.byref(extended),
                        c.byref(process),
                    )
                )
            finally:
                api.DeleteProcThreadAttributeList(attributes)
        self.process = process
        try:
            _check(self.kernel.AssignProcessToJobObject(self.job, process.process))
            checkpoint()
            if self.kernel.ResumeThread(process.thread) == 0xFFFFFFFF:
                raise c.WinError(c.get_last_error())
        finally:
            self.kernel.CloseHandle(process.thread)
