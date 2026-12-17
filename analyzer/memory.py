"""How much memory the PC has left, so a run waits instead of running Windows out of memory.

Windows lets programs commit memory up to physical memory + the page file. When that runs out, allocations fail
everywhere: SQLite reports "disk I/O error", converters crash, other programs fail. A run therefore starts no new file
while the memory still available to commit is under LOW_COMMIT_BYTES (or under LOW_COMMIT_SHARE of the limit); it
waits for the files in progress to finish.

    status()        (physical total, physical free, commit limit, commit available), in bytes
    low()           a sentence saying why memory is low, or None
    process_private_bytes(), reader_keep_limit()
                    what a reader process still holds after a file, and how much is too much (then pipeline.py
                    starts fresh reader processes, and the old ones end once their files are done)
"""

from __future__ import annotations

import ctypes

LOW_COMMIT_BYTES = 3 * 1024**3
LOW_COMMIT_SHARE = 0.12


class _Status(ctypes.Structure):
    """Windows' MEMORYSTATUSEX, filled by GlobalMemoryStatusEx: memory load, physical, commit (page file) and virtual
    totals and what is free of each, in bytes."""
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


def _memory_gb() -> float:
    """The PC's physical memory in GB; 8 when it can't be told."""
    found = status()
    return found[0] / 1024**3 if found else 8.0


def default_workers() -> int:
    """How many files a read works on at once, from this PC: half its cores, no more than one per 2 GB of memory, at
    most 12 (more mostly waits on the drive or the network), and never fewer than 4 (what an 8 GB laptop handles)."""
    import os

    return max(4, min((os.cpu_count() or 4) // 2, int(_memory_gb() // 2), 12))


def connection_workers() -> int:
    """How many processes work out the connections' file-by-file steps (intel.py): every core but two, no more than
    one per 2 GB of memory, at most 32; 1 means one process, as before."""
    import os

    return max(1, min((os.cpu_count() or 2) - 2, int(_memory_gb() // 2), 32))


def reader_limit() -> int:
    """How much memory one reader process may use: 85% of the physical memory, and no more than 40% of what Windows
    can commit (several readers run at once). 0 when it can't be told."""
    found = status()
    if found is None:
        return 0
    total, _free, limit, _available = found
    return int(min(total * 0.85, limit * 0.4))


def process_private_bytes() -> int:
    """How much memory this process holds that no other can use (its private commit), in bytes; 0 when it can't be
    told."""
    try:
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            """Windows' PROCESS_MEMORY_COUNTERS_EX, filled by GetProcessMemoryInfo."""
            _fields_ = [("size", wintypes.DWORD), ("page_faults", wintypes.DWORD)]
            _fields_ += [(name, ctypes.c_size_t) for name in (
                "peak_working_set", "working_set", "quota_peak_paged", "quota_paged", "quota_peak_nonpaged",
                "quota_nonpaged", "pagefile", "peak_pagefile", "private")]

        counters = Counters()
        counters.size = ctypes.sizeof(Counters)
        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.windll.psapi
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        if psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.size):
            return int(counters.private)
    except (AttributeError, OSError):
        pass
    return 0


def reader_keep_limit() -> int:
    """How much memory a reader process may still hold after a file before fresh ones take over (pipeline.py): 4% of
    the physical memory, at least 3 GB (a reader holds well under 1 GB after an ordinary file).
    PROJECT_ANALYZER_READER_KEEP_GB sets it by hand (the self-test sets it tiny).

    A reader process reads file after file, and after a huge drawing it keeps what it used (Python doesn't hand
    memory back that's fragmented across the drawing's millions of small objects): on a 96 GB PC two idle readers
    held 32 GB each after drawings of 360 and 460 MB, and the run waited with 0.6 GB left to Windows."""
    import os

    try:
        by_hand = float(os.environ.get("PROJECT_ANALYZER_READER_KEEP_GB", "") or "nan")
    except ValueError:
        by_hand = float("nan")
    if by_hand == by_hand:          # set, and a number
        return int(max(by_hand, 0.0) * 1024**3)
    return int(max(3 * 1024**3, 0.04 * _memory_gb() * 1024**3))


def limit_process(limit_bytes: int) -> bool:
    """Put this process (and the programs it starts, such as ODA File Converter) in a Windows job that caps each
    process's memory at `limit_bytes`: past it, allocations fail in that process only (Python raises MemoryError, the
    file fails), instead of running the whole PC out of memory. True when the cap is in place."""
    if limit_bytes <= 0:
        return False
    try:
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            """Windows' JOBOBJECT_BASIC_LIMIT_INFORMATION: which limits a job sets (flags) and the basic ones."""
            _fields_ = [("per_process_time", ctypes.c_int64), ("per_job_time", ctypes.c_int64),
                        ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
                        ("max_working_set", ctypes.c_size_t), ("active_processes", wintypes.DWORD),
                        ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]

        class Counters(ctypes.Structure):
            """Windows' IO_COUNTERS (unused here, but part of the structure below)."""
            _fields_ = [(name, ctypes.c_ulonglong) for name in ("reads", "writes", "others", "read_bytes",
                                                               "written_bytes", "other_bytes")]

        class Extended(ctypes.Structure):
            """Windows' JOBOBJECT_EXTENDED_LIMIT_INFORMATION, which holds the per-process memory cap."""
            _fields_ = [("basic", Basic), ("io", Counters), ("process_memory", ctypes.c_size_t),
                        ("job_memory", ctypes.c_size_t), ("peak_process", ctypes.c_size_t),
                        ("peak_job", ctypes.c_size_t)]

        kernel = ctypes.windll.kernel32
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        job = kernel.CreateJobObjectW(None, None)
        if not job:
            return False
        info = Extended()
        info.basic.flags = 0x00000100            # JOB_OBJECT_LIMIT_PROCESS_MEMORY
        info.process_memory = limit_bytes
        if not kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):   # extended limits
            return False
        return bool(kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()))
    except (AttributeError, OSError):
        return False
