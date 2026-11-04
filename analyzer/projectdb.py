"""The project database: one SQLite file per job, shared by the whole suite (docs/suite-knowledge.md).

    <shared>\\projects\\<slug>.db      <shared> = PROJECT_KNOWLEDGE_DIR, else Documents\\Project Knowledge

The table layout is schema/project-db.sql (applied on every open; safe on an existing database). This module holds
what every part of the analyzer needs around it:

    shared_root(), slug(), db_path()     where a job's database is
    connect(path)                        open (or create) it with the suite's connection settings
    put_text / get_text / part_text      store and read a file's text, compressed (zstd), in parts
    delete_text                          remove a file's text (before it is read again)
    share_text                           give a copy the text its original has now, without storing it twice
    fts_query / search_text              full-text search, with codes like MH-3 or 12+50 kept together
    text_stats                           how much text is stored, before and after compression
    import_json_notes                    one-time move of an old <slug>.json notes file into the database
    js_now()                             the suite's timestamp form

Functions take a sqlite3.Connection, so they work both on the analyzer's Store (which wraps its own connection in a
lock for its worker threads) and on a plain connection (tests, the fixture builder, kb.py).

How text is stored
------------------
A file's text is a list of parts (label, Markdown text): one per page, sheet, layout, slide or message, or a single
part with label None. Parts are packed in order (UTF-8) into blocks of about BLOCK_BYTES, the text of many small
files sharing one block (pack_text); each block is compressed as one zstd frame and stored in text_blocks;
text_parts says where each part lies (block, byte offset, length). One frame per block, instead of one per part or
per file, is what makes this compress well: a short email alone compresses about 2-3x, a block of similar emails and
memos 5-10x. Every part is also added to the full-text index
text_search (FTS5, contentless: it keeps the words and their positions, not the text), so searching needs no
decompression; showing a hit decompresses one block.

The other tools (Civil 3D MCP in TypeScript, TBC MCP in Python) read the same layout; Node decompresses with
zlib.zstdDecompressSync. Codec 'zlib' and 'none' are also allowed by the contract (for a tool without zstd).
"""

from __future__ import annotations

import json
import ntpath
import os
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import zstandard

SCHEMA_VERSION = 1
SCHEMA_FILE = Path(__file__).resolve().parent.parent / "schema" / "project-db.sql"
TOOL = "project-analyzer"
FOLDER_NAME = "Project Knowledge"
# Earlier defaults, still used as they are when they exist (newest first): Civil 3D MCP's folder before the suite
# had its own name, and its folder before 2.2.0
EARLIER_FOLDER_NAMES = ("Civil3DMcp-KnowledgeBase", "Civil3DMcp")
# About 256 KB of text per compressed block: big enough to compress well, small enough that showing one search hit
# decompresses little. A single part bigger than this gets a block of its own.
BLOCK_BYTES = 256 * 1024
# zstd level 12: about 4-8x on documents, still fast (a few MB/s per worker); higher levels gain little on text.
ZSTD_LEVEL = 12

_compressor = zstandard.ZstdCompressor(level=ZSTD_LEVEL)
_decompressor = zstandard.ZstdDecompressor()


class SchemaTooNew(Exception):
    """The database was written by a newer version of a suite tool (meta.schema_version > SCHEMA_VERSION)."""


