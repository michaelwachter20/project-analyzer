"""Backups of a project database, so one file is never the only copy of everything learned about a job.

    <shared>\\projects\\<slug>.backups\\<slug> 2026-10-27 2130.db    the last KEEP copies, newest last
    <backup_to>\\<slug>.backups\\...                                 the same copies on another drive (optional)

When: every few hours during `analyze.py run` (pipeline.Runner, BACKUP_EVERY_HOURS), at the end of every `run`
(finished or stopped), and on `analyze.py backup`. Each copy is made with SQLite's backup API, so it is a consistent
snapshot even while the run keeps writing, then checked (PRAGMA quick_check) before it is kept. A copy that fails the
check is thrown away and the older copies stay: it means the database itself is damaged, so the caller stops the run
(BackupError). Only the oldest of our own copies are ever deleted, never the database.

`analyze.py restore` puts a chosen copy back. The database it replaces is kept beside it (<slug>.db.before-restore-
<time>), never deleted. The other copy location is remembered in the database (meta `backup_to`).

Everything here is local: no copy goes anywhere the user didn't name.
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from . import projectdb

# How many copies are kept in each place.
KEEP = 3
# How often `run` makes a copy while it's going.
BACKUP_EVERY_HOURS = 3


class BackupError(Exception):
    """The copy failed its check (the database is damaged) or couldn't be written."""


def folder(db: Path, base: Path | None = None) -> Path:
    """Where the copies of `db` go: <db folder>\\<slug>.backups, or <base>\\<slug>.backups for the other drive."""
    return (base or db.parent) / f"{db.stem}.backups"


def copies(db: Path, base: Path | None = None) -> list[Path]:
    """The copies in one place, oldest first (their names sort by time)."""
    where = folder(db, base)
    return sorted(where.glob(f"{db.stem} *.db")) if where.is_dir() else []


def check(path: Path) -> str:
    """'ok', or what SQLite's quick check found wrong with the database file at `path`."""
    try:
        con = sqlite3.connect(projectdb.readonly_uri(path), uri=True)
        try:
            rows = con.execute("PRAGMA quick_check").fetchall()
        finally:
            con.close()
    except sqlite3.Error as error:
        return f"can't be opened: {error}"
    result = "; ".join(str(r[0]) for r in rows[:5])
    return "ok" if result == "ok" else result


def size(paths) -> int:
    """Total size in bytes of the files that exist."""
    return sum(p.stat().st_size for p in paths if p.is_file())


def make(db: Path, backup_to: Path | None = None) -> dict:
    """Copy `db` into its backups folder (and `backup_to`), check the copy, keep the newest KEEP in each place.

    Returns {"path", "bytes", "seconds", "other": path on the other drive or None, "other_error": why that copy
    failed or None}. Raises BackupError when the copy fails its check (the older copies are kept) or can't be
    written. A failure on the other drive only fills other_error: the local copy is still good.
    """
    started = time.time()
    where = folder(db)
    where.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d %H%M%S")
    target = where / f"{db.stem} {stamp}.db"
    partial = where / f".{target.name}.partial"
    try:
        source = sqlite3.connect(str(db), timeout=30)
        try:
            dest = sqlite3.connect(str(partial))
            try:
                # One step: a consistent snapshot of everything committed, while the run goes on writing (WAL).
                source.backup(dest)
                # The copy is a single file: in WAL mode (the database's own) the check below, which opens it
                # read-only, would leave a -shm and a -wal beside it, and they'd stay behind once it is renamed.
                # A tool that opens a restored copy sets WAL again itself.
                dest.execute("PRAGMA journal_mode = DELETE")
            finally:
                dest.close()
        finally:
            source.close()
    except (sqlite3.Error, OSError) as error:
        partial.unlink(missing_ok=True)
        raise BackupError(f"the backup couldn't be written: {error}") from error
    result = check(partial)
    if result != "ok":
        partial.unlink(missing_ok=True)
        raise BackupError(f"the database failed its check ({result}); the older backups were kept")
    try:
        for leftover in (partial.with_name(partial.name + "-wal"), partial.with_name(partial.name + "-shm")):
            leftover.unlink(missing_ok=True)   # none since the copy is a single file; an older version's are tidied
        _replace(partial, target)
    except OSError as error:
        raise BackupError(f"the backup couldn't be put in its place: {error}") from error
    _rotate(db, None)
    other = other_error = None
    if backup_to:
        try:
            far = folder(db, backup_to)
            far.mkdir(parents=True, exist_ok=True)
            other = far / target.name
            shutil.copyfile(target, far / f".{target.name}.partial")
            (far / f".{target.name}.partial").replace(other)
            _rotate(db, backup_to)
        except OSError as error:
            other, other_error = None, str(error)
    return {"path": target, "bytes": target.stat().st_size, "seconds": time.time() - started, "other": other,
            "other_error": other_error}


def _rotate(db: Path, base: Path | None) -> None:
    """Delete the oldest copies in one place beyond KEEP (only files this module made). One that another program has
    open (`analyze.py restore` checking the backups) is left for the next backup to delete: the new copy is good, and
    the error ended the run's progress thread, or the whole run."""
    for old in copies(db, base)[:-KEEP]:
        try:
            old.unlink(missing_ok=True)
        except OSError:
            pass


def restore(db: Path, backup: Path) -> Path:
    """Put `backup` back as `db`. The current database (with its -wal/-shm files, after folding the WAL into it) is
    renamed <slug>.db.before-restore-<time>, never deleted. Returns that name. Raises BackupError when the backup
    fails its check or the database is in use."""
    result = check(backup)
    if result != "ok":
        raise BackupError(f"{backup.name} failed its check ({result})")
    kept = db.with_name(f"{db.name}.before-restore-{datetime.now().strftime('%Y-%m-%d %H%M%S')}")
    if db.exists():
        try:
            con = sqlite3.connect(str(db), timeout=5)
            try:
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.OperationalError:
                raise
            except sqlite3.DatabaseError:
                pass   # damaged (the usual reason to restore): kept as it is, with its -wal and -shm beside it
            finally:
                con.close()
            _replace(db, kept)
        except (sqlite3.Error, OSError) as error:
            raise BackupError(f"{db.name} is in use ({error}); close the analyzer, Civil 3D MCP and TBC MCP "
                              "first") from error
        for suffix in ("-wal", "-shm"):
            extra = db.with_name(db.name + suffix)
            if extra.exists():
                _replace(extra, kept.with_name(kept.name + suffix))
    shutil.copyfile(backup, db)
    return kept


# A rename refused because another program has the file open is tried again this many times, this far apart.
REPLACE_TRIES = 10
REPLACE_WAIT = 0.5


def _replace(path: Path, target: Path) -> None:
    """Rename `path` to `target`, trying again for a few seconds while Windows refuses (PermissionError). The window
    opens the job's database for a moment every few seconds to show the log, and SQLite opens files without letting
    them be renamed meanwhile: a restore landing at that instant waits it out instead of failing. Raises the last
    PermissionError when it never gets through (a program that really keeps the database open)."""
    for attempt in range(REPLACE_TRIES):
        try:
            path.replace(target)
            return
        except PermissionError:
            if attempt == REPLACE_TRIES - 1:
                raise
            time.sleep(REPLACE_WAIT)
