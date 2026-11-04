"""Make sure the analyzer only ever READS the job folder.

Project Analyzer is the suite's reader (docs/suite-knowledge.md, Roles): it must never change, create, delete, rename
or re-date anything in the job folder, nor in the folders the files were copied from. The design already avoids that
(every tool works on a temporary copy, everything learned goes into the project database), and this module enforces
it, so a bug, a library or a future change can't break the promise silently:

    protect(*roots)       From now on, for the rest of the process, refuse any write under these folders. Uses a Python
                          audit hook (sys.addaudithook), which can't be removed once installed and sees every file
                          operation made by Python code, including libraries: opening a file for writing, creating,
                          deleting, renaming, moving, copying into, changing times or permissions, opening a SQLite
                          database there, and starting a program whose arguments or working folder lie there.
                          A refused operation raises SourceWriteRefused (a PermissionError).
    check_tool_args(...)  The same rule for the external programs (tools.run): no argument and no working folder under
                          a protected folder. The audit hook also sees subprocess starts; this gives a clearer message.
    check_id(id)          A file id must be 16 hex characters before any path is built from it or anything deleted.
    job_folder_holding()  The job folder a database given with --db lies inside, if any: refused before anything is
                          written next to it (a lock, SQLite's -wal).
    temp_root()           This run's private temporary folder (%TEMP%\\project-analyzer\\run-...), clearing leftovers
                          of killed runs: those whose process is gone, and any older than 12 hours.
    changed_files(store)  Which files in the job folder no longer have the size and modification time recorded when
                          they were read (run at the end of every run; "Source unchanged: yes" when none).
    rehash(store)         The same, comparing full SHA-256 hashes (`analyze.py verify-source`).

What it can't see: what an external program does internally. The programs only ever get a temporary copy, but a
drawing's xrefs or a workbook's links still name their original locations, and a program that follows them opens
those files itself. They only read them, as far as is known; the strongest protection against any program is to
mark the external drive read-only in Windows (README, "Protecting the job folder").
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

_FILE_ID = re.compile(r"[0-9a-f]{16}")
# Normalized protected roots (see _norm). Only ever added to.
_PROTECTED: list[str] = []
_installed = False
# open() modes and os.open() flags that write.
_WRITE_MODE = re.compile(r"[wax+]")
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
# Audit events whose arguments name paths that are written (index of each path argument).
_PATH_EVENTS = {
    "os.remove": (0,), "os.rmdir": (0,), "os.mkdir": (0,), "os.rename": (0, 1), "os.chmod": (0,),
    "os.chown": (0,), "os.utime": (0,), "os.truncate": (0,), "os.link": (0, 1), "os.symlink": (1,),
    "shutil.rmtree": (0,), "shutil.move": (0, 1), "shutil.copyfile": (1,), "shutil.copytree": (1,),
    "shutil.copymode": (1,), "shutil.copystat": (1,), "shutil.chown": (0,), "sqlite3.connect": (0,),
}
STALE_SECONDS = 12 * 3600


class SourceWriteRefused(PermissionError):
    """Something tried to write under the job folder (or another protected folder)."""


def _norm(path) -> str | None:
    """A comparable form of a path: absolute, without the \\\\?\\ prefix, case-folded, no trailing separator.
    None for things that aren't paths (file descriptors, None, ':memory:')."""
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    if not isinstance(path, (str, os.PathLike)):
        return None
    text = os.fspath(path)
    if not text or text == ":memory:" or text.startswith("file:"):
        return None
    if text.startswith("\\\\?\\UNC\\"):
        text = "\\\\" + text[8:]
    elif text.startswith("\\\\?\\"):
        text = text[4:]
    try:
        text = os.path.abspath(text)
    except (ValueError, OSError):
        return None
    return os.path.normcase(text).rstrip("\\/") or os.path.normcase(text)


def unprotect(root) -> None:
    """Stop guarding a folder this program made itself to stand in for a job folder (outlook.py), so it can be removed.
    Never for a real job folder."""
    n = _norm(root)
    if n in _PROTECTED:
        _PROTECTED.remove(n)


def is_protected(path) -> bool:
    """True when `path` is a protected folder or lies inside one."""
    p = _norm(path)
    if p is None:
        return False
    return any(p == root or p.startswith(root + os.sep) for root in _PROTECTED)


def protected_roots() -> list[str]:
    """The protected folders (normalized)."""
    return list(_PROTECTED)


def _refuse(what: str, path) -> None:
    """Raise SourceWriteRefused, saying what was refused ('writing', 'os.remove'...) and on which path."""
    raise SourceWriteRefused(f"Refused: {what} {path} - Project Analyzer only reads the job folder.")