def js_now() -> str:
    """UTC time in JavaScript's toISOString() form, '2026-10-25T21:42:47.123Z' (every time stored in the database)."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# --- where ----------------------------------------------------------------------------------------------------------


def shared_root(documents: Path | None = None) -> Path:
    """The suite's shared folder (docs/suite-knowledge.md, "Where"): PROJECT_KNOWLEDGE_DIR, else CIVIL3D_KNOWLEDGE_DIR
    (its earlier name), else Documents\\Project Knowledge if it exists, else an earlier default that exists
    (Documents\\Civil3DMcp-KnowledgeBase, then Documents\\Civil3DMcp) as it is, else Documents\\Project Knowledge.

    Nothing is created, renamed or moved here: a tool of an older version on the same PC would lose a moved folder.
    `documents` is for tests (default <home>\\Documents).
    """
    for variable in ("PROJECT_KNOWLEDGE_DIR", "CIVIL3D_KNOWLEDGE_DIR"):
        configured = os.environ.get(variable, "").strip()
        if configured:
            return Path(configured)
    documents = documents or Path.home() / "Documents"
    for name in (FOLDER_NAME, *EARLIER_FOLDER_NAMES):
        if (documents / name).is_dir():
            return documents / name
    return documents / FOLDER_NAME


def slug(name: str) -> str:
    """'Elm Street Drainage' -> 'elm-street-drainage': lowercase, every run of non-[a-z0-9] to '-', trimmed, then cut
    at 64 characters (exactly as civil3d-mcp-unified's projectNotes.ts, so every tool finds the same file)."""
    return re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")[:64]


def db_path(name: str, shared: Path | None = None) -> Path:
    """Where the database of the job called `name` lives: <shared>\\projects\\<slug>.db. Raises ValueError for a name
    without letters or digits."""
    s = slug(name)
    if not s:
        raise ValueError("The project name needs letters or digits.")
    return (shared or shared_root()) / "projects" / f"{s}.db"


# --- user knowledge ---------------------------------------------------------------------------------------------------
# The user's own reference documents for one job (guidelines, requirements, standards), in
# <shared>\projects\<slug>\User Knowledge\ next to <slug>.db. They are read like job files into `files` rows whose path
# starts with USER_PREFIX ('<' and '>' can't occur in a Windows file name, so no job file ever starts with it).

USER_KNOWLEDGE_FOLDER = "User Knowledge"
USER_PREFIX = "<user knowledge>\\"


def user_knowledge_dir(db: Path) -> Path:
    """The User Knowledge folder of the job whose database is `db`: <db folder>\\<db name without .db>\\User Knowledge."""
    return db.with_suffix("") / USER_KNOWLEDGE_FOLDER


def is_user_knowledge(path: str) -> bool:
    """True for the logical path of a user-knowledge document (or of a file found inside one)."""
    return path.startswith(USER_PREFIX)


def job_files_only(column: str = "path") -> str:
    """SQL condition keeping only the job folder's files (not user knowledge), e.g. "WHERE status = 'done' AND " +
    job_files_only()."""
    return f"substr({column}, 1, {len(USER_PREFIX)}) <> '{USER_PREFIX}'"


def user_files_only(column: str = "path") -> str:
    """SQL condition keeping only user-knowledge documents."""
    return f"substr({column}, 1, {len(USER_PREFIX)}) = '{USER_PREFIX}'"


# --- emails from Outlook --------------------------------------------------------------------------------------------
# Emails read from an Outlook folder (analyze.py outlook, analyzer/outlook.py) rather than from a file in the job
# folder. Each Outlook folder is one top-level `files` row of kind "mailbox" whose path is OUTLOOK_PREFIX + the folder
# ("<outlook>\Inbox\Projects\1234 Elm St"), its messages and their attachments are inside it like a .pst's. They are
# job files (searched, read for people, threads and checks), but not on the drive: nothing in the job folder is
# compared with them, and an update never takes them as removed.

OUTLOOK_PREFIX = "<outlook>\\"


def is_outlook(path: str) -> bool:
    """True for the logical path of an Outlook folder, or of a message or attachment read from one."""
    return path.startswith(OUTLOOK_PREFIX)


# --- more than one job folder ---------------------------------------------------------------------------------------
# A job can have more folders than its job folder (meta source_root): meta job_folders, a JSON list of
# {"name": "Survey", "path": "P:\\Survey\\1234"} (`analyze.py run ... --also FOLDER`). Their files' paths start with
# folder_prefix(name) ("<job folder: Survey>\\CP.job"), the job folder's have none. on_disk turns a stored path into the
# file's place on this computer; every tool of the suite does it the same way.

FOLDER_PREFIX = "<job folder: "


def folder_prefix(name: str) -> str:
    r"""The start of the paths of the files of the job's extra folder `name`.

    >>> folder_prefix("Survey")
    '<job folder: Survey>\\'
    """
    return f"{FOLDER_PREFIX}{name}>\\"


def job_folders(value: str | None) -> list[dict]:
    """The job's extra folders from meta job_folders: [{"name", "path"}] ([] when none or unreadable)."""
    try:
        folders = json.loads(value or "[]")
    except ValueError:
        return []
    return [f for f in folders if isinstance(f, dict) and f.get("name") and f.get("path")]


def on_disk(path: str, source_root: str | None, folders: list[dict]) -> str | None:
    r"""Where a top-level file of the job is on this computer: an extra folder's path + the rest for a path starting
    with folder_prefix, else the job folder (source_root) + path; None for a file that isn't in a folder of the job
    (user knowledge, Outlook) or whose folder isn't known.

    >>> on_disk("<job folder: Survey>\\CP.job", "D:\\Job", [{"name": "survey", "path": "P:\\Survey\\1234"}])
    'P:\\Survey\\1234\\CP.job'
    >>> on_disk("CAD\\Base.dwg", "D:\\Job", []), on_disk("<outlook>\\Inbox", "D:\\Job", [])
    ('D:\\Job\\CAD\\Base.dwg', None)
    """
    if path.startswith(FOLDER_PREFIX):
        name, _, rest = path[len(FOLDER_PREFIX):].partition(">\\")
        for folder in folders:
            if folder["name"].lower() == name.lower():
                return ntpath.join(folder["path"], rest)
        return None
    if path.startswith("<") or not source_root:
        return None
    return ntpath.join(source_root, path)


def on_drive_only(column: str = "path") -> str:
    """SQL condition keeping only files that are in the job folder on the drive: job_files_only() without the emails
    read from Outlook. For what compares the database with the job folder (an update's walk, removed files, the
    latest version of a file, references, verify-source)."""
    return f"{job_files_only(column)} AND substr({column}, 1, {len(OUTLOOK_PREFIX)}) <> '{OUTLOOK_PREFIX}'"


# --- opening --------------------------------------------------------------------------------------------------------


def readonly_uri(path) -> str:
    """The address that opens a database for reading only, wherever it is. `Path.as_uri()` gives a network path as
    file://server/share/..., which SQLite refuses ("invalid uri authority"), and `resolve()` turns a mapped drive into
    that network path first. SQLite takes a network path after four slashes and a drive after one; the path is kept as
    given, and the characters an address can't hold are escaped.

    >>> readonly_uri(r"C:\\Jobs\\Elm St #2\\elm.db")
    'file:/C:/Jobs/Elm%20St%20%232/elm.db?mode=ro'
    >>> readonly_uri(r"\\\\server\\share\\projects\\elm.db")
    'file:////server/share/projects/elm.db?mode=ro'
    """
    text = os.path.abspath(str(path)).replace("\\", "/")
    escaped = "".join(f"%{ord(c):02X}" if c in "%?# " else c for c in text)
    return ("file://" + escaped if escaped.startswith("//") else "file:/" + escaped) + "?mode=ro"


def connect(path: Path, name: str | None = None, check_same_thread: bool = True,
            read_newer: bool = False) -> sqlite3.Connection:
    """Open the project database at `path`, creating it (and its folder) if needed, with the suite's settings.

    - WAL journal and a 30 s busy timeout, so an MCP can add a note while a long analyzer run writes.
    - The schema is applied (IF NOT EXISTS everywhere), then meta is filled on first creation: schema_version,
      project_id (12 random hex characters, never changes), created, and project_name when `name` is given.
    - An old <slug>.json notes file next to it is imported once (import_json_notes).
    Rows come back as sqlite3.Row. A database a newer tool wrote (newer_schema) raises SchemaTooNew, or with
    `read_newer` is opened read-only as it is (the contract: read it as far as you understand it, never write it).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=30, check_same_thread=check_same_thread)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 30000")
        version = _meta(db, "schema_version")
        if version and int(version) > SCHEMA_VERSION:
            if not read_newer:
                raise SchemaTooNew(newer_message(path, version))
            db.close()
            db = sqlite3.connect(readonly_uri(path), uri=True, timeout=30,
                                 check_same_thread=check_same_thread)
            db.row_factory = sqlite3.Row
            return db
        if str(db.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
            # Switching rewrites the file's header: an existing database in another mode (a copy, one another tool
            # made) is checked first, so a damaged one is never changed (the DatabaseError is answered upstream).
            if version:
                found = db.execute("PRAGMA quick_check").fetchone()[0]
                if found != "ok":
                    raise sqlite3.DatabaseError(f"database disk image is malformed ({found})")
            db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))
        with db:
            if not version:
                _set_meta(db, "schema_version", str(SCHEMA_VERSION))
                _set_meta(db, "project_id", secrets.token_hex(6))
                _set_meta(db, "created", js_now())
            if name and not _meta(db, "project_name"):
                _set_meta(db, "project_name", name)
        legacy = path.with_suffix(".json")
        if legacy.exists():
            import_json_notes(db, legacy)
    except BaseException:
        # A damaged database, a newer one, anything: the file isn't left open (on Windows an open file can't be
        # renamed, so `analyze.py restore` couldn't put a backup in its place).
        db.close()
        raise
    return db


def newer_message(path: Path, version: str) -> str:
    """What to tell the user about a database written by a newer suite tool."""
    return (f"{path} was written by a newer suite tool (schema {version}). It can be read, but only an updated "
            "Project Analyzer can change it: update Project Analyzer.")


def newer_schema(db: sqlite3.Connection) -> str | None:
    """The database's schema_version when it is newer than this code knows (so it must not be written), else None."""
    version = _meta(db, "schema_version")
    return version if version and int(version) > SCHEMA_VERSION else None


def ensure_indexes(db: sqlite3.Connection) -> None:
    """Add the contract's indexes that are missing: the "CREATE INDEX IF NOT EXISTS" lines of project-db.sql.

    connect() runs the whole schema, but intel.py, insights.py and series.py drop and recreate their tables (and so
    their indexes) on every rebuild; each calls this right after, so the indexes are defined in one place. Commits."""
    db.executescript("\n".join(line for line in SCHEMA_FILE.read_text(encoding="utf-8").splitlines()
                               if line.startswith("CREATE INDEX IF NOT EXISTS")))


def job_for_folder(folder: Path, shared: Path | None = None) -> Path | None:
    """The database of the job that already has `folder` as its job folder (meta source_root) or as a linked folder
    (`folders`, which the MCPs add), when exactly one does; else None.

    So `run FOLDER --project "Elm St"` on a folder an MCP linked as "Elm Street Drainage" uses that job instead of
    making a second database. Paths are compared case-insensitively as absolute paths; databases that can't be read
    are skipped."""
    want = os.path.normcase(os.path.abspath(folder))
    found = []
    for path in sorted(((shared or shared_root()) / "projects").glob("*.db")):
        try:
            db = sqlite3.connect(readonly_uri(path), uri=True, timeout=5)
            try:
                paths = [r[0] for r in db.execute("SELECT value FROM meta WHERE key = 'source_root'")]
                paths += [r[0] for r in db.execute("SELECT path FROM folders")]
                row = db.execute("SELECT value FROM meta WHERE key = 'job_folders'").fetchone()
                paths += [f["path"] for f in job_folders(row[0] if row else None)]
            finally:
                db.close()
        except sqlite3.Error:
            continue
        if any(p and os.path.normcase(os.path.abspath(p)) == want for p in paths):
            found.append(path)
    return found[0] if len(found) == 1 else None


def _meta(db: sqlite3.Connection, key: str) -> str | None:
    """The value stored under `key` in the meta table, or None when it has none (or there is no meta table yet: a
    brand-new file)."""
    try:
        row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    except sqlite3.OperationalError:  # a brand-new file: no meta table yet
        return None
    return row[0] if row else None


def _set_meta(db: sqlite3.Connection, key: str, value: str) -> None:
    """Store `value` under `key` in the meta table, replacing any earlier value (the caller commits)."""
    db.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
               (key, value))


