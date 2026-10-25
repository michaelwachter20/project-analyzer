"""The suite's shared project knowledge: one knowledge base per job for Project Analyzer, civil3d-mcp-unified and TBC MCP.

All three tools read and write the same plain files (format set by civil3d-mcp-unified's projectNotes.ts; see
docs/shared-project-knowledge.md):

    <shared dir>\\projects\\<slug>.json   {name, folders, notes: [{id: note-N, note, added, updated?, source?}]}
    <shared dir>\\projects\\<slug>\\      the job's files folder; Project Analyzer's reports go under analysis\\

<shared dir> is CIVIL3D_KNOWLEDGE_DIR, else Documents\\Civil3DMcp-KnowledgeBase. Each note's `source` says which tool
wrote it ("project-analyzer", "tbc"; none = civil3d-mcp-unified, which predates the field). Rules: a tool updates
only its own notes; another tool's note is corrected by adding a new one; nothing is deleted.

Analyzer -> shared: key facts become notes (source "project-analyzer", text ending "[source: <file>; fact-N]" so a
corrected fact updates its note in place); the drive's drawing folders are linked; the views and the automatic
intel reports go to the files folder under analysis\\.

Shared -> analyzer: every other tool's note becomes a fact sourced to "shared:<tool>:note-N"; a changed note
supersedes the fact it came from. Drawings are still read only by CADCraft.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from .knowledge import Knowledge, KnowledgeError, now, one_line, write_atomically
from .views import VIEW_NAMES, build_views

TOOL = "project-analyzer"
TOOL_LABELS = {"civil3d": "Civil 3D", "tbc": "TBC", TOOL: "Project Analyzer"}
INTEL_REPORTS = ("CHECKS.md", "STORIES.md", "ENTITIES.md", "TIMELINE.md", "THREADS.md", "VERSIONS.md", "AMOUNTS.md",
                 "REFERENCES.md", "relink_map.csv", "graph.html", "timeline.html")
FOLDER_NAME = "Civil3DMcp-KnowledgeBase"
LEGACY_FOLDER_NAME = "Civil3DMcp"  # civil3d-mcp-unified's default before 2.2.0
POINTER = ("Full analysis of this project (overview, timeline, people, issues, index) is in this project's files "
           "folder under analysis\\. Facts there cite the original files.")
_OWN_TEXT = re.compile(r"; (fact-\d+)\]$")  # notes written before the source field existed


def js_now() -> str:
    """The timestamp form the other tools write (JavaScript's toISOString)."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def default_root() -> Path:
    """Same rule as civil3d-mcp-unified's knowledgeRoot(), including its one-time move from the pre-2.2.0 folder, so
    creating the new folder here never strands someone's existing knowledge in the old one."""
    configured = os.environ.get("CIVIL3D_KNOWLEDGE_DIR", "").strip()
    if configured:
        return Path(configured)
    documents = Path.home() / "Documents"
    legacy, current = documents / LEGACY_FOLDER_NAME, documents / FOLDER_NAME
    if legacy.is_dir() and not current.exists():
        try:
            legacy.rename(current)
        except OSError:
            pass  # in use: the old folder stays intact
    return current


def slug(name: str) -> str:
    """Same as projectNotes.ts: lowercase, non-alphanumerics to '-', trimmed, at most 64 characters."""
    return re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")[:64]


def origin(note: dict) -> str:
    """Which tool wrote a note."""
    if note.get("source"):
        return str(note["source"])
    text = note.get("note", "")
    if _OWN_TEXT.search(text) or text == POINTER:
        return TOOL
    return "civil3d"


# --- link -------------------------------------------------------------------------------------------------------------


def link(kb: Knowledge, name: str | None = None, kb_dir: str | None = None) -> dict:
    """Remember which shared project this analysis belongs to (stored in knowledge\\project.json)."""
    project = kb.require_project()
    target = one_line(name or project["name"])
    if not slug(target):
        raise KnowledgeError("The project name needs letters or digits.")
    root = Path(kb_dir) if kb_dir else default_root()
    previous = project.get("shared") or project.get("civil3d") or {}
    project.pop("civil3d", None)
    project["shared"] = {
        "knowledge_dir": str(root.resolve()),
        "project": target,
        "slug": slug(target),
        "linked": previous.get("linked") or now(),
        "pulled": previous.get("pulled", {}),
    }
    write_atomically(kb.project_file, json.dumps(project, indent=2) + "\n")
    return project["shared"]


def linked(kb: Knowledge) -> dict:
    project = kb.require_project()
    config = project.get("shared") or project.get("civil3d")
    if not config:
        raise KnowledgeError("Not linked to a shared project yet: run `kb.py link-shared` first.")
    return config


def project_file(config: dict) -> Path:
    return Path(config["knowledge_dir"]) / "projects" / f"{config['slug']}.json"


# --- sync -------------------------------------------------------------------------------------------------------------


def sync(kb: Knowledge, extra_folders=(), include_drawing_folders: bool = True, max_notes: int = 200) -> dict:
    config = linked(kb)
    path = project_file(config)
    existed = path.exists()
    data = json.loads(path.read_text(encoding="utf-8-sig")) if existed else \
        {"name": config["project"], "folders": [], "notes": []}
    data.setdefault("folders", [])
    data.setdefault("notes", [])

    pulled = _pull(kb, config, data["notes"])
    pushed = _push(kb, data, extra_folders, include_drawing_folders, max_notes)
    # Where the analysed copy is, and where its files originally lived: relink_map.csv paths are relative to the
    # first, and paths written in the files start with the second (contract: Copied project folders).
    data[TOOL + "_root"] = kb.store.get_meta("source")
    data[TOOL + "_copy"] = kb.store.get_meta("copy_status")
    data[TOOL + "_original_locations"] = [
        {"original": o, "in_copy": c} for o, c in json.loads(kb.store.get_meta("reference_roots", "[]") or "[]")]
    write_atomically(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    project = kb.require_project()
    project.pop("civil3d", None)
    project["shared"] = {**config, "pulled": config["pulled"], "last_sync": now()}
    write_atomically(kb.project_file, json.dumps(project, indent=2) + "\n")

    views_dir = _copy_reports(kb, config)
    return {"project_file": str(path), "created": not existed, "analysis_folder": str(views_dir), **pushed, **pulled}


def _pull(kb: Knowledge, config: dict, notes: list[dict]) -> dict:
    """Notes other tools wrote become facts; a changed note supersedes its earlier fact."""
    record = config["pulled"]  # note id -> {"fact": fact id, "text": note text when pulled}
    added = superseded = 0
    by_tool: dict[str, int] = {}
    for note in notes:
        text = one_line(note.get("note", ""))
        note_id = note.get("id", "")
        tool = origin(note)
        if not text or not note_id or tool == TOOL:
            continue
        seen = record.get(note_id)
        if seen and seen["text"] == text:
            continue
        label = TOOL_LABELS.get(tool, tool)
        action, fact = kb.add_fact(text, [f"shared:{tool}:{note_id}"], [f"from {label}"],
                                   supersedes=seen["fact"] if seen else None)
        record[note_id] = {"fact": fact["id"], "text": text}
        if seen:
            superseded += 1
        elif action == "added":
            added += 1
            by_tool[label] = by_tool.get(label, 0) + 1
    return {"facts_pulled": added, "facts_updated_by_others": superseded, "facts_pulled_by_tool": by_tool}


def _push(kb: Knowledge, data: dict, extra_folders, include_drawing_folders: bool, max_notes: int) -> dict:
    folders_before = len(data["folders"])
    for folder in [*(_drawing_folders(kb) if include_drawing_folders else []), *map(str, extra_folders)]:
        normalized = os.path.normpath(os.path.abspath(folder)).rstrip("\\/")
        if not any(normalized.lower() == f.lower() for f in data["folders"]):
            data["folders"].append(normalized)

    facts = kb.facts()
    by_id = {f["id"]: f for f in facts}
    superseded = kb.superseded_ids(facts)
    replaced_by = {f["supersedes"]: f["id"] for f in facts if f.get("supersedes")}
    # Facts that came from the shared project aren't sent back; they're already its notes.
    key = [f for f in facts if f.get("key") and f["id"] not in superseded
           and not all(s["file"].startswith(("shared:", "civil3d:")) for s in f["sources"])]
    key.sort(key=lambda f: (f.get("date") or "9999", f["id"]))

    notes = data["notes"]
    updated = 0
    for note in notes:
        if origin(note) != TOOL:
            continue  # never rewrite another tool's note
        note.setdefault("source", TOOL)
        m = _OWN_TEXT.search(note.get("note", ""))
        if not m or m.group(1) not in replaced_by:
            continue
        latest = m.group(1)
        while latest in replaced_by:
            latest = replaced_by[latest]
        note["note"] = _note_text(by_id[latest])
        note["updated"] = js_now()
        updated += 1

    known = {n.get("note", "").lower() for n in notes}
    numbers = [int(m.group(1)) for n in notes if (m := re.fullmatch(r"note-(\d+)", str(n.get("id", ""))))]
    next_number = max(numbers, default=0) + 1
    added = 0
    for text in [POINTER] + [_note_text(f) for f in key[:max_notes]]:
        if text.lower() in known:
            continue
        notes.append({"id": f"note-{next_number}", "note": text, "added": js_now(), "source": TOOL})
        known.add(text.lower())
        next_number += 1
        added += 1
    return {"notes_added": added, "notes_updated": updated, "notes_total": len(notes),
            "folders_linked": len(data["folders"]) - folders_before, "folders": data["folders"]}


def _note_text(fact: dict) -> str:
    when = f" ({fact['date']})" if fact.get("date") else ""
    source = next((s["path"] for s in fact["sources"] if not s["file"].startswith(("shared:", "civil3d:"))),
                  fact["sources"][0]["path"])
    return one_line(f"{fact['fact']}{when} [source: {source}; {fact['id']}]")


def _drawing_folders(kb: Knowledge) -> list[str]:
    source = kb.store.get_meta("source")
    if not source:
        return []
    rows = kb.store.query("SELECT path FROM files WHERE depth = 0 AND kind = 'cad'")
    folders = sorted({os.path.normpath(os.path.join(os.path.abspath(source), os.path.dirname(r["path"]))) for r in rows},
                     key=len)
    # Projects are matched by folder prefix, so the outermost folders are enough.
    kept: list[str] = []
    for folder in folders:
        if not any(folder.lower() == k.lower() or folder.lower().startswith(k.lower() + os.sep) for k in kept):
            kept.append(folder)
    return kept


def _copy_reports(kb: Knowledge, config: dict) -> Path:
    """The knowledge views to analysis\\ and the automatic intel reports to analysis\\intel\\, with links pointing back
    to the extracted files (which stay in the analysis output folder)."""
    build_views(kb)
    target = Path(config["knowledge_dir"]) / "projects" / config["slug"] / "analysis"
    files_dir = (kb.out / "files").resolve().as_posix()
    copies = [(kb.dir / v, target / v) for v in VIEW_NAMES]
    copies += [(kb.out / "intel" / r, target / "intel" / r) for r in INTEL_REPORTS if (kb.out / "intel" / r).exists()]
    for src, dst in copies:
        dst.parent.mkdir(parents=True, exist_ok=True)
        text = src.read_text(encoding="utf-8")
        # Markdown links and the pages' embedded data both point at ../files/; send them to the real folder.
        text = text.replace("](../files/", f"](file:///{files_dir}/").replace('"../files/', f'"file:///{files_dir}/')
        write_atomically(dst, text)
    return target
