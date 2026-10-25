"""Generated views of the knowledge base (never edited by hand; rebuilt from facts, summaries and questions),
and the export to civil3d-mcp-unified's knowledge folder.

Every statement in a view links to the content.txt it came from, so any claim can be checked.
"""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from pathlib import Path, PurePosixPath

from .knowledge import TYPED_TOPICS, Knowledge, KnowledgeError, now, one_line, write_atomically

VIEW_NAMES = ("OVERVIEW.md", "TIMELINE.md", "PEOPLE.md", "ISSUES.md", "INDEX.md")
ISSUE_TOPICS = {"issue", "risk", "dispute", "claim", "delay", "problem", "open item", "defect", "change order"}


def _link(source: dict) -> str:
    target = PurePosixPath("..", "files", source["file"][:2], source["file"], "content.txt")
    label = source["path"] + (f" ({source['where']})" if source.get("where") else "")
    label = label.replace("[", "(").replace("]", ")")
    return f"[{label}]({str(target).replace(' ', '%20')})"


def _sources(fact: dict) -> str:
    return "; ".join(_link(s) for s in fact.get("sources", []))


def _fact_line(fact: dict, superseded: set[str], with_date: bool = True) -> str:
    text = fact["fact"]
    if fact["id"] in superseded:
        text = f"~~{text}~~ (superseded)"
    date = f"{fact['date']}: " if with_date and fact.get("date") else ""
    conf = "" if fact.get("confidence", "high") == "high" else f" *({fact['confidence']} confidence)*"
    return f"- {date}{text}{conf} [{fact['id']}] — {_sources(fact)}"


