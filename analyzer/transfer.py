"""Moving a project's knowledge between computers, and combining one person's knowledge with another's.

Everything the suite knows about a job is one file, the project database (<shared>\\projects\\<slug>.db), so:

    kb.py export --project NAME --to E:\\Handover\\ElmSt.db [--no-text] [--by NAME] [--note TEXT]
        A consistent snapshot of the database (SQLite VACUUM INTO: compact, safe while another program writes). It
        holds every file's text (compressed), details, references, the automatic connections and every tool's facts.
        --no-text leaves the files' text out (much smaller; facts, summaries and the file list stay).

    kb.py import-package E:\\Handover\\ElmSt.db [--source F:\\Jobs\\ElmSt] [--project NAME]
        Puts a package in place as this computer's database of the job (<shared>\\projects\\<slug>.db). Refused when
        this computer already has one for the job: merge it instead. The imported database gets its own identity
        (both sides keep adding facts with the same fact-N numbers, so merges must tell them apart).

    kb.py merge --project NAME FROM
        Adds the knowledge in FROM (a package, or another database file) to this job's database, e.g. a manager's
        knowledge into an employee's: facts (of every tool), summaries, answers and standing rules. Nothing of the
        receiver's is removed or overwritten; nothing is duplicated; every merged entry records whose it was; merging
        the same package again adds nothing.

How a merge matches files
-------------------------
Facts and summaries cite files by id. Two analyses of the same job give the same ids when the copies have the same
folder layout (ids come from paths relative to the job folder). Otherwise files are matched by path, then by content
fingerprint (SHA-256). A source that matches no file here is kept, marked "missing_here", so nothing is lost.

What is merged
--------------
- Facts: a statement already here (same text) gets the new sources, topics and "key" mark when it is the same tool's
  fact (`confirmed_by` names who confirmed it); a new statement is added with a new id, keeping its tool and an
  "origin" (whose it was, from which database, its id there). Corrections and contradictions are re-pointed.
- Summaries: added for files that have none here (the receiver's own summary always wins).
- Questions: new ones added; an open question here that they answered gets their answer.
- Rules (standing rules for the job): added when new.
- Every merge is recorded in the `merges` table.

Packages hold the job's data: treat them like the job's files. They're refused inside the analyzer's own folder, so
they can never end up in its Git repository. Like everything the analyzer writes, a package can't be written to a
network drive (readonly.py refuses it): write it on this computer, then copy it by hand.

Used by kb.py's export, import-package and merge commands; it touches databases only, never a job's files.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import sqlite3
from pathlib import Path

from . import projectdb, readonly
from .knowledge import Knowledge, KnowledgeError, now, one_line

REPO = Path(__file__).resolve().parent.parent


class TransferError(KnowledgeError):
    """A package or merge refused, the message saying why (a place it can't go, a file that isn't a project
    database, a package from a newer suite tool...)."""
    pass


def _who(by: str | None) -> str:
    """Who is exporting / merging: --by, else the Windows user name."""
    return one_line(by or os.environ.get("USERNAME") or os.environ.get("USER") or "unknown")


def _refuse_bad_place(path: Path, what: str) -> None:
    """Refuse to write `what` (a package, a project database) inside this repository or inside the job folder:
    it holds the job's data, and the job folder is only ever read."""
    if readonly.inside(path, REPO):
        raise TransferError(f"{what} holds the job's data, so it can't go inside the analyzer's own folder ({REPO}).")
    if readonly.is_protected(path):
        raise TransferError(f"{what} can't go inside the job folder: Project Analyzer only reads it.")
    where = readonly.network_location(path)
    if where:
        raise TransferError(f"{what} can't go on a network drive ({where}): Project Analyzer never writes to one. "
                            "Write it on this computer, then copy it there yourself.")


# --- export ---------------------------------------------------------------------------------------------------------


