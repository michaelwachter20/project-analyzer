"""How much memory the PC has left, so a run waits instead of running Windows out of memory.

Windows lets programs commit memory up to physical memory + the page file. When that runs out, allocations fail
everywhere: SQLite reports "disk I/O error", converters crash, other programs fail. A run therefore starts no new file
while the memory still available to commit is under LOW_COMMIT_BYTES (or under LOW_COMMIT_SHARE of the limit); it
waits for the files in progress to finish.

    status()        (physical total, physical free, commit limit, commit available), in bytes
    low()           a sentence saying why memory is low, or None
"""

from __future__ import annotations

import ctypes

LOW_COMMIT_BYTES = 3 * 1024**3
LOW_COMMIT_SHARE = 0.12


class _Status(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                ("free", ctypes.c_ulonglong), ("commit_total", ctypes.c_ulonglong),
                ("commit_free", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong),
                ("virtual_free", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]


def status() -> tuple[int, int, int, int] | None:
    """(physical total, physical free, commit limit, commit available) in bytes; None when it can't be told."""
    try:
        state = _Status()
        state.length = ctypes.sizeof(_Status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
            return int(state.total), int(state.free), int(state.commit_total), int(state.commit_free)
    except (AttributeError, OSError):
        pass
    return None


def low() -> str | None:
    """Why memory is too low to start another file now ("2.1 GB of 27.4 GB left to Windows"), or None."""
    found = status()
    if found is None:
        return None
    _total, _free, limit, available = found
    if available < max(LOW_COMMIT_BYTES, LOW_COMMIT_SHARE * limit):
        return f"{available / 1024**3:.1f} GB of {limit / 1024**3:.1f} GB of memory left to Windows"
    return None
