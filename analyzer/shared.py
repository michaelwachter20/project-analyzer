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

Where it sits
-------------
Called only by kb.py (`link-shared`, `sync-shared`); nothing here runs during `analyze.py run`. It sits on top of
knowledge.py (facts, project.json) and views.py (the reports it copies). It never imports code from the other tools:
the file format in docs/shared-project-knowledge.md is the whole contract.

What it reads and writes
------------------------
- <out>\\knowledge\\project.json, key "shared" (written by `link`, updated by `sync`):
      {"knowledge_dir": "<shared dir, absolute>", "project": "<shared project name>", "slug": "<slug>",
       "linked": "<time first linked>", "pulled": {"note-1": {"fact": "fact-12", "text": "<note text when pulled>"}},
       "last_sync": "<time>"}
  "pulled" remembers which shared notes were already turned into facts, and with which text, so a repeat sync adds
  nothing and a note whose text changed supersedes its earlier fact. (Older versions used the key "civil3d" for
  the same thing; it's read as a fallback and replaced by "shared" on the next link or sync.)
- <shared dir>\\projects\\<slug>.json: our own notes are added / updated; drawing folders added; three top-level fields
  of our own are (re)written on every sync (prefixed with the tool name, as the contract asks):
      project-analyzer_root                the analysed folder (absolute), which relink_map.csv paths are relative to
      project-analyzer_copy                the copy status text from `analyze.py run` (e.g. "assumed to be a copy ...")
      project-analyzer_original_locations  [{"original": "p:\\jobs\\1234 elm st", "in_copy": "Project"}, ...] from
                                           references.py: a path starting with `original` is <root>\\<in_copy>\\<rest>
  Every other field and every other tool's note is written back exactly as read.
- <shared dir>\\projects\\<slug>\\analysis\\ (views) and ...\\analysis\\intel\\ (intel reports): copies, rewritten on
  each sync.
- facts.jsonl (through Knowledge.add_fact): one fact per new or changed note from another tool.

Design choices
--------------
- Only KEY facts (and one pointer note) go out, at most 200 per sync: the shared notes are shown to the other tools'
  AI with every drawing they open, so they must stay short. The full analysis is in the copied reports.
- A note's text ends "[source: <file>; fact-N]": the fact id lets a later sync find and update OUR note when the
  fact is corrected, even in files written before the `source` field existed (see `origin`).
- Facts that came from the shared project are never sent back as notes (they already are notes there).

Known limits
------------
- Read, change, write is not locked: if another tool saves <slug>.json while a sync is running (between the read at
  the start and the write in the middle of `sync`), that tool's change is overwritten. Syncs are short, so this is
  unlikely but possible.
- A <slug>.json that isn't valid JSON stops the sync with a Python error (json.JSONDecodeError); it is not rewritten.
- The "pulled" record is keyed by note id; it is cleared when `link` points the analysis at a different shared
  project (another folder or name), so another project's note ids are never mistaken for already-pulled ones.
- Notes over the 200 limit are simply not sent; undated key facts are sent last, so they're the ones left out.

How to extend
-------------
- A new tool joining the suite: give it a `source` value and add a readable name to TOOL_LABELS (and to the label
  table in Knowledge.resolve_source, which builds "<label> project note note-N").
- Another report to share: add its file name to INTEL_REPORTS (copied only if it exists in <out>\\intel\\).
- More analyzer-owned data in <slug>.json: add a field named TOOL + "_<name>" in `sync`, and describe it in
  docs/shared-project-knowledge.md so the other tools can read it.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

from .knowledge import Knowledge, KnowledgeError, now, one_line, write_atomically
from .views import VIEW_NAMES, build_views

# This tool's `source` value on the notes it writes, and the prefix of its own top-level fields in <slug>.json.
TOOL = "project-analyzer"
# Readable names for `source` values; used as the topic "from <name>" on pulled facts and in printed counts.
# "civil3d" is what `origin` returns for notes with no source field (civil3d-mcp-unified predates the field).
TOOL_LABELS = {"civil3d": "Civil 3D", "tbc": "TBC", TOOL: "Project Analyzer"}
# Files in <out>\intel\ (written by intel.py, insights.py and references.py) copied to the shared analysis\intel\.
# graph.html and timeline.html embed links to ../files/, which `_copy_reports` rewrites.
INTEL_REPORTS = ("CHECKS.md", "STORIES.md", "ENTITIES.md", "TIMELINE.md", "THREADS.md", "VERSIONS.md", "AMOUNTS.md",
                 "REFERENCES.md", "relink_map.csv", "graph.html", "timeline.html")
FOLDER_NAME = "Civil3DMcp-KnowledgeBase"
LEGACY_FOLDER_NAME = "Civil3DMcp"  # civil3d-mcp-unified's default before 2.2.0
# The first note this tool adds to every shared project, telling the other tools' AI where the full analysis is.
# Its exact text is also how `origin` recognizes it as ours in files written before the source field existed, so
# changing it would make old copies of it look like Civil 3D notes (and add a second pointer).
POINTER = ("Full analysis of this project (overview, timeline, people, issues, index) is in this project's files "
           "folder under analysis\\. Facts there cite the original files.")
# Our notes end "...; fact-N]" (see `_note_text`); group 1 is the fact id. Used to recognize our notes when they have
# no source field, and to find which fact a note came from.
_OWN_TEXT = re.compile(r"; (fact-\d+)\]$")  # notes written before the source field existed


def js_now() -> str:
    """The timestamp form the other tools write (JavaScript's toISOString).

    UTC with milliseconds and a 'Z', e.g. '2026-10-25T21:42:47.123Z'. Used for "added" / "updated" on notes in
    <slug>.json; the analyzer's own files use knowledge.now() (seconds, '+00:00') instead.
    """
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def default_root() -> Path:
    """Same rule as civil3d-mcp-unified's knowledgeRoot(), including its one-time move from the pre-2.2.0 folder, so
    creating the new folder here never strands someone's existing knowledge in the old one.

    Returns CIVIL3D_KNOWLEDGE_DIR if that environment variable is set (not checked for existence), else
    <home>\\Documents\\Civil3DMcp-KnowledgeBase. Side effect: if only the old Documents\\Civil3DMcp exists, it is
    renamed to the new name (silently left alone if the rename fails, e.g. a file in it is open).
    """
    configured = os.environ.get("CIVIL3D_KNOWLEDGE_DIR", "").strip()
    if configured:
        return Path(configured)
    documents = Path.home() / "Documents"
    legacy, current = documents / LEGACY_FOLDER_NAME, documents / FOLDER_NAME
    # Only when the new folder doesn't exist at all: never merge two folders or overwrite anything.
    if legacy.is_dir() and not current.exists():
        try:
            legacy.rename(current)
        except OSError:
            pass  # in use: the old folder stays intact
    return current


def slug(name: str) -> str:
    """Same as projectNotes.ts: lowercase, non-alphanumerics to '-', trimmed, at most 64 characters.

    'Elm Street Drainage' -> 'elm-street-drainage'. Only ASCII letters and digits survive (accented letters become
    '-'), exactly as the other tools do it, so all three find the same <slug>.json. A name with no ASCII letters
    or digits gives ''. The cut at 64 can leave a trailing '-' (as in projectNotes.ts).
    """
    return re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")[:64]


def origin(note: dict) -> str:
    """Which tool wrote a note.

    Returns the note's "source" field when present ('tbc', 'project-analyzer', any future tool). Without one: TOOL if
    the text looks like ours (ends '; fact-N]' or is the POINTER), else 'civil3d' (the contract: no source =
    civil3d-mcp-unified).
    """
    if note.get("source"):
        return str(note["source"])
    text = note.get("note", "")
    if _OWN_TEXT.search(text) or text == POINTER:
        return TOOL
    return "civil3d"


# --- link -------------------------------------------------------------------------------------------------------------


def link(kb: Knowledge, name: str | None = None, kb_dir: str | None = None) -> dict:
    """Remember which shared project this analysis belongs to (stored in knowledge\\project.json).

    name:   the shared project's name (default: the knowledge base's own name from `kb.py init`). Its slug decides
            the file <shared dir>\\projects\\<slug>.json, so use the name the other tools already use for the job.
    kb_dir: the shared folder (default: `default_root()`), stored as an absolute path.
    Nothing in the shared folder is created or read here; that happens on the first `sync`.
    Re-linking to the same shared project keeps the original "linked" time and the "pulled" record. Linking to a
    different one (another folder or name) starts both afresh: note ids belong to one project file, so the old
    record would make the new project's note-3 look already pulled.
    Returns the new link config (the "shared" dict). Side effect: rewrites project.json (and drops the legacy
    "civil3d" key). Raises KnowledgeError when there's no project.json or the name has no letters or digits.
    """
    project = kb.require_project()
    target = one_line(name or project["name"])
    if not slug(target):
        raise KnowledgeError("The project name needs letters or digits.")
    root = Path(kb_dir) if kb_dir else default_root()
    # "civil3d" is the key older versions used for this link; carry its data over.
    previous = project.get("shared") or project.get("civil3d") or {}
    project.pop("civil3d", None)
    same = (previous.get("slug") == slug(target)
            and str(previous.get("knowledge_dir", "")).lower() == str(root.resolve()).lower())
    if not same:
        previous = {}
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
    """The link config saved by `link` (project.json "shared", or the legacy "civil3d" key).

    Raises KnowledgeError when the analysis isn't linked yet (or has no project.json).
    """
    project = kb.require_project()
    config = project.get("shared") or project.get("civil3d")
    if not config:
        raise KnowledgeError("Not linked to a shared project yet: run `kb.py link-shared` first.")
    return config


def project_file(config: dict) -> Path:
    """The shared project's notes file for a link config: <knowledge_dir>\\projects\\<slug>.json (may not exist)."""
    return Path(config["knowledge_dir"]) / "projects" / f"{config['slug']}.json"


# --- sync -------------------------------------------------------------------------------------------------------------


def sync(kb: Knowledge, extra_folders=(), include_drawing_folders: bool = True, max_notes: int = 200) -> dict:
    """Exchange knowledge with the linked shared project, both ways (what `kb.py sync-shared` runs).

    Steps, in this order:
      1. read <slug>.json (or start a new one: {name, folders: [], notes: []});
      2. pull: every other tool's new or changed note becomes a fact (`_pull`; facts.jsonl is written);
      3. push: link folders and add / update our own notes (`_push`), then set our three top-level fields
         (where the copy is, its copy status, the original locations) and write <slug>.json;
      4. save the updated "pulled" record and "last_sync" in project.json;
      5. rebuild the views and copy them and the intel reports to the shared files folder (`_copy_reports`).
    Pulling comes first so that facts just pulled from the shared project are known (and excluded) when pushing.

    extra_folders:           more folders to add to "folders" (kb.py --folder), any path form; made absolute.
    include_drawing_folders: also add the outermost folders holding drawings in the analysed folder.
    max_notes:               at most this many key facts are sent (plus the pointer note).
    Returns {project_file, created (True if <slug>.json was new), analysis_folder, notes_added, notes_updated,
    notes_total, folders_linked, folders, facts_pulled, facts_updated_by_others, facts_pulled_by_tool}.
    A repeat sync with nothing new adds no notes or facts (it still rewrites the files; project.json's last_sync
    changes).
    Raises KnowledgeError if not linked; json.JSONDecodeError if <slug>.json is damaged (nothing written then).
    """
    config = linked(kb)
    path = project_file(config)
    existed = path.exists()
    # utf-8-sig: tolerate a byte-order mark, as the contract requires.
    data = json.loads(path.read_text(encoding="utf-8-sig")) if existed else \
        {"name": config["project"], "folders": [], "notes": []}
    data.setdefault("folders", [])
    data.setdefault("notes", [])

    # Both helpers change `data` and config["pulled"] in place.
    pulled = _pull(kb, config, data["notes"])
    pushed = _push(kb, data, extra_folders, include_drawing_folders, max_notes)
    # Where the analysed copy is, and where its files originally lived: relink_map.csv paths are relative to the
    # first, and paths written in the files start with the second (contract: Copied project folders).
    data[TOOL + "_root"] = kb.store.get_meta("source")
    data[TOOL + "_copy"] = kb.store.get_meta("copy_status")
    # reference_roots (written by references.Resolver.run) is a JSON list of [original prefix (lowercase), folder in
    # the copy ("" = top folder)] pairs; `or "[]"` also covers an empty stored value.
    data[TOOL + "_original_locations"] = [
        {"original": o, "in_copy": c} for o, c in json.loads(kb.store.get_meta("reference_roots", "[]") or "[]")]
    # Contract: UTF-8 without BOM, 2-space indent, LF endings (write_atomically); ensure_ascii=False keeps names
    # readable.
    write_atomically(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    # Re-read project.json (rather than reuse what `linked` read) so nothing written in between is lost; then store
    # the updated "pulled" record (`_pull` changed config["pulled"] in place) and the sync time.
    project = kb.require_project()
    project.pop("civil3d", None)
    project["shared"] = {**config, "pulled": config["pulled"], "last_sync": now()}
    write_atomically(kb.project_file, json.dumps(project, indent=2) + "\n")

    views_dir = _copy_reports(kb, config)
    return {"project_file": str(path), "created": not existed, "analysis_folder": str(views_dir), **pushed, **pulled}


def _pull(kb: Knowledge, config: dict, notes: list[dict]) -> dict:
    """Notes other tools wrote become facts; a changed note supersedes its earlier fact.

    notes:  the "notes" list of <slug>.json (not changed here).
    config: the link config; its "pulled" record is updated in place (the caller saves it).
    For each note not written by this tool:
      - not seen before: added as a fact, sourced to 'shared:<tool>:note-N', topic 'from <tool label>'
        (e.g. 'from TBC'), confidence high, not key;
      - seen with the same text: skipped (so repeat syncs add nothing);
      - seen with a different text: a new fact that supersedes the one made from the old text.
    If a note's text is the same as an existing fact, Knowledge.add_fact adds the source (and any "supersedes" link)
    to that fact instead of making a duplicate; the record then points at that existing fact.
    Returns {"facts_pulled": new facts, "facts_updated_by_others": changed notes,
             "facts_pulled_by_tool": {"Civil 3D": 1, "TBC": 1}} (counts of new facts per tool).
    """
    record = config["pulled"]  # note id -> {"fact": fact id, "text": note text when pulled}
    added = superseded = 0
    by_tool: dict[str, int] = {}
    for note in notes:
        text = one_line(note.get("note", ""))
        note_id = note.get("id", "")
        tool = origin(note)
        # Skip empty or id-less notes, and our own notes (they came from our facts in the first place).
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
        # Only a genuinely new fact counts; "source added" (the statement was already known) isn't counted.
        elif action == "added":
            added += 1
            by_tool[label] = by_tool.get(label, 0) + 1
    return {"facts_pulled": added, "facts_updated_by_others": superseded, "facts_pulled_by_tool": by_tool}


def _push(kb: Knowledge, data: dict, extra_folders, include_drawing_folders: bool, max_notes: int) -> dict:
    """Add our folders and key facts to the shared project data (`data`, the parsed <slug>.json, changed in place).

    1. Folders: the drawing folders (if wanted) and `extra_folders`, as absolute normalized paths without a trailing
       slash, added when not already there (compared case-insensitively). Existing folders are never removed.
    2. Our existing notes whose fact was corrected get the text of the latest fact in the correction chain
       (fact-3 superseded by fact-8 superseded by fact-11 -> fact-11) and an "updated" time. Our notes without a
       "source" field get source "project-analyzer". Other tools' notes are not touched.
    3. New notes: the POINTER, then current key facts (oldest date first, undated last, at most `max_notes`), each
       added only if no note with the same text (case-insensitive) exists, with the next free note-N id.
    Returns {notes_added, notes_updated, notes_total, folders_linked (new ones), folders (the full list)}.
    """
    folders_before = len(data["folders"])
    for folder in [*(_drawing_folders(kb) if include_drawing_folders else []), *map(str, extra_folders)]:
        normalized = os.path.normpath(os.path.abspath(folder)).rstrip("\\/")
        if not any(normalized.lower() == f.lower() for f in data["folders"]):
            data["folders"].append(normalized)

    facts = kb.facts()
    by_id = {f["id"]: f for f in facts}
    superseded = kb.superseded_ids(facts)
    # old fact id -> id of the fact that corrects it (one step of the chain).
    replaced_by = {f["supersedes"]: f["id"] for f in facts if f.get("supersedes")}
    # Facts that came from the shared project aren't sent back; they're already its notes.
    # (A fact counts as shared-only when ALL its sources are shared notes; one extracted file is enough to send it.)
    key = [f for f in facts if f.get("key") and f["id"] not in superseded
           and not all(s["file"].startswith(("shared:", "civil3d:")) for s in f["sources"])]
    # Oldest first; "9999" puts undated facts last (so they're the ones cut by max_notes). Ids sort as text.
    key.sort(key=lambda f: (f.get("date") or "9999", f["id"]))

    notes = data["notes"]
    updated = 0
    for note in notes:
        if origin(note) != TOOL:
            continue  # never rewrite another tool's note
        # Upgrade our notes from before the source field existed (contract: missing source = civil3d-mcp-unified).
        note.setdefault("source", TOOL)
        m = _OWN_TEXT.search(note.get("note", ""))
        if not m or m.group(1) not in replaced_by:
            continue
        latest = m.group(1)
        # Follow the chain to the newest correction. (No loop is possible unless facts.jsonl was edited by hand:
        # add_fact only lets a fact supersede one that already exists, i.e. an older one.)
        while latest in replaced_by:
            latest = replaced_by[latest]
        note["note"] = _note_text(by_id[latest])
        note["updated"] = js_now()
        updated += 1

    # Built AFTER the updates above, so a corrected fact whose note was just updated in place isn't added again.
    known = {n.get("note", "").lower() for n in notes}
    # Next id: highest note-N of ANY tool + 1 (ids are shared by all tools and never reused).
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
    """The shared note for a fact: '<fact> (<date>) [source: <path>; fact-N]', on one line.

    e.g. 'The culvert is upsized to 36-inch RCP. (2026-10-03) [source: Documents\\minutes.docx; fact-1]'.
    The date part is left out for undated facts. The source shown is the first extracted file (a shared-note source
    only if there is nothing else). The trailing '; fact-N]' must stay: `_OWN_TEXT` relies on it.
    """
    when = f" ({fact['date']})" if fact.get("date") else ""
    source = next((s["path"] for s in fact["sources"] if not s["file"].startswith(("shared:", "civil3d:"))),
                  fact["sources"][0]["path"])
    return one_line(f"{fact['fact']}{when} [source: {source}; {fact['id']}]")


def _drawing_folders(kb: Knowledge) -> list[str]:
    """The outermost folders of the analysed folder that hold drawings, as absolute paths.

    Only drawings directly in the analysed folder count (depth 0, kind 'cad'), not ones inside archives or emails,
    which have no folder of their own on the drive. Shared projects match a drawing to a job by folder prefix, so a
    folder inside
    one already listed is dropped: CAD and CAD\\Sheets -> just CAD. Returns [] when the analysis has no source.
    """
    source = kb.store.get_meta("source")
    if not source:
        return []
    rows = kb.store.query("SELECT path FROM files WHERE depth = 0 AND kind = 'cad'")
    # Shortest first, so a parent folder is always kept before any folder inside it is considered.
    folders = sorted({os.path.normpath(os.path.join(os.path.abspath(source), os.path.dirname(r["path"]))) for r in rows},
                     key=len)
    # Projects are matched by folder prefix, so the outermost folders are enough.
    kept: list[str] = []
    for folder in folders:
        # `k + os.sep` so that "CAD2" isn't treated as inside "CAD".
        if not any(folder.lower() == k.lower() or folder.lower().startswith(k.lower() + os.sep) for k in kept):
            kept.append(folder)
    return kept


def _copy_reports(kb: Knowledge, config: dict) -> Path:
    """The knowledge views to analysis\\ and the automatic intel reports to analysis\\intel\\, with links pointing back
    to the extracted files (which stay in the analysis output folder).

    Rebuilds the views first (views.build_views), so the copies are current. Intel reports that don't exist (intel
    not run yet) are skipped. Existing copies are overwritten; nothing else in the files folder is touched.
    Returns the shared analysis folder: <knowledge_dir>\\projects\\<slug>\\analysis.
    The output folder's path is URL-encoded in the links (spaces -> %20), so they work in every Markdown viewer.
    """
    build_views(kb)
    target = Path(config["knowledge_dir"]) / "projects" / config["slug"] / "analysis"
    # Forward slashes and URL-encoded, e.g. 'D:/My%20Analysis/files', so the links become file:///D:/My%20Analysis/...
    files_dir = urllib.parse.quote((kb.out / "files").resolve().as_posix(), safe="/:")
    copies = [(kb.dir / v, target / v) for v in VIEW_NAMES]
    copies += [(kb.out / "intel" / r, target / "intel" / r) for r in INTEL_REPORTS if (kb.out / "intel" / r).exists()]
    for src, dst in copies:
        dst.parent.mkdir(parents=True, exist_ok=True)
        text = src.read_text(encoding="utf-8")
        # Markdown links and the pages' embedded data both point at ../files/; send them to the real folder.
        text = text.replace("](../files/", f"](file:///{files_dir}/").replace('"../files/', f'"file:///{files_dir}/')
        write_atomically(dst, text)
    return target