def export_package(kb: Knowledge, to: Path, by: str | None = None, note: str | None = None,
                   with_text: bool = True) -> dict:
    """Write a snapshot of the job's database to `to` (any name; .db is usual). Returns what's in it.

    The snapshot is written under a temporary name and renamed at the end, so an interrupted export never leaves a
    half-written package. Its meta records exported_by, exported_at and the note.
    """
    project = kb.require_project()
    to = Path(to)
    _refuse_bad_place(to, "A package")
    if to.resolve() == Path(kb.store.path).resolve():
        raise TransferError("That is the database itself; export to another file.")
    to.parent.mkdir(parents=True, exist_ok=True)
    tmp = to.with_name(to.name + ".partial")
    tmp.unlink(missing_ok=True)
    with kb.store.lock:
        kb.db.commit()
        kb.db.execute("VACUUM INTO ?", (str(tmp),))
    snap = sqlite3.connect(str(tmp))
    try:
        with snap:
            if not with_text:
                snap.execute("DELETE FROM text_parts")
                snap.execute("DELETE FROM text_blocks")
                snap.execute("DROP TABLE IF EXISTS intel_scan")  # the kept scans hold emails' bodies (scan.py)
                snap.execute("DROP TABLE text_search")
                snap.executescript("CREATE VIRTUAL TABLE text_search USING fts5(body, content='', contentless_delete=1, "
                                   "tokenize='unicode61 remove_diacritics 2');")
            for key, value in {"exported_by": _who(by), "exported_at": now(), "export_note": one_line(note or ""),
                               # Passed on again, a package without its text still has none (intel.text_left_out).
                               "export_has_text": "yes" if with_text and kb.store.get_meta("export_has_text") != "no"
                               else "no"}.items():
                snap.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))
        snap.execute("VACUUM")
        counts = {t: snap.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("files", "facts", "summaries", "questions", "rules")}
    finally:
        snap.close()
    os.replace(tmp, to)
    return {"package": str(to), "project": project["name"], "exported_by": _who(by), "counts": counts,
            "size": to.stat().st_size, "with_text": with_text}


# --- import ---------------------------------------------------------------------------------------------------------


def _open_readonly(path: Path) -> sqlite3.Connection:
    """Another database, opened read-only (a merge never changes it). On a network drive it is opened immutable, so
    nothing at all is written beside it there (a read-only open can still create the -shm of a WAL database)."""
    if not Path(path).is_file():
        raise TransferError(f"{path} isn't a file.")
    immutable = "&immutable=1" if readonly.network_location(path) else ""
    db = sqlite3.connect(projectdb.readonly_uri(path) + immutable, uri=True)
    db.row_factory = sqlite3.Row
    try:
        version = db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    except sqlite3.DatabaseError as error:
        db.close()
        raise TransferError(f"{path} isn't a project database ({error}).") from error
    if not version:
        db.close()
        raise TransferError(f"{path} isn't a project database.")
    if int(version[0]) > projectdb.SCHEMA_VERSION:
        db.close()
        raise TransferError("This package was made by a newer suite tool; update Project Analyzer first.")
    return db


def import_package(package: Path, source: str | None = None, name: str | None = None,
                   shared: Path | None = None) -> dict:
    """Put a package in place as this computer's database of its job. Returns {"db", "project", "files", "source"}.

    source: where the job's files are on this computer (meta.source_root); kept as it was when not given.
    name:   the job's name here (default: the package's project name); decides <shared>\\projects\\<slug>.db.
    """
    incoming = _open_readonly(package)
    try:
        meta = {r["key"]: r["value"] for r in incoming.execute("SELECT key, value FROM meta")}
        files = incoming.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    finally:
        incoming.close()
    name = name or meta.get("project_name") or Path(package).stem
    dest = projectdb.db_path(name, shared)
    _refuse_bad_place(dest, "A project database")
    if dest.exists():
        raise TransferError(f"This computer already has a database for '{name}' ({dest}): merge the package into it "
                            "with `kb.py merge` instead.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".partial")
    shutil.copyfile(package, tmp)
    db = sqlite3.connect(str(tmp))
    try:
        with db:
            for key, value in {"project_name": name, "project_id": secrets.token_hex(6),
                               "imported_from": json.dumps({"package": Path(package).name,
                                                            "exported_by": meta.get("exported_by"),
                                                            "knowledge_id": meta.get("project_id"), "at": now()}),
                               **({"source_root": str(Path(source).resolve())} if source else {})}.items():
                db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))
    finally:
        db.close()
    os.replace(tmp, dest)
    return {"db": str(dest), "project": name, "files": files, "source": source or meta.get("source_root")}


