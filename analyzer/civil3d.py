"""Sharing knowledge with civil3d-mcp-unified, in both directions, through its knowledge folder.

Nothing in civil3d-mcp-unified changes: this reads and writes the files it already uses for one job,

    <Civil 3D knowledge folder>\\projects\\<slug>.json     {name, folders, notes: [{id: note-N, note, added, updated?}]}
    <Civil 3D knowledge folder>\\projects\\<slug>\\        the project's files folder, which its assistant reads on demand

Analyzer -> Civil 3D: key facts become project notes (each ends with "[source: ...; fact-N]" so it can be found again
and updated when the fact is corrected); the drive's drawing folders are linked, so the notes come back whenever one of
those drawings is open; the views go to the files folder under analysis\\.

Civil 3D -> analyzer: notes the Civil 3D assistant recorded while working on the drawings become facts with the source
"civil3d:note-N". If a note changes later, the new text supersedes the old fact (add, never delete, on both sides).

The plugin's own notes and folders are never removed or rewritten. Drawings are still read only by CADCraft.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .knowledge import Knowledge, KnowledgeError, now, one_line, write_atomically
from .views import VIEW_NAMES, build_views

SOURCE_PREFIX = "civil3d:"
POINTER = ("Full analysis of this project (overview, timeline, people, issues, index) is in this project's files "
           "folder under analysis\\. Facts there cite the original files.")
_OWN_NOTE = re.compile(r"; (fact-\d+)\]$")


def default_root() -> Path:
    """Same rule as civil3d-mcp-unified's knowledgeRoot(): CIVIL3D_KNOWLEDGE_DIR, else Documents\\Civil3DMcp-KnowledgeBase."""
    configured = os.environ.get("CIVIL3D_KNOWLEDGE_DIR", "").strip()
    return Path(configured) if configured else Path.home() / "Documents" / "Civil3DMcp-KnowledgeBase"


def slug(name: str) -> str:
    """Same as projectNotes.ts: lowercase, non-alphanumerics to '-', trimmed, at most 64 characters."""
    return re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")[:64]


# --- link -------------------------------------------------------------------------------------------------------------


def link(kb: Knowledge, name: str | None = None, kb_dir: str | None = None) -> dict:
    """Remember which Civil 3D project this analysis shares knowledge with (stored in knowledge\\project.json)."""
    project = kb.require_project()
    target = one_line(name or project["name"])
    if not slug(target):
        raise KnowledgeError("The project name needs letters or digits.")
    root = Path(kb_dir) if kb_dir else default_root()
    previous = project.get("civil3d", {})
    project["civil3d"] = {
        "knowledge_dir": str(root.resolve()),
        "project": target,
        "slug": slug(target),
        "linked": previous.get("linked") or now(),
        "pulled": previous.get("pulled", {}),
    }
    write_atomically(kb.project_file, json.dumps(project, indent=2) + "\n")
    return project["civil3d"]


def linked(kb: Knowledge) -> dict:
    config = kb.require_project().get("civil3d")
    if not config:
        raise KnowledgeError("Not linked to a Civil 3D project yet: run `kb.py link-civil3d` first.")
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
    write_atomically(path, json.dumps(data, indent=2) + "\n")

    project = kb.require_project()
    project["civil3d"] = {**config, "pulled": config["pulled"], "last_sync": now()}
    write_atomically(kb.project_file, json.dumps(project, indent=2) + "\n")

    views_dir = _copy_views(kb, config)
    return {"civil3d_project_file": str(path), "created": not existed, "analysis_folder": str(views_dir),
            **pushed, **pulled}


def _pull(kb: Knowledge, config: dict, notes: list[dict]) -> dict:
    """Notes the Civil 3D assistant wrote (not ours) become facts; a changed note supersedes its earlier fact."""
    record = config["pulled"]  # note id -> {"fact": fact id, "text": note text when pulled}
    added = superseded = 0
    for note in notes:
        text = one_line(note.get("note", ""))
        note_id = note.get("id", "")
        if not text or not note_id or text == POINTER or _OWN_NOTE.search(text):
            continue
        seen = record.get(note_id)
        if seen and seen["text"] == text:
            continue
        action, fact = kb.add_fact(
            text, [f"{SOURCE_PREFIX}{note_id}"], ["from Civil 3D"], confidence="high",
            supersedes=seen["fact"] if seen else None,
        )
        record[note_id] = {"fact": fact["id"], "text": text}
        if seen:
            superseded += 1
        elif action == "added":
            added += 1
    return {"facts_from_civil3d": added, "facts_updated_from_civil3d": superseded}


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
    # Facts that came from Civil 3D aren't sent back; they're already its notes.
    key = [f for f in facts if f.get("key") and f["id"] not in superseded
           and not all(s["file"].startswith(SOURCE_PREFIX) for s in f["sources"])]
    key.sort(key=lambda f: (f.get("date") or "9999", f["id"]))

    notes = data["notes"]
    updated = 0
    for note in notes:
        m = _OWN_NOTE.search(note.get("note", ""))
        if not m or m.group(1) not in replaced_by:
            continue
        latest = m.group(1)
        while latest in replaced_by:
            latest = replaced_by[latest]
        note["note"] = _note_text(by_id[latest])
        note["updated"] = now()
        updated += 1

    known = {n.get("note", "").lower() for n in notes}
    numbers = [int(m.group(1)) for n in notes if (m := re.fullmatch(r"note-(\d+)", str(n.get("id", ""))))]
    next_number = max(numbers, default=0) + 1
    added = 0
    for text in [POINTER] + [_note_text(f) for f in key[:max_notes]]:
        if text.lower() in known:
            continue
        notes.append({"id": f"note-{next_number}", "note": text, "added": now()})
        known.add(text.lower())
        next_number += 1
        added += 1
    return {"notes_added": added, "notes_updated": updated, "notes_total": len(notes),
            "folders_linked": len(data["folders"]) - folders_before, "folders": data["folders"]}


def _note_text(fact: dict) -> str:
    when = f" ({fact['date']})" if fact.get("date") else ""
    source = next((s["path"] for s in fact["sources"] if not s["file"].startswith(SOURCE_PREFIX)), fact["sources"][0]["path"])
    return one_line(f"{fact['fact']}{when} [source: {source}; {fact['id']}]")


def _drawing_folders(kb: Knowledge) -> list[str]:
    source = kb.store.get_meta("source")
    if not source:
        return []
    rows = kb.store.query("SELECT path FROM files WHERE depth = 0 AND kind = 'cad'")
    folders = sorted({os.path.normpath(os.path.join(os.path.abspath(source), os.path.dirname(r["path"]))) for r in rows},
                     key=len)
    # civil3d-mcp-unified matches a drawing to a project by folder prefix, so the outermost folders are enough.
    kept: list[str] = []
    for folder in folders:
        if not any(folder.lower() == k.lower() or folder.lower().startswith(k.lower() + os.sep) for k in kept):
            kept.append(folder)
    return kept


def _copy_views(kb: Knowledge, config: dict) -> Path:
    build_views(kb)
    target = Path(config["knowledge_dir"]) / "projects" / config["slug"] / "analysis"
    target.mkdir(parents=True, exist_ok=True)
    files_dir = (kb.out / "files").resolve().as_posix()
    for view in VIEW_NAMES:
        text = (kb.dir / view).read_text(encoding="utf-8")
        # The extracted files stay in the analysis output folder; point the links there.
        write_atomically(target / view, text.replace("](../files/", f"](file:///{files_dir}/"))
    return target