def _anchor(topic: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")


def _typed(topic: str) -> tuple[str | None, str]:
    head, sep, rest = topic.partition(":")
    if sep and head.lower() in TYPED_TOPICS and rest.strip():
        return head.lower(), rest.strip()
    return None, topic


def build_views(kb: Knowledge) -> list[Path]:
    project = kb.require_project()
    facts = kb.facts()
    superseded = kb.superseded_ids(facts)
    current = [f for f in facts if f["id"] not in superseded]
    summaries = kb.summaries()
    questions = kb.questions()
    prefs = kb.preferences()
    progress = kb.progress()
    stamp = f"*Generated {now()} from facts.jsonl, summaries.jsonl and questions.jsonl. Don't edit; run `kb.py build-views`.*"
    written: list[Path] = []

    def write(name: str, lines: list[str]) -> None:
        path = kb.dir / name
        write_atomically(path, "\n".join(lines).rstrip() + "\n")
        written.append(path)

    # --- OVERVIEW ---
    pct = 100 * progress["files_read"] / max(progress["readable_files"], 1)
    lines = [f"# {project['name']}", "", stamp, "",
             f"- Source: `{project.get('source') or kb.store.get_meta('source')}`",
             f"- Files read: **{progress['files_read']:,} of {progress['readable_files']:,}** ({pct:.0f}%), "
             f"{progress['chars_read']:,} of {progress['readable_chars']:,} characters",
             f"- Facts: {progress['facts_current']:,} current ({progress['key_facts']:,} key), "
             f"{progress['facts'] - progress['facts_current']:,} superseded",
             f"- Open questions: {progress['questions_open']:,} ([ISSUES.md](ISSUES.md))",
             "- Also: [TIMELINE.md](TIMELINE.md), [PEOPLE.md](PEOPLE.md), [INDEX.md](INDEX.md)", ""]
    if prefs:
        lines += ["## Standing rules for this analysis", ""] + [f"- [{p['id']}] {p['rule']}" for p in prefs] + [""]
    key = sorted([f for f in current if f.get("key")], key=lambda f: (f.get("date") or "9999", f["id"]))
    lines += ["## Key facts", ""]
    lines += [_fact_line(f, superseded) for f in key] or ["(none marked key yet)"]
    topic_counts: dict[str, int] = defaultdict(int)
    for f in current:
        for t in f.get("topics", []):
            topic_counts[t] += 1
    if topic_counts:
        top = sorted(topic_counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))[:40]
        lines += ["", "## Main topics", "", ", ".join(f"[{t}](INDEX.md#{_anchor(t)}) ({n})" for t, n in top)]
    write("OVERVIEW.md", lines)

    # --- TIMELINE ---
    dated = sorted([f for f in facts if f.get("date")], key=lambda f: (f["date"], f["id"]))
    lines = ["# Timeline", "", stamp, ""]
    year = None
    for f in dated:
        if f["date"][:4] != year:
            year = f["date"][:4]
            lines += ["", f"## {year}", ""]
        lines.append(_fact_line(f, superseded))
    undated = len(facts) - len(dated)
    if not dated:
        lines.append("(no dated facts yet)")
    lines += ["", f"*{undated:,} facts have no date and are listed in [INDEX.md](INDEX.md).*"]
    write("TIMELINE.md", lines)

    # --- PEOPLE (person:/org: topics, plus the people named in file summaries) ---
    by_entity: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for f in facts:
        for t in f.get("topics", []):
            kind, name = _typed(t)
            if kind in ("person", "org"):
                by_entity[(kind, name)].append(f)
    mentioned: dict[str, list[dict]] = defaultdict(list)
    display: dict[str, str] = {}
    for s in summaries.values():
        for person in s.get("people", []):
            mentioned[person.lower()].append(s)
            display.setdefault(person.lower(), person)
    lines = ["# People and organizations", "", stamp, ""]
    for kind, title in (("person", "People"), ("org", "Organizations")):
        entities = sorted([n for k, n in by_entity if k == kind], key=str.lower)
        lines += [f"## {title}", ""]
        if not entities:
            lines += ["(none yet)", ""]
        for name in entities:
            lines += [f"### {name}", ""]
            lines += [_fact_line(f, superseded) for f in sorted(by_entity[(kind, name)], key=lambda f: f.get("date") or "")]
            files = mentioned.get(name.lower(), [])
            if files:
                lines.append(f"- Named in {len(files)} file{'' if len(files) == 1 else 's'}: " + "; ".join(
                    _link({"file": s["file"], "path": s["path"]}) for s in files[:15]) + (" ..." if len(files) > 15 else ""))
            lines.append("")
    loose = sorted({p for p in mentioned if not any(n.lower() == p for _, n in by_entity)})
    if loose:
        lines += ["## Also named in files (no facts recorded about them yet)", "",
                  ", ".join(f"{display[p]} ({len(mentioned[p])} files)" for p in loose)]
    write("PEOPLE.md", lines)

    # --- ISSUES (contradictions, issue-type topics, open questions) ---
    by_id = {f["id"]: f for f in facts}
    lines = ["# Issues, contradictions and open questions", "", stamp, "", "## Contradictions between sources", ""]
    conflicts = [f for f in facts if f.get("conflicts_with")]
    for f in conflicts:
        lines.append(_fact_line(f, superseded))
        for other in f["conflicts_with"]:
            if other in by_id:
                lines.append("  - conflicts with: " + _fact_line(by_id[other], superseded)[2:])
    if not conflicts:
        lines.append("(none recorded)")
    issue_facts = [f for f in current if {t.lower() for t in f.get("topics", [])} & ISSUE_TOPICS]
    lines += ["", "## Issues, risks, delays, claims, change orders", ""]
    lines += [_fact_line(f, superseded) for f in sorted(issue_facts, key=lambda f: f.get("date") or "")] or ["(none recorded)"]
    lines += ["", "## Open questions (the files don't settle these)", ""]
    open_q = [q for q in questions if q.get("status") == "open"]
    for q in open_q:
        src = "; ".join(_link(s) for s in q.get("sources", []))
        lines.append(f"- [{q['id']}] {q['question']}" + (f" — {src}" if src else ""))
    if not open_q:
        lines.append("(none)")
    answered = [q for q in questions if q.get("status") == "answered"]
    if answered:
        lines += ["", "## Answered questions", ""]
        lines += [f"- [{q['id']}] {q['question']} **Answer:** {q.get('answer', '')}" for q in answered]
    write("ISSUES.md", lines)

    # --- INDEX (every topic with its facts; every file read with its summary) ---
    by_topic: dict[str, list[dict]] = defaultdict(list)
    for f in facts:
        for t in f.get("topics", []) or ["(no topic)"]:
            by_topic[t].append(f)
    lines = ["# Index", "", stamp, "", "## Facts by topic", ""]
    for topic in sorted(by_topic, key=str.lower):
        lines += [f'<a id="{_anchor(topic)}"></a>', f"### {topic}", ""]
        lines += [_fact_line(f, superseded) for f in sorted(by_topic[topic], key=lambda f: (f.get("date") or "", f["id"]))]
        lines.append("")
    lines += ["## Files read", ""]
    by_folder: dict[str, list[dict]] = defaultdict(list)
    for s in summaries.values():
        top = s["path"].split("::")[0]
        folder = str(Path(top).parent) if Path(top).parent != Path(".") else "(top level)"
        by_folder[folder].append(s)
    for folder in sorted(by_folder, key=str.lower):
        lines += [f"### {folder}", ""]
        for s in sorted(by_folder[folder], key=lambda s: s["path"].lower()):
            lines.append(f"- {_link({'file': s['file'], 'path': s['path']})}: {s['summary']}")
            lines += [f"  - {p}" for p in s.get("points", [])]
        lines.append("")
    write("INDEX.md", lines)
    return written


# --- Export to civil3d-mcp-unified ---------------------------------------------------------------------------------


def civil3d_root(explicit: str | None) -> Path:
    """Same rules as civil3d-mcp-unified's knowledgeRoot(): CIVIL3D_KNOWLEDGE_DIR, else Documents\\Civil3DMcp-KnowledgeBase."""
    if explicit:
        return Path(explicit)
    configured = os.environ.get("CIVIL3D_KNOWLEDGE_DIR", "").strip()
    if configured:
        return Path(configured)
    return Path.home() / "Documents" / "Civil3DMcp-KnowledgeBase"