# --- merge ----------------------------------------------------------------------------------------------------------


class FileMatcher:
    """Finds, for a file cited in someone else's database, the same file here: same id, else same path, else same
    content (SHA-256). None when the file isn't here."""

    def __init__(self, kb: Knowledge, theirs: dict[str, dict]):
        """Index this database's files by id, path and SHA-256 (for a hash shared by several: a file with status done
        first, then the least deep). `theirs`: their files rows by id."""
        self.theirs = theirs
        rows = kb.store.query("SELECT id, path, sha256, depth, status FROM files")
        self.ids = {r["id"]: r["path"] for r in rows}
        self.by_path = {r["path"].lower(): r["id"] for r in rows}
        self.by_sha: dict[str, str] = {}
        for r in sorted(rows, key=lambda r: (r["status"] != "done", r["depth"])):
            if r["sha256"] and r["sha256"] not in self.by_sha:
                self.by_sha[r["sha256"]] = r["id"]

    def match(self, file_id: str, path: str | None = None) -> str | None:
        """This database's id for their file `file_id` (cited at `path`): the same id, else the same path (any case),
        else the same content; None when the file isn't here."""
        if file_id in self.ids:
            return file_id
        info = self.theirs.get(file_id, {})
        for p in (path, info.get("path")):
            if p and p.lower() in self.by_path:
                return self.by_path[p.lower()]
        sha = info.get("sha256")
        return self.by_sha.get(sha) if sha else None

    def source(self, s: dict) -> dict:
        """One of their sources, rewritten for this database (a file here, or marked missing_here)."""
        out = dict(s)
        ref = s.get("file", "")
        if ref == "user" or ":" in ref:
            return out  # not a file in the database: kept as it is
        mine = self.match(ref, s.get("path"))
        if mine:
            out["file"], out["path"] = mine, self.ids[mine]
            out.pop("missing_here", None)
        else:
            out["missing_here"] = True
        return out


def _origin_of(entry: dict, origin: dict) -> dict:
    """Where an entry came from; an entry they had merged from a third person keeps that person's name."""
    first = json.loads(entry["origin"]) if entry.get("origin") else {}
    out = {"by": first.get("by") or origin["by"], "via": origin["by"] if first.get("by") else None,
           "knowledge_id": first.get("knowledge_id") or origin["knowledge_id"], "id": first.get("id") or entry.get("id"),
           "added": first.get("added") or entry.get("added")}
    return {k: v for k, v in out.items() if v}


