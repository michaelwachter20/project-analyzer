"""What changed in the job folder since the last run, so a job can be kept up to date day by day (`analyze.py
update`) without reading everything again.

A run on a job that was read before is an update. The walk still lists every file, which only looks at names, sizes
and modified times (a few minutes for 60,000 files), and reads only what is new or changed. This module records, in
the table `file_changes` (one row per file):

    added      a file that wasn't there on the last run, with its one-line summary once read
    changed    a file whose size or modified time changed: what changed in its text (lines added and removed, which
               pages or sheets), in its format (drawings: layers, blocks, Civil 3D objects, label formats; Word and
               Excel: styles, tabs, formulas...), in its title block, and for a mailbox how many new messages
    removed    a file that is no longer in the folder. Its knowledge is kept (it was part of the job); it gets the
               detail `gone` = when it was noticed
    moved      a removed file whose content turned up under another name or folder (same SHA-256), or one
               edited and moved: same file name and kind, the only one of that name (compared as changed)
    restored   a file noticed as removed that is back

How a changed file is compared: just before its old knowledge is replaced, store.upsert_discovered calls
save_version, which keeps the old text (compressed), its format profiles and title block in `file_versions`. Once
the new version is read, after_read compares the two, writes the `file_changes` row and deletes the saved version,
so old versions never pile up. Text over SNAPSHOT_MAX_CHARS isn't kept: such a file's change says only that it
changed, and how its size did.

A mailbox exported again keeps the messages already read (each message's id comes from its Message-ID, see
mail.message_key): only new mail is read, and the change says how many messages were added.

Safety: when the walk finds fewer than half the files known from the last run (a drive not connected, a folder
renamed at the top), nothing is marked removed and a warning says why.

    save_version(db, file_id)           keep the old version of a file about to be read again (caller holds the lock)
    after_read(store, file_id, added)   compare and record, once the file is read
    mark_gone(store, seen, skip)        record files no longer in the folder; files that came back
    find_moves(store, since)            pair removed files with new ones of the same content; adopt them
    adopt(store, old_id, new_id)        a moved file's knowledge goes to its new path (moved_to on the old)
    since_last(store, since)            this run's changes, counted by kind
    whats_new(store, since)             the changes, newest first (kb.py whats-new)
    events(store)                       timeline events of kind 'file change' (intel.py)
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import zlib

from . import projectdb
from .store import EMPTY_SHA256

log = logging.getLogger("analyzer")

SNAPSHOT_MAX_CHARS = 20_000_000
MAX_LINES = 40  # lines added / removed kept in a change's details
LINE_CHARS = 300
# Parts that are the format written out, compared as data instead (format sentences).
FORMAT_PARTS = {"Drawing setup", "Document format", "Workbook format", "Document properties"}
PROFILE_KEYS = ("drawing", "document", "workbook")
GONE_SAFETY = 0.5


def _changes_for(key: str):
    """The `changes(a, b)` function that compares two format profiles of this kind ("drawing", "document" or
    "workbook"), imported only when needed."""
    if key == "drawing":
        from .drawing_history import changes
    elif key == "document":
        from .word_format import changes
    else:
        from .sheet_format import changes
    return changes


def save_version(db, file_id: str) -> None:
    """Keep what is known about a top-level file's current version in `file_versions`, before it is read again.
    The caller holds the store's lock (store.upsert_discovered)."""
    row = db.execute("SELECT path, kind, size, mtime, sha256, status, summary FROM files WHERE id = ?",
                     (file_id,)).fetchone()
    if row is None:
        return
    text = None
    if row["status"] in ("done", "partial"):
        parts = projectdb.get_text(db, file_id)
        if sum(len(t) for _, t in parts) <= SNAPSHOT_MAX_CHARS:
            text = zlib.compress(json.dumps(parts, ensure_ascii=False).encode("utf-8"), 6)
    props = {r[0]: r[1] for r in db.execute(
        "SELECT key, value FROM props WHERE file_id = ? AND (key IN ('drawing', 'document', 'workbook') "
        "OR key LIKE 'title_block.%')", (file_id,))}
    inside = db.execute("SELECT count(*) FROM files WHERE root_id = ? AND id != ?", (file_id, file_id)).fetchone()[0]
    db.execute("INSERT OR REPLACE INTO file_versions(file_id, path, kind, size, mtime, sha256, status, summary, "
               "inside, text, props, saved) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (file_id, row["path"], row["kind"], row["size"], row["mtime"], row["sha256"], row["status"],
                row["summary"], inside, text, json.dumps(props), projectdb.js_now()))


