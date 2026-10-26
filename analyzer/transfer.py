"""Moving project knowledge between computers, and combining one person's knowledge with another's.

Three situations, three commands (kb.py):

    kb.py export --out <analysis> --to Package.zip [--full]
        Pack the knowledge into one file. A *knowledge package* (default, small) holds the checked knowledge base, a
        list of every analysed file with its fingerprint (SHA-256), the readable reports, and the job's shared notes
        (Civil 3D MCP / TBC MCP). A *full package* (--full) holds everything: the database, every extracted file,
        previews, the originals found inside archives and emails. It can be large.

    kb.py import-package Package.zip --out <new folder> [--source <where the project files are on this PC>]
        Set up a full package on another computer (or for another person) as a working analysis: everything is
        unpacked into a new folder, the project folder's location is updated, and the job's shared notes are added to
        this computer's shared knowledge folder.

    kb.py merge --out <my analysis> <Package.zip | another analysis folder>
        Add someone else's knowledge to mine, e.g. a manager handing a job to an employee who has analysed their own
        copy of the project. Their facts, file summaries, answers and standing rules are added; mine are kept. Nothing
        is duplicated, every merged entry records who it came from, and merging the same package again adds nothing.

How a merge matches files
-------------------------
Facts and summaries cite files by id. The same project analysed on two computers gives the same ids when the copies
have the same folder layout (ids come from paths relative to the analysed folder). When they don't (one copy is a
folder deeper, or files were renamed), files are matched by their path, then by their content fingerprint. A source
that matches no file in my analysis is kept, marked "not in this analysis", so nothing is lost.

What is merged, and how
-----------------------
- Facts: a statement I already have (same text) gets their sources, topics and "key" flag added; a new statement is
  added with a new id (fact-N continues my numbering) and an "origin" saying whose it was and its id there. Their
  corrections ("supersedes") and contradictions ("conflicts_with") are re-pointed at the right facts here.
- Summaries: theirs are added for files I haven't summarised (so my reading list skips what they already read); mine
  are kept as they are.
- Questions: a new one is added; one I have open that they answered gets their answer (and who gave it).
- Preferences (standing rules): added when I don't have them.
- Shared notes (Civil 3D / TBC): when my analysis is linked to a shared project (kb.py link-shared), their notes for
  the job are added to it (same text = already there), keeping which tool wrote each note.
- Every merge is recorded in knowledge\\project.json ("merges").

Packages hold project data: treat them like the project's files (store them with the job, send them only to people who
work on it). They are refused inside the analyzer's own folder, so they can never end up in its Git repository.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from . import __version__
from .knowledge import Knowledge, KnowledgeError, next_id, now, one_line, read_jsonl, write_atomically, write_jsonl
from .store import Store

PACKAGE_FORMAT = "project-analyzer-package"
FORMAT_VERSION = 1
REPO = Path(__file__).resolve().parent.parent
# Reports worth carrying in a knowledge package (for reading on the other side); the CSVs of every mention are left
# out (they're rebuilt from the analysis and can be large), except the relink map, which other tools use.
INTEL_FILES = ("CHECKS.md", "STORIES.md", "ENTITIES.md", "TIMELINE.md", "THREADS.md", "VERSIONS.md", "AMOUNTS.md",
               "REFERENCES.md", "relink_map.csv", "graph.html", "timeline.html")
KNOWLEDGE_FILES = ("project.json", "preferences.json", "summaries.jsonl", "facts.jsonl", "questions.jsonl",
                   "OVERVIEW.md", "TIMELINE.md", "PEOPLE.md", "ISSUES.md", "INDEX.md")


class TransferError(KnowledgeError):
    pass


def _inside(path: Path, folder: Path) -> bool:
    try:
        return path.resolve().is_relative_to(folder.resolve())
    except (OSError, ValueError):
        return False


def _who(by: str | None) -> str:
    """Who is exporting / merging: --by, else the Windows user name."""
    return one_line(by or os.environ.get("USERNAME") or os.environ.get("USER") or "unknown")


# --- export ---------------------------------------------------------------------------------------------------------


def export_package(kb: Knowledge, to: Path, full: bool = False, by: str | None = None, note: str | None = None) -> dict:
    """Write a package of this analysis to `to` (a .zip). Returns the manifest written into it.

    A knowledge package needs a knowledge base (kb.py init); a full package doesn't. The zip is written to a temporary
    name and renamed at the end, so an interrupted export never leaves a half-written package under the real name.
    """
    to = Path(to)
    if to.suffix.lower() != ".zip":
        to = to.with_suffix(".zip")
    if _inside(to, REPO):
        raise TransferError(f"Packages hold project data, so they can't go inside the analyzer's own folder ({REPO}).")
    if _inside(to, kb.out):
        raise TransferError("Put the package outside the analysis folder it's made from.")
    project = kb.project()
    if not full and not project:
        raise TransferError("No knowledge base to export yet: run `kb.py init` first (or use --full to move the "
                            "whole analysis).")
    if project:
        from .views import build_views

        build_views(kb)  # so the package's views are current
    q = kb.store.query
    manifest = {
        "format": PACKAGE_FORMAT, "format_version": FORMAT_VERSION, "kind": "full" if full else "knowledge",
        "analyzer_version": __version__, "exported_at": now(), "exported_by": _who(by), "note": one_line(note or ""),
        "project": project["name"] if project else None,
        "knowledge_id": kb.identity() if project else None,
        "source": kb.store.get_meta("source"), "copy_status": kb.store.get_meta("copy_status"),
        "original_locations": json.loads(kb.store.get_meta("reference_roots", "[]") or "[]"),
        "counts": {
            "files": q("SELECT COUNT(*) n FROM files")[0]["n"],
            "facts": len(kb.facts()), "summaries": len(kb.summaries()), "questions": len(kb.questions()),
            "preferences": len(kb.preferences()),
        },
        "shared_project": (project or {}).get("shared", {}).get("project"),
    }
    to.parent.mkdir(parents=True, exist_ok=True)
    tmp = to.with_name(to.name + ".partial")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        # Every file's id, path and fingerprint: how the other side matches the files facts and summaries cite.
        inventory = [dict(r) for r in q("SELECT id, path, sha256, kind, depth, status FROM files")]
        z.writestr("inventory.json", json.dumps(inventory, ensure_ascii=False))
        if kb.dir.exists():
            for name in KNOWLEDGE_FILES:
                if (kb.dir / name).exists():
                    z.write(kb.dir / name, f"knowledge/{name}")
        intel = kb.out / "intel"
        for name in (INTEL_FILES if not full else [p.name for p in intel.glob("*") if p.is_file()] if intel.exists() else []):
            if (intel / name).exists():
                z.write(intel / name, f"intel/{name}")
        shared_notes = _add_shared(kb, z)
        if full:
            _add_full(kb, z)
    os.replace(tmp, to)
    manifest["shared_notes"] = shared_notes
    manifest["package"] = str(to)
    manifest["size"] = to.stat().st_size
    return manifest


def _add_shared(kb: Knowledge, z: zipfile.ZipFile) -> int:
    """The job's shared project file and its files folder (except analysis\\, which is regenerated), when linked."""
    from . import shared

    project = kb.project() or {}
    config = project.get("shared")
    if not config:
        return 0
    pf = shared.project_file(config)
    if not pf.exists():
        return 0
    z.write(pf, "shared/project.json")
    folder = pf.with_suffix("")
    if folder.exists():
        for p in folder.rglob("*"):
            rel = p.relative_to(folder)
            if p.is_file() and rel.parts[0].lower() != "analysis":
                z.write(p, "shared/files/" + rel.as_posix())
    return len(json.loads(pf.read_text(encoding="utf-8-sig")).get("notes", []))


