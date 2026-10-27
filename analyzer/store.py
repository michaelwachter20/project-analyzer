"""The analyzer's handle on a project database: one SQLite file per job, shared with the suite's other tools.

The database is <shared>\\projects\\<slug>.db (projectdb.db_path), or any path given with --db. Its tables are
schema/project-db.sql (see docs/suite-knowledge.md); this module is how the pipeline and every later stage read and
write them from several worker threads:

    files       one row per file: every file in the job folder (depth 0) and every file found inside one (depth 1+:
                archive members, email attachments, mailbox messages). Columns are described in schema/project-db.sql;
                the ones this module and the pipeline use most: id (16 hex characters, pipeline.file_id), root_id
                (the depth-0 file it came from), parent_id, depth, path ("outer.zip::inner/file.pdf" inside a file),
                kind, size, mtime, sha256, status, duplicate_of, reader, chars, summary, doc_date, author, error.
    text_*      the text of each file, compressed (put_text / get_text, via projectdb)
    props       details of each file (set_props), e.g. title-block fields, photo date, document properties
    refs        references from one file to another (add_refs; resolved by references.py)
    meta        settings: source_root, copy_status, original_roots, last_run_started ...
    log         what happened during runs (the pipeline's log handler writes here too)

Nothing is written outside the database: no copies, no text files.

Status values (files.status)
----------------------------
    pending    found by the walk, not processed yet
    running    being processed; still set after a crash or hard stop, and then redone on the next run
    done       read completely
    partial    read, with warnings (in `error`)
    failed     could not be read (tool error, crash, nested too deep...); reason in `error`
    password   password protected / encrypted
    no_reader  no installed tool reads this type (or the handler raised Skip, e.g. binary data in a .txt)
    duplicate  same content (sha256) as a file already read; see duplicate_of (its text is stored once, there)
    ignored    OS litter / lock files, never opened
The last seven are FINISHED: a top-level file with one of them is not redone on the next run unless its size or
modification time changed (upsert_discovered).

Concurrency
-----------
The pipeline's worker threads share ONE connection (check_same_thread=False), and every method takes `self.lock`
(re-entrant) so only one thread talks to SQLite at a time. Writes are committed in batches (after each top-level
file, every 200 children, every 5000 discovered files). WAL mode and a 30 s busy timeout (projectdb.connect) let other
programs (kb.py, Civil 3D MCP, TBC MCP) read, and add notes, while a run writes.

Known limits
------------
- Files deleted from the job folder after an earlier run keep their rows (the walk only adds and updates).
- A file that finished as `failed` is not retried unless it changes on the source.
- Deleting a file's rows (reset_children / _delete_tree) doesn't fix `duplicate_of` values elsewhere that pointed at
  them (requeue_orphan_duplicates handles the top-level ones after a run).
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from pathlib import Path

from . import projectdb

# Statuses that mean "this file has been dealt with": an unchanged top-level file in one of these is skipped on the
# next run. `pending` and `running` are deliberately absent, so interrupted work is picked up again.
FINISHED = ("done", "partial", "failed", "password", "no_reader", "duplicate", "ignored")
# A file id: what pipeline.file_id makes. Checked before an id is used for anything but a parameter (readonly.py).
FILE_ID = re.compile(r"[0-9a-f]{16}")


def now() -> str:
    """The current UTC time in the suite's form, '2026-10-25T21:42:47.123Z' (sorts in time order)."""
    return projectdb.js_now()