def _lines(parts) -> dict[str, list[str]]:
    """A file's text as {part label: its non-blank lines}, for comparing two versions line by line. The parts that
    are a format written out (FORMAT_PARTS) are left out: those are compared as data instead. A part with no label is
    "Text"."""
    out: dict[str, list[str]] = {}
    for label, text in parts:
        if label in FORMAT_PARTS:
            continue
        out.setdefault(label or "Text", []).extend(line.rstrip() for line in text.splitlines() if line.strip())
    return out


def _diff(old: list[str], new: list[str]) -> tuple[list[str], list[str]]:
    """Lines added and removed, in order. Long texts are compared as sets of lines (difflib is quadratic)."""
    if len(old) + len(new) > 40_000:
        a, b = set(old), set(new)
        return [line for line in new if line not in a], [line for line in old if line not in b]
    added, removed = [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if op in ("replace", "delete"):
            removed += old[i1:i2]
        if op in ("replace", "insert"):
            added += new[j1:j2]
    return added, removed


def compare(old_parts, new_parts, old_props: dict, new_props: dict) -> dict:
    """What changed between two versions of a file: {"text": {...}, "format": [sentences], "title_block": [...]}."""
    details: dict = {}
    if old_parts is not None:
        a, b = _lines(old_parts), _lines(new_parts)
        text = {"added": 0, "removed": 0, "parts_added": sorted(set(b) - set(a))[:20],
                "parts_removed": sorted(set(a) - set(b))[:20], "parts_changed": [], "lines_added": [],
                "lines_removed": []}
        for label in list(a) + [x for x in b if x not in a]:
            added, removed = _diff(a.get(label, []), b.get(label, []))
            if not added and not removed:
                continue
            if label in a and label in b:
                text["parts_changed"].append(label)
            text["added"] += len(added)
            text["removed"] += len(removed)
            for kind, lines in (("lines_added", added), ("lines_removed", removed)):
                room = MAX_LINES - len(text[kind])
                text[kind] += [f"{label}: {line[:LINE_CHARS]}" for line in lines[:max(room, 0)]]
        text["parts_changed"] = text["parts_changed"][:20]
        if text["added"] or text["removed"] or text["parts_added"] or text["parts_removed"]:
            details["text"] = text
    sentences = []
    for key in PROFILE_KEYS:
        if old_props.get(key) and new_props.get(key):
            try:
                sentences += _changes_for(key)(json.loads(old_props[key]), json.loads(new_props[key]))
            except (ValueError, TypeError, KeyError, AttributeError):
                pass
    if sentences:
        details["format"] = sentences[:30]
    tb = [f"{k.split('.', 1)[1]} {old_props.get(k) or '-'} -> {new_props.get(k) or '-'}"
          for k in sorted({k for k in list(old_props) + list(new_props) if k.startswith("title_block.")})
          if old_props.get(k) != new_props.get(k)]
    if tb:
        details["title_block"] = tb
    return details


def _summary(details: dict, old, new) -> str:
    """The one-line summary of a change, for `kb.py whats-new`: the title-block changes, new messages, lines added
    and removed (and in which parts), and the first format changes ('title block revision B -> C; 12 lines added, 3
    removed (p.2)').

    When none of those changed, it says why the file still counts as changed: saved again with the same content (same
    SHA-256), too much text to compare (the old version's text wasn't kept), or a different file with the same text.
    `old` is the stored earlier version, `new` the file's row now. At most 1,000 characters."""
    bits = []
    if details.get("title_block"):
        bits.append("title block " + ", ".join(details["title_block"][:3]))
    if details.get("messages"):
        bits.append(f"{details['messages']:,} new message{'s' if details['messages'] != 1 else ''}")
    text = details.get("text")
    if text:
        where = text["parts_changed"][:3] + [f"new {p}" for p in text["parts_added"][:2]]
        bits.append(f"{text['added']:,} line{'s' if text['added'] != 1 else ''} added, {text['removed']:,} removed"
                    + (f" ({', '.join(where)})" if where else ""))
    bits += details.get("format", [])[:3]
    if not bits:
        if old["sha256"] and new["sha256"] and old["sha256"] == new["sha256"]:
            bits.append("saved again, same content")
        elif old["text"] is None and old["status"] in ("done", "partial"):
            bits.append(f"changed (too much text to compare); size {old['size'] or 0:,} -> {new['size'] or 0:,} bytes")
        else:
            bits.append(f"content changed, same text; size {old['size'] or 0:,} -> {new['size'] or 0:,} bytes")
    return "; ".join(bits)[:1000]


def _insert(store, file_id: str, path: str, change: str, mtime: str | None, summary: str, details: dict | None = None,
            old_path: str | None = None, old_sha: str | None = None, new_sha: str | None = None) -> None:
    """Record one change of a file (added, changed, removed, moved, restored) in file_changes, seen now; `details`
    is stored as JSON. Doesn't commit."""
    store.query("INSERT INTO file_changes(file_id, path, change, seen, mtime, old_path, old_sha256, new_sha256, "
                "summary, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (file_id, path, change, projectdb.js_now(), mtime, old_path, old_sha, new_sha, summary,
                 json.dumps(details, ensure_ascii=False) if details else None))