def merge(kb: Knowledge, from_path: Path, by: str | None = None) -> dict:
    """Add the knowledge in `from_path` (a package or another database) to this job's database.

    by: whose knowledge it is (default: who exported the package; else the Windows user name). Returns counts per
    kind of entry: added, merged into an existing one, already here, not matched to a file here.
    """
    if Path(from_path).resolve() == Path(kb.store.path).resolve():
        raise TransferError("That is this same database; nothing to merge.")
    if not kb.project():
        raise TransferError("Name this job first (`kb.py init --project NAME`), or import the package instead.")
    incoming = _open_readonly(from_path)
    try:
        meta = {r["key"]: r["value"] for r in incoming.execute("SELECT key, value FROM meta")}
        theirs = {r["id"]: dict(r) for r in incoming.execute("SELECT id, path, sha256 FROM files")}
        their_facts = [dict(r) for r in incoming.execute(
            "SELECT * FROM facts WHERE retired IS NULL ORDER BY added, CAST(SUBSTR(id, 6) AS INTEGER)")]
        their_summaries = {}
        for r in incoming.execute("SELECT s.*, f.path FROM summaries s LEFT JOIN files f ON f.id = s.file_id ORDER BY s.id"):
            their_summaries[r["file_id"]] = dict(r)
        their_questions = [dict(r) for r in incoming.execute("SELECT * FROM questions ORDER BY added")]
        their_rules = [dict(r) for r in incoming.execute("SELECT * FROM rules WHERE retired IS NULL ORDER BY added")]
    finally:
        incoming.close()
    who = _who(by or meta.get("exported_by"))
    origin = {"by": who, "knowledge_id": meta.get("project_id")}
    files = FileMatcher(kb, theirs)
    counts: dict[str, int] = {}

    def count(key: str, n: int = 1) -> None:
        """Add `n` to what the merge reports under `key`."""
        counts[key] = counts.get(key, 0) + n

    mine_id = kb.store.get_meta("project_id")
    dropped = _removed_here(kb, "rules", mine_id)
    for rule in their_rules:
        o = _origin_of(rule, origin)
        if (o.get("knowledge_id"), o.get("id")) in dropped:
            count("rules removed here before (left out)")
            continue
        action, _ = kb.add_preference(rule["rule"], extra={"origin": _origin_of(rule, origin)})
        count("rules " + ("added" if action == "added" else "already here"))
    _merge_facts(kb, their_facts, origin, files, count)
    summarized = set(kb.summaries())
    for their_file, s in their_summaries.items():
        here = files.match(their_file, s.get("path"))
        if not here:
            count("summaries of files not in this database")
        elif here in summarized:
            count("summaries already here (yours kept)")
        else:
            kb.add_summary(here, s["summary"], json.loads(s["points"] or "[]"), json.loads(s["people"] or "[]"),
                           json.loads(s["dates"] or "[]"), origin=_origin_of(s, origin), file_id=here)
            summarized.add(here)
            count("summaries added")
    mine = {q["question"].lower(): q for q in kb.questions()}
    for q in their_questions:
        existing = mine.get(q["question"].lower())
        if existing:
            if existing.get("status") == "open" and q["status"] == "answered":
                kb.answer_question(existing["id"], q["answer"] or "", by=who)
                count("questions answered by them")
            else:
                count("questions already here")
            continue
        _, asked = kb.add_question(q["question"], json.loads(q["topics"] or "[]"),
                                   resolved=[files.source(s) for s in json.loads(q["sources"] or "[]")],
                                   origin=_origin_of(q, origin))
        if q["status"] == "answered":
            kb.answer_question(asked["id"], q["answer"] or "", by=who)
        mine[q["question"].lower()] = {**asked, "status": q["status"]}
        count("questions added")
    with kb._write():
        kb.db.execute("INSERT INTO merges(at, source, by, knowledge_id, counts) VALUES (?, ?, ?, ?, ?)",
                      (now(), Path(from_path).name, who, origin["knowledge_id"], json.dumps(counts)))
    return counts


def _removed_here(kb: Knowledge, table: str, mine_id: str | None) -> set[tuple]:
    """(knowledge id, id) of the `table` ("facts" or "rules") entries removed (retired) here: a package that still holds
    one, theirs or ours come back, must not bring it back on every merge."""
    out = set()
    for r in kb.store.query(f"SELECT id, origin FROM {table} WHERE retired IS NOT NULL"):
        origin = json.loads(r["origin"]) if r["origin"] else {"knowledge_id": mine_id, "id": r["id"]}
        if origin.get("knowledge_id") and origin.get("id"):
            out.add((origin["knowledge_id"], origin["id"]))
    return out