# --- text -----------------------------------------------------------------------------------------------------------


def compress(data: bytes) -> tuple[str, bytes]:
    """(codec, blob) for one block: zstd, or 'none' when that wouldn't be smaller (tiny or incompressible text)."""
    packed = _compressor.compress(data)
    return ("zstd", packed) if len(packed) < len(data) else ("none", data)


def decompress(codec: str, data: bytes) -> bytes:
    """A block's bytes back, by its codec ('zstd', 'zlib' or 'none'). Raises ValueError for an unknown codec."""
    if codec == "zstd":
        return _decompressor.decompress(data)
    if codec == "zlib":
        import zlib

        return zlib.decompress(data)
    if codec == "none":
        return bytes(data)
    raise ValueError(f"unknown text codec '{codec}'")


def delete_text(db: sqlite3.Connection, file_id: str) -> None:
    """Remove a file's text: its search entries and parts, and every block no part uses any more (the caller commits).
    A block shared with other files' text stays (their parts still point into it)."""
    rows = db.execute("SELECT id, block_id FROM text_parts WHERE file_id = ?", (file_id,)).fetchall()
    for part_id, _ in rows:
        db.execute("DELETE FROM text_search WHERE rowid = ?", (part_id,))
    db.execute("DELETE FROM text_parts WHERE file_id = ?", (file_id,))
    for block_id in {b for _, b in rows}:
        db.execute("DELETE FROM text_blocks WHERE id = ? AND NOT EXISTS (SELECT 1 FROM text_parts WHERE block_id = ?)",
                   (block_id, block_id))