def after_read(store, file_id: str, added: bool) -> None:
    """Once a top-level file of an update has been read: compare it with its saved version and record the change
    (then delete the saved version), or record it as added. Commits."""
    new = store.query("SELECT id, path, kind, size, mtime, sha256, status, summary FROM files WHERE id = ?",
                      (file_id,))
    if not new or new[0]["status"] in ("pending", "running"):
        return
    new = new[0]
    old = store.query("SELECT * FROM file_versions WHERE file_id = ?", (file_id,))
    if old:
        old = old[0]
        old_parts = json.loads(zlib.decompress(old["text"])) if old["text"] is not None else None
        new_parts = store.get_text(file_id) if old_parts is not None else None
        new_props = {k: v for k, v in store.props(file_id).items()
                     if k in PROFILE_KEYS or k.startswith("title_block.")}
        details = compare(old_parts, new_parts or [], json.loads(old["props"] or "{}"), new_props)
        inside = store.query("SELECT count(*) AS n FROM files WHERE root_id = ? AND id != ?",
                             (file_id, file_id))[0]["n"]
        if new["kind"] == "mailbox" and inside > (old["inside"] or 0):
            details["messages"] = inside - (old["inside"] or 0)
        _insert(store, file_id, new["path"], "changed", new["mtime"], _summary(details, old, new), details,
                old_sha=old["sha256"], new_sha=new["sha256"])
        store.query("DELETE FROM file_versions WHERE file_id = ?", (file_id,))
    elif added:
        _insert(store, file_id, new["path"], "added", new["mtime"], new["summary"] or new["status"],
                new_sha=new["sha256"])
    store.commit()


def mark_gone(store, seen: set[str], skip: set[str]) -> tuple[int, int]:
    """After the walk of an update: record the job folder's top-level files that are no longer there (removed; their
    knowledge stays, with the detail `gone`), and files noticed as removed earlier that are back (restored). Files in
    folders left out with --skip aren't counted as removed. Returns (removed, restored). Commits."""
    rows = store.query(f"SELECT id, path, mtime, sha256, summary, status FROM files WHERE depth = 0 AND status != "
                       f"'ignored' AND {projectdb.on_drive_only()}")
    gone_now = {r["file_id"] for r in store.query("SELECT file_id FROM props WHERE key = 'gone'")}
    restored = 0
    for r in rows:
        if r["id"] in seen and r["id"] in gone_now:
            store.query("DELETE FROM props WHERE file_id = ? AND key = 'gone'", (r["id"],))
            _insert(store, r["id"], r["path"], "restored", r["mtime"], "back in the job folder", new_sha=r["sha256"])
            restored += 1

    def left_out(path: str) -> bool:
        """True for a path inside a folder left out with --skip."""
        lower = path.lower()
        return any(lower.startswith(s + "\\") for s in skip)

    missing = [r for r in rows if r["id"] not in seen and r["id"] not in gone_now and not left_out(r["path"])]
    # Not the files removed earlier: counted, a job that lost half its files over the years recorded no removal again.
    known = len([r for r in rows if not left_out(r["path"]) and (r["id"] in seen or r["id"] not in gone_now)])
    if missing and len(seen) < GONE_SAFETY * known:
        log.warning("Only %d of the %d files known from the last run were found: is the drive connected and the job "
                    "folder right? Nothing is marked as removed this time.", len(seen), known)
        store.commit()
        return 0, restored
    when = projectdb.js_now()
    for r in missing:
        store.query("INSERT INTO props(file_id, key, value) VALUES (?, 'gone', ?)", (r["id"], when))
        _insert(store, r["id"], r["path"], "removed", r["mtime"], f"no longer in the job folder (was: "
                f"{r['summary'] or r['status']})"[:1000], old_sha=r["sha256"])
    store.commit()
    return len(missing), restored