class Store:
    """A project database, open for the analyzer: read and write rows thread-safely.

    Example:
        store = Store(projectdb.db_path("Elm Street Drainage"), "Elm Street Drainage")
        rows = store.query("SELECT path, status FROM files WHERE status = ?", ("failed",))
        store.close()
    """

    def __init__(self, db_path: Path, name: str | None = None):
        """Open (or create) the database at `db_path` with the suite's settings (projectdb.connect); `name` becomes
        meta.project_name when the database has none yet. Raises projectdb.SchemaTooNew for a newer database."""
        # Re-entrant, so a method holding the lock can call another method that takes it too.
        self.lock = threading.RLock()
        self.path = db_path
        # check_same_thread=False: the worker threads share this one connection (serialised by self.lock).
        self.db = projectdb.connect(db_path, name, check_same_thread=False)
        # synchronous=NORMAL: much faster commits; in WAL mode a crash of the program loses nothing committed, a
        # power cut may lose the last commits (a resumed run simply redoes those files).
        self.db.execute("PRAGMA synchronous=NORMAL")
        # Text waiting to be packed into shared blocks: (file id, label, text), in order (see put_text / _flush_text).
        self._pending: list[tuple[str, str | None, str]] = []
        self._pending_bytes = 0

    # --- meta ---------------------------------------------------------------------------------------------------

    def set_meta(self, key: str, value: str) -> None:
        """Store `value` under `key` in `meta` (replacing any earlier value) and commit at once (which also commits any
        other uncommitted changes on the shared connection)."""
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))
            self._flush_text()
            self.db.commit()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        """The value stored under `key` in `meta`, or `default` when there is none."""
        with self.lock:
            row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    # --- discovery ------------------------------------------------------------------------------------------------

    def upsert_discovered(self, row: dict) -> bool:
        """Record a top-level file found by the walk. Returns True when it needs (re)processing.

        `row` has keys id, path, name, ext, kind, size, mtime, ctime, status ("pending", or "ignored" for litter).
        - Already known, same size and modification time, and FINISHED: left alone; returns False.
        - Already known but changed, or unfinished: its old rows (itself, everything found inside it, their text,
          details and refs) are deleted and it is inserted afresh; returns True.
        - New: inserted; returns True.
        Does not commit (the caller commits in batches).
        """
        with self.lock:
            old = self.db.execute("SELECT size, mtime, status FROM files WHERE id = ?", (row["id"],)).fetchone()
            if old and old["size"] == row["size"] and old["mtime"] == row["mtime"] and old["status"] in FINISHED:
                return False
            if old:
                self._delete_tree(row["id"])
            self.db.execute(
                "INSERT INTO files(id, root_id, parent_id, depth, path, name, ext, kind, size, mtime, ctime, status) "
                "VALUES (:id, :id, NULL, 0, :path, :name, :ext, :kind, :size, :mtime, :ctime, :status)",
                row,
            )
            return True

    def commit(self) -> None:
        """Pack any text still waiting, then commit everything written so far on the shared connection (by any
        thread). A file's text and its `done` status are therefore always committed together."""
        with self.lock:
            self._flush_text()
            self.db.commit()

    def pending_top_level(self, user_knowledge: bool = False) -> list[sqlite3.Row]:
        """The files in the job folder (or, with user_knowledge, the job's User Knowledge folder) still to be
        processed: `pending`, or `running` (left over from a run that was killed). Sorted by path so a run goes
        through the folders in a predictable order."""
        area = projectdb.user_files_only() if user_knowledge else projectdb.job_files_only()
        with self.lock:
            return self.db.execute(
                f"SELECT * FROM files WHERE depth = 0 AND status IN ('pending', 'running') AND {area} ORDER BY path"
            ).fetchall()

    def forget_missing(self, seen: set[str], user_knowledge: bool) -> list[str]:
        """Delete the top-level files of one area (job folder, or user knowledge) whose id isn't in `seen`, with
        everything found inside them, their text, details and refs. Used for user knowledge, where a document the
        user removed from the folder must stop being followed. Commits. Returns the removed paths."""
        area = projectdb.user_files_only() if user_knowledge else projectdb.job_files_only()
        with self.lock:
            gone = [(r[0], r[1]) for r in self.db.execute(f"SELECT id, path FROM files WHERE depth = 0 AND {area}")
                    if r[0] not in seen]
            for fid, _ in gone:
                self._delete_tree(fid)
            self.db.commit()
        return [p for _, p in gone]

    def reset_children(self, root_id: str) -> list[str]:
        """Forget everything read from inside a top-level file, and the file's own text, details and refs (used when
        it is redone). Commits. Returns the ids of the deleted child rows."""
        with self.lock:
            removed = [r[0] for r in self.db.execute(
                "SELECT id FROM files WHERE root_id = ? AND id != ?", (root_id, root_id))]
            for fid in removed + [root_id]:
                self._forget_contents(fid)
            self.db.execute("DELETE FROM files WHERE root_id = ? AND id != ?", (root_id, root_id))
            self.db.execute("DELETE FROM refs WHERE root_id = ?", (root_id,))
            self.db.commit()
        return removed

    def requeue_orphan_duplicates(self) -> int:
        """Top-level duplicates whose original no longer exists go back to `pending` (read on the next run).
        Returns how many. Commits."""
        with self.lock:
            n = self.db.execute(
                "UPDATE files SET status = 'pending', duplicate_of = NULL WHERE depth = 0 AND status = 'duplicate' "
                "AND duplicate_of IS NOT NULL AND duplicate_of NOT IN (SELECT id FROM files)").rowcount
            self.db.commit()
        return n

    def fail_unfinished(self, root_id: str, reason: str) -> None:
        """Mark everything found inside a top-level file that is still `running` as `failed` (after a crash in the
        analyzer itself). Not committed here."""
        with self.lock:
            self.db.execute("UPDATE files SET status = 'failed', error = ?, finished = ? WHERE root_id = ? AND "
                            "id != ? AND status = 'running'", (reason, now(), root_id, root_id))

    def _delete_tree(self, root_id: str) -> None:
        """Delete a top-level file's row, everything found inside it, their text, details and refs. Caller holds
        the lock and commits."""
        for (fid,) in self.db.execute("SELECT id FROM files WHERE root_id = ?", (root_id,)).fetchall():
            self._forget_contents(fid)
        self.db.execute("DELETE FROM files WHERE root_id = ?", (root_id,))
        self.db.execute("DELETE FROM refs WHERE root_id = ?", (root_id,))

    def _forget_contents(self, file_id: str) -> None:
        """Delete one file's stored text (also any still waiting to be packed) and details (not its row). Caller holds
        the lock."""
        if any(fid == file_id for fid, _, _ in self._pending):
            self._pending = [e for e in self._pending if e[0] != file_id]
            self._pending_bytes = sum(len(text.encode("utf-8")) for _, _, text in self._pending)
        projectdb.delete_text(self.db, file_id)
        self.db.execute("DELETE FROM props WHERE file_id = ?", (file_id,))

    def add_refs(self, file_id: str, root_id: str, refs: list[tuple[str, str, str, str]]) -> None:
        """refs: (kind, as written, normalized, where). One `refs` row each; resolved later by references.py.
        Does not commit."""
        if not refs:
            return
        with self.lock:
            self.db.executemany(
                "INSERT INTO refs(file_id, root_id, kind, raw, normalized, location) VALUES (?, ?, ?, ?, ?, ?)",
                [(file_id, root_id, k, raw, norm, where) for k, raw, norm, where in refs])

    # --- processing -----------------------------------------------------------------------------------------------

    def insert_child(self, row: dict) -> None:
        """Record a file found inside another one, with status `running` and started = now. A row with the same id
        is replaced (its old text and details go too). Does not commit."""
        with self.lock:
            self._forget_contents(row["id"])
            self.db.execute(
                "INSERT OR REPLACE INTO files(id, root_id, parent_id, depth, path, name, ext, kind, size, mtime, "
                "ctime, status, started) VALUES (:id, :root_id, :parent_id, :depth, :path, :name, :ext, :kind, "
                ":size, :mtime, :ctime, 'running', :started)",
                {**row, "started": now()},
            )

    def update(self, file_id: str, **fields) -> None:
        """Set columns of one `files` row, e.g. update(id, status="done", chars=1234). The keyword names are column
        names chosen in code (never text from a file). Does not commit."""
        if not fields:
            return
        cols = ", ".join(f"{k} = :{k}" for k in fields)
        with self.lock:
            self.db.execute(f"UPDATE files SET {cols} WHERE id = :id", {**fields, "id": file_id})

    def find_extracted_copy(self, sha256: str, not_id: str, user_knowledge: bool = False) -> str | None:
        """Another file (any depth) with the same content that was already read (`done` / `partial`), or None.
        Only finished files count, so a copy of a file that `failed` is tried again. Only files of the same area
        count (job folder or user knowledge), so removing a user-knowledge document never takes a job file's text
        with it."""
        area = projectdb.user_files_only() if user_knowledge else projectdb.job_files_only()
        with self.lock:
            row = self.db.execute(
                f"SELECT id FROM files WHERE sha256 = ? AND id != ? AND status IN ('done', 'partial') AND {area} LIMIT 1",
                (sha256, not_id),
            ).fetchone()
        return row[0] if row else None

    # --- text and details -----------------------------------------------------------------------------------------

    def put_text(self, file_id: str, parts: list[tuple[str | None, str]]) -> int:
        """Store a file's text (replacing earlier text), compressed and indexed for search. Returns the characters.

        The parts wait in memory and are packed together with other files' text into shared blocks of about
        projectdb.BLOCK_BYTES (projectdb.pack_text), which is what makes many small files compress well. They are
        written when enough has gathered and at every commit, so nothing waits longer than one commit. Does not
        commit by itself.
        """
        parts = [(label, text) for label, text in parts if text and text.strip()]
        with self.lock:
            self._forget_contents(file_id)
            for label, text in parts:
                self._pending.append((file_id, label, text))
                self._pending_bytes += len(text.encode("utf-8"))
            if self._pending_bytes >= projectdb.BLOCK_BYTES:
                self._flush_text()
        return sum(len(text) for _, text in parts)

    def _flush_text(self) -> None:
        """Write the text waiting in memory (packed into shared blocks). Caller holds the lock; not committed."""
        if self._pending:
            projectdb.pack_text(self.db, self._pending)
            self._pending, self._pending_bytes = [], 0

    def get_text(self, file_id: str) -> list[tuple[str | None, str]]:
        """A file's text as [(label, text)] in order; for a duplicate, the text of the file it duplicates."""
        with self.lock:
            self._flush_text()
            dup = self.db.execute("SELECT duplicate_of FROM files WHERE id = ?", (file_id,)).fetchone()
            target = dup[0] if dup and dup[0] else file_id
            return projectdb.get_text(self.db, target)

    def full_text(self, file_id: str) -> str:
        """A file's whole text: parts joined, each labelled part under a '## <label>' line."""
        return "\n\n".join(f"## {label}\n\n{text}" if label else text for label, text in self.get_text(file_id))

    def set_props(self, file_id: str, props: dict) -> None:
        """Replace a file's details with `props` (nested dicts become dotted keys; lists and other values are stored
        as JSON unless they're plain text or numbers). Does not commit."""
        rows = []

        def walk(prefix: str, value) -> None:
            if isinstance(value, dict):
                for k, v in value.items():
                    walk(f"{prefix}.{k}" if prefix else str(k), v)
            elif value is None or value == "" or value == [] or value == {}:
                return
            elif isinstance(value, (str, int, float)):
                rows.append((file_id, prefix.lower(), str(value)))
            else:
                rows.append((file_id, prefix.lower(), json.dumps(value, default=str, ensure_ascii=False)))

        walk("", props)
        with self.lock:
            self.db.execute("DELETE FROM props WHERE file_id = ?", (file_id,))
            self.db.executemany("INSERT INTO props(file_id, key, value) VALUES (?, ?, ?)", rows)

    def props(self, file_id: str) -> dict[str, str]:
        """A file's details as {dotted key: value text}."""
        with self.lock:
            return {r["key"]: r["value"] for r in
                    self.db.execute("SELECT key, value FROM props WHERE file_id = ? ORDER BY key", (file_id,))}

    def log(self, level: str, message: str, file_id: str | None = None) -> None:
        """Add a line to the `log` table (not committed; the next batch commit saves it)."""
        with self.lock:
            self.db.execute("INSERT INTO log(time, level, message, file_id) VALUES (?, ?, ?, ?)",
                            (now(), level, message[:4000], file_id))

    # --- reading --------------------------------------------------------------------------------------------------

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        """Run any SQL with `?` parameters and return all result rows (readable by column name). Also usable for
        writes (the caller then commits)."""
        with self.lock:
            return self.db.execute(sql, params).fetchall()

    def close(self) -> None:
        """Commit anything outstanding and close the database. The Store can't be used afterwards."""
        with self.lock:
            self._flush_text()
            self.db.commit()
            self.db.close()
