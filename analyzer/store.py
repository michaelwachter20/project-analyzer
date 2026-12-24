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
    no_reader  no installed tool reads this type (or the handler raised Skip, e.g. binary data in a .txt), or the
               file is empty (0 bytes: nothing to read, so no reader is started)
    duplicate  same content (sha256) as a file already read; see duplicate_of (its text is stored once, there). When
               that file changes, a copy that can't be read again keeps the old text as its own (_release_copies)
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
- Files deleted from the job folder after an earlier run keep their rows and knowledge; an update marks them with
  the detail `gone` and records the removal (updates.mark_gone).
- A file that finished as `failed` is not retried unless it changes on the source, or `run --retry-failed` asks.
- Deleting a file's rows (reset_children / _delete_tree) doesn't fix `duplicate_of` values elsewhere that pointed at
  them (requeue_orphan_duplicates handles the top-level ones after a run), except when it changed or was removed from
  User Knowledge (_release_copies).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from . import projectdb

# Statuses that mean "this file has been dealt with": an unchanged top-level file in one of these is skipped on the
# next run. `pending` and `running` are deliberately absent, so interrupted work is picked up again.
FINISHED = ("done", "partial", "failed", "password", "no_reader", "duplicate", "ignored")
# Kinds whose reading picks up where an interrupted run stopped: the files found inside them that finished are kept
# and skipped, so a 9 GB mailbox isn't read again from its first message (pipeline.Runner._process_top).
RESUMABLE_KINDS = ("mailbox", "archive")
# The statuses `analyze.py run --retry-failed` reads again.
RETRY = ("failed", "partial")


def reader_upgraded(stored: str, found: str) -> bool:
    """True when a file read before as kind `stored` is now found as kind `found` because the analyzer learned to
    read that type (a point cloud once stored as `noreader`, a RINEX file once read as text). Then it is read again
    with the new reader, though it hasn't changed. Not when `found` is `unknown` (the stored kind came from looking at
    the content, e.g. text) or `ignored` (an AutoCAD leftover now skipped: what was read from it stays)."""
    return stored != found and found not in ("unknown", "ignored")


# While a run reads (Store.keep_committing), whatever it has written is committed at least this often. The worker
# threads share one connection, and a file's first write (its status `running`) opens a transaction that was only
# committed when some file finished: during one big drawing that held the database's write lock for minutes, and a
# note from Civil 3D MCP or TBC MCP (which wait 30 s) failed with "database is locked".
COMMIT_EVERY = 2.0
# After each of those commits (and each committed batch of insert_many) the analyzer starts no new write for this
# long, so another program's waiting write gets in. Without it the next write began at once, and a note waiting on
# SQLite's busy handler (which looks again every 100 ms) almost never found the database free: under continuous
# writing no note got in at all (suitetest.py). The worker threads go on reading files meanwhile.
GIVE_WAY = 0.25

# The SHA-256 of a file with nothing in it.
EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
# A row of a file still in the job folder: not removed from it (detail `gone`), nor the old place of a file that moved
# (`moved_to`, updates.adopt). For a WHERE clause on `files`.
_NOT_GONE = "id NOT IN (SELECT file_id FROM props WHERE key IN ('gone', 'moved_to'))"