def mark_folder_removed(store, prefix: str, folder: str) -> int:
    """One of the job's extra folders is no longer read (`run --remove-folder`): its top-level files (paths starting
    with `prefix`) are recorded as removed, their knowledge kept (props `gone`), as mark_gone does for files no longer
    in the job folder. Returns how many. Commits."""
    rows = store.query("SELECT id, path, mtime, sha256, summary, status FROM files WHERE depth = 0 AND status != "
                       "'ignored' AND substr(path, 1, ?) = ? AND id NOT IN (SELECT file_id FROM props WHERE key = "
                       "'gone')", (len(prefix), prefix))
    when = projectdb.js_now()
    for r in rows:
        store.query("INSERT INTO props(file_id, key, value) VALUES (?, 'gone', ?)", (r["id"], when))
        _insert(store, r["id"], r["path"], "removed", r["mtime"], f"the job's folder {folder} is no longer read (was: "
                f"{r['summary'] or r['status']})"[:1000], old_sha=r["sha256"])
    store.commit()
    return len(rows)


def find_moves(store, since: str) -> int:
    """Pair this update's removed files with its added ones: the added row becomes `moved` (old_path = where it was)
    and the removed row is dropped. Returns how many. Commits.

    First by content (same SHA-256: moved or renamed, unchanged). Then, for what is left, by name: a removed file
    and an added one with the same file name and kind, each the only one of that name among this update's removals
    and additions, are taken as the same file edited and moved, unless their text shows two different documents that
    share a name ('notes.txt'). Last, by text: of what is still left, a removed and
    an added file of the same kind whose stored text is at least SAME_TEXT alike (and each other's best match) are
    the same file edited, renamed and moved. The new version is compared with what is stored about the old one (its
    knowledge is kept), as for a file changed in place."""
    # Not the empty fingerprint: every empty file has it, so two different empty files would make a "move".
    removed = store.query("SELECT id, file_id, path, old_sha256 FROM file_changes WHERE change = 'removed' AND "
                          "seen >= ? AND old_sha256 IS NOT NULL AND old_sha256 != ?", (since, EMPTY_SHA256))
    moved = 0
    left = []
    for r in removed:
        added = store.query("SELECT id, path FROM file_changes WHERE change = 'added' AND seen >= ? AND "
                            "new_sha256 = ? ORDER BY id LIMIT 1", (since, r["old_sha256"]))
        if added:
            store.query("UPDATE file_changes SET change = 'moved', old_path = ?, summary = ? WHERE id = ?",
                        (r["path"], f"moved from {r['path']}", added[0]["id"]))
            store.query("DELETE FROM file_changes WHERE id = ?", (r["id"],))
            new_id = store.query("SELECT file_id FROM file_changes WHERE id = ?", (added[0]["id"],))[0]["file_id"]
            adopt(store, r["file_id"], new_id)
            moved += 1
        else:
            left.append(r)

    def name(path: str) -> str:
        """A path's file name, in lower case."""
        return path.rsplit("\\", 1)[-1].lower()

    added = store.query("SELECT c.id, c.file_id, c.path, f.kind FROM file_changes c JOIN files f ON f.id = c.file_id "
                        "WHERE c.change = 'added' AND c.seen >= ?", (since,))
    added_names: dict[str, list] = {}
    for a in added:
        added_names.setdefault(name(a["path"]), []).append(a)
    removed_names: dict[str, int] = {}
    for r in left:
        removed_names[name(r["path"])] = removed_names.get(name(r["path"]), 0) + 1
    for r in left:
        candidates = added_names.get(name(r["path"]), [])
        old = store.query("SELECT kind, size, sha256, status, summary FROM files WHERE id = ?", (r["file_id"],))
        if len(candidates) != 1 or removed_names[name(r["path"])] != 1 or not old or \
                candidates[0]["kind"] != old[0]["kind"] or _different_text(store, r["file_id"], candidates[0]["file_id"]):
            continue
        _moved_and_changed(store, r, candidates[0], old[0], "")
        moved += 1
    moved += _pair_by_text(store, since)
    store.commit()
    return moved