def pack_text(db: sqlite3.Connection, entries: list[tuple[str, str | None, str]]) -> None:
    """Store text parts of one or many files, packed in order into shared blocks of about BLOCK_BYTES, and index them.

    entries: [(file id, label, text)], each file's parts consecutive and in order (their seq continues after any parts
    the file already has). Packing the text of many small files (emails, memos, notes) into one block is what makes it
    compress well: a short text alone compresses 2-3x, a block of similar texts 5-10x. A block holding several files'
    text has file_id '' (readers never use the column: they go part -> block -> offset). The caller commits.
    """
    seq: dict[str, int] = {}
    pending: list[tuple[str, str | None, str, bytes]] = []
    size = 0

    def flush() -> None:
        """Write the pending parts as one compressed block, then a text_parts row (where in the block) and a search
        entry for each, continuing each file's seq; the block's file_id is '' when it holds several files' text."""
        nonlocal pending, size
        if not pending:
            return
        raw = b"".join(data for *_, data in pending)
        codec, blob = compress(raw)
        owners = {fid for fid, *_ in pending}
        block_id = db.execute("INSERT INTO text_blocks(file_id, codec, raw_size, data) VALUES (?, ?, ?, ?)",
                              (owners.pop() if len(owners) == 1 else "", codec, len(raw), blob)).lastrowid
        offset = 0
        for fid, label, text, data in pending:
            if fid not in seq:
                seq[fid] = db.execute("SELECT COALESCE(MAX(seq), 0) FROM text_parts WHERE file_id = ?", (fid,)).fetchone()[0]
            seq[fid] += 1
            part_id = db.execute(
                "INSERT INTO text_parts(file_id, seq, label, block_id, offset, length) VALUES (?, ?, ?, ?, ?, ?)",
                (fid, seq[fid], label, block_id, offset, len(data))).lastrowid
            db.execute("INSERT INTO text_search(rowid, body) VALUES (?, ?)", (part_id, text))
            offset += len(data)
        pending, size = [], 0

    for fid, label, text in entries:
        data = text.encode("utf-8")
        if pending and size + len(data) > BLOCK_BYTES:
            flush()
        pending.append((fid, label, text, data))
        size += len(data)
    flush()


