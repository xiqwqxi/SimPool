"""Validate independent Player audio evidence. A missing endpoint is never a mute."""

import os
import re


def quiet_mode(startup, pid, *, now=None, legacy=False):
    """Return the observed mode, or None for missing or contradictory evidence."""
    if not isinstance(startup, str) or type(pid) is not int or pid <= 0:
        return None
    if "quiet_session_verification_failed" in startup:
        return None
    rows = [row for row in startup.splitlines() if "quiet_" in row]
    if not rows:
        return None
    active = f"quiet_active_verified pid={pid}"
    if legacy and rows == [active]:
        # Historical offline archives may only retain the active-session witness.
        return "active"
    if len(rows) == 2 and rows[1] == active:
        if re.fullmatch(r"quiet_session_verified outputs=[1-9][0-9]*", rows[0]):
            return "active"
        return None
    if len(rows) < 4 or rows[:2] != [
        "quiet_session_verified outputs=0",
        f"quiet_no_outputs_verified pid={pid}",
    ]:
        return None
    last = None
    for row in rows[2:]:
        match = re.fullmatch(
            rf"quiet_no_outputs_check pid={pid} tick=([0-9]{{1,20}})", row
        )
        if match is None:
            return None
        tick = int(match[1])
        if tick >= 2**64 or (last is not None and not 500 <= tick - last <= 3000):
            return None
        last = tick
    if now is not None and not 0 <= now - last <= 3000:
        return None
    return "no_outputs"


def live_quiet(startup, pid):
    """Use the same system uptime counter as the native watcher, never wall time."""
    if any(
        os.environ.get(name) != "1" for name in ("ARKROGUE_HEADLESS", "ARKROGUE_QUIET")
    ):
        return None
    if "quiet_no_outputs" not in startup:
        return quiet_mode(startup, pid)
    import ctypes

    ticks = ctypes.WinDLL("kernel32").GetTickCount64
    ticks.argtypes = []
    ticks.restype = ctypes.c_ulonglong
    return quiet_mode(startup, pid, now=ticks())