# How alike (estimated share of shared word groups, _alike) two files' stored text must be for a removed
# and an added file of the same kind to be taken as one file edited, renamed and moved.
SAME_TEXT = 0.6
# Below this, two files with one name are different documents, however much one might have been edited.
DIFFERENT_TEXT = 0.1


def _text_sketch(store, file_id):
    """What _alike compares of a file: its text sketch (intel._sketch), its number of words, and for a short text its
    three-word runs. None when it has fewer than 20 words: too little to tell two files apart."""
    from .intel import _sketch

    text = " ".join(body for _label, body in store.get_text(file_id))
    if len(text.split()) < 20:
        return None
    words = re.findall(r"\w+", text.lower())
    threes = {tuple(words[i:i + 3]) for i in range(len(words) - 2)} if len(words) < 300 else set()
    return _sketch(text), len(words), threes


def _alike(old, new) -> float:
    """The estimated share of text two files (_text_sketch) have in common, 0.0 to 1.0.

    A sketch holds five-word runs for a text of 30 words or more and three-word runs for a shorter one, so a memo of
    26 words that a line made 31 shared nothing with itself: such a pair is compared by the three-word runs of both.

    >>> memo = [("the pipe class at MH-3 is III " * 3).split()[i:i + 3] for i in range(19)]
    >>> threes = {tuple(run) for run in memo}
    >>> _alike(({1}, 26, threes), ({2}, 31, threes)), _alike(({1}, 40, threes), ({2}, 31, threes))
    (1.0, 0.0)
    """
    from .intel import _similarity

    if (old[1] < 30) != (new[1] < 30):
        return len(old[2] & new[2]) / max(1, len(old[2] | new[2]))
    return _similarity(old[0], new[0])


def _different_text(store, old_id: str, new_id: str) -> bool:
    """Whether both files have enough text to tell, and it shows two different documents."""
    old, new = _text_sketch(store, old_id), _text_sketch(store, new_id)
    return bool(old and new) and _alike(old, new) < DIFFERENT_TEXT


def _pair_by_text(store, since: str) -> int:
    """find_moves' last pass: this update's removed and added files still unpaired, matched by their stored text."""
    removed = store.query("SELECT c.id, c.file_id, c.path, f.kind FROM file_changes c JOIN files f ON f.id = c.file_id "
                          "WHERE c.change = 'removed' AND c.seen >= ?", (since,))
    added = store.query("SELECT c.id, c.file_id, c.path, f.kind FROM file_changes c JOIN files f ON f.id = c.file_id "
                        "WHERE c.change = 'added' AND c.seen >= ?", (since,))
    if not removed or not added or len(removed) * len(added) > 250_000:   # a reorganised folder: names did the work
        return 0

    old_sketch = {r["id"]: _text_sketch(store, r["file_id"]) for r in removed}
    new_sketch = {a["id"]: _text_sketch(store, a["file_id"]) for a in added}
    scores = []
    for r in removed:
        for a in added:
            if r["kind"] == a["kind"] and old_sketch[r["id"]] and new_sketch[a["id"]]:
                alike = _alike(old_sketch[r["id"]], new_sketch[a["id"]])
                if alike >= SAME_TEXT:
                    scores.append((alike, r, a))
    paired, taken = 0, set()
    for alike, r, a in sorted(scores, key=lambda x: -x[0]):   # best first: each one's best match
        if r["id"] in taken or a["id"] in taken:
            continue
        taken |= {r["id"], a["id"]}
        old = store.query("SELECT kind, size, sha256, status, summary FROM files WHERE id = ?", (r["file_id"],))
        if old:
            _moved_and_changed(store, r, a, old[0], f" (renamed; {round(alike * 100)}% the same text)")
            paired += 1
    return paired