def put_text(db: sqlite3.Connection, file_id: str, parts: list[tuple[str | None, str]]) -> int:
    """Store one file's text right away (replacing any earlier text of it) in blocks of its own, and index it for
    search. Returns the characters stored. (The analyzer's pipeline uses Store.put_text instead, which packs many
    files' text into shared blocks.) parts: [(label, text)] in order; empty parts are skipped. The caller commits."""
    delete_text(db, file_id)
    parts = [(label, text) for label, text in parts if text and text.strip()]
    pack_text(db, [(file_id, label, text) for label, text in parts])
    return sum(len(text) for _, text in parts)


def share_text(db: sqlite3.Connection, from_id: str, to_id: str) -> int:
    """Give `to_id` the text `from_id` has now (replacing any it had), as parts of its own that point into the same
    blocks: the text isn't stored twice, only its words go into the search index again. delete_text keeps a block
    while any part uses it, so the text stays when `from_id`'s is replaced: an exact copy keeps its old text when its
    original changes (store.Store._keep_own_copy). Returns how many parts. The caller commits."""
    delete_text(db, to_id)
    parts = db.execute("SELECT seq, label, block_id, offset, length FROM text_parts WHERE file_id = ? ORDER BY seq",
                       (from_id,)).fetchall()
    for part, (_, text) in zip(parts, get_text(db, from_id)):
        part_id = db.execute(
            "INSERT INTO text_parts(file_id, seq, label, block_id, offset, length) VALUES (?, ?, ?, ?, ?, ?)",
            (to_id, part["seq"], part["label"], part["block_id"], part["offset"], part["length"])).lastrowid
        db.execute("INSERT INTO text_search(rowid, body) VALUES (?, ?)", (part_id, text))
    return len(parts)