def _merge_facts(kb: Knowledge, their_facts: list[dict], origin: dict, files: FileMatcher, count) -> None:
    """Facts of every tool: matched by origin (merged before) or text; new ones added with their tool and origin;
    supersedes / conflicts_with re-pointed at the facts here. One removed here before stays removed."""
    mine_id = kb.store.get_meta("project_id")
    dropped = _removed_here(kb, "facts", mine_id)
    mine = kb.facts()
    by_text = {f["fact"].lower(): f for f in mine}
    by_origin = {(mine_id, f["id"]): f for f in mine if mine_id and not f.get("origin")}   # ours, come back in their package
    by_origin |= {(f["origin"].get("knowledge_id"), f["origin"].get("id")): f for f in mine if f.get("origin")}
    id_map: dict[str, str] = {}
    added: list[tuple[str, dict]] = []
    corrected: list[tuple[str, dict]] = []   # facts both have, which only theirs says supersede another
    with kb._write():
        for f in their_facts:
            o = _origin_of(f, origin)
            if (o.get("knowledge_id"), o.get("id")) in dropped:
                count("facts removed here before (left out)")
                continue
            sources = [files.source(s) for s in json.loads(f["sources"] or "[]")]
            existing = by_origin.get((o.get("knowledge_id"), o.get("id"))) or by_text.get(f["fact"].lower())
            if existing:
                id_map[f["id"]] = existing["id"]
                if existing["tool"] != f["tool"]:
                    count("facts already here (as another tool's)")
                    continue
                if f["supersedes"] and not existing.get("supersedes"):
                    corrected.append((existing["id"], f))
                new_sources = [s for s in sources if s not in existing["sources"] and not s.get("missing_here")]
                new_topics = set(json.loads(f["topics"] or "[]")) - set(existing.get("topics", []))
                if new_sources or new_topics or (f["key"] and not existing.get("key")):
                    existing["sources"] += new_sources
                    existing["topics"] = sorted(set(existing.get("topics", [])) | new_topics, key=str.lower)
                    confirmed = existing.get("confirmed_by", [])
                    if origin["by"] not in confirmed:
                        confirmed.append(origin["by"])
                    kb.db.execute("UPDATE facts SET sources = ?, topics = ?, key = ?, confirmed_by = ?, updated = ? "
                                  "WHERE id = ?", (json.dumps(existing["sources"]),
                                                   json.dumps(existing["topics"], ensure_ascii=False),
                                                   int(bool(f["key"]) or existing.get("key", False)),
                                                   json.dumps(confirmed), now(), existing["id"]))
                    count("facts merged into existing")
                else:
                    count("facts already here")
                continue
            new_id = projectdb.next_id(kb.db, "facts", "fact")
            kb.db.execute(
                "INSERT INTO facts(id, fact, topics, date, confidence, key, sources, tool, author, origin, added) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (new_id, f["fact"], f["topics"] or "[]", f["date"], f["confidence"] or "high", f["key"] or 0,
                 json.dumps(sources), f["tool"], f["author"], json.dumps(o), f["added"] or now()))
            entry = {"id": new_id, "fact": f["fact"], "tool": f["tool"], "sources": sources, "origin": o}
            by_text[f["fact"].lower()] = by_origin[(o.get("knowledge_id"), o.get("id"))] = entry
            id_map[f["id"]] = new_id
            added.append((new_id, f))
            count("facts added")
            unmatched = sum(1 for s in sources if s.get("missing_here"))
            if unmatched:
                count("fact sources not in this database", unmatched)
        for new_id, f in added:
            sup = id_map.get(f["supersedes"]) if f["supersedes"] else None
            conflicts = [id_map[c] for c in json.loads(f["conflicts_with"] or "[]") if id_map.get(c)]
            kb.db.execute("UPDATE facts SET supersedes = ?, conflicts_with = ? WHERE id = ?",
                          (sup if sup != new_id else None, json.dumps([c for c in conflicts if c != new_id]), new_id))
        for fact_id, f in corrected:
            sup = id_map.get(f["supersedes"])
            if sup and not _supersedes(kb, sup, fact_id):
                kb.db.execute("UPDATE facts SET supersedes = ?, updated = ? WHERE id = ?", (sup, now(), fact_id))
                count("facts that now supersede an older one")


def _supersedes(kb: Knowledge, newer: str, older: str) -> bool:
    """True when fact `newer` supersedes `older`, directly or through others (or is the same one): making `older`
    supersede it would strike them both out."""
    seen: set[str] = set()
    while newer and newer not in seen:
        if newer == older:
            return True
        seen.add(newer)
        row = kb.db.execute("SELECT supersedes FROM facts WHERE id = ?", (newer,)).fetchone()
        newer = row[0] if row else None
    return False