def _moved_and_changed(store, r, a, old, how: str) -> None:
    """Record the added row `a` as removed row `r`'s file, moved and changed: compared with what is stored about the
    old version, the removed row dropped, the old version pointing to the new one (moved_to)."""
    new = store.query("SELECT size, sha256 FROM files WHERE id = ?", (a["file_id"],))[0]
    keep = lambda fid: {k: v for k, v in store.props(fid).items()  # noqa: E731
                        if k in PROFILE_KEYS or k.startswith("title_block.")}
    details = compare(store.get_text(r["file_id"]), store.get_text(a["file_id"]), keep(r["file_id"]),
                      keep(a["file_id"]))
    was = dict(old) | {"text": b"" if old["status"] in ("done", "partial") else None}
    said = _summary(details, was, dict(new))
    store.query("UPDATE file_changes SET change = 'moved', old_path = ?, old_sha256 = ?, summary = ?, details = ? "
                "WHERE id = ?", (r["path"], old["sha256"], f"moved from {r['path']}{how} and changed: {said}"[:1000],
                                 json.dumps(details, ensure_ascii=False) if details else None, a["id"]))
    store.query("DELETE FROM file_changes WHERE id = ?", (r["id"],))
    # The old version keeps what was known about it (it was a different version); it points to the new one.
    store.query("INSERT INTO props(file_id, key, value) VALUES (?, 'moved_to', ?)", (r["file_id"], a["file_id"]))


def adopt(store, old_id: str, new_id: str) -> None:
    """A file moved or renamed without changing: what is known about it moves to its new path, so searches, the
    timeline and the reports show where it is now. Its text, details, references and the files found inside it go to
    the new row, which takes the old one's status and reader; files that duplicated it point to the new one; the
    analyzer's own facts, summaries and questions cite the new id. Other tools' notes are theirs to change (suite
    rule), so they keep the old id: the old row stays (marked `gone`, a duplicate of the new one) with the detail
    `moved_to` = the new id, which every tool follows. A file that couldn't be read at its old place (a time-out, a
    program missing then) and was at its new one keeps its new reading. The caller commits."""
    old = store.query("SELECT * FROM files WHERE id = ?", (old_id,))
    new = store.query("SELECT path, status FROM files WHERE id = ?", (new_id,))
    if not old or not new:
        return
    old, new_path = old[0], new[0]["path"]
    if new[0]["status"] in ("done", "partial") and old["status"] not in ("done", "partial", "duplicate"):
        _point_to(store, old_id, new_id, new_path)
        return
    with store.lock:
        store._flush_text()
        db = store.db
        db.execute("UPDATE files SET kind = ?, status = ?, reader = ?, chars = ?, summary = ?, doc_date = ?, "
                   "author = ?, error = ?, duplicate_of = ? WHERE id = ?",
                   (old["kind"], old["status"], old["reader"], old["chars"], old["summary"], old["doc_date"],
                    old["author"], old["error"], old["duplicate_of"], new_id))
        for table in ("text_blocks", "text_parts"):
            db.execute(f"UPDATE {table} SET file_id = ? WHERE file_id = ?", (new_id, old_id))
        db.execute("DELETE FROM props WHERE file_id = ?", (new_id,))
        db.execute("UPDATE props SET file_id = ? WHERE file_id = ? AND key NOT IN ('gone', 'moved_to')", (new_id, old_id))
        db.execute("INSERT INTO props(file_id, key, value) VALUES (?, 'moved_to', ?)", (old_id, new_id))
        db.execute("UPDATE refs SET file_id = ? WHERE file_id = ?", (new_id, old_id))
        db.execute("UPDATE refs SET root_id = ? WHERE root_id = ?", (new_id, old_id))
        db.execute("UPDATE refs SET target_id = ? WHERE target_id = ?", (new_id, old_id))
        # Files found inside it (emails of a mailbox, members of an archive): their paths start with the new one now.
        db.execute("UPDATE files SET path = ? || substr(path, ?), root_id = ? WHERE root_id = ? AND id != ?",
                   (new_path, len(old["path"]) + 1, new_id, old_id, old_id))
        db.execute("UPDATE files SET parent_id = ? WHERE parent_id = ?", (new_id, old_id))
        db.execute("UPDATE files SET duplicate_of = ? WHERE duplicate_of = ? AND id != ?", (new_id, old_id, new_id))
        db.execute("UPDATE files SET status = 'duplicate', duplicate_of = ?, chars = NULL WHERE id = ?",
                   (old["duplicate_of"] or new_id, old_id))
        _cite_new_place(db, old_id, new_id, new_path)