def get_text(db: sqlite3.Connection, file_id: str) -> list[tuple[str | None, str]]:
    """A file's text as [(label, text)] in order ([] when none is stored). Each block is decompressed once."""
    blocks: dict[int, bytes] = {}
    out = []
    for part in db.execute("SELECT label, block_id, offset, length FROM text_parts WHERE file_id = ? ORDER BY seq",
                           (file_id,)).fetchall():
        if part["block_id"] not in blocks:
            row = db.execute("SELECT codec, data FROM text_blocks WHERE id = ?", (part["block_id"],)).fetchone()
            blocks[part["block_id"]] = decompress(row["codec"], row["data"])
        data = blocks[part["block_id"]][part["offset"]:part["offset"] + part["length"]]
        out.append((part["label"], data.decode("utf-8")))
    return out


def full_text(db: sqlite3.Connection, file_id: str) -> str:
    """A file's whole text, parts separated by a blank line and, when labelled, a '## <label>' heading line."""
    return "\n\n".join(f"## {label}\n\n{text}" if label else text for label, text in get_text(db, file_id))


def part_text(db: sqlite3.Connection, part_id: int) -> tuple[str, str | None, str]:
    """(file id, label, text) of one part (e.g. a search hit)."""
    part = db.execute("SELECT p.file_id, p.label, p.offset, p.length, b.codec, b.data FROM text_parts p "
                      "JOIN text_blocks b ON b.id = p.block_id WHERE p.id = ?", (part_id,)).fetchone()
    data = decompress(part["codec"], part["data"])[part["offset"]:part["offset"] + part["length"]]
    return part["file_id"], part["label"], data.decode("utf-8")


# Words, and codes that keep their joining characters: MH-3, 12+50, C-104, 36", 2026-10-03, J.Smith.
_TOKEN = re.compile(r"[^\W_]+(?:[-+./][^\W_]+)*")


def fts_query(text: str) -> str:
    """Turn what someone typed into an FTS5 query that finds every word, in any order.

    Each word becomes a quoted term, and a code becomes a quoted phrase of its pieces, so 'MH-3 culvert' ->
    '"MH 3" "culvert"' (the index splits MH-3 into MH and 3; the phrase keeps them next to each other). Returns ''
    when there are no words.
    """
    terms = []
    for token in _TOKEN.findall(text):
        pieces = re.findall(r"[^\W_]+", token)
        terms.append('"' + " ".join(pieces) + '"')
    return " ".join(terms)


def search_text(db: sqlite3.Connection, text: str, limit: int = 20) -> list[dict]:
    """Best matching parts for `text`: [{"file_id", "part_id", "label", "snippet"}], best first ([] for no words).

    The snippet is about 240 characters around the first place one of the words occurs (case-insensitive).
    """
    query = fts_query(text)
    if not query:
        return []
    rows = db.execute("SELECT rowid FROM text_search WHERE text_search MATCH ? ORDER BY rank LIMIT ?",
                      (query, limit)).fetchall()
    words = [w for w in re.findall(r"[^\W_]+", text.lower()) if len(w) > 1] or [text.lower()]
    hits = []
    for (part_id,) in rows:
        file_id, label, body = part_text(db, part_id)
        lower = body.lower()
        at = min((i for i in (lower.find(w) for w in words) if i >= 0), default=0)
        start = max(at - 100, 0)
        snippet = re.sub(r"\s+", " ", body[start:start + 240]).strip()
        hits.append({"file_id": file_id, "part_id": part_id, "label": label,
                     "snippet": ("…" if start else "") + snippet})
    return hits


