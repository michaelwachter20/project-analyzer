"""Views of the knowledge base, written on request (`kb.py report`): never kept, never edited by hand.

Every statement in a view links to the file it came from (the real file in the job folder), so any claim can be
checked.

Where this sits in the pipeline
-------------------------------
The knowledge base (knowledge.py) is the facts, summaries, questions and rules tables of the project database, filled
by a person or an AI reading the job's files, and by Civil 3D MCP and TBC MCP while they work. This module turns them
into five Markdown pages that are easy to read and browse, in a folder the user names (`kb.py report --to DIR`, which
also writes the automatic reports). The pages are a snapshot: the database is the knowledge.

What it reads (through the Knowledge object)
--------------------------------------------
    facts       {"id": "fact-N", "fact", "topics", "date", "sources": [{"file", "path", "where"?}], "confidence",
                "key", "supersedes"?, "conflicts_with"?, "tool"}; a source's "file" is a file id, "user", or an MCP's
                "drawing:<path>" / "tbc:<path>" (shown as text: there's no file in the database to open)
    summaries   latest per file: {"file", "path", "summary", "points", "people", "dates"}
    questions   {"id": "q-N", "question", "topics", "sources", "status", "answer"?}
    rules       [{"id": "rule-N", "rule"}]
    practices   the suite's good practices (practices.py), listed in the overview

What it writes (into the folder given)
--------------------------------------
    OVERVIEW.md   project name, job folder, reading progress, fact and question counts, standing rules, practices in
                  use, key facts, the 40 most used topics (linking into INDEX.md)
    FACTS-TIMELINE.md   every dated fact (superseded ones struck through), grouped by year
    PEOPLE.md     one section per person:/org: topic with its facts, plus the files whose summaries name them; then
                  the people named in summaries that no fact is about yet
    ISSUES.md     facts that contradict each other, issue-type facts (risks, delays, claims...), open and answered
                  questions
    INDEX.md      every topic with all its facts (with HTML anchors so other pages can link to a topic), then every file
                  read, grouped by folder, with its summary and points

Key ideas
---------
- Nothing is deleted from the knowledge base: a correction is a new fact that "supersedes" the old one. Views show
  superseded facts struck through ("~~text~~ (superseded)") where history matters (timeline, people, index) and leave
  them out where only the current state matters (overview key facts and topic counts, issue list).
- Contradictions are recorded, not resolved ("conflicts_with"); ISSUES.md shows each such fact with the facts it
  conflicts with right under it.
- Typed topics ("person:J. Smith", "org:City of Springfield", "place:Pond 2", "doc:RFI 12"; see TYPED_TOPICS) give a
  topic a meaning; PEOPLE.md is built from the person: and org: ones.
- A fact another tool wrote (Civil 3D MCP, TBC MCP) is marked with the tool's name.
- Links open the job's own files (links.Linker), so they work while the job folder's drive is attached.

Known limits
------------
- ISSUE_TOPICS matching is exact (case-insensitive) on whole topics: a fact tagged "drainage issue" or "doc:CO 4" is
  not listed under issues unless it also carries one of the ISSUE_TOPICS words as a topic of its own.
- Two topics that differ only in punctuation or case ("Pond 2" and "pond-2") get the same anchor, so an OVERVIEW link
  jumps to whichever comes first in INDEX.md.
- People named in summaries are matched to person:/org: topics by exact (case-insensitive) name, so "J. Smith" in a
  summary and "person:John Smith" stay separate.

How to extend
-------------
- A new view: add a block to build_views() that builds `lines` and calls write("NAME.md", lines), add the name to
  VIEW_NAMES, and link it from the OVERVIEW "Also:" line.
- A new issue word: add it (lower case) to ISSUE_TOPICS.
- A new typed topic: add its prefix to TYPED_TOPICS in knowledge.py; _typed() then recognises it.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

from . import practices as practices_file
from .knowledge import TOOL, TOOL_LABELS, TYPED_TOPICS, Knowledge, now
from .links import Linker

# Topics (compared in lower case, whole topic only) that put a fact in the "Issues, risks, delays..." part of ISSUES.md.
ISSUE_TOPICS = {"issue", "risk", "dispute", "claim", "delay", "problem", "open item", "defect", "change order"}


# The files build_views() writes.
# FACTS-TIMELINE: TIMELINE.md is the automatic timeline (intel.render_reports), written into the same folder.
VIEW_NAMES = ("OVERVIEW.md", "FACTS-TIMELINE.md", "PEOPLE.md", "ISSUES.md", "INDEX.md")


# Set by build_views for the duration of one build: makes the links to the job's files.
_linker: Linker | None = None


def _link(source: dict) -> str:
    """A source as Markdown: a link to the file in the job folder, labelled with its path (and where in it).

    Args:
        source: a source as stored in facts/questions ({"file": file id, "path", "where"?}); a summary is passed in
            the same shape.

    A source with no file in the database (the user, a drawing or TBC project an MCP looked at) is shown as italic
    text; one merged from someone else's knowledge that names a file this database doesn't have says so. Square
    brackets in the label become parentheses so they can't break the link.
    """
    label = source["path"] + (f" ({source['where']})" if source.get("where") else "")
    label = label.replace("[", "(").replace("]", ")")
    if source.get("missing_here"):
        return f"{label} (not in this analysis)"
    if source["file"] == "user" or ":" in source["file"]:
        return f"*{label}*"
    url = _linker.url(source["file"]) if _linker else None
    return f"[{label}]({url})" if url else label


def _sources(fact: dict) -> str:
    """All of a fact's (or question's) sources as links separated by "; " (empty text when it has none)."""
    return "; ".join(_link(s) for s in fact.get("sources", []))


def _fact_line(fact: dict, superseded: set[str], with_date: bool = True) -> str:
    """One Markdown list item for a fact, with its id and sources.

    Args:
        fact: a fact (Knowledge.facts).
        superseded: ids of facts that a newer fact replaces (from kb.superseded_ids()); these are struck through.
        with_date: put the fact's date in front when it has one (every current caller leaves this True).

    Returns:
        e.g. "- 2023-04-12: CO 4 was approved for $12,400 *(medium confidence)* [fact-17] — [Contracts\\CO 4.pdf](..)".
        High confidence (the default) is not written, to keep lines short; only lower confidence is called out.
        A superseded fact reads "- ~~old text~~ (superseded) [fact-3] — ...".

    ISSUES.md relies on the line starting with "- " (it strips those two characters to nest a fact under another).
    """
    text = fact["fact"]
    if fact["id"] in superseded:
        text = f"~~{text}~~ (superseded)"
    if fact.get("tool") and fact["tool"] != TOOL:
        text += f" *({TOOL_LABELS.get(fact['tool'], fact['tool'])})*"
    date = f"{fact['date']}: " if with_date and fact.get("date") else ""
    conf = "" if fact.get("confidence", "high") == "high" else f" *({fact['confidence']} confidence)*"
    return f"- {date}{text}{conf} [{fact['id']}] — {_sources(fact)}"


def _anchor(topic: str) -> str:
    """The HTML anchor id for a topic in INDEX.md: lower case, every run of other characters turned into one "-".

    e.g. _anchor("person:J. Smith") -> "person-j-smith", _anchor("Pond 2") -> "pond-2". OVERVIEW.md links to
    "INDEX.md#<anchor>", and INDEX.md writes '<a id="<anchor>"></a>' above each topic heading, so both must use this.
    A topic with no letters or digits gets an empty anchor.
    """
    return re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")


def _typed(topic: str) -> tuple[str | None, str]:
    """Split a typed topic into (type, name).

    Args:
        topic: a fact topic, e.g. "person: Robin Lee", "Org:City of Springfield" or "drainage".

    Returns:
        ("person", "Robin Lee") / ("org", "City of Springfield") when the part before the first ":" is one of
        TYPED_TOPICS (any case) and something follows it; otherwise (None, topic unchanged), e.g. (None, "drainage")
        or (None, "note: see below") since "note" isn't a typed prefix. The type is lower-cased; the name keeps its
        case but loses surrounding spaces.
    """
    head, sep, rest = topic.partition(":")
    if sep and head.lower() in TYPED_TOPICS and rest.strip():
        return head.lower(), rest.strip()
    return None, topic


def build_views(kb: Knowledge, to_dir: Path) -> list[Path]:
    """Write every Markdown view of the knowledge base into `to_dir`.

    Args:
        kb: an open Knowledge object.
        to_dir: the folder to write into (created if needed).

    Returns:
        The paths written, in the order of VIEW_NAMES: OVERVIEW.md, FACTS-TIMELINE.md, PEOPLE.md, ISSUES.md, INDEX.md.

    Side effects:
        Overwrites those five files. The database is only read.

    Raises:
        KnowledgeError (from kb.require_project()) when the knowledge base has not been started with `kb.py init`.

    Each view is built as a list of lines and written in one go; see the module docstring for what each contains.
    """
    global _linker
    project = kb.require_project()
    _linker = Linker(kb.store)
    to_dir.mkdir(parents=True, exist_ok=True)
    # All facts, including superseded ones; `current` leaves those out. Most sections use one or the other on purpose:
    # history views (timeline, people, index, contradictions) show everything, state views show current facts only.
    facts = kb.facts()
    superseded = kb.superseded_ids(facts)
    current = [f for f in facts if f["id"] not in superseded]
    # {file id: latest summary entry}; older summaries of a re-read file stay in the log but aren't shown.
    summaries = kb.summaries()
    questions = kb.questions()
    prefs = kb.preferences()
    # Counts: readable_files/chars, files_read, chars_read, facts, facts_current, key_facts, questions_open ...
    progress = kb.progress()
    stamp = f"*Generated {now()} from the project database. Don't edit: it is a snapshot; run `kb.py report` again.*"
    written: list[Path] = []

    def write(name: str, lines: list[str]) -> None:
        """Write one view (lines joined with newlines, exactly one newline at the end) and remember its path."""
        path = to_dir / name
        path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        written.append(path)

    # --- OVERVIEW ---
    # max(..., 1) avoids dividing by zero before any file has been extracted.
    pct = 100 * progress["files_read"] / max(progress["readable_files"], 1)
    lines = [f"# {project['name']}", "", stamp, "",
             f"- Job folder: `{project.get('source') or '?'}`",
             f"- Files read: **{progress['files_read']:,} of {progress['readable_files']:,}** ({pct:.0f}%), "
             f"{progress['chars_read']:,} of {progress['readable_chars']:,} characters",
             f"- Facts: {progress['facts_current']:,} current ({progress['key_facts']:,} key), "
             f"{progress['facts'] - progress['facts_current']:,} superseded",
             f"- Open questions: {progress['questions_open']:,} ([ISSUES.md](ISSUES.md))",
             "- Also: [FACTS-TIMELINE.md](FACTS-TIMELINE.md), [PEOPLE.md](PEOPLE.md), [INDEX.md](INDEX.md)", ""]
    if prefs:
        lines += ["## Standing rules for this job", ""] + [f"- [{p['id']}] {p['rule']}" for p in prefs] + [""]
    practices = practices_file.current()
    if practices:
        lines += ["## Practices in use (all jobs)", ""] + [
            f"- [{p['id']}] {p['practice']} *({TOOL_LABELS.get(p.get('source'), p.get('source'))})*" for p in practices] + [""]
    # Key facts (marked key=True when added), current only, oldest first; undated ones sort last ("9999"), then by id.
    # Note: ids sort as text, so fact-10 comes before fact-9 among facts with the same date.
    key = sorted([f for f in current if f.get("key")], key=lambda f: (f.get("date") or "9999", f["id"]))
    lines += ["## Key facts", ""]
    # `[...] or [...]`: an empty list is false, so the placeholder line is used when there are no key facts.
    lines += [_fact_line(f, superseded) for f in key] or ["(none marked key yet)"]
    # How many current facts carry each topic (exact topic text, so "Drainage" and "drainage" count separately).
    topic_counts: dict[str, int] = defaultdict(int)
    for f in current:
        for t in f.get("topics", []):
            topic_counts[t] += 1
    if topic_counts:
        # The 40 most used topics, most facts first, then alphabetically; each links to its section in INDEX.md.
        top = sorted(topic_counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))[:40]
        lines += ["", "## Main topics", "", ", ".join(f"[{t}](INDEX.md#{_anchor(t)}) ({n})" for t, n in top)]
    write("OVERVIEW.md", lines)

    # --- TIMELINE ---
    # All dated facts, superseded ones included (struck through), so the timeline shows what was believed when.
    # Dates are text (YYYY, YYYY-MM or YYYY-MM-DD), which sorts chronologically; a year-only date sorts before every
    # more precise date of the same year. Ties are broken by id (as text).
    dated = sorted([f for f in facts if f.get("date")], key=lambda f: (f["date"], f["id"]))
    lines = ["# Timeline of the recorded facts", "", stamp, ""]
    year = None
    for f in dated:
        # A "## YYYY" heading each time the year changes (the list is sorted, so each year appears once).
        if f["date"][:4] != year:
            year = f["date"][:4]
            lines += ["", f"## {year}", ""]
        lines.append(_fact_line(f, superseded))
    undated = len(facts) - len(dated)
    if not dated:
        lines.append("(no dated facts yet)")
    lines += ["", f"*{undated:,} facts have no date and are listed in [INDEX.md](INDEX.md).*"]
    write("FACTS-TIMELINE.md", lines)

    # --- PEOPLE (person:/org: topics, plus the people named in file summaries) ---
    # {("person" | "org", name as written in the topic): [facts with that topic]}, all facts (superseded included).
    by_entity: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for f in facts:
        for t in f.get("topics", []):
            kind, name = _typed(t)
            if kind in ("person", "org"):
                by_entity[(kind, name)].append(f)
    # People listed in file summaries ("people": [...] given when the file was read), keyed by lower-case name so
    # spellings that differ only in case are merged: {name lower: [summaries]}; `display` keeps the first spelling.
    mentioned: dict[str, list[dict]] = defaultdict(list)
    display: dict[str, str] = {}
    for s in summaries.values():
        for person in s.get("people", []):
            mentioned[person.lower()].append(s)
            display.setdefault(person.lower(), person)
    lines = ["# People and organizations", "", stamp, ""]
    for kind, title in (("person", "People"), ("org", "Organizations")):
        # Names with that topic type, alphabetical ignoring case. Topic names are compared exactly, so
        # "person:Robin Lee" and "person:robin lee" get separate sections.
        entities = sorted([n for k, n in by_entity if k == kind], key=str.lower)
        lines += [f"## {title}", ""]
        if not entities:
            lines += ["(none yet)", ""]
        for name in entities:
            lines += [f"### {name}", ""]
            # Their facts, oldest first (undated first, as "" sorts before any date).
            lines += [_fact_line(f, superseded) for f in sorted(by_entity[(kind, name)], key=lambda f: f.get("date") or "")]
            # The files whose summaries name them (an org name can match too); at most 15 links, then "...".
            files = mentioned.get(name.lower(), [])
            if files:
                lines.append(f"- Named in {len(files)} file{'' if len(files) == 1 else 's'}: " + "; ".join(
                    _link({"file": s["file"], "path": s["path"]}) for s in files[:15]) + (" ..." if len(files) > 15 else ""))
            lines.append("")
    # Names that appear in summaries but match no person:/org: topic: leads for facts still to be recorded.
    loose = sorted({p for p in mentioned if not any(n.lower() == p for _, n in by_entity)})
    if loose:
        lines += ["## Also named in files (no facts recorded about them yet)", "",
                  ", ".join(f"{display[p]} ({len(mentioned[p])} files)" for p in loose)]
    write("PEOPLE.md", lines)

    # --- ISSUES (contradictions, issue-type topics, open questions) ---
    by_id = {f["id"]: f for f in facts}
    lines = ["# Issues, contradictions and open questions", "", stamp, "", "## Contradictions between sources", ""]
    # Every fact that declares conflicts (superseded ones included, so a contradiction stays visible after one side
    # is corrected), followed by the facts it conflicts with as indented sub-items. A pair is listed under the fact
    # that recorded the conflict (the later one), not twice.
    conflicts = [f for f in facts if f.get("conflicts_with")]
    for f in conflicts:
        lines.append(_fact_line(f, superseded))
        for other in f["conflicts_with"]:
            if other in by_id:
                # [2:] drops the "- " of the other fact's line so it nests as "  - conflicts with: ...".
                lines.append("  - conflicts with: " + _fact_line(by_id[other], superseded)[2:])
    if not conflicts:
        lines.append("(none recorded)")
    # Current facts with at least one issue-type topic (whole topic, any case; see ISSUE_TOPICS).
    issue_facts = [f for f in current if {t.lower() for t in f.get("topics", [])} & ISSUE_TOPICS]
    lines += ["", "## Issues, risks, delays, claims, change orders", ""]
    lines += [_fact_line(f, superseded) for f in sorted(issue_facts, key=lambda f: f.get("date") or "")] or ["(none recorded)"]
    lines += ["", "## Open questions (the files don't settle these)", ""]
    open_q = [q for q in questions if q.get("status") == "open"]
    for q in open_q:
        # Questions may have no sources; the " — sources" part is only added when there are some.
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
    # {topic: [facts]} over all facts; a fact with no topics is filed under "(no topic)" so nothing is left out.
    by_topic: dict[str, list[dict]] = defaultdict(list)
    for f in facts:
        for t in f.get("topics", []) or ["(no topic)"]:
            by_topic[t].append(f)
    lines = ["# Index", "", stamp, "", "## Facts by topic", ""]
    for topic in sorted(by_topic, key=str.lower):
        # An explicit HTML anchor, because Markdown viewers make heading ids in different ways; OVERVIEW links to it.
        lines += [f'<a id="{_anchor(topic)}"></a>', f"### {topic}", ""]
        lines += [_fact_line(f, superseded) for f in sorted(by_topic[topic], key=lambda f: (f.get("date") or "", f["id"]))]
        lines.append("")
    lines += ["## Files read", ""]
    # Summaries grouped by the folder of the file on the source. For a file found inside another file the path is
    # "outer.zip::inner/file.pdf"; the part before "::" (the top-level file) decides the folder, so attachments and
    # archive contents are listed with the file they came from.
    by_folder: dict[str, list[dict]] = defaultdict(list)
    for s in summaries.values():
        top = s["path"].split("::")[0]
        folder = str(Path(top).parent) if Path(top).parent != Path(".") else "(top level)"
        by_folder[folder].append(s)
    for folder in sorted(by_folder, key=str.lower):
        lines += [f"### {folder}", ""]
        for s in sorted(by_folder[folder], key=lambda s: s["path"].lower()):
            lines.append(f"- {_link({'file': s['file'], 'path': s['path']})}: {s['summary']}")
            # The summary's key points as nested items.
            lines += [f"  - {p}" for p in s.get("points", [])]
        lines.append("")
    write("INDEX.md", lines)
    return written