def clean_text(text):
    """Text that can be stored as UTF-8: a lone surrogate (half an emoji, from a DXF's \\U+ escape or a damaged
    file's properties) becomes '?'. Anything that isn't text is given back as it is.

    >>> clean_text("half an emoji \\ud83d here"), clean_text(12)
    ('half an emoji ? here', 12)
    """
    return text.encode("utf-8", "replace").decode("utf-8") if isinstance(text, str) else text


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
        meta.project_name when the database has none yet. A database a newer tool wrote is opened read-only
        (`read_only` is then True): reading works, and a write raises sqlite3.OperationalError ("readonly")."""
        # Re-entrant, so a method holding the lock can call another method that takes it too.
        self.lock = threading.RLock()
        self.path = db_path
        # check_same_thread=False: the worker threads share this one connection (serialised by self.lock).
        self.db = projectdb.connect(db_path, name, check_same_thread=False, read_newer=True)
        self.read_only = projectdb.newer_schema(self.db) is not None
        # synchronous=NORMAL: much faster commits; in WAL mode a crash of the program loses nothing committed, a
        # power cut may lose the last commits (a resumed run simply redoes those files).
        self.db.execute("PRAGMA synchronous=NORMAL")
        # Text waiting to be packed into shared blocks: (file id, label, text), in order (see put_text / _flush_text).
        self._pending: list[tuple[str, str | None, str]] = []
        self._pending_bytes = 0
        # Set by the pipeline on an update (a job read before): a changed file's old version is kept until its new one
        # has been compared with it (updates.save_version / after_read).
        self.keep_versions = False
        self._committer: threading.Thread | None = None
        self._stop_committing = threading.Event()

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

    def upsert_discovered(self, row: dict, retry: bool = False, reread: dict[str, str] | None = None) -> bool:
        """Record a top-level file found by the walk. Returns True when it needs (re)processing.

        `row` has keys id, path, name, ext, kind, size, mtime, ctime, status ("pending", or "ignored" for litter).
        - Already known, same size and modification time, and FINISHED: left alone; returns False. With `retry`,
          one that is itself failed/partial, or has anything failed/partial inside it, is processed again. So is one
          whose kind is now another (reader_upgraded: a newer version reads that type of file), and one whose kind
          is in `reread` ({kind: when that was asked}, `analyze.py run --reread sheet`: that reader got better) and
          that was last read before then (so an interrupted re-read goes on with the rest, not from the start).
        - Already known, unchanged, a RESUMABLE_KINDS file (mailbox, archive) and unfinished or retried: set back to
          `pending` with everything found inside it kept, so the next pass picks up where it stopped; returns True.
        - Already known but changed, or unfinished: its old rows (itself, everything found inside it, their text,
          details and refs) are deleted and it is inserted afresh; returns True. With keep_versions, a finished file's
          old version is first kept for comparison (updates.save_version). A changed mailbox whose messages have
          ids from their Message-ID (props mailbox.ids) keeps them: only its new mail is read. The copies of a
          changed file's old content are read themselves, or keep that content as their own (_release_copies).
        - New: inserted; returns True.
        Does not commit (the caller commits in batches).
        """
        with self.lock:
            old = self.db.execute("SELECT size, mtime, status, kind, finished FROM files WHERE id = ?",
                                  (row["id"],)).fetchone()
            since = self._reread_since(row, reread or {})
            again = bool(since and old and (old["finished"] or "") < since)
            same = bool(old) and old["size"] == row["size"] and old["mtime"] == row["mtime"]
            if (same and old["status"] in FINISHED and not (retry and self._needs_retry(row["id"]))
                    and not reader_upgraded(old["kind"], row["kind"]) and not again):
                return False
            if same and not again and old["kind"] in RESUMABLE_KINDS and row["kind"] == old["kind"]:
                self.db.execute("UPDATE files SET status = 'pending' WHERE id = ?", (row["id"],))
                return True
            if old and not same and self.keep_versions and old["status"] in FINISHED and old["status"] != "ignored":
                # Only a file that changed on the drive: reading a failed file again (--retry-failed) isn't a change.
                from .updates import save_version

                save_version(self.db, row["id"])
            keyed = (bool(old) and not again and old["kind"] == "mailbox" == row["kind"]
                     and self.keyed_mailbox(row["id"]))
            if old and not same:
                # Copies of its old content point at text that's about to be replaced (_release_copies). A keyed
                # mailbox keeps the messages it already read, and with them what was found inside them: only copies
                # of the mailbox itself lose their original.
                self._release_copies(row["id"], whole_tree=not keyed)
            if keyed:
                self.db.execute("UPDATE files SET status = 'pending', size = :size, mtime = :mtime, ctime = :ctime "
                                "WHERE id = :id", row)
                return True
            if old:
                self._delete_tree(row["id"])
            self.db.execute(
                "INSERT INTO files(id, root_id, parent_id, depth, path, name, ext, kind, size, mtime, ctime, status) "
                "VALUES (:id, :id, NULL, 0, :path, :name, :ext, :kind, :size, :mtime, :ctime, :status)",
                row,
            )
            return True

    def _reread_since(self, row: dict, reread: dict[str, str]) -> str | None:
        """When `row`'s file was asked to be read again (reread: {"kind" or "kind:object type": when}), or None. A
        "cad:section view" entry only takes the drawings whose profile (props "drawing") lists that Civil 3D object,
        by its name or its class (drawings.CIVIL_NAMES: 'section view' is AECC_GRAPH_SECTION_VIEW). The drawings
        holding it are found once per object type with one query (_files_having) and kept, so the walk doesn't look
        each one up. Caller holds the lock."""
        since = None
        for key, when in reread.items():
            kind, _, having = key.partition(":")
            if kind != row["kind"]:
                continue
            if having and row["id"] not in self._files_having(having):
                continue
            since = max(since or "", when)
        return since

    def _files_having(self, having: str) -> set[str]:
        """The ids of the files whose drawing profile (props "drawing") mentions this Civil 3D object type, by name or
        class; worked out on first use and kept on the store. Caller holds the lock."""
        from .drawings import CIVIL_NAMES

        cache = self.__dict__.setdefault("_having_cache", {})
        if having not in cache:
            names = [having] + [cls for cls, name in CIVIL_NAMES.items() if name.lower() == having.lower()]
            cache[having] = {r[0] for r in self.db.execute(
                "SELECT file_id FROM props WHERE key = 'drawing' AND (" + " OR ".join(["value LIKE ?"] * len(names)) + ")",
                [f"%{n}%" for n in names])}
        return cache[having]

    def commit(self) -> None:
        """Pack any text still waiting, then commit everything written so far on the shared connection (by any
        thread). A file's text and its `done` status are therefore always committed together: nothing in this class
        commits any other way (a plain db.commit() here saved another worker's `done` while its text was still
        only in memory, and a run killed just then never read that file again)."""
        with self.lock:
            self._flush_text()
            self.db.commit()

    def cut_off_files(self, user_knowledge: bool = False) -> list[str]:
        """Ids of the top-level files left `running` by a run that was killed or crashed (not a mailbox or archive
        stopped inside on purpose: those go on from where they stopped)."""
        area = projectdb.user_files_only() if user_knowledge else projectdb.on_drive_only()
        kinds = ", ".join(f"'{k}'" for k in RESUMABLE_KINDS)
        with self.lock:
            return [r[0] for r in self.db.execute(
                f"SELECT id FROM files WHERE depth = 0 AND status = 'running' AND kind NOT IN ({kinds}) AND {area}")]

    def note_cut_off(self, ids: list[str]) -> list[str]:
        """Count one more cut-off run for each of `ids` (meta 'cut_off': {file id: runs it was cut off in}); files that finished
        since are dropped from the count. Those cut off pipeline.MAX_INTERRUPTED times are marked failed. Returns their
        paths. Commits."""
        from .pipeline import MAX_INTERRUPTED

        counts = json.loads(self.get_meta("cut_off", "{}") or "{}")
        with self.lock:
            done = {r[0] for r in self.db.execute(
                f"SELECT id FROM files WHERE status IN {FINISHED}") if r[0] in counts}
            counts = {k: v for k, v in counts.items() if k not in done}
            for fid in ids:
                counts[fid] = counts.get(fid, 0) + 1
            given_up = [fid for fid, n in counts.items() if n >= MAX_INTERRUPTED]
            paths = []
            for fid in given_up:
                row = self.db.execute("SELECT path FROM files WHERE id = ?", (fid,)).fetchone()
                if row:
                    paths.append(row[0])
                    self.db.execute("UPDATE files SET status = 'failed', finished = ?, error = ? WHERE id = ?",
                                    (now(), f"the run was cut off (killed or crashed) while reading it in "
                                            f"{counts[fid]} runs; left out so the rest could be read. "
                                            "--retry-failed tries it again", fid))
                counts.pop(fid)
        self.set_meta("cut_off", json.dumps(counts))
        return paths

    def cut_off_before(self) -> set[str]:
        """Ids of the files counted in meta 'cut_off' (see note_cut_off): read last in this run."""
        return set(json.loads(self.get_meta("cut_off", "{}") or "{}"))

    def pending_top_level(self, user_knowledge: bool = False) -> list[sqlite3.Row]:
        """The files in the job folder (or, with user_knowledge, the job's User Knowledge folder) still to be
        processed: `pending`, or `running` (left over from a run that was killed). Sorted by path so a run goes
        through the folders in a predictable order. Folders read from Outlook aren't in the job folder: never here.
        Nor files no longer in the job folder (detail `gone`, or `moved_to` a new place): they can't be read, and one
        that is back has lost its `gone` before this is asked (updates.mark_gone)."""
        area = projectdb.user_files_only() if user_knowledge else projectdb.on_drive_only()
        with self.lock:
            return self.db.execute(
                f"SELECT * FROM files WHERE depth = 0 AND status IN ('pending', 'running') AND {area} AND {_NOT_GONE} "
                "ORDER BY path").fetchall()

    def forget_missing(self, seen: set[str], user_knowledge: bool) -> list[str]:
        """Delete the top-level files of one area (job folder, or user knowledge) whose id isn't in `seen`, with
        everything found inside them, their text, details and refs. Used for user knowledge, where a document the
        user removed from the folder must stop being followed. Commits. Returns the removed paths."""
        area = projectdb.user_files_only() if user_knowledge else projectdb.job_files_only()
        with self.lock:
            gone = [(r[0], r[1]) for r in self.db.execute(f"SELECT id, path FROM files WHERE depth = 0 AND {area}")
                    if r[0] not in seen]
            for fid, _ in gone:
                # Its copies elsewhere in the folder (another copy of a guideline, one inside a zip) don't lose their
                # text with it.
                self._release_copies(fid)
                self._delete_tree(fid)
            self.commit()
        return [p for _, p in gone]

    def reset_children(self, root_id: str) -> list[str]:
        """Forget everything read from inside a top-level file, and the file's own text, details and refs (used when
        it is redone). Commits. Returns the ids of the deleted child rows."""
        with self.lock:
            removed = [r[0] for r in self.db.execute(
                "SELECT id FROM files WHERE root_id = ? AND id != ?", (root_id, root_id))]
            self._set_aside_copies(removed, root_id)
            for fid in removed + [root_id]:
                self._forget_contents(fid)
            self.db.execute("DELETE FROM files WHERE root_id = ? AND id != ?", (root_id, root_id))
            self.db.execute("DELETE FROM refs WHERE root_id = ?", (root_id,))
            self.commit()
        return removed

    def requeue_orphan_duplicates(self) -> int:
        """Top-level duplicates whose original no longer exists go back to `pending` (read on the next run).
        Returns how many. Commits."""
        with self.lock:
            n = self.db.execute(
                "UPDATE files SET status = 'pending', duplicate_of = NULL WHERE depth = 0 AND status = 'duplicate' "
                f"AND duplicate_of IS NOT NULL AND duplicate_of NOT IN (SELECT id FROM files) AND {_NOT_GONE}").rowcount
            self.commit()
        return n

    def drop_layout_pictures(self) -> int:
        """Forget the signature pictures (mail.layout_picture: logos, social icons) that earlier versions read from
        emails, and the small pictures of emails with the same content (meta signature_pictures): their rows, text
        and details. One that a file other than such a picture is a duplicate of stays. Sets meta files_forgotten,
        so the connections that still name them are rebuilt (intel.up_to_date). Commits. Returns how many."""
        from .mail import LAYOUT_PICTURE_BYTES, layout_picture

        with self.lock:
            # Small pictures of emails: those named like a signature picture, and those with the same content as one
            # (the same logo arrives as "Outlook-….png" in one email and "image006.png" in the next).
            rows = self.db.execute(
                "SELECT c.id, c.name, c.size, c.sha256 FROM files c JOIN files p ON p.id = c.parent_id WHERE "
                "p.kind = 'email' AND c.kind = 'image' AND c.size <= ?", (LAYOUT_PICTURE_BYTES,)).fetchall()
            row = self.db.execute("SELECT value FROM meta WHERE key = 'signature_pictures'").fetchone()
            known = set(json.loads(row[0] if row and row[0] else "[]"))
            shas = known | {r["sha256"] for r in rows if r["sha256"] and layout_picture(r["name"], r["size"] or 0)}
            if shas != known:
                self.db.execute("INSERT INTO meta(key, value) VALUES ('signature_pictures', ?) ON CONFLICT(key) DO "
                                "UPDATE SET value = excluded.value", (json.dumps(sorted(shas)),))
            drop = {r["id"] for r in rows if layout_picture(r["name"], r["size"] or 0) or r["sha256"] in shas}
            if not drop:
                self.commit()
                return 0
            copies = self.db.execute("SELECT id, duplicate_of FROM files WHERE duplicate_of IS NOT NULL").fetchall()
            drop -= {r["duplicate_of"] for r in copies if r["duplicate_of"] in drop and r["id"] not in drop}
            for fid in drop:
                self._forget_contents(fid)
                self.db.execute("DELETE FROM refs WHERE file_id = ?", (fid,))
            self.db.executemany("DELETE FROM files WHERE id = ?", [(fid,) for fid in drop])
            # The connections still name them: the next run rebuilds them (intel.up_to_date).
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('files_forgotten', ?)", (projectdb.js_now(),))
            self.commit()
        return len(drop)

    def redate_documents(self) -> int:
        """Give Office documents read by earlier versions the date extract.office_date gives (a document made from
        someone else's or a template is dated by its last save, not the template's creation), from their stored
        properties: nothing is read again. Sets meta dates_changed when any changed, so the connections are rebuilt
        (intel.up_to_date). Commits. Returns how many."""
        from .extract import office_date

        with self.lock:
            props: dict[str, dict] = {}
            for r in self.db.execute(
                    "SELECT file_id, key, value FROM props WHERE key IN ('doc.created', 'doc.modified', 'doc.creator', "
                    "'doc.last_modified_by', 'properties.created', 'properties.modified', 'properties.creator', "
                    "'properties.lastmodifiedby', 'info.properties.created', 'info.properties.modified', "
                    "'info.properties.creator', 'info.properties.lastmodifiedby')"):
                props.setdefault(r["file_id"], {})[r["key"].rsplit(".", 1)[-1]] = r["value"]
            dates = {r["id"]: r["doc_date"] for r in self.db.execute(
                "SELECT id, doc_date FROM files WHERE id IN (SELECT DISTINCT file_id FROM props WHERE key IN "
                "('doc.created', 'properties.created', 'info.properties.created'))")}
            changes = []
            for fid, p in props.items():
                if fid not in dates:
                    continue
                want = office_date(p.get("created"), p.get("modified"), p.get("creator"),
                                   p.get("last_modified_by") or p.get("lastmodifiedby"))
                if want and want != dates[fid]:
                    changes.append((want, fid))
            if changes:
                self.db.executemany("UPDATE files SET doc_date = ? WHERE id = ?", changes)
                self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('dates_changed', ?)",
                                (projectdb.js_now(),))
            self.commit()
        return len(changes)

    def keyed_mailbox(self, file_id: str) -> bool:
        """True when a mailbox's messages were read with ids from their Message-ID (props mailbox.ids), so the same
        messages keep their ids when it is exported again (mail.message_key)."""
        with self.lock:
            return self.db.execute("SELECT 1 FROM props WHERE file_id = ? AND key = 'mailbox.ids' AND value = "
                                   "'message key'", (file_id,)).fetchone() is not None

    def top_level_ids(self) -> set[str]:
        """The ids of every file of the job folder known so far (depth 0)."""
        with self.lock:
            return {r[0] for r in self.db.execute(f"SELECT id FROM files WHERE depth = 0 AND "
                                                  f"{projectdb.on_drive_only()}")}

    def _needs_retry(self, root_id: str) -> bool:
        """True when a top-level file, or anything found inside it, ended failed or partial. Caller holds the lock."""
        return self.db.execute(f"SELECT 1 FROM files WHERE root_id = ? AND status IN {RETRY} LIMIT 1",
                               (root_id,)).fetchone() is not None

    def has_children(self, root_id: str) -> bool:
        """True when files found inside this top-level file are recorded (from an earlier, maybe interrupted, run)."""
        with self.lock:
            return self.db.execute("SELECT 1 FROM files WHERE root_id = ? AND id != ? LIMIT 1",
                                   (root_id, root_id)).fetchone() is not None

    def resume_children(self, root_id: str, retry: bool = False) -> int:
        """Prepare a top-level file to be read again from where an earlier run stopped: the files found inside it
        that finished are kept (pipeline skips them); the others (unfinished, and with `retry` failed or partial),
        together with every file they are inside, are forgotten (rows, text, details, refs) so they are read again.
        The top-level file's own text, details and refs are forgotten too (its handler runs again). Commits. Returns
        how many files inside it were kept."""
        keep = tuple(s for s in FINISHED if not (retry and s in RETRY))
        with self.lock:
            rows = self.db.execute("SELECT id, parent_id, status FROM files WHERE root_id = ? AND id != ?",
                                   (root_id, root_id)).fetchall()
            parent = {r["id"]: r["parent_id"] for r in rows}
            redo = set()
            for r in rows:
                if r["status"] not in keep:
                    node = r["id"]
                    while node in parent and node not in redo:   # the file and every file it is inside
                        redo.add(node)
                        node = parent[node]
            self._set_aside_copies(sorted(redo), root_id)
            for fid in redo | {root_id}:
                self._forget_contents(fid)
                self.db.execute("DELETE FROM refs WHERE file_id = ?", (fid,))
            self.db.executemany("DELETE FROM files WHERE id = ?", [(fid,) for fid in redo])
            self.commit()
        return len(rows) - len(redo)

    def finished_child(self, file_id: str) -> bool:
        """True when a file found inside another one is already recorded as finished (kept by resume_children)."""
        with self.lock:
            row = self.db.execute("SELECT status FROM files WHERE id = ?", (file_id,)).fetchone()
        return row is not None and row["status"] in FINISHED

    def fail_unfinished(self, root_id: str, reason: str) -> None:
        """Mark everything found inside a top-level file that is still `running` as `failed` (after a crash in the
        analyzer itself). Not committed here."""
        with self.lock:
            self.db.execute("UPDATE files SET status = 'failed', error = ?, finished = ? WHERE root_id = ? AND "
                            "id != ? AND status = 'running'", (reason, now(), root_id, root_id))

    def _delete_tree(self, root_id: str) -> None:
        """Delete a top-level file's row, everything found inside it, their text, details and refs. Copies of them
        elsewhere set their text aside first (_set_aside_copies). Caller holds the lock and commits."""
        ids = [fid for (fid,) in self.db.execute("SELECT id FROM files WHERE root_id = ?", (root_id,)).fetchall()]
        self._set_aside_copies(ids, root_id)
        for fid in ids:
            self._forget_contents(fid)
        self.db.execute("DELETE FROM files WHERE root_id = ?", (root_id,))
        self.db.execute("DELETE FROM refs WHERE root_id = ?", (root_id,))

    def _set_aside_copies(self, ids: list[str], root_id: str) -> None:
        """Before files found inside a top-level file are deleted to be read again from the same content (asked
        for, a better reader, --retry-failed), their copies elsewhere set aside what the originals hold now. Most come
        back with the same ids and the copies point at them as before; one that doesn't (a reader that no longer finds
        it) would leave its copies pointing at nothing, with no text, and a copy inside another file can't be read
        again by itself. Each copy takes the original's text (shared blocks: nothing is stored twice), details,
        references and columns, stays a `duplicate` of it, and notes in `kept.*` details what was its own until then.
        settle_kept_copies decides once the container has been read again. Caller holds the lock."""
        if not ids:
            return
        self._flush_text()
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            marks = ", ".join("?" * len(chunk))
            # '+' keeps SQLite off the status's index (every duplicate of the job, for each file) and on duplicate_of's.
            copies = self.db.execute(
                f"SELECT c.id, c.root_id, c.duplicate_of, o.status FROM files c JOIN files o ON o.id = c.duplicate_of "
                f"WHERE +c.status = 'duplicate' AND c.root_id != ? AND c.duplicate_of IN ({marks}) AND c.id NOT IN "
                "(SELECT file_id FROM props WHERE key = 'kept.from')", (root_id, *chunk)).fetchall()
            for copy in copies:
                own = {r[0] for r in self.db.execute("SELECT key FROM props WHERE file_id = ?", (copy["id"],))}
                projectdb.share_text(self.db, copy["duplicate_of"], copy["id"])
                taken = [r[0] for r in self.db.execute(
                    "SELECT key FROM props WHERE file_id = ? AND key NOT IN ('gone', 'moved_to')",
                    (copy["duplicate_of"],)) if r[0] not in own]
                self.db.executemany("INSERT INTO props(file_id, key, value) SELECT ?, key, value FROM props WHERE "
                                    "file_id = ? AND key = ?", [(copy["id"], copy["duplicate_of"], k) for k in taken])
                had_refs = self.db.execute("SELECT 1 FROM refs WHERE file_id = ? LIMIT 1", (copy["id"],)).fetchone()
                cols = [r[1] for r in self.db.execute("PRAGMA table_info(refs)") if r[1] not in ("file_id", "root_id")]
                if cols and not had_refs:
                    self.db.execute(f"INSERT INTO refs(file_id, root_id, {', '.join(cols)}) SELECT ?, ?, "
                                    f"{', '.join(cols)} FROM refs WHERE file_id = ?",
                                    (copy["id"], copy["root_id"], copy["duplicate_of"]))
                self.db.execute(
                    "UPDATE files SET (reader, chars, summary, doc_date, author, error) = (SELECT reader, chars, summary, "
                    "doc_date, author, error FROM files WHERE id = :original) WHERE id = :copy",
                    {"original": copy["duplicate_of"], "copy": copy["id"]})
                self.db.executemany("INSERT OR REPLACE INTO props(file_id, key, value) VALUES (?, ?, ?)", [
                    (copy["id"], "kept.from", copy["duplicate_of"]), (copy["id"], "kept.root", root_id),
                    (copy["id"], "kept.status", copy["status"]), (copy["id"], "kept.keys", json.dumps(taken)),
                    (copy["id"], "kept.refs", "" if had_refs else "taken")])

    def settle_kept_copies(self) -> tuple[int, int]:
        """For each copy that set its text aside (_set_aside_copies), once the file it came from has been read again
        (its top-level file finished; a run stopped before that leaves it for the next): when its original came back,
        what it took is dropped and it is a plain `duplicate` again, so nothing is counted twice; when it didn't, it
        keeps it and becomes a file of its own, with the original's status, as _keep_own_copy makes one. Commits.
        Returns (pointing at their original again, standing on their own)."""
        back = alone = 0
        with self.lock:
            kept = self.db.execute(
                "SELECT f.id, f.duplicate_of, f.id IN (SELECT file_id FROM props WHERE key = 'moved_to') AS moved, "
                "(SELECT value FROM props WHERE file_id = f.id AND key = 'kept.root') AS root, "
                "(SELECT value FROM props WHERE file_id = f.id AND key = 'kept.status') AS status, "
                "(SELECT value FROM props WHERE file_id = f.id AND key = 'kept.keys') AS keys, "
                "(SELECT value FROM props WHERE file_id = f.id AND key = 'kept.refs') AS refs "
                "FROM files f WHERE f.id IN (SELECT file_id FROM props WHERE key = 'kept.from')").fetchall()
            for copy in kept:
                root = self.db.execute("SELECT status FROM files WHERE id = ?", (copy["root"],)).fetchone()
                if root and root["status"] not in FINISHED:
                    continue   # still to be read (again): what it finds decides
                if copy["duplicate_of"] and self.db.execute("SELECT 1 FROM files WHERE id = ?",
                                                            (copy["duplicate_of"],)).fetchone():
                    self._forget_text(copy["id"])
                    keys = json.loads(copy["keys"] or "[]")
                    self.db.executemany("DELETE FROM props WHERE file_id = ? AND key = ?", [(copy["id"], k) for k in keys])
                    if copy["refs"] == "taken":
                        self.db.execute("DELETE FROM refs WHERE file_id = ?", (copy["id"],))
                    back += 1
                elif copy["moved"]:
                    # The old place of a moved file: what is known is at its new place; it stays a duplicate there.
                    self.db.execute("UPDATE files SET duplicate_of = NULL WHERE id = ?", (copy["id"],))
                    alone += 1
                else:
                    self.db.execute("UPDATE files SET status = ?, duplicate_of = NULL WHERE id = ?",
                                    (copy["status"] if copy["status"] != "duplicate" else "done", copy["id"]))
                    alone += 1
                self.db.execute("DELETE FROM props WHERE file_id = ? AND key LIKE 'kept.%'", (copy["id"],))
            self.commit()
        return back, alone

    def _release_copies(self, root_id: str, whole_tree: bool = True) -> None:
        """Before a top-level file's rows are replaced (it changed) or deleted (a User Knowledge document removed):
        the files that are copies of it, or with `whole_tree` of a file found inside it, stop pointing at it, since
        their text would become its new text, or none (store.get_text follows duplicate_of).

        - A copy at the top level, still in the job folder, is read itself (`pending`).
        - Any other copy can't be read again: one no longer in the job folder (detail `gone`), the old place of a
          moved file (`moved_to`), and a file found inside another one (an email's attachment, an archive's member:
          those come only from their container, which hasn't changed). It keeps what it had (_keep_own_copy).
        Copies inside the same file are deleted with it, so they're left alone. Caller holds the lock and commits."""
        originals = "SELECT id FROM files WHERE root_id = ?" if whole_tree else "SELECT ?"
        # The index on duplicate_of finds the few copies; '+' keeps SQLite from going through every `duplicate` instead.
        self.db.execute("UPDATE files SET status = 'pending', duplicate_of = NULL WHERE +status = 'duplicate' AND "
                        f"depth = 0 AND root_id != ? AND duplicate_of IN ({originals}) AND {_NOT_GONE}",
                        (root_id, root_id))
        copies = self.db.execute(
            "SELECT id, root_id, duplicate_of, id IN (SELECT file_id FROM props WHERE key = 'moved_to') AS moved FROM "
            f"files WHERE +status = 'duplicate' AND root_id != ? AND duplicate_of IN ({originals})",
            (root_id, root_id)).fetchall()
        for copy in copies:
            self._keep_own_copy(copy)

    def _keep_own_copy(self, copy: sqlite3.Row) -> None:
        """Give a copy (a `files` row with id, root_id, duplicate_of, moved) its own copy of what its original holds
        now, and clear its duplicate_of: its text (projectdb.share_text: parts of its own in the same blocks, so the
        text isn't stored twice), details and references, so it reads and is found by a search as if it had been read
        itself. It also takes the original's status, reader, characters, summary, date, author and error, so the
        connections scan it as a file of its own. Not the old place of a moved file (moved): it stays a `duplicate`,
        since what is known about the file is at its new place, and the connections mustn't count it twice. What was
        found inside the original (a zip's members, an email's attachments) isn't copied: the copy keeps the
        original's own text, a list of them. Caller holds the lock."""
        self._flush_text()   # the original's text, if still waiting to be packed
        projectdb.share_text(self.db, copy["duplicate_of"], copy["id"])
        # Its own details (`gone`, `moved_to`) stay; the original's go beside them.
        self.db.execute("INSERT INTO props(file_id, key, value) SELECT ?, key, value FROM props WHERE file_id = ? AND "
                        "key NOT IN ('gone', 'moved_to') AND key NOT IN (SELECT key FROM props WHERE file_id = ?)",
                        (copy["id"], copy["duplicate_of"], copy["id"]))
        # Every column but the two that say whose they are, so a database made before a column was added copies too.
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(refs)") if r[1] not in ("file_id", "root_id")]
        if cols:
            self.db.execute(f"INSERT INTO refs(file_id, root_id, {', '.join(cols)}) SELECT ?, ?, {', '.join(cols)} "
                            "FROM refs WHERE file_id = ?", (copy["id"], copy["root_id"], copy["duplicate_of"]))
        if copy["moved"]:
            self.db.execute("UPDATE files SET duplicate_of = NULL WHERE id = ?", (copy["id"],))
            return
        self.db.execute(
            "UPDATE files SET (status, reader, chars, summary, doc_date, author, error) = (SELECT status, reader, "
            "chars, summary, doc_date, author, error FROM files WHERE id = :original), duplicate_of = NULL "
            "WHERE id = :copy",
            {"original": copy["duplicate_of"], "copy": copy["id"]})

    def _forget_contents(self, file_id: str) -> None:
        """Delete one file's stored text (also any still waiting to be packed) and details (not its row): when it is
        about to be read again, or its row goes. Caller holds the lock."""
        self._forget_text(file_id)
        self.db.execute("DELETE FROM props WHERE file_id = ?", (file_id,))

    def _forget_text(self, file_id: str) -> None:
        """Delete one file's stored text, and any still waiting to be packed (not its details). Caller holds the
        lock."""
        if any(fid == file_id for fid, _, _ in self._pending):
            self._pending = [e for e in self._pending if e[0] != file_id]
            self._pending_bytes = sum(len(text.encode("utf-8")) for _, _, text in self._pending)
        projectdb.delete_text(self.db, file_id)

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
        names chosen in code (never text from a file); the values may be (a summary, an author, an error), so half an
        emoji in them is cleaned as in the text (clean_text). Does not commit."""
        if not fields:
            return
        cols = ", ".join(f"{k} = :{k}" for k in fields)
        with self.lock:
            self.db.execute(f"UPDATE files SET {cols} WHERE id = :id",
                            {**{k: clean_text(v) for k, v in fields.items()}, "id": file_id})

    def size_read_before(self, size: int, not_id: str, user_knowledge: bool = False) -> bool:
        """True when another file of this exact size was read (`done` / `partial`): a cheap sign that this one may be
        a copy, worth hashing on the drive before copying it (pipeline.Runner._process_top)."""
        area = projectdb.user_files_only() if user_knowledge else projectdb.job_files_only()
        with self.lock:
            return self.db.execute(f"SELECT 1 FROM files WHERE size = ? AND id != ? AND status IN ('done', 'partial') "
                                   f"AND {area} LIMIT 1", (size, not_id)).fetchone() is not None

    def find_extracted_copy(self, sha256: str, not_id: str, user_knowledge: bool = False) -> str | None:
        """Another file (any depth) with the same content that was already read (`done` / `partial`), or None.
        Only finished files count, so a copy of a file that `failed` is tried again. Only files of the same area
        count (job folder or user knowledge), so removing a user-knowledge document never takes a job file's text
        with it. Empty files all have one fingerprint but aren't copies of each other: an empty drawing and an empty
        text file would otherwise each take their status from whichever was read first."""
        if sha256 == EMPTY_SHA256:
            return None
        area = projectdb.user_files_only() if user_knowledge else projectdb.job_files_only()
        with self.lock:
            row = self.db.execute(
                f"SELECT id FROM files WHERE sha256 = ? AND id != ? AND status IN ('done', 'partial') AND {area} LIMIT 1",
                (sha256, not_id),
            ).fetchone()
        return row[0] if row else None

    # --- text and details -----------------------------------------------------------------------------------------

    def put_text(self, file_id: str, parts: list[tuple[str | None, str]]) -> int:
        """Store a file's text (replacing earlier text; its details stay), compressed and indexed for search. Returns
        the characters.

        The parts wait in memory and are packed together with other files' text into shared blocks of about
        projectdb.BLOCK_BYTES (projectdb.pack_text), which is what makes many small files compress well. They are
        written when enough has gathered and at every commit, so nothing waits longer than one commit. Does not
        commit by itself.
        """
        # A lone surrogate (half an emoji from a DXF's \U+ escape) can't be stored as UTF-8, and one left waiting would
        # fail every later flush and stop the run: replaced here (in the labels too), the file is read like any other.
        parts = [(clean_text(label), clean_text(text)) for label, text in parts if text and text.strip()]
        with self.lock:
            # Only the text: details stored before it stay, whichever a caller writes first. A file's old details go
            # when it starts being read again (reset_children, resume_children, insert_child, _delete_tree).
            self._forget_text(file_id)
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
            # While its original is being read again (_set_aside_copies), a copy reads the text it set aside.
            if target != file_id and not self.db.execute("SELECT 1 FROM files WHERE id = ?", (target,)).fetchone():
                target = file_id
            return projectdb.get_text(self.db, target)

    def full_text(self, file_id: str) -> str:
        """A file's whole text: parts joined, each labelled part under a '## <label>' line."""
        return "\n\n".join(f"## {label}\n\n{text}" if label else text for label, text in self.get_text(file_id))

    def set_props(self, file_id: str, props: dict) -> None:
        """Replace a file's details with `props` (nested dicts become dotted keys; lists and other values are stored
        as JSON unless they're plain text or numbers). Does not commit."""
        rows = []

        def walk(prefix: str, value) -> None:
            """Add a row per plain value in `value`, its key the dotted path to it ('doc.author'); empty values are left
            out, and lists and other values are stored as JSON."""
            if isinstance(value, dict):
                for k, v in value.items():
                    walk(f"{prefix}.{k}" if prefix else str(k), v)
            elif value is None or value == "" or value == [] or value == {}:
                return
            elif isinstance(value, (str, int, float)):
                rows.append((file_id, clean_text(prefix.lower()), clean_text(str(value))))
            else:
                # Half an emoji in a title block or a document property fails the insert as it would in the text.
                rows.append((file_id, clean_text(prefix.lower()),
                             clean_text(json.dumps(value, default=str, ensure_ascii=False))))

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

    def insert_many(self, sql: str, rows, batch: int = 20_000) -> None:
        """executemany(sql, rows) in batches of `batch` rows, each committed: a table of a million rows rebuilt at the
        end of a run (intel_mentions, intel_events, intel_edges) doesn't hold the database's write lock for the whole
        time, so another program's write waits seconds, not minutes; after each batch GIVE_WAY lets it in. `rows` may
        be any iterable."""
        rows = iter(rows)
        with self.lock:
            while True:
                chunk = [r for _, r in zip(range(batch), rows)]
                if not chunk:
                    return
                self.db.executemany(sql, chunk)
                self.db.commit()
                if len(chunk) == batch:   # more to come: let a waiting write in first
                    time.sleep(GIVE_WAY)

    # --- reading --------------------------------------------------------------------------------------------------

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        """Run any SQL with `?` parameters and return all result rows (readable by column name). Also usable for
        writes (the caller then commits)."""
        with self.lock:
            return self.db.execute(sql, params).fetchall()

    def keep_committing(self, every: float = COMMIT_EVERY) -> None:
        """From now until close(), commit what has been written (text waiting included) at least every `every`
        seconds, from a background thread, so another program's write waits at most about that long. Safe because a
        file's text and details are written before its final status: a commit in between leaves it `running`, and a
        crash then has it read again. Used by the pipeline's runs; other users of a Store commit when they choose."""
        if self._committer:
            return

        def loop():
            """The committer thread: every `every` seconds until close(), commit when anything is waiting, then hold the
            lock a moment longer so another program's write gets its turn."""
            while not self._stop_committing.wait(every):
                with self.lock:
                    if self.db.in_transaction or self._pending:
                        self._flush_text()
                        self.db.commit()
                        time.sleep(GIVE_WAY)   # still holding self.lock: no new write starts meanwhile

        self._committer = threading.Thread(target=loop, name="store-committer", daemon=True)
        self._committer.start()

    def close(self) -> None:
        """Commit anything outstanding and close the database. The Store can't be used afterwards."""
        self._stop_committing.set()
        if self._committer:
            self._committer.join()
        with self.lock:
            self._flush_text()
            self.db.commit()
            self.db.close()