def _add_full(kb: Knowledge, z: zipfile.ZipFile) -> None:
    """Everything else of the analysis: a consistent copy of the database (SQLite's backup, so changes still in the
    write-ahead log are included), every file's outputs, and the reports."""
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "analysis.db"
        dst = sqlite3.connect(copy)
        with kb.store.lock:
            kb.store.db.commit()
            kb.store.db.backup(dst)
        dst.close()
        z.write(copy, "analysis.db")
    for name in ("REPORT.md", "inventory.csv", "log.txt"):
        if (kb.out / name).exists():
            z.write(kb.out / name, name)
    files = kb.out / "files"
    if files.exists():
        for p in files.rglob("*"):
            if p.is_file():
                z.write(p, "files/" + p.relative_to(files).as_posix())


# --- reading a package or another analysis folder -------------------------------------------------------------------


class Incoming:
    """Someone else's knowledge, from a package (.zip) or straight from their analysis folder (read only)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.zip = None
        if self.path.is_file():
            try:
                self.zip = zipfile.ZipFile(self.path)
            except zipfile.BadZipFile as error:
                raise TransferError(f"{self.path} isn't a package (not a zip file).") from error
            raw = self.read("manifest.json")
            self.manifest = json.loads(raw) if raw else {}
            if self.manifest.get("format") != PACKAGE_FORMAT:
                raise TransferError(f"{self.path} isn't a Project Analyzer package.")
            if self.manifest.get("format_version", 0) > FORMAT_VERSION:
                raise TransferError("This package was made by a newer Project Analyzer; update this one first.")
        elif (self.path / "analysis.db").exists():
            project = self._json("knowledge/project.json")
            if not project:
                raise TransferError(f"{self.path} has no knowledge base (kb.py init was never run there).")
            # Same rule as Knowledge.identity (not called here: that would open their database for writing).
            ident = project.get("id") or hashlib.sha1(str(project.get("created", "")).encode()).hexdigest()[:12]
            self.manifest = {"kind": "folder", "project": project.get("name"), "knowledge_id": ident,
                             "exported_by": None}
        else:
            raise TransferError(f"{self.path} is neither a package (.zip) nor an analysis folder.")

    def read(self, rel: str) -> str | None:
        """A text file from the package/folder by its package path ('knowledge/facts.jsonl'), or None."""
        if self.zip is not None:
            try:
                return self.zip.read(rel).decode("utf-8-sig")
            except KeyError:
                return None
        p = self.path / Path(rel)
        if rel.startswith("shared/"):
            return self._shared_text(rel)
        return p.read_text(encoding="utf-8-sig") if p.exists() else None

    def _json(self, rel: str):
        text = self.read(rel)
        return json.loads(text) if text else None

    def jsonl(self, rel: str) -> list[dict]:
        text = self.read(rel)
        if not text:
            return []
        out = []
        for line in text.splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return out

    def inventory(self) -> dict[str, dict]:
        """Their files: id -> {path, sha256, ...}."""
        if self.zip is not None:
            rows = self._json("inventory.json") or []
        else:
            # Opened read-only: merging from someone's analysis folder never changes it.
            db = sqlite3.connect((self.path / "analysis.db").resolve().as_uri() + "?mode=ro", uri=True)
            db.row_factory = sqlite3.Row
            try:
                rows = [dict(r) for r in db.execute("SELECT id, path, sha256, kind, depth, status FROM files")]
            finally:
                db.close()
        return {r["id"]: r for r in rows}

    def _shared_config(self):
        project = self._json("knowledge/project.json") or {}
        return project.get("shared")

    def _shared_text(self, rel: str) -> str | None:
        """For an analysis folder: its linked shared project file, read in place."""
        from . import shared

        config = self._shared_config()
        if not config or rel != "shared/project.json":
            return None
        pf = shared.project_file(config)
        return pf.read_text(encoding="utf-8-sig") if pf.exists() else None

    def shared_files(self) -> list[tuple[str, bytes]]:
        """(relative path, bytes) of the files in their shared files folder (not analysis\\)."""
        if self.zip is not None:
            return [(n[len("shared/files/"):], self.zip.read(n)) for n in self.zip.namelist()
                    if n.startswith("shared/files/") and not n.endswith("/")]
        from . import shared

        config = self._shared_config()
        if not config:
            return []
        folder = shared.project_file(config).with_suffix("")
        if not folder.exists():
            return []
        return [(p.relative_to(folder).as_posix(), p.read_bytes()) for p in folder.rglob("*")
                if p.is_file() and p.relative_to(folder).parts[0].lower() != "analysis"]

    def close(self) -> None:
        if self.zip is not None:
            self.zip.close()


# --- import (full packages) -----------------------------------------------------------------------------------------


def import_package(package: Path, dest: Path, source: str | None = None, shared_dir: str | None = None,
                   by: str | None = None, include_shared: bool = True) -> dict:
    """Unpack a full package into `dest` (a new or empty folder) as a working analysis. Returns a summary.

    source: where the project's files are on this computer (the analysed folder); recorded so a later
            `analyze.py run` can resume or re-check. The old location is kept when it isn't given.
    The shared-project link in the package is dropped (it pointed at the other computer's folders); when the package
    carries the job's shared notes, the analysis is linked to this computer's shared folder (shared_dir, else the
    default) under the same project name, and the notes are merged into it.
    """
    package, dest = Path(package), Path(dest)
    incoming = Incoming(package)
    try:
        if incoming.manifest.get("kind") != "full":
            raise TransferError("This is a knowledge package: merge it into an analysis of the same project with "
                                "`kb.py merge --out <your analysis> <package>` (import needs a --full package).")
        if _inside(dest, REPO):
            raise TransferError(f"An analysis holds project data, so it can't go inside the analyzer's folder ({REPO}).")
        if dest.exists() and any(dest.iterdir()):
            raise TransferError(f"{dest} isn't empty; import into a new folder.")
        dest.mkdir(parents=True, exist_ok=True)
        root = dest.resolve()
        for info in incoming.zip.infolist():
            name = info.filename
            if name.endswith("/") or name.startswith("shared/") or name in ("manifest.json", "inventory.json"):
                continue
            target = (root / PurePosixPath(name)).resolve()
            if not target.is_relative_to(root):  # a malicious "..\..\x" entry
                raise TransferError(f"Refusing a package entry outside the folder: {name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with incoming.zip.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 4 * 1024 * 1024)
        store = Store(dest / "analysis.db")
        try:
            if source:
                store.set_meta("source", str(Path(source).resolve()))
            store.set_meta("imported_from", json.dumps({"package": package.name, "exported_by":
                                                        incoming.manifest.get("exported_by"), "at": now()}))
        finally:
            store.close()
        result = {"folder": str(dest), "files": incoming.manifest.get("counts", {}).get("files"),
                  "project": incoming.manifest.get("project"), "source": source or incoming.manifest.get("source"),
                  "shared": None}
        kb = Knowledge(dest)
        try:
            project = kb.project()
            if project:
                project.pop("shared", None)  # the other computer's shared folder
                # From here on this is a separate knowledge base (both sides keep adding facts with the same fact-N
                # numbers), so it gets its own id; merges tell entries apart by (knowledge base id, entry id).
                project["imported"] = {"package": package.name, "exported_by": incoming.manifest.get("exported_by"),
                                       "knowledge_id": incoming.manifest.get("knowledge_id"), "at": now()}
                project["id"] = uuid.uuid4().hex[:12]
                write_atomically(kb.project_file, json.dumps(project, indent=2) + "\n")
                if include_shared and incoming.read("shared/project.json"):
                    from . import shared

                    name = (json.loads(incoming.read("shared/project.json")) or {}).get("name") or project["name"]
                    shared.link(kb, name, shared_dir)
                    result["shared"] = _merge_shared(kb, incoming, _who(by or incoming.manifest.get("exported_by")))
                    _renumber_note_sources(kb, result["shared"].pop("note_map"))
        finally:
            kb.close()
        return result
    finally:
        incoming.close()


def _renumber_note_sources(kb: Knowledge, note_map: dict[str, str]) -> None:
    """After an import, point facts and questions that cite a shared note at the note's id on this computer (only
    differs when this computer's shared project already had a different note under that id)."""
    changes = {old: new for old, new in note_map.items() if old != new}
    if not changes:
        return
    for path, entries in ((kb.facts_file, kb.facts()), (kb.questions_file, kb.questions())):
        touched = False
        for entry in entries:
            for s in entry.get("sources", []):
                parts = s.get("file", "").split(":")
                if parts[0] in ("shared", "civil3d") and parts[-1] in changes:
                    s["path"] = s.get("path", "").replace(parts[-1], changes[parts[-1]])
                    s["file"] = ":".join(parts[:-1] + [changes[parts[-1]]])
                    touched = True
        if touched:
            write_jsonl(path, entries)


# --- merge ----------------------------------------------------------------------------------------------------------


def merge(kb: Knowledge, from_path: Path, by: str | None = None, include_shared: bool = True) -> dict:
    """Add the knowledge in `from_path` (a package or another analysis folder) to this knowledge base.

    by: whose knowledge it is (default: who exported the package; for a folder, required in practice - the Windows
        user name is used otherwise). Returns counts per kind of entry: added, merged into an existing one, already
        there, not matched to a file here.
    """
    if Path(from_path).is_dir() and Path(from_path).resolve() == kb.out.resolve():
        raise TransferError("That is this same analysis folder; nothing to merge.")
    incoming = Incoming(from_path)
    try:
        # A package of this same knowledge base is allowed (everything in it is simply found already here).
        their_id = incoming.manifest.get("knowledge_id")
        project = kb.project()
        if not project:
            kb.init(incoming.manifest.get("project") or "Merged project")
            project = kb.project()
        who = _who(by or incoming.manifest.get("exported_by"))
        origin = {"by": who, "knowledge_id": their_id}
        files = FileMatcher(kb, incoming.inventory())

        counts: dict[str, int] = {}

        def count(key: str, n: int = 1) -> None:
            counts[key] = counts.get(key, 0) + n

        note_map: dict[str, str] = {}
        if include_shared and project.get("shared") and incoming.read("shared/project.json"):
            result = _merge_shared(kb, incoming, who)
            note_map = result.pop("note_map")
            for k, v in result.items():
                count("shared " + k, v)
        elif incoming.read("shared/project.json"):
            count("shared notes skipped (this analysis isn't linked: kb.py link-shared, then merge again)")

        _merge_preferences(kb, incoming, origin, count)
        _merge_facts(kb, incoming, origin, files, note_map, count)
        _merge_summaries(kb, incoming, origin, files, count)
        _merge_questions(kb, incoming, origin, files, note_map, count)

        project = kb.require_project()
        project.setdefault("merges", []).append({
            "from": incoming.path.name, "by": who, "knowledge_id": their_id, "at": now(), "counts": counts})
        write_atomically(kb.project_file, json.dumps(project, indent=2) + "\n")
        from .views import build_views

        build_views(kb)
        return counts
    finally:
        incoming.close()


class FileMatcher:
    """Finds, for a file cited in someone else's knowledge, the same file in this analysis: same id (same folder
    layout), else same path, else same content (SHA-256). None when the file isn't here."""

    def __init__(self, kb: Knowledge, theirs: dict[str, dict]):
        self.theirs = theirs
        rows = kb.store.query("SELECT id, path, sha256, depth, status FROM files")
        self.ids = {r["id"]: r["path"] for r in rows}
        self.by_path = {r["path"].lower(): r["id"] for r in rows}
        self.by_sha: dict[str, str] = {}
        # Prefer a file that was actually read (not a duplicate) and one on the source (depth 0).
        for r in sorted(rows, key=lambda r: (r["status"] != "done", r["depth"])):
            if r["sha256"] and r["sha256"] not in self.by_sha:
                self.by_sha[r["sha256"]] = r["id"]

    def match(self, file_id: str, path: str | None = None) -> str | None:
        if file_id in self.ids:
            return file_id
        info = self.theirs.get(file_id, {})
        for p in (path, info.get("path")):
            if p and p.lower() in self.by_path:
                return self.by_path[p.lower()]
        sha = info.get("sha256")
        return self.by_sha.get(sha) if sha else None

    def source(self, s: dict, note_map: dict[str, str], who: str) -> dict:
        """One of their sources, rewritten for this analysis."""
        out = dict(s)
        if s.get("file", "").startswith(("shared:", "civil3d:")):
            parts = s["file"].split(":")
            note = parts[-1]
            if note in note_map:
                out["file"] = ":".join(parts[:-1] + [note_map[note]])
                out["path"] = s.get("path", "").replace(note, note_map[note])
            else:
                out["missing_here"] = True
                out["path"] = f"{s.get('path', s['file'])} (in {who}'s shared project)"
            return out
        mine = self.match(s.get("file", ""), s.get("path"))
        if mine:
            out["file"], out["path"] = mine, self.ids[mine]
            out.pop("missing_here", None)
        else:
            out["missing_here"] = True
        return out


def _origin_of(entry: dict, origin: dict) -> dict:
    """Where an entry came from. An entry they had merged from a third person keeps that person's name."""
    first = entry.get("origin") or {}
    out = {"by": first.get("by") or origin["by"], "via": origin["by"] if first.get("by") else None,
           "knowledge_id": first.get("knowledge_id") or origin["knowledge_id"], "id": first.get("id") or entry.get("id"),
           "added": first.get("added") or entry.get("added")}
    return {k: v for k, v in out.items() if v}


def _merge_preferences(kb: Knowledge, incoming: Incoming, origin: dict, count) -> None:
    data = json.loads(incoming.read("knowledge/preferences.json") or "{}")
    for p in data.get("preferences", []):
        if not one_line(p.get("rule", "")):
            continue
        action, _ = kb.add_preference(p["rule"], extra={"origin": _origin_of(p, origin)})
        count("preferences " + ("added" if action == "added" else "already here"))


def _merge_facts(kb: Knowledge, incoming: Incoming, origin: dict, files: FileMatcher, note_map, count) -> None:
    mine = kb.facts()
    by_text = {f["fact"].lower(): f for f in mine}
    by_origin = {(f.get("origin", {}).get("knowledge_id"), f.get("origin", {}).get("id")): f
                 for f in mine if f.get("origin")}
    id_map: dict[str, str] = {}
    added: list[dict] = []
    for f in incoming.jsonl("knowledge/facts.jsonl"):
        o = _origin_of(f, origin)
        sources = [files.source(s, note_map, origin["by"]) for s in f.get("sources", [])]
        unmatched = sum(1 for s in sources if s.get("missing_here"))
        existing = by_origin.get((o["knowledge_id"], o["id"])) or by_text.get(f["fact"].lower())
        if existing:
            id_map[f["id"]] = existing["id"]
            changed = False
            for s in sources:
                if s not in existing["sources"] and not s.get("missing_here"):
                    existing["sources"].append(s)
                    changed = True
            new_topics = set(f.get("topics", [])) - set(existing.get("topics", []))
            if new_topics:
                existing["topics"] = sorted(set(existing.get("topics", [])) | new_topics, key=str.lower)
                changed = True
            if f.get("key") and not existing.get("key"):
                existing["key"] = changed = True
            if f.get("date") and not existing.get("date"):
                existing["date"], changed = f["date"], True
            if changed:
                existing.setdefault("confirmed_by", [])
                if origin["by"] not in existing["confirmed_by"]:
                    existing["confirmed_by"].append(origin["by"])
                existing["updated"] = now()
            count("facts merged into existing" if changed else "facts already here")
            continue
        new = {k: v for k, v in f.items() if k not in ("supersedes", "conflicts_with", "updated", "origin")}
        new["id"] = next_id(mine, "fact")
        new["sources"] = sources
        new["origin"] = o
        new["_their_links"] = (f.get("supersedes"), f.get("conflicts_with", []))
        mine.append(new)
        by_text[new["fact"].lower()] = new
        id_map[f["id"]] = new["id"]
        added.append(new)
        count("facts added")
        if unmatched:
            count("fact sources not in this analysis", unmatched)
    # Re-point their corrections and contradictions at the facts they correspond to here.
    for new in added:
        sup, conflicts = new.pop("_their_links")
        if sup and id_map.get(sup) and id_map[sup] != new["id"]:
            new["supersedes"] = id_map[sup]
        mapped = [id_map[c] for c in conflicts if id_map.get(c) and id_map[c] != new["id"]]
        if mapped:
            new["conflicts_with"] = mapped
    write_jsonl(kb.facts_file, mine)


def _merge_summaries(kb: Knowledge, incoming: Incoming, origin: dict, files: FileMatcher, count) -> None:
    mine = kb.summaries()
    latest: dict[str, dict] = {}
    for s in incoming.jsonl("knowledge/summaries.jsonl"):
        latest[s["file"]] = s
    new_lines = []
    for their_file, s in latest.items():
        here = files.match(their_file, s.get("path"))
        if not here:
            count("summaries of files not in this analysis")
            continue
        if here in mine:
            count("summaries already here (mine kept)")
            continue
        entry = dict(s, file=here, path=files.ids[here], origin=_origin_of(s, origin))
        new_lines.append(entry)
        mine[here] = entry
        count("summaries added")
    for entry in new_lines:
        kb._append(kb.summaries_file, entry)


def _merge_questions(kb: Knowledge, incoming: Incoming, origin: dict, files: FileMatcher, note_map, count) -> None:
    mine = kb.questions()
    by_text = {q["question"].lower(): q for q in mine}
    changed = False
    for q in incoming.jsonl("knowledge/questions.jsonl"):
        existing = by_text.get(q["question"].lower())
        if existing:
            if existing.get("status") == "open" and q.get("status") == "answered":
                existing.update(status="answered", answer=q.get("answer", ""), answered=q.get("answered") or now(),
                                answered_by=origin["by"])
                changed = True
                count("questions answered by them")
            else:
                count("questions already here")
            continue
        new = dict(q, id=next_id(mine, "q"), origin=_origin_of(q, origin),
                   sources=[files.source(s, note_map, origin["by"]) for s in q.get("sources", [])])
        mine.append(new)
        by_text[new["question"].lower()] = new
        changed = True
        count("questions added")
    if changed:
        write_jsonl(kb.questions_file, mine)


def _merge_shared(kb: Knowledge, incoming: Incoming, who: str) -> dict:
    """Add their shared notes (Civil 3D / TBC / Project Analyzer) for the job to my linked shared project.

    Same text = already there. A new note keeps its id when that id is free here (so facts citing it stay right),
    else gets the next free note-N; it keeps its "source" (the tool that wrote it) and records "imported_from". Their folders are added only when they exist on this computer (drive letters differ
    between computers). Files they dropped in the job's files folder are copied when not already here.
    Returns counts and note_map (their note id -> note id here).
    """
    from . import shared

    config = shared.linked(kb)
    pf = shared.project_file(config)
    theirs = json.loads(incoming.read("shared/project.json") or "{}")
    data = json.loads(pf.read_text(encoding="utf-8-sig")) if pf.exists() else \
        {"name": config["project"], "folders": [], "notes": []}
    data.setdefault("folders", [])
    data.setdefault("notes", [])
    by_text = {one_line(n.get("note", "")).lower(): n for n in data["notes"]}
    used = {str(n.get("id", "")) for n in data["notes"]}

    def number(note_id: str) -> int:
        tail = note_id.removeprefix("note-")
        return int(tail) if note_id.startswith("note-") and tail.isdigit() else 0

    # Above every id on both sides, so a renumbered note can't take an id a later note of theirs keeps.
    next_number = max([number(i) for i in used] + [number(str(n.get("id", ""))) for n in theirs.get("notes", [])],
                      default=0) + 1
    note_map: dict[str, str] = {}
    added = existing = 0
    for n in theirs.get("notes", []):
        text = one_line(n.get("note", ""))
        if not text:
            continue
        if text.lower() in by_text:
            note_map[n.get("id", "")] = by_text[text.lower()]["id"]
            existing += 1
            continue
        their_id = str(n.get("id", ""))
        if number(their_id) and their_id not in used:
            new_id = their_id
        else:
            new_id = f"note-{next_number}"
            next_number += 1
        used.add(new_id)
        new = dict(n, id=new_id, imported_from=who)
        data["notes"].append(new)
        by_text[text.lower()] = new
        note_map[n.get("id", "")] = new["id"]
        added += 1
    folders = 0
    for f in theirs.get("folders", []):
        if isinstance(f, str) and os.path.isdir(f) and not any(f.lower() == g.lower() for g in data["folders"]):
            data["folders"].append(f)
            folders += 1
    write_atomically(pf, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    copied = 0
    folder = pf.with_suffix("")
    for rel, content in incoming.shared_files():
        target = (folder / PurePosixPath(rel)).resolve()
        if not target.is_relative_to(folder.resolve()) or target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        copied += 1
    return {"notes added": added, "notes already here": existing, "folders linked": folders,
            "reference files copied": copied, "note_map": note_map}