def _hook(event: str, args: tuple) -> None:
    """The audit hook protect() installs: refuses any event that would change something under a protected folder.

    That is opening a file there for writing, removing, renaming, copying onto or changing a path there (and even
    opening an SQLite database there, which would leave a journal beside it), starting a program with an argument or
    working folder there, or os.system with a command naming one. It does nothing until a folder is protected."""
    if not _PROTECTED:
        return
    if event == "open":
        path, mode, flags = (list(args) + [None, None, None])[:3]
        writes = (isinstance(mode, str) and _WRITE_MODE.search(mode)) or (isinstance(flags, int) and flags & _WRITE_FLAGS)
        if writes and is_protected(path):
            _refuse("writing", path)
    elif event in _PATH_EVENTS:
        for i in _PATH_EVENTS[event]:
            if i < len(args) and is_protected(args[i]):
                _refuse(event, args[i])
    elif event == "subprocess.Popen":
        executable, cmd, cwd = (list(args) + [None, None, None])[:3]
        check_tool_args(cmd if isinstance(cmd, (list, tuple)) else [cmd], cwd)
    elif event == "os.system":
        command = str(args[0]) if args else ""
        if any(root in os.path.normcase(command) for root in _PROTECTED):
            _refuse("running a command naming", command)


def protect(*roots) -> None:
    """Refuse every write under these folders for the rest of the process (installs the audit hook once).
    Empty or None roots are ignored."""
    global _installed
    for root in roots:
        n = _norm(root)
        if n and n not in _PROTECTED:
            _PROTECTED.append(n)
    if not _installed and _PROTECTED:
        sys.addaudithook(_hook)
        _installed = True


def check_tool_args(args, cwd=None) -> None:
    """Refuse to start a program with an argument or working folder under a protected folder. An argument counts
    when it is such a path itself or ends in one after an option prefix ("-oC:\\Job" style)."""
    if not _PROTECTED:
        return
    if cwd is not None and is_protected(cwd):
        _refuse("running a program in", cwd)
    for arg in args or ():
        if isinstance(arg, (str, bytes, os.PathLike)):
            text = os.fsdecode(arg) if isinstance(arg, bytes) else os.fspath(arg)
            for candidate in (text, text[2:] if text.startswith("-") and len(text) > 2 else None):
                if candidate and (os.path.isabs(candidate) or candidate.startswith("\\\\")) and is_protected(candidate):
                    _refuse("giving a program the path", candidate)


def check_id(file_id: str) -> str:
    """Return `file_id` if it is a real file id (16 hex characters); raise ValueError otherwise. Called before an id
    becomes part of a path or picks something to delete, so a damaged database can't point anywhere else."""
    if not isinstance(file_id, str) or not _FILE_ID.fullmatch(file_id):
        raise ValueError(f"not a file id: {file_id!r}")
    return file_id


def inside(path: Path, folder: Path) -> bool:
    """True when `path` is `folder` or inside it (normalized, case-insensitive on Windows)."""
    a, b = _norm(path), _norm(folder)
    return bool(a and b and (a == b or a.startswith(b + os.sep)))


def job_folder_holding(db: Path, extra=()) -> str | None:
    """The folder of the job that the database `db` lies inside, or None. Looked for among `extra` (the folders a
    command was given: `run`'s job folder and --also) and, when the database is there, the folders it records: meta
    source_root, original_roots, job_folders, user_knowledge_root.

    Asked before a command writes anything: its run lock (<db>.run), SQLite's -wal and -shm files and the backups go
    next to the database, and the job's folders are guarded only once it is open (protect_job), so `--db` pointing
    into the job folder (P:\\Jobs\\1234 Elm St\\elm.db) would leave files there. The database is read without writing
    anything beside it (SQLite's immutable=1: no -wal, -shm or lock); one that can't be read gives only `extra`."""
    folders = [str(f) for f in extra if f]
    db = Path(db)
    if db.is_file():
        import sqlite3

        from . import projectdb

        try:
            con = sqlite3.connect(projectdb.readonly_uri(db) + "&immutable=1", uri=True)
            try:
                meta = dict(con.execute("SELECT key, value FROM meta WHERE key IN ('source_root', 'original_roots', "
                                        "'job_folders', 'user_knowledge_root')").fetchall())
            finally:
                con.close()
        except sqlite3.Error:
            meta = {}
        folders += [meta.get("source_root"), meta.get("user_knowledge_root")]
        folders += [f["path"] for f in projectdb.job_folders(meta.get("job_folders"))]
        try:
            folders += [r for r in json.loads(meta.get("original_roots") or "[]") if isinstance(r, str)]
        except ValueError:
            pass
    return next((f for f in folders if f and inside(db, Path(f))), None)


# --- temporary folder -------------------------------------------------------------------------------------------------