def text_stats(db: sqlite3.Connection) -> dict:
    """{"files", "parts", "raw_bytes", "stored_bytes", "ratio"} of the stored text (ratio = raw / stored)."""
    raw, stored = db.execute("SELECT COALESCE(SUM(raw_size), 0), COALESCE(SUM(LENGTH(data)), 0) FROM text_blocks").fetchone()
    files, parts = db.execute("SELECT COUNT(DISTINCT file_id), COUNT(*) FROM text_parts").fetchone()
    return {"files": files, "parts": parts, "raw_bytes": raw, "stored_bytes": stored,
            "ratio": round(raw / stored, 1) if stored else 0.0}


# --- moving from the JSON notes files --------------------------------------------------------------------------------


def import_json_notes(db: sqlite3.Connection, json_path: Path) -> int:
    """Import an old <slug>.json (name, folders, notes) into the database once, then rename it to *.json.imported.

    Each note becomes a fact owned by the tool that wrote it (its "source"; none = civil3d), with its times kept and
    origin {"note_id": ...}. Folders become rows of `folders`. A file that doesn't parse is left alone. Returns the
    number of notes imported.
    """
    done = json_path.with_name(json_path.name + ".imported")
    if _meta(db, "json_notes_imported"):
        # Imported before, but the rename failed then (file in use): only retry the rename.
        try:
            json_path.rename(done)
        except OSError:
            pass
        return 0
    try:
        data = json.loads(json_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0
    count = 0
    if db.in_transaction:
        db.commit()
    with db:
        db.execute("BEGIN IMMEDIATE")
        _set_meta(db, "json_notes_imported", js_now())
        if data.get("name") and not _meta(db, "project_name"):
            _set_meta(db, "project_name", str(data["name"]))
        for folder in data.get("folders", []) or []:
            if isinstance(folder, str) and folder.strip():
                db.execute("INSERT OR IGNORE INTO folders(path, tool, added) VALUES (?, 'civil3d', ?)",
                           (folder, js_now()))
        for note in data.get("notes", []) or []:
            text = " ".join(str(note.get("note", "")).split())
            if not text:
                continue
            fact_id = next_id(db, "facts", "fact")
            db.execute(
                "INSERT INTO facts(id, fact, sources, tool, origin, added, updated) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (fact_id, text, json.dumps([{"file": "user", "path": "project note"}]),
                 str(note.get("source") or "civil3d"), json.dumps({"note_id": note.get("id")}),
                 note.get("added") or js_now(), note.get("updated")))
            count += 1
    try:
        json_path.rename(done)
    except OSError:
        pass  # in use: meta.json_notes_imported stops a second import; the rename is retried on the next open
    return count


def next_id(db: sqlite3.Connection, table: str, prefix: str) -> str:
    """The next free '<prefix>-N' id in `table` (N = highest existing + 1). Call inside the write transaction that
    inserts it, so two tools can't take the same number."""
    row = db.execute(f"SELECT MAX(CAST(SUBSTR(id, {len(prefix) + 2}) AS INTEGER)) FROM {table} "
                     f"WHERE id GLOB '{prefix}-[0-9]*'").fetchone()
    return f"{prefix}-{(row[0] or 0) + 1}"


def locate(project: str | None = None, db: str | None = None, must_exist: bool = True) -> Path:
    """The database a command works on: --db PATH, else the job called --project NAME in the shared folder.

    Raises ValueError (with a message for the user) when neither is given, or when must_exist and it doesn't exist.
    """
    if db:
        path = Path(db)
    elif project:
        path = db_path(project)
    else:
        known = sorted(p.stem for p in (shared_root() / "projects").glob("*.db"))
        raise ValueError("Say which job: --project NAME" + (f" (on this computer: {', '.join(known)})" if known else "")
                         + " or --db PATH.")
    if must_exist and not path.exists():
        raise ValueError(f"No project database at {path}: run `analyze.py run <job folder> --project NAME` first.")
    return path