def civil3d_slug(name: str) -> str:
    """Matches projectNotes.ts: lowercase, non-alphanumerics to '-', trimmed, at most 64 characters."""
    return re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")[:64]


def _drawing_folders(kb: Knowledge) -> list[str]:
    source = kb.store.get_meta("source")
    if not source:
        return []
    rows = kb.store.query("SELECT path FROM files WHERE depth = 0 AND kind = 'cad'")
    folders = sorted({os.path.normpath(os.path.join(os.path.abspath(source), os.path.dirname(r["path"]))) for r in rows},
                     key=len)
    # A project folder covers its subfolders (civil3d-mcp-unified matches by prefix), so keep only the outermost.
    kept: list[str] = []
    for folder in folders:
        if not any(folder.lower() == k.lower() or folder.lower().startswith(k.lower() + os.sep) for k in kept):
            kept.append(folder)
    return kept


def export_civil3d(kb: Knowledge, name: str | None = None, kb_dir: str | None = None,
                   extra_folders=(), include_drawing_folders: bool = True, max_notes: int = 200) -> dict:
    """Write the project into civil3d-mcp-unified's knowledge folder, in the formats it already reads:

    projects\\<slug>.json      {name, folders, notes: [{id: note-N, note, added}]}: key facts become notes (added,
                               never removing the plugin's own notes); folders = the project's drawing folders
    projects\\<slug>\\analysis\\ the generated views, refreshed on every export
    """
    project = kb.require_project()
    name = one_line(name or project["name"])
    root = civil3d_root(kb_dir)
    slug = civil3d_slug(name)
    if not slug:
        raise KnowledgeError("The project name needs letters or digits.")
    project_json = root / "projects" / f"{slug}.json"
    existing = json.loads(project_json.read_text(encoding="utf-8-sig")) if project_json.exists() else None
    data = existing or {"name": name, "folders": [], "notes": []}

    folders = list(data.get("folders", []))
    candidates = [*(_drawing_folders(kb) if include_drawing_folders else []), *map(str, extra_folders)]
    for folder in candidates:
        normalized = os.path.normpath(os.path.abspath(folder)).rstrip("\\/")
        if not any(normalized.lower() == f.lower() for f in folders):
            folders.append(normalized)
    data["folders"] = folders

    facts = kb.facts()
    by_id = {f["id"]: f for f in facts}
    superseded = kb.superseded_ids(facts)
    replaced_by = {f["supersedes"]: f["id"] for f in facts if f.get("supersedes")}
    key = [f for f in facts if f.get("key") and f["id"] not in superseded]
    key.sort(key=lambda f: (f.get("date") or "9999", f["id"]))

    def note_text(fact: dict) -> str:
        # The fact id at the end lets a later export find this note again when the fact is corrected.
        when = f" ({fact['date']})" if fact.get("date") else ""
        return one_line(f"{fact['fact']}{when} [source: {fact['sources'][0]['path']}; {fact['id']}]")

    notes = list(data.get("notes", []))
    updated = 0
    # A fact corrected since the last export: update its note in place (civil3d's update action), never delete it.
    for note in notes:
        m = re.search(r"; (fact-\d+)\]$", note.get("note", ""))
        if not m or m.group(1) not in replaced_by:
            continue
        latest = m.group(1)
        while latest in replaced_by:
            latest = replaced_by[latest]
        note["note"] = note_text(by_id[latest])
        note["updated"] = now()
        updated += 1

    known = {n["note"].lower() for n in notes}
    numbers = [int(m.group(1)) for n in notes if (m := re.fullmatch(r"note-(\d+)", str(n.get("id", ""))))]
    next_number = max(numbers, default=0) + 1
    added = 0
    pointer = ("Full analysis of this project (overview, timeline, people, issues, index) is in this project's files "
               "folder under analysis\\. Facts there cite the original files.")
    for text in [pointer] + [note_text(f) for f in key[:max_notes]]:
        if text.lower() in known:
            continue
        notes.append({"id": f"note-{next_number}", "note": text, "added": now()})
        known.add(text.lower())
        next_number += 1
        added += 1
    data["notes"] = notes
    write_atomically(project_json, json.dumps(data, indent=2) + "\n")

    build_views(kb)
    analysis_dir = root / "projects" / slug / "analysis"
    analysis_dir.mkdir(parents=True, exist_ok=True)
    for view in VIEW_NAMES:
        text = (kb.dir / view).read_text(encoding="utf-8")
        # Links point at the extracted files, which stay in the analysis output folder.
        files_dir = (kb.out / "files").resolve().as_posix()
        text = text.replace("](../files/", f"](file:///{files_dir}/")
        write_atomically(analysis_dir / view, text)
    return {"project_file": str(project_json), "analysis_folder": str(analysis_dir), "folders": folders,
            "notes_added": added, "notes_updated": updated, "notes_total": len(notes), "key_facts": len(key),
            "created": existing is None}