def temp_base() -> Path:
    """%TEMP%\\project-analyzer (or PROJECT_ANALYZER_TEMP): where every run's temporary folder goes."""
    configured = os.environ.get("PROJECT_ANALYZER_TEMP", "").strip()
    return Path(configured) if configured else Path(tempfile.gettempdir()) / "project-analyzer"


def temp_root() -> Path:
    """Create this run's temporary folder, run-<time>-<pid>, after removing run folders not touched for 12 hours
    (left by runs that were killed). Never inside a protected folder."""
    base = temp_base()
    base.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - STALE_SECONDS
    for old in base.glob("run-*"):
        try:
            # run-<date>-<time>-<pid>: the run that made it is gone (killed), or it is older than 12 hours.
            pid = old.name.rsplit("-", 1)[-1]
            if old.is_dir() and (old.stat().st_mtime < cutoff or (pid.isdigit() and not _alive(int(pid)))):
                # With the long-path prefix: a killed run can leave copies deeper than 260 characters.
                shutil.rmtree("\\\\?\\" + str(old.resolve()) if os.name == "nt" else old, ignore_errors=True)
        except OSError:
            pass
    run = base / f"run-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    if is_protected(run):
        _refuse("using a temporary folder in", run)
    run.mkdir(parents=True, exist_ok=True)
    return run


def _alive(pid: int) -> bool:
    """True when a process with this id is running (on Windows asked with OpenProcess, since os.kill would end it)."""
    if pid == os.getpid():
        return True
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.GetLastError() == 5   # access denied: it exists, owned by someone else
    try:
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        return code.value == 259   # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


# --- proof ------------------------------------------------------------------------------------------------------------


def _source_rows(store):
    """The job folder's top-level files (user knowledge is in another folder and checked by nothing here, emails read
    from Outlook aren't on the drive), without
    those an update found removed or moved (props `gone`: their knowledge is kept, but they aren't on the drive)."""
    from .projectdb import on_drive_only

    return store.query(f"SELECT id, path, size, mtime, sha256, status FROM files WHERE depth = 0 AND {on_drive_only()} "
                       "AND id NOT IN (SELECT file_id FROM props WHERE key = 'gone')")


def _place(store, source: Path):
    """A function giving a stored path's place on this computer (projectdb.on_disk: the job folder `source`, or one
    of the job's extra folders)."""
    from .projectdb import job_folders, on_disk

    folders = job_folders(store.get_meta("job_folders"))
    return lambda path: on_disk(path, str(source), folders)


def changed_files(store, source: Path) -> list[str]:
    """Paths (relative) of files in the job folder (and the job's extra folders) whose size or modification time
    differs from what was recorded when they were found, or that can no longer be found. Reads only names and
    file-system details."""
    from .pipeline import iso_time, long_path

    from .pipeline import online_only
    from .projectdb import folder_prefix, job_folders

    changed = []
    place = _place(store, source)
    # A job's other folder that isn't there (a drive not connected) was left out of the run: its files aren't "gone".
    away = tuple(folder_prefix(f["name"]) for f in job_folders(store.get_meta("job_folders"))
                 if not os.path.isdir(long_path(f["path"])))
    for row in _source_rows(store):
        if away and row["path"].startswith(away):
            continue
        try:
            st = os.stat(long_path(place(row["path"]) or ""), follow_symlinks=False)
        except OSError:
            changed.append(row["path"] + " (gone)")
            continue
        if online_only(st):
            continue  # kept only online: the run reported it and didn't read it
        if st.st_size != row["size"] or iso_time(st.st_mtime) != row["mtime"]:
            changed.append(row["path"])
    return changed


def rehash(store, source: Path, progress=None) -> list[str]:
    """Paths of files whose SHA-256 differs from the one recorded (only files that have one). Reads every file,
    except those kept only online (OneDrive), which are listed as not checked."""
    from .pipeline import CHUNK, long_path

    from .pipeline import online_only

    changed = []
    place = _place(store, source)
    rows = [r for r in _source_rows(store) if r["sha256"]]
    for i, row in enumerate(rows, 1):
        sha = hashlib.sha256()
        try:
            if online_only(os.stat(long_path(place(row["path"]) or ""))):
                # Kept only online (OneDrive): reading it would download it, so its content isn't checked.
                changed.append(row["path"] + " (kept only online: not checked)")
                continue
            with open(long_path(place(row["path"]) or ""), "rb") as f:
                while chunk := f.read(CHUNK):
                    sha.update(chunk)
        except OSError:
            changed.append(row["path"] + " (unreadable)")
            continue
        if sha.hexdigest() != row["sha256"]:
            changed.append(row["path"])
        if progress and i % 500 == 0:
            progress(i, len(rows))
    return changed
