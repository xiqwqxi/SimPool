"""Keep one writing process tree attached to a real user-data directory."""

from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import subprocess
import threading


class FileIdentity(c.Structure):
    _fields_ = [
        ("attributes", w.DWORD),
        ("created", w.FILETIME),
        ("accessed", w.FILETIME),
        ("written", w.FILETIME),
        ("volume", w.DWORD),
        ("size_high", w.DWORD),
        ("size_low", w.DWORD),
        ("links", w.DWORD),
        ("index_high", w.DWORD),
        ("index_low", w.DWORD),
    ]


_leases = {}
_guard = threading.RLock()


def kernel():
    api = c.WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.argtypes = [
        w.LPCWSTR,
        w.DWORD,
        w.DWORD,
        c.c_void_p,
        w.DWORD,
        w.DWORD,
        w.HANDLE,
    ]
    api.CreateFileW.restype = w.HANDLE
    api.CloseHandle.argtypes = [w.HANDLE]
    api.GetFileInformationByHandle.argtypes = [w.HANDLE, c.POINTER(FileIdentity)]
    api.SetHandleInformation.argtypes = [w.HANDLE, w.DWORD, w.DWORD]
    return api


def identity(api, handle):
    info = FileIdentity()
    if not api.GetFileInformationByHandle(handle, c.byref(info)):
        raise c.WinError(c.get_last_error())
    return info.volume, info.index_high, info.index_low


def process_running(pid):
    api = c.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    api.OpenProcess.restype = w.HANDLE
    api.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    api.CloseHandle.argtypes = [w.HANDLE]
    handle = api.OpenProcess(0x100000, False, pid)
    if not handle:
        return c.get_last_error() != 87
    try:
        return api.WaitForSingleObject(handle, 0) != 0
    finally:
        api.CloseHandle(handle)


class StateLease:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.api = kernel()
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / ".ark-player.lock"
        inherited = os.environ.get("ARKROGUE_STATE_LEASE_HANDLE")
        if (
            inherited
            and Path(os.environ.get("ARKROGUE_STATE_ROOT", "")).resolve() == self.root
        ):
            self.handle = int(inherited)
            probe = self.api.CreateFileW(str(path), 0x80000000, 7, None, 3, 0x80, None)
            if probe == c.c_void_p(-1).value:
                raise c.WinError(c.get_last_error())
            try:
                if identity(self.api, self.handle) != identity(self.api, probe):
                    raise ValueError("继承的数据目录租约身份不符")
            finally:
                self.api.CloseHandle(probe)
            if not self.api.SetHandleInformation(self.handle, 1, 0):
                raise c.WinError(c.get_last_error())
        else:
            self.handle = self.api.CreateFileW(
                str(path), 0xC0000000, 1, None, 4, 0x80, None
            )
            if self.handle == c.c_void_p(-1).value:
                raise OSError(
                    "用户数据目录正在被另一个实例使用，或目录不可写：" + str(self.root)
                )

    def close(self):
        if self.handle is not None:
            self.api.CloseHandle(self.handle)
            self.handle = None


@contextmanager
def state_lease(root):
    key = str(Path(root).resolve()).casefold()
    with _guard:
        entry = _leases.get(key)
        if entry is None:
            entry = [StateLease(root), 0]
            _leases[key] = entry
        entry[1] += 1
    try:
        yield entry[0]
    finally:
        with _guard:
            entry[1] -= 1
            if entry[1] == 0:
                entry[0].close()
                del _leases[key]


@contextmanager
def inherited_lease(root):
    """Only the lease handle is inherited by a managed child process."""
    with state_lease(root) as lease, _guard:
        if not lease.api.SetHandleInformation(lease.handle, 1, 1):
            raise c.WinError(c.get_last_error())
        startup = subprocess.STARTUPINFO()
        startup.lpAttributeList = {"handle_list": [lease.handle]}
        try:
            yield (
                startup,
                {
                    "ARKROGUE_STATE_ROOT": str(lease.root),
                    "ARKROGUE_STATE_LEASE_HANDLE": str(lease.handle),
                },
            )
        finally:
            lease.api.SetHandleInformation(lease.handle, 1, 0)
