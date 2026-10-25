"""The run's state: one SQLite row per file (on disk or inside another file), so a run can stop and resume."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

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

FINISHED = ("done", "partial", "failed", "password", "no_reader", "duplicate", "ignored")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, db_path: Path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(db_path), check_same_thread=False, timeout=60)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

    # --- meta ---------------------------------------------------------------------------------------------------

    def set_meta(self, key: str, value: str) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))
            self.db.commit()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self.lock:
            row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    # --- discovery ------------------------------------------------------------------------------------------------

    def upsert_discovered(self, row: dict) -> bool:
        """Record a top-level file found by the walk. Returns True when it needs (re)processing."""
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
        with self.lock:
            self.db.commit()

    def pending_top_level(self) -> list[sqlite3.Row]:
        with self.lock:
            return self.db.execute(
                "SELECT * FROM files WHERE depth = 0 AND status IN ('pending', 'running') ORDER BY path"
            ).fetchall()

    def reset_children(self, root_id: str) -> None:
        """Forget everything extracted from inside a top-level file (used when it is redone after a crash)."""
        with self.lock:
            self.db.execute("DELETE FROM files WHERE root_id = ? AND id != ?", (root_id, root_id))
            self.db.execute("DELETE FROM refs WHERE root_id = ?", (root_id,))
            self.db.commit()

    def _delete_tree(self, root_id: str) -> None:
        self.db.execute("DELETE FROM files WHERE root_id = ?", (root_id,))
        self.db.execute("DELETE FROM refs WHERE root_id = ?", (root_id,))

    def add_refs(self, file_id: str, root_id: str, refs: list[tuple[str, str, str, str]]) -> None:
        """refs: (kind, as written, normalized, where)."""
        if not refs:
            return
        with self.lock:
            self.db.executemany(
                "INSERT INTO refs(file_id, root_id, kind, raw, normalized, location) VALUES (?, ?, ?, ?, ?, ?)",
                [(file_id, root_id, k, raw, norm, where) for k, raw, norm, where in refs])

    # --- processing -----------------------------------------------------------------------------------------------

    def insert_child(self, row: dict) -> None:
        with self.lock:
            self.db.execute(
                "INSERT OR REPLACE INTO files(id, root_id, parent_id, depth, path, name, ext, kind, size, mtime, "
                "ctime, status, started) VALUES (:id, :root_id, :parent_id, :depth, :path, :name, :ext, :kind, "
                ":size, :mtime, :ctime, 'running', :started)",
                {**row, "started": now()},
            )

    def update(self, file_id: str, **fields) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = :{k}" for k in fields)
        with self.lock:
            self.db.execute(f"UPDATE files SET {cols} WHERE id = :id", {**fields, "id": file_id})

    def find_extracted_copy(self, sha256: str, not_id: str) -> str | None:
        """An already-extracted file with the same content, so a duplicate doesn't get extracted twice."""
        with self.lock:
            row = self.db.execute(
                "SELECT id FROM files WHERE sha256 = ? AND id != ? AND status IN ('done', 'partial') LIMIT 1",
                (sha256, not_id),
            ).fetchone()
        return row[0] if row else None

    # --- reporting ------------------------------------------------------------------------------------------------

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.db.execute(sql, params).fetchall()

    def close(self) -> None:
        with self.lock:
            self.db.commit()
            self.db.close()
