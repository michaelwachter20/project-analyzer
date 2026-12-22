"""Make sure the analyzer only ever READS the job folder, and never writes to a network drive at all.

Project Analyzer is the suite's reader (docs/suite-knowledge.md, Roles): it must never change, create, delete, rename
or re-date anything in the job folder, nor in the folders the files were copied from. The design already avoids that
(every tool works on a temporary copy, everything learned goes into the project database), and this module enforces
it, so a bug, a library or a future change can't break the promise silently:

    network drives        Always, from the moment this module is imported (every command imports it): any write to a
                          network location is refused, whatever the command and whether or not a job folder is
                          protected. A network location is a \\\\server\\share path (also written \\\\?\\UNC\\...), a drive
                          letter Windows reports as a network drive (a mapped drive such as L:), or a local path whose
                          real target (a junction or link) is one of those. Project Analyzer keeps nothing on a network
                          drive: its database, backups, temporary copies and reports are on this computer (put a
                          package or report there, then copy it by hand). The same Python audit hook as below.
    protect(*roots)       From now on, for the rest of the process, refuse any write under these folders. Uses a Python
                          audit hook (sys.addaudithook), which can't be removed once installed and sees every file
                          operation made by Python code, including libraries: opening a file for writing, creating,
                          deleting, renaming, moving, copying into, changing times or permissions, opening a SQLite
                          database there (a file: URI too, unless it is opened immutable, which writes nothing), and
                          starting a program with its working folder there.
                          A refused operation raises SourceWriteRefused (a PermissionError).
    unprotect(root)       The one way back, for a folder this program made itself to stand in for a job folder
                          (outlook.py, a job with no job folder). Never for a real job folder.
    check_tool_args(...)  The rule for the external programs (tools.run, which starts every converter): no argument and
                          no working folder under a protected folder or on a network drive. The audit hook can't
                          check the arguments of a program started any other way: Windows gets them as one line of
                          text, and the analyzer starts itself with the job folder on it (analyze.supervise).
    network_location(p)   The network place a path is on (for messages and for opening databases there immutable).
    check_id(id)          A file id must be 16 hex characters before any path is built from it or anything deleted.
    job_folder_holding()  The job folder a database given with --db lies inside, if any: refused before anything is
                          written next to it (a lock, SQLite's -wal).
    temp_root()           This run's private temporary folder (%TEMP%\\project-analyzer\\run-...), clearing leftovers
                          of killed runs: those whose process is gone, and any older than 12 hours.
    changed_files(store)  Which files in the job folder no longer have the size and modification time recorded when
                          they were read (run at the end of every run; "Source unchanged: yes" when none).
    rehash(store)         The same, comparing full SHA-256 hashes (`analyze.py verify-source`).

Who turns it on: pipeline.Runner (the job folder and its extra folders, and every reader process through
pipeline._reader_start), analyze.protect_job (the analyze.py commands that open a job's database, plus the folders the
files were copied from), kb.py (every command that works on a job's database, before it runs). The network-drive refusal needs nobody:
importing this module installs it. The window, the connector and control.py run commands as processes of their own,
so the guard always lives in the process that works on the job.

What it can't see: what an external program does internally. The programs only ever get a temporary copy, but a
drawing's xrefs or a workbook's links still name their original locations, and a program that follows them opens
those files itself. They only read them, as far as is known; LibreOffice is told never to update links
(readers._libreoffice). The strongest protection against any program is to mark an external drive read-only in
Windows, or, for a network share, to read it with an account that only has read rights there (README, "Protecting
the job folder").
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
from urllib.parse import parse_qs, unquote, urlsplit

_FILE_ID = re.compile(r"[0-9a-f]{16}")
# Normalized protected roots (see _norm). Only ever added to, except by unprotect() for a stand-in folder this program
# made itself.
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


# --- network drives: never written ------------------------------------------------------------------------------------

_DRIVE_REMOTE = 4   # GetDriveTypeW: a network drive
_DRIVE = re.compile(r"[a-z]:(?=\\|$)")
_DRIVE_IN_TEXT = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]):[\\/]")
if os.name == "nt":
    import ctypes

    _GetDriveTypeW = ctypes.windll.kernel32.GetDriveTypeW
    _GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
    _GetDriveTypeW.restype = ctypes.c_uint
else:
    _GetDriveTypeW = None


def _drive_type(letter: str) -> int:
    """Windows' type of the drive 'l:' (4 = a network drive); 0 where there are no drive letters. Asked every time,
    not cached: a drive can be mapped while a run goes on."""
    return int(_GetDriveTypeW(letter + "\\")) if _GetDriveTypeW else 0


def _network_of(text: str) -> str | None:
    """The network place of a normalized path (see _norm), without following links: '\\\\server\\share' or 'l:'."""
    if text.startswith("\\\\"):
        if text.startswith("\\\\.\\"):
            return None   # the device namespace (named pipes, consoles): not a share
        parts = text[2:].split("\\")
        return "\\\\" + "\\".join(parts[:2])
    drive = _DRIVE.match(text)
    if drive and _drive_type(drive.group(0)) == _DRIVE_REMOTE:
        return drive.group(0).upper()
    return None


def network_location(path) -> str | None:
    """The network place `path` is on, or None for a path on this computer: '\\\\server\\share' for a UNC path
    (\\\\?\\UNC\\ too), 'L:' for a drive Windows reports as a network drive (a mapped drive), and the same for a local
    path whose real target (a junction or symbolic link somewhere in it) is on one. A file: URI is read as its path."""
    if isinstance(path, str) and path.startswith("file:"):
        path = _uri_path(path)
    text = _norm(path)
    if text is None:
        return None
    found = _network_of(text)
    if found:
        return found
    try:
        real = _norm(os.path.realpath(text))
    except (OSError, ValueError):
        real = None
    return _network_of(real) if real and real != text else None


def _uri_path(uri: str) -> str | None:
    """The path a SQLite file: URI names ('file:/C:/Jobs/a.db?mode=ro' -> 'C:\\Jobs\\a.db', 'file:////server/s/a.db'
    -> '\\\\server\\s\\a.db'), or None when it names no file (':memory:', mode=memory)."""
    parts = urlsplit(uri)
    if parse_qs(parts.query).get("mode") == ["memory"]:
        return None
    raw = unquote((("//" + parts.netloc) if parts.netloc else "") + parts.path)
    if not raw or raw == ":memory:":
        return None
    if re.match(r"/[A-Za-z]:", raw):
        raw = raw[1:]
    elif raw.startswith("////"):
        raw = raw[2:]
    return raw.replace("/", "\\") if os.name == "nt" else raw


def _sqlite_target(database) -> tuple[str | None, bool]:
    """(the file a sqlite3.connect opens, whether that open writes nothing at all). Only an URI with immutable=1
    writes nothing: even a read-only (mode=ro) open of a database in WAL mode may create its -shm beside it."""
    if isinstance(database, bytes):
        database = os.fsdecode(database)
    if isinstance(database, str) and database.startswith("file:"):
        return _uri_path(database), parse_qs(urlsplit(database).query).get("immutable") == ["1"]
    return (os.fspath(database) if isinstance(database, (str, os.PathLike)) else None), False


def _refuse_network(what: str, path) -> None:
    """Raise SourceWriteRefused when `path` is on a network drive."""
    where = network_location(path)
    if where:
        raise SourceWriteRefused(f"Refused: {what} {path} - Project Analyzer never writes to a network drive ({where}).")


def _refused_place(what: str, path) -> None:
    """Refuse a write to `path`: on a network drive, or under a protected folder."""
    _refuse_network(what, path)
    if is_protected(path):
        _refuse(what, path)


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
    """The audit hook, installed when this module is imported: refuses any event that would change something on a
    network drive (always) or under a protected folder (once protect() named one).

    That is opening a file there for writing, removing, renaming, copying onto or changing a path there (and even
    opening an SQLite database there, which would leave a journal beside it, unless it is opened immutable), starting
    a program with its working folder there (its arguments: check_tool_args), or os.system with a command naming one."""
    if event == "open":
        path, mode, flags = (list(args) + [None, None, None])[:3]
        writes = (isinstance(mode, str) and _WRITE_MODE.search(mode)) or (isinstance(flags, int) and flags & _WRITE_FLAGS)
        if writes:
            _refused_place("writing", path)
    elif event == "sqlite3.connect":
        target, writes_nothing = _sqlite_target(args[0] if args else None)
        if target and not writes_nothing:
            _refused_place("opening a database (it writes beside itself)", target)
    elif event in _PATH_EVENTS:
        for i in _PATH_EVENTS[event]:
            if i < len(args):
                _refused_place(event, args[i])
    elif event == "subprocess.Popen":
        executable, cmd, cwd = (list(args) + [None, None, None])[:3]
        # On Windows `cmd` is the whole command line as one text, which check_tool_args can't take for a path.
        check_tool_args(cmd if isinstance(cmd, (list, tuple)) else [cmd], cwd)
    elif event == "os.system":
        command = str(args[0]) if args else ""
        if any(root in os.path.normcase(command) for root in _PROTECTED):
            _refuse("running a command naming", command)
        if _names_network(command):
            raise SourceWriteRefused(f"Refused: running a command naming a network drive ({command[:120]}) - "
                                     "Project Analyzer never writes to a network drive.")


def _names_network(command: str) -> bool:
    """True when a command line names a network location: a \\\\server path or a network drive letter."""
    if re.search(r"(?<![\\/])\\\\(?!\.\\|\?\\)[^\\\s\"']+\\", command):
        return True
    return any(_drive_type(m.group(1).lower() + ":") == _DRIVE_REMOTE for m in _DRIVE_IN_TEXT.finditer(command))


def protect(*roots) -> None:
    """Refuse every write under these folders for the rest of the process (on top of the network drives, which are
    always refused). Empty or None roots are ignored."""
    for root in roots:
        n = _norm(root)
        if n and n not in _PROTECTED:
            _PROTECTED.append(n)
    _install()


def _install() -> None:
    """Install the audit hook, once per process (it can't be removed)."""
    global _installed
    if not _installed:
        sys.addaudithook(_hook)
        _installed = True


def check_tool_args(args, cwd=None) -> None:
    """Refuse to start a program with an argument or working folder under a protected folder or on a network drive.
    An argument counts when it is such a path itself, ends in one after an option prefix ("-oC:\\Job" style), or is
    an option's value ("-env:X=file:///L:/Job")."""
    if cwd is not None:
        _refused_place("running a program in", cwd)
    for arg in args or ():
        if isinstance(arg, (str, bytes, os.PathLike)):
            text = os.fsdecode(arg) if isinstance(arg, bytes) else os.fspath(arg)
            for candidate in (text, text[2:] if text.startswith("-") and len(text) > 2 else None,
                              text.split("=", 1)[1] if "=" in text and text.startswith("-") else None):
                if candidate and candidate.startswith("file:"):
                    candidate = _uri_path(candidate) or ""
                if candidate and (os.path.isabs(candidate) or candidate.startswith("\\\\")):
                    _refused_place("giving a program the path", candidate)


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
    _refused_place("using a temporary folder in", run)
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


def changed_files(store, source: Path, progress=None) -> list[str]:
    """Paths (relative) of files in the job folder (and the job's extra folders) whose size or modification time
    differs from what was recorded when they were found, or that can no longer be found. Reads only names and
    file-system details. `progress(done, total)` is called every 1,000 files: on a network drive each file is a
    round trip, so tens of thousands take minutes."""
    from .pipeline import iso_time, long_path

    from .pipeline import online_only
    from .projectdb import folder_prefix, job_folders

    changed = []
    place = _place(store, source)
    # A job's other folder that isn't there (a drive not connected) was left out of the run: its files aren't "gone".
    away = tuple(folder_prefix(f["name"]) for f in job_folders(store.get_meta("job_folders"))
                 if not os.path.isdir(long_path(f["path"])))
    rows = list(_source_rows(store))
    for done, row in enumerate(rows):
        if progress and done and done % 1000 == 0:
            progress(done, len(rows))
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


# Installed on import: every command and every reader process imports this module, so a write to a network drive
# is refused from the start, before any job folder is protected.
_install()
