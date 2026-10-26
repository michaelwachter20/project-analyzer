"""The run's state: one SQLite row per file (on disk or inside another file), so a run can stop and resume.

The database is <out>/analysis.db. It is written by pipeline.Runner during `analyze.py run` and read (and partly
updated) by everything after it: references.py fills in the resolution columns of `refs`, intel.py / insights.py,
report.py, shared.py and the knowledge base read `files`, `meta` and `refs`, and `analyze.py status` reads it while a
run is going.

Tables
------
files   one row per file: every file on the source (depth 0) and every file found inside another one (depth 1+:
        archive members, email attachments, mailbox messages). Columns:
            id            16 hex characters from the file's logical path (pipeline.file_id); also the name of its output
                          folder <out>/files/<id[:2]>/<id>/
            root_id       id of the top-level file it came from (its own id at depth 0). Everything extracted from one
                          top-level file shares a root_id, which is how a redo deletes it all at once.
            parent_id     id of the file it was directly inside (NULL at depth 0)
            depth         0 = on the source; 1 = inside a top-level file; 2 = inside that ...
            path          relative to the source; "outer.zip::inner/file.pdf" for a file inside another one
            name, ext     file name, and lower-case extension with the dot (kinds.ext_of); ext "" for mailbox messages
            kind          handler kind (kinds.kind_of, corrected after sniffing an unknown extension)
            size          bytes (NULL for virtual children such as mailbox messages)
            mtime, ctime  modified / created time from the file system (UTC ISO 8601), or from the archive entry;
                          ctime is NULL for children
            sha256        hash of the content; used to spot duplicates (find_extracted_copy) and listed in
                          inventory.csv. NULL for virtual children and for files that failed before hashing.
            status        see below
            duplicate_of  for status `duplicate`: id of the file with the same content whose extraction is used instead
            chars         characters of extracted text
            summary       one line: pages, sheets, OCR, sender ...
            doc_date      when it was written / sent / taken, from inside the file
            author        author, sender or creator, from inside the file
            error         why it failed, or the warnings for a `partial` file ("; "-separated)
            started, finished   UTC ISO 8601 times of the last processing
meta    key -> value settings of the analysis. Written here: source, first_started, last_started, last_finished
        (pipeline.Runner.run). Others are written by analyze.py (copy_status, original_roots) and later stages (e.g.
        intel_built).
refs    one row per reference from a file to another file. The pipeline fills file_id, root_id, kind, raw,
        normalized, location; references.py fills status, target_path, target_id, expected_path, method, candidates.

Status values (files.status)
----------------------------
    pending    found by the walk, not processed yet
    running    being processed; still set after a crash or hard stop, and then redone on the next run
    done       read completely
    partial    read, with warnings (in `error`)
    failed     could not be read (tool error, crash, nested too deep...); reason in `error`
    password   password protected / encrypted
    no_reader  no installed tool reads this type (or the handler raised Skip, e.g. binary data in a .txt)
    duplicate  same content (sha256) as a file already extracted; see duplicate_of
    ignored    OS litter / lock files, never opened
The last seven are FINISHED: a top-level file with one of them is not redone on the next run unless its size or
modification time changed (upsert_discovered).

Concurrency
-----------
The pipeline's worker threads share ONE connection (check_same_thread=False), and every method takes `self.lock`
(re-entrant) so only one thread talks to SQLite at a time. Writes are not committed one by one: the pipeline commits
after each top-level file, every 200 children and every 5000 discovered files, which is much faster. Because the
connection is shared, a commit by any thread also commits the other threads' pending changes. WAL journal mode lets
other processes (e.g. `analyze.py status`) read while a run writes.

Known limits
------------
- Files deleted from the source after an earlier run keep their rows (the walk only adds and updates).
- A file that finished as `failed` is not retried unless it changes on the source.
- Deleting a file's rows (reset_children / _delete_tree) doesn't delete its output folders on disk, and doesn't fix
  `duplicate_of` values elsewhere that pointed at the deleted rows.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

# The table definitions, applied on every open. "IF NOT EXISTS" makes this safe on an existing database, but it also
# means a column added here later is NOT added to an older database (there is no migration step). The "--" notes
# inside the string are SQL comments describing each column (see the module docstring for more).
SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id           TEXT PRIMARY KEY,
    root_id      TEXT NOT NULL,      -- the top-level file on the source this came from (itself for top-level files)
    parent_id    TEXT,               -- the archive, email or mailbox it was inside
    depth        INTEGER NOT NULL,   -- 0 = on the source; 1+ = inside another file
    path         TEXT NOT NULL,      -- relative to the source; 'outer.zip::inner/file.pdf' inside another file
    name         TEXT NOT NULL,
    ext          TEXT NOT NULL,
    kind         TEXT NOT NULL,
    size         INTEGER,
    mtime        TEXT,
    ctime        TEXT,
    sha256       TEXT,
    status       TEXT NOT NULL,      -- pending running done partial failed password no_reader duplicate ignored
    duplicate_of TEXT,
    chars        INTEGER,            -- characters of extracted text
    summary      TEXT,               -- one line: pages, sheets, OCR, sender ...
    doc_date     TEXT,               -- when it was written / sent / taken, from inside the file
    author       TEXT,               -- author, sender or creator, from inside the file
    error        TEXT,
    started      TEXT,
    finished     TEXT
);
CREATE INDEX IF NOT EXISTS files_sha ON files(sha256);
CREATE INDEX IF NOT EXISTS files_status ON files(status);
CREATE INDEX IF NOT EXISTS files_root ON files(root_id);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS refs (    -- a reference from a file to another file (xref, link, path written in text)
    file_id       TEXT NOT NULL,
    root_id       TEXT NOT NULL,
    kind          TEXT NOT NULL,     -- xref, linked image, hyperlink, linked workbook, path in text, path inside file...
    raw           TEXT NOT NULL,     -- as written in the file
    normalized    TEXT,              -- as a Windows path
    location      TEXT,              -- where in the file (xref name, page...)
    status        TEXT,              -- found, found by name, ambiguous, missing, support, ignored (set by references.py)
    target_path   TEXT,              -- where it is in the analysed folder, relative to the top folder
    target_id     TEXT,
    expected_path TEXT,              -- where it should be, when it's missing and the original location is known
    method        TEXT,
    candidates    TEXT
);
CREATE INDEX IF NOT EXISTS refs_file ON refs(file_id);
CREATE INDEX IF NOT EXISTS refs_root ON refs(root_id);
"""