def _cite_new_place(db, old_id: str, new_id: str, new_path: str) -> None:
    """The analyzer's own summaries, facts and questions about a moved file cite its new id and path."""
    db.execute("UPDATE summaries SET file_id = ? WHERE file_id = ? AND tool = 'project-analyzer'", (new_id, old_id))
    for table in ("facts", "questions"):
        for row in db.execute(f"SELECT id, sources FROM {table} WHERE tool = 'project-analyzer' AND sources LIKE ?",
                              (f'%{old_id}%',)).fetchall():
            sources = json.loads(row["sources"] or "[]")
            for source in sources:
                if isinstance(source, dict) and source.get("file") == old_id:
                    source["file"], source["path"] = new_id, new_path
            db.execute(f"UPDATE {table} SET sources = ? WHERE id = ?", (json.dumps(sources), row["id"]))


def _point_to(store, old_id: str, new_id: str, new_path: str) -> None:
    """adopt for a file that was only read at its new place: the new row keeps what its reading found, and the old one
    becomes a duplicate pointing there (moved_to). Taken over like any other, the old failure replaced a good reading,
    and the file was never read again."""
    with store.lock:
        db = store.db
        store._forget_text(old_id)
        db.execute("DELETE FROM refs WHERE file_id = ?", (old_id,))
        db.execute("INSERT INTO props(file_id, key, value) VALUES (?, 'moved_to', ?)", (old_id, new_id))
        db.execute("UPDATE refs SET target_id = ? WHERE target_id = ?", (new_id, old_id))
        db.execute("UPDATE files SET duplicate_of = ? WHERE duplicate_of = ? AND id != ?", (new_id, old_id, new_id))
        db.execute("UPDATE files SET status = 'duplicate', duplicate_of = ?, chars = NULL WHERE id = ?", (new_id, old_id))
        _cite_new_place(db, old_id, new_id, new_path)


def since_last(store, since: str) -> dict[str, int]:
    """This update's changes counted by kind, e.g. {"added": 12, "changed": 3, "removed": 1}."""
    return {r["change"]: r["n"] for r in store.query(
        "SELECT change, count(*) AS n FROM file_changes WHERE seen >= ? GROUP BY change", (since,))}


def whats_new(store, since: str | None = None, limit: int = 500) -> list[dict]:
    """The recorded changes, newest first (since a time or date, when given)."""
    rows = store.query("SELECT file_id, path, change, seen, mtime, old_path, summary, details FROM file_changes "
                       + ("WHERE seen >= ? " if since else "") + "ORDER BY seen DESC, id DESC LIMIT ?",
                       ((since, limit) if since else (limit,)))
    return [dict(r) | {"details": json.loads(r["details"]) if r["details"] else None} for r in rows]


def events(store) -> list[tuple]:
    """Timeline events of kind 'file change' for changed, removed, moved and restored files (an added file is on the
    timeline already, by its own date). Dated by the file's modified time, a removal by when it was noticed."""
    out = []
    try:
        rows = store.query("SELECT file_id, path, change, seen, mtime, summary FROM file_changes WHERE change != "
                           "'added'")
    except Exception:  # noqa: BLE001 - a database from before this table existed
        return out
    for r in rows:
        day = ((r["seen"] if r["change"] == "removed" else r["mtime"]) or r["seen"] or "")[:10]
        name = r["path"].rsplit("\\", 1)[-1]
        out.append((day, "day", "file change", "medium", f"{name} {r['change']}: {r['summary'] or ''}"[:500],
                    r["file_id"], ""))
    return out