# Statuses that mean "this file has been dealt with": an unchanged top-level file in one of these is skipped on the
# next run. `pending` and `running` are deliberately absent, so interrupted work is picked up again.
FINISHED = ("done", "partial", "failed", "password", "no_reader", "duplicate", "ignored")


def now() -> str:
    """The current time in UTC as ISO 8601 text to the second, e.g. "2026-10-25T14:03:12+00:00".
    Used for the started/finished columns and the meta times; text in this form sorts in time order."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    """The analysis database (analysis.db): open it, create the tables if needed, and read/write rows thread-safely.

    Example:
        store = Store(Path(r"D:\\Analysis\\analysis.db"))
        rows = store.query("SELECT path, status FROM files WHERE status = ?", ("failed",))
        store.close()
    """

    def __init__(self, db_path: Path):
        """Open (or create) the database at `db_path` and make sure the tables and indexes exist.

        Side effects: creates the file if missing; switches it to WAL mode (which adds analysis.db-wal and
        analysis.db-shm next to it while open).
        """
        # Re-entrant, so a method holding the lock can call another method that takes it too.
        self.lock = threading.RLock()
        # check_same_thread=False: the worker threads share this one connection (serialised by self.lock).
        # timeout=60: if another process (e.g. `analyze.py status` or kb.py) holds a write lock, wait up to a minute
        # before giving up with "database is locked".
        self.db = sqlite3.connect(str(db_path), check_same_thread=False, timeout=60)
        # Rows can be read by column name: row["path"].
        self.db.row_factory = sqlite3.Row
        # WAL: readers don't block the writer and vice versa. synchronous=NORMAL: much faster commits; in WAL mode a
        # crash of the program loses nothing committed, a power cut may lose the last commits (a resumed run simply
        # redoes those files).
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

    # --- meta ---------------------------------------------------------------------------------------------------

    def set_meta(self, key: str, value: str) -> None:
        """Store `value` under `key` in the `meta` table (replacing any earlier value) and commit at once.

        Note that the commit also commits any other uncommitted changes on the shared connection.
        """
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))
            self.db.commit()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        """The value stored under `key` in `meta`, or `default` when there is none."""
        with self.lock:
            row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    # --- discovery ------------------------------------------------------------------------------------------------

    def upsert_discovered(self, row: dict) -> bool:
        """Record a top-level file found by the walk. Returns True when it needs (re)processing.

        `row` has keys id, path, name, ext, kind, size, mtime, ctime, status (built in pipeline.Runner.discover;
        status is "pending", or "ignored" for litter).

        - Already known, same size and modification time, and FINISHED: left alone; returns False. This is what lets
          a rerun skip everything done before.
        - Already known but changed, or unfinished (pending/running): all its old rows (itself, everything found
          inside it, and its refs) are deleted and it is inserted afresh as `row`; returns True.
        - New: inserted; returns True.
        Note "True" is also returned for an ignored file; the caller doesn't count those as needing work.
        Does not commit (the caller commits in batches).
        """
        with self.lock:
            old = self.db.execute("SELECT size, mtime, status FROM files WHERE id = ?", (row["id"],)).fetchone()
            if old and old["size"] == row["size"] and old["mtime"] == row["mtime"] and old["status"] in FINISHED:
                return False
            if old:
                self._delete_tree(row["id"])
            # root_id = its own id, no parent, depth 0: this is a file on the source.
            self.db.execute(
                "INSERT INTO files(id, root_id, parent_id, depth, path, name, ext, kind, size, mtime, ctime, status) "
                "VALUES (:id, :id, NULL, 0, :path, :name, :ext, :kind, :size, :mtime, :ctime, :status)",
                row,
            )
            return True

    def commit(self) -> None:
        """Commit everything written so far on the shared connection (by any thread)."""
        with self.lock:
            self.db.commit()

    def pending_top_level(self) -> list[sqlite3.Row]:
        """The files on the source still to be processed: status `pending`, or `running` (left over from a run that
        was killed or crashed). Sorted by path so a run goes through the folders in a predictable order."""
        with self.lock:
            return self.db.execute(
                "SELECT * FROM files WHERE depth = 0 AND status IN ('pending', 'running') ORDER BY path"
            ).fetchall()

    def reset_children(self, root_id: str) -> list[str]:
        """Forget everything extracted from inside a top-level file (used when it is redone after a crash).

        Deletes every `files` row with this root_id except the top-level row itself, and all `refs` rows with this
        root_id (including the top-level file's own references). Called at the start of every top-level file's
        processing, so a half-finished earlier attempt leaves nothing behind in the database. Commits immediately.
        Returns the ids of the deleted rows, so the caller can delete their output folders on disk too (this method
        only touches the database).
        """
        with self.lock:
            removed = [r[0] for r in self.db.execute(
                "SELECT id FROM files WHERE root_id = ? AND id != ?", (root_id, root_id))]
            self.db.execute("DELETE FROM files WHERE root_id = ? AND id != ?", (root_id, root_id))
            self.db.execute("DELETE FROM refs WHERE root_id = ?", (root_id,))
            self.db.commit()
        return removed

    def requeue_orphan_duplicates(self) -> int:
        """Top-level duplicates whose original no longer exists go back to `pending` (read on the next run).

        A file marked `duplicate` points at the file it copies (duplicate_of). If that file was inside an archive that
        changed and was redone without it, the pointer leads nowhere and the duplicate's content would never be read.
        Duplicates found inside other files are left as they are: they can only be redone with their whole top-level
        file. Returns how many were re-queued. Commits.
        """
        with self.lock:
            n = self.db.execute(
                "UPDATE files SET status = 'pending', duplicate_of = NULL WHERE depth = 0 AND status = 'duplicate' "
                "AND duplicate_of IS NOT NULL AND duplicate_of NOT IN (SELECT id FROM files)").rowcount
            self.db.commit()
        return n

    def fail_unfinished(self, root_id: str, reason: str) -> None:
        """Mark everything found inside a top-level file that is still `running` as `failed` (after a crash in the
        analyzer itself, so nothing is left `running` forever). Not committed here."""
        with self.lock:
            self.db.execute("UPDATE files SET status = 'failed', error = ?, finished = ? WHERE root_id = ? AND "
                            "id != ? AND status = 'running'", (reason, now(), root_id, root_id))

    def _delete_tree(self, root_id: str) -> None:
        """Delete a top-level file's row, everything found inside it, and their refs. Caller holds the lock and
        commits."""
        self.db.execute("DELETE FROM files WHERE root_id = ?", (root_id,))
        self.db.execute("DELETE FROM refs WHERE root_id = ?", (root_id,))

    def add_refs(self, file_id: str, root_id: str, refs: list[tuple[str, str, str, str]]) -> None:
        """refs: (kind, as written, normalized, where).

        Inserts one `refs` row per tuple for the file `file_id` (whose top-level file is `root_id`). `normalized` is
        the reference turned into a Windows path (references.to_windows). The resolution columns stay empty until
        references.py runs. Does not commit.
        """
        if not refs:
            return
        with self.lock:
            self.db.executemany(
                "INSERT INTO refs(file_id, root_id, kind, raw, normalized, location) VALUES (?, ?, ?, ?, ?, ?)",
                [(file_id, root_id, k, raw, norm, where) for k, raw, norm, where in refs])

    # --- processing -----------------------------------------------------------------------------------------------

    def insert_child(self, row: dict) -> None:
        """Record a file found inside another one, with status `running` and started = now.

        `row` has keys id, root_id, parent_id, depth, path, name, ext, kind, size, mtime, ctime (built in
        pipeline.Runner._process_child). "OR REPLACE": a row with the same id is overwritten, which also happens
        when one parent holds two children with the same inner name (they get the same id). Does not commit.
        """
        with self.lock:
            self.db.execute(
                "INSERT OR REPLACE INTO files(id, root_id, parent_id, depth, path, name, ext, kind, size, mtime, "
                "ctime, status, started) VALUES (:id, :root_id, :parent_id, :depth, :path, :name, :ext, :kind, "
                ":size, :mtime, :ctime, 'running', :started)",
                {**row, "started": now()},
            )

    def update(self, file_id: str, **fields) -> None:
        """Set columns of one `files` row, e.g. update(id, status="done", chars=1234). Does nothing without fields.

        The keyword names become column names in the SQL text (only the values are passed as parameters), so they
        must be real column names chosen in code, never text that comes from a file. Does not commit.
        """
        if not fields:
            return
        cols = ", ".join(f"{k} = :{k}" for k in fields)
        with self.lock:
            self.db.execute(f"UPDATE files SET {cols} WHERE id = :id", {**fields, "id": file_id})

    def find_extracted_copy(self, sha256: str, not_id: str) -> str | None:
        """An already-extracted file with the same content, so a duplicate doesn't get extracted twice.

        Returns the id of any other file (at any depth) with this sha256 and status `done` or `partial`, or None.
        Only finished extractions count: two identical files processed at the same moment by different worker
        threads are both extracted, and a copy of a file that `failed` is tried again.
        """
        with self.lock:
            row = self.db.execute(
                "SELECT id FROM files WHERE sha256 = ? AND id != ? AND status IN ('done', 'partial') LIMIT 1",
                (sha256, not_id),
            ).fetchone()
        return row[0] if row else None

    # --- reporting ------------------------------------------------------------------------------------------------

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        """Run any SQL with `?` parameters and return all result rows (readable by column name). Used by the
        pipeline and by every later stage for reading; also usable for writes (the caller then commits)."""
        with self.lock:
            return self.db.execute(sql, params).fetchall()

    def close(self) -> None:
        """Commit anything outstanding and close the database. The Store can't be used afterwards."""
        with self.lock:
            self.db.commit()
            self.db.close()
