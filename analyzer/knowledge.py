"""The project knowledge base (step 2): what was learned from reading the extracted files.

Where it sits
-------------
Step 1 (`analyze.py run`, analyzer/pipeline.py) turns every file of a project folder into text
(<out>\\files\\<xx>\\<id>\\content.txt) and records each file in SQLite (<out>\\analysis.db, see store.py). Step 2 is a
person or an AI reading that text and writing down what it says. This module is the storage layer for step 2; the
command line on top of it is kb.py, the generated Markdown views are in views.py, and the sharing with the other
tools of the suite (civil3d-mcp-unified, TBC MCP) is in shared.py.

Modeled on civil3d-mcp-unified's knowledge base (src/tools/knowledgeBase.ts, projectNotes.ts):

    <out>\\knowledge\\
        project.json        name, source, created
        preferences.json    the user's standing rules for this analysis               (pref-N)
        summaries.jsonl     one entry per file read; the reading log, so reading resumes
        facts.jsonl         one fact per line, with topics, date and sources (fact-N); append-only
        questions.jsonl     what the files don't settle, for the user to answer       (q-N)
        OVERVIEW.md, TIMELINE.md, PEOPLE.md, ISSUES.md, INDEX.md   generated views (views.py)

Rules carried over: plain files; small entries with ids and timestamps; duplicate check on add; atomic writes;
add, never delete (a correction is a new fact that `supersedes` the old one). Added for analysis: every fact must
cite at least one extracted file, and contradictions are recorded (`conflicts_with`) instead of resolved silently.

File formats (all UTF-8, LF line endings; read with BOM tolerance)
------------------------------------------------------------------
project.json      {"name": "Elm Street Drainage", "source": "<analysed folder>", "created": "<UTC ISO time>",
                   "updated"?: ..., "shared"?: {...link to the suite's shared project, written by shared.py...}}
preferences.json  {"preferences": [{"id": "pref-1", "rule": "The 2019 folder holds superseded drafts",
                   "added": "<time>"}]}
summaries.jsonl   one JSON object per line: {"file": "<file id>", "path": "<relative path>", "summary": "...",
                   "points": [...], "people": [...], "dates": [...], "added": "<time>"}. Re-reading a file appends
                   another line; the newest line per file wins (see `Knowledge.summaries`).
facts.jsonl       one JSON object per line: {"id": "fact-7", "fact": "...", "topics": [...], "date": "2026-10-03"|null,
                   "sources": [{"file": "<file id>", "path": "...", "where"?: "p.3"}], "confidence": "high",
                   "key": true|false, "added": "<time>", "updated"?: ..., "supersedes"?: "fact-3",
                   "conflicts_with"?: ["fact-5"]}
questions.jsonl   {"id": "q-1", "question": "...", "topics": [...], "sources": [...], "status": "open"|"answered",
                   "added": ..., "answer"?: ..., "answered"?: ...}

Timestamps are UTC ISO 8601 to the second ("2026-10-25T21:42:47+00:00"), see `now`. (The shared project files use
JavaScript's millisecond form instead; shared.py has its own `js_now` for those.)

Source references (what `--source` / `file_ref` accept, see `Knowledge.resolve_source`)
-------------------------------------------------------------------------------------
    '<file id>'                    the id column of inventory.csv / the files table
    '<file id>@p.3'                the same, plus where in the file (page, sheet, message...) - free text after '@'
    'Documents\\minutes.docx'       an exact relative path from inventory.csv (also with '@where')
    'shared:<tool>:note-N'         a note another tool wrote in the suite's shared project (shared.py), e.g.
                                   'shared:tbc:note-2'; the older form 'civil3d:note-N' is still accepted

Key ideas
---------
- Facts are never deleted or edited in place except for two narrow cases: the same statement from another file adds
  that file to the existing fact's sources, and nothing else. A correction is a NEW fact with `supersedes`; the views
  strike the old one out. Questions are the exception: answering one updates its line (status, answer).
- Preferences, unlike facts, can be removed (they are the user's own rules, as in civil3d-mcp-unified).
- The reading queue lists every extracted file not summarized yet, in folder order or importance order (the latter
  uses the automatic connections that `analyze.py intel` writes into analysis.db).
- Every write goes through `write_atomically` (temp file + rename), so a crash never leaves half a file.

Known limits
------------
- Appending rewrites the whole JSONL file each time (to stay atomic); fine for tens of thousands of entries.
- Duplicate checks are exact, case-insensitive text matches after whitespace is collapsed: "36-inch" and "36 inch"
  are different facts.
- A path that itself contains '@' can't be used as a source (everything after the first '@' is taken as "where");
  use the file id instead.
- Nothing here locks the files: two kb.py processes writing at the same moment can lose one entry.

How to extend
-------------
- A new entry type: add a `<name>_file` property, a reader (via `read_jsonl`), an `add_<name>` method that validates,
  checks duplicates and calls `_append`, a branch in `import_jsonl`, a command in kb.py, and (if it should show up)
  a section in views.py.
- A new field on facts: add a keyword argument to `add_fact`, store it in `entry`, pass it through `import_jsonl` and
  kb.py's add-fact; old lines without the field must keep working (read it with .get()).
- A new kind of source reference: extend the regex at the top of `resolve_source` and teach views.py's `_link` how to
  show it (views treat "shared:"/"civil3d:" sources as text, not links).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .store import Store

# Allowed values of a fact's "confidence" field (also the choices of kb.py add-fact --confidence).
CONFIDENCE = ("high", "medium", "low")
# Kinds whose own text is just a list of what's inside; their contents are read instead.
NOT_READ_DIRECTLY = ("archive", "mailbox")
# Topic prefixes with a meaning in the views: person:J. Smith, org:City of Springfield, place:Pond 2, doc:RFI 12.
TYPED_TOPICS = ("person", "org", "place", "doc")


class KnowledgeError(Exception):
    """A problem the user can fix: bad input (empty text, unknown source or id, bad date) or a missing prerequisite
    (no analysis, no `kb.py init` yet, no automatic connections yet). kb.py prints the message as "error: ..." and
    exits with code 1; `import_jsonl` records it per line and carries on."""
    pass


def now() -> str:
    """The current UTC time, ISO 8601 to the second, e.g. '2026-10-25T21:42:47+00:00'. Used for every
    added / updated / answered / created timestamp in the knowledge files."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def one_line(value: str) -> str:
    """`value` as a single trimmed line: every run of whitespace (including newlines and tabs) becomes one space.
    None and '' give ''. Used on all user text so each JSONL entry stays one line and duplicate checks aren't fooled
    by extra spaces."""
    return re.sub(r"\s+", " ", str(value or "")).strip()


def write_atomically(path: Path, text: str) -> None:
    """Write `text` to `path` so that readers only ever see the old file or the complete new one.

    The text goes to a temporary file next to the target (same folder, so the rename stays on one drive), named
    '.<name>.<process id>.tmp' so two processes never share a temp file; then os.replace swaps it in, which is
    atomic on Windows and POSIX. Parent folders are created. Also used by shared.py and views.py.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    # LF line endings on every platform, as civil3d-mcp-unified and TBC MCP write the shared files.
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def read_jsonl(path: Path) -> list[dict]:
    """All entries of a JSON-lines file, in file order. A missing file gives [].

    Read as 'utf-8-sig' so a byte-order mark (added if someone saved the file in Notepad) is tolerated. Blank lines
    and lines that aren't valid JSON are skipped silently.
    """
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a damaged line never blocks reading the rest
    return entries


def write_jsonl(path: Path, entries: list[dict]) -> None:
    """Rewrite a whole JSON-lines file (one compact JSON object per line), atomically.

    Used when an existing entry changes (a source added to a fact, a question answered). ensure_ascii=False keeps
    names like "Café" readable in Notepad instead of \\u escapes.
    """
    write_atomically(path, "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))


def next_id(entries: list[dict], prefix: str) -> str:
    """The next free id for `prefix`: highest existing '<prefix>-N' + 1, e.g. ['fact-1', 'fact-7'] -> 'fact-8'.

    Ids that don't have exactly that form are ignored; an empty list gives '<prefix>-1'. Because facts and questions
    are never deleted, their numbers are never reused. Preferences can be removed, so removing the highest
    'pref-N' lets the next added preference get the same number again.
    """
    numbers = [int(m.group(1)) for e in entries if (m := re.fullmatch(rf"{prefix}-(\d+)", str(e.get("id", ""))))]
    return f"{prefix}-{max(numbers, default=0) + 1}"


@dataclass
class Source:
    """One resolved source of a fact, question or summary.

    file:  the file id from analysis.db, or 'shared:<tool>:note-N' for a note from the suite's shared project.
    path:  the file's path relative to the analysed folder (for a shared note: a readable label such as
           'TBC project note note-2'), so entries stay understandable even without the database.
    where: optional position inside the file, free text ('p.3', 'Sheet2', 'message 4'); None when not given.
    """
    file: str
    path: str
    where: str | None = None

    def as_dict(self) -> dict:
        """The form stored in facts.jsonl / questions.jsonl: {"file", "path"} plus "where" only when it is set."""
        d = {"file": self.file, "path": self.path}
        if self.where:
            d["where"] = self.where
        return d


class Knowledge:
    """The knowledge base of one analysis output folder (`out`): reads and writes the files in <out>\\knowledge\\
    and looks files up in <out>\\analysis.db.

    Every method re-reads the files it needs, so several short-lived Knowledge objects (or a person editing in
    Notepad between commands) never work from stale data. Call `close()` when done, to close the database.

    Raises KnowledgeError when <out>\\analysis.db doesn't exist (step 1 hasn't been run on that folder).
    """

    def __init__(self, out: Path):
        self.out = out
        self.dir = out / "knowledge"
        db = out / "analysis.db"
        # Checked before opening: Store() would otherwise create an empty database in a wrong folder.
        if not db.exists():
            raise KnowledgeError(f"No analysis in {out} (run analyze.py run first).")
        self.store = Store(db)

    # --- files -----------------------------------------------------------------------------------------------------
    # Where each knowledge file lives. None of them has to exist yet; readers treat a missing file as empty.

    @property
    def project_file(self) -> Path:
        """<out>\\knowledge\\project.json: the project's name, the analysed folder and the shared-project link."""
        return self.dir / "project.json"

    @property
    def preferences_file(self) -> Path:
        """<out>\\knowledge\\preferences.json: the user's standing rules for this analysis."""
        return self.dir / "preferences.json"

    @property
    def summaries_file(self) -> Path:
        """<out>\\knowledge\\summaries.jsonl: the reading log (one summary per file read)."""
        return self.dir / "summaries.jsonl"

    @property
    def facts_file(self) -> Path:
        """<out>\\knowledge\\facts.jsonl: every fact, including superseded ones."""
        return self.dir / "facts.jsonl"

    @property
    def questions_file(self) -> Path:
        """<out>\\knowledge\\questions.jsonl: open and answered questions."""
        return self.dir / "questions.jsonl"

    def close(self) -> None:
        """Close the analysis database (commits first; see Store.close)."""
        self.store.close()

    # --- project ---------------------------------------------------------------------------------------------------

    def init(self, name: str) -> dict:
        """Start the knowledge base (write project.json), or rename it if it already exists.

        name: the project's name, e.g. "Elm Street Drainage" (whitespace collapsed; must not be empty).
        Returns the project dict ({"name", "source", "created", ...}). On a rerun with the same name nothing is
        written; with a new name only "name" and "updated" change, so the shared-project link is kept.
        "source" is the analysed folder as recorded by step 1 (analysis.db meta 'source').
        Raises KnowledgeError for an empty name.
        """
        name = one_line(name)
        if not name:
            raise KnowledgeError("Give the project a name.")
        project = self.project()
        if project:
            if project["name"] != name:
                project["name"] = name
                project["updated"] = now()
                write_atomically(self.project_file, json.dumps(project, indent=2) + "\n")
            return project
        # "id" tells knowledge bases apart when they're merged (transfer.py): it never changes, even on a rename.
        project = {"name": name, "id": uuid.uuid4().hex[:12], "source": self.store.get_meta("source"),
                   "created": now()}
        write_atomically(self.project_file, json.dumps(project, indent=2) + "\n")
        return project

    def identity(self) -> str:
        """This knowledge base's permanent id (project.json "id"; for one started before ids existed, derived from its
        creation time, which never changes either). Used by transfer.py to recognise what was already merged."""
        project = self.require_project()
        return project.get("id") or hashlib.sha1(str(project.get("created", "")).encode()).hexdigest()[:12]

    def project(self) -> dict | None:
        """The contents of project.json, or None when `init` hasn't been run. A damaged file raises
        json.JSONDecodeError (not caught: it needs fixing by hand)."""
        if not self.project_file.exists():
            return None
        return json.loads(self.project_file.read_text(encoding="utf-8-sig"))

    def require_project(self) -> dict:
        """Like `project`, but raises KnowledgeError (telling the user to run `kb.py init`) when there is none."""
        project = self.project()
        if not project:
            raise KnowledgeError("No knowledge base yet: run `kb.py init --project NAME` first.")
        return project

    # --- sources ---------------------------------------------------------------------------------------------------

    def resolve_source(self, ref: str) -> Source:
        """'<file id>', '<file id>@p.3', an exact path from inventory.csv (optionally '@where'), or
        'shared:<tool>:note-N' (a note another tool wrote in the shared project; see shared.py).

        Returns a Source. Lookup order for files: by id first, then by exact relative path (as in inventory.csv,
        case-sensitive, backslashes, 'outer.zip::inner/file' for files inside other files). Any file in the
        database counts, whatever its status. Shared-note references are NOT checked against the shared project
        file: they are only reformatted ('civil3d:note-N' becomes 'shared:civil3d:note-N').
        Raises KnowledgeError when no file has that id or path.

        Examples:
            'a1b2c3...@p.3'          -> Source('a1b2c3...', 'Documents\\minutes.pdf', 'p.3')
            'Documents\\minutes.docx' -> Source('<its id>', 'Documents\\minutes.docx', None)
            'shared:tbc:note-2'      -> Source('shared:tbc:note-2', 'TBC project note note-2')
        """
        ref = ref.strip()
        # Group 1/2: 'shared:<tool>:note-N'. Group 3: the older 'civil3d:note-N' (from before TBC MCP joined), which
        # always meant a Civil 3D note.
        if m := re.fullmatch(r"shared:([\w-]+):(note-\d+)|civil3d:(note-\d+)", ref):
            tool, note = (m.group(1), m.group(2)) if m.group(1) else ("civil3d", m.group(3))
            # Readable names for the known tools; any other tool is shown by its own key.
            label = {"civil3d": "Civil 3D", "tbc": "TBC"}.get(tool, tool)
            return Source(f"shared:{tool}:{note}", f"{label} project note {note}")
        # Split off '@where' at the FIRST '@'. A leading '@' is not a separator (there would be no file part), so the
        # whole text is then looked up as is (and fails).
        target, _, where = ref.partition("@") if "@" in ref and not ref.startswith("@") else (ref, "", "")
        rows = self.store.query("SELECT id, path FROM files WHERE id = ?", (target,))
        if not rows:
            rows = self.store.query("SELECT id, path FROM files WHERE path = ?", (target,))
        if not rows:
            raise KnowledgeError(f"Unknown source '{target}': use a file id or path from inventory.csv.")
        return Source(rows[0]["id"], rows[0]["path"], where.strip() or None)

    def content_path(self, file_id: str) -> Path:
        """Where step 1 wrote a file's extracted text: <out>\\files\\<first 2 characters of id>\\<id>\\content.txt.
        (The two-character folder keeps any one folder from holding hundreds of thousands of entries.) The file
        may not exist if extraction failed."""
        return self.out / "files" / file_id[:2] / file_id / "content.txt"

    # --- preferences (as civil3d-mcp-unified) ---------------------------------------------------------------------

    def preferences(self) -> list[dict]:
        """All standing rules, in the order added: [{"id": "pref-N", "rule": "...", "added": "<time>"}]."""
        if not self.preferences_file.exists():
            return []
        return json.loads(self.preferences_file.read_text(encoding="utf-8-sig")).get("preferences", [])

    def _last_pref_number(self) -> int:
        """The highest preference number ever given out (kept in preferences.json as "last_id"), so a removed
        preference's id is never given to a new one."""
        if not self.preferences_file.exists():
            return 0
        data = json.loads(self.preferences_file.read_text(encoding="utf-8-sig"))
        numbers = [int(m.group(1)) for p in data.get("preferences", [])
                   if (m := re.fullmatch(r"pref-(\d+)", str(p.get("id", ""))))]
        return max([int(data.get("last_id", 0) or 0), *numbers])

    def _save_preferences(self, prefs: list[dict], last_id: int) -> None:
        write_atomically(self.preferences_file,
                         json.dumps({"preferences": prefs, "last_id": last_id}, indent=2) + "\n")

    def add_preference(self, rule: str, extra: dict | None = None) -> tuple[str, dict]:
        """Add a standing rule for this analysis ("The 2019 folder holds superseded drafts").

        extra: optional fields stored with the rule (transfer.py records where a merged rule came from).
        Returns ("added", new entry) or, when the same rule exists already (case-insensitive), ("unchanged",
        existing entry) without writing. Rewrites preferences.json. Ids are never reused, even after a removal.
        Raises KnowledgeError for an empty rule or when the knowledge base hasn't been started (`kb.py init`).
        """
        self.require_project()
        text = one_line(rule)
        if not text:
            raise KnowledgeError("The preference is empty.")
        prefs = self.preferences()
        dup = next((p for p in prefs if p["rule"].lower() == text.lower()), None)
        if dup:
            return "unchanged", dup
        number = self._last_pref_number() + 1
        pref = {"id": f"pref-{number}", "rule": text, "added": now(), **(extra or {})}
        self._save_preferences(prefs + [pref], number)
        return "added", pref

    def remove_preference(self, pref_id: str) -> dict:
        """Delete the preference with id `pref_id` ('pref-2') and return it. Unlike facts, preferences really are
        removed (they're the user's own rules, as in civil3d-mcp-unified); its id is not reused.
        Raises KnowledgeError for an unknown id."""
        prefs = self.preferences()
        pref = next((p for p in prefs if p["id"] == pref_id), None)
        if not pref:
            raise KnowledgeError(f"No preference '{pref_id}'.")
        self._save_preferences([p for p in prefs if p["id"] != pref_id], self._last_pref_number())
        return pref

    # --- summaries (the reading log) ------------------------------------------------------------------------------

    def summaries(self) -> dict[str, dict]:
        """Latest summary per file (re-reading a file adds a newer entry; older ones stay in the log).

        Returns {file id: summary entry}. A file counts as "read" (and leaves the reading queue) once it has a key
        here. Entries are in file order, so a later line for the same file simply overwrites the earlier one.
        """
        latest: dict[str, dict] = {}
        for entry in read_jsonl(self.summaries_file):
            latest[entry["file"]] = entry
        return latest

    def add_summary(self, file_ref: str, summary: str, points=(), people=(), dates=()) -> dict:
        """Record that a file was read, with what it says.

        file_ref: a source reference (file id or exact path; see `resolve_source`). Any '@where' part is ignored.
        summary:  a few sentences on what the file is and says (must not be empty).
        points, people, dates: optional lists of short strings; blank ones are dropped. Dates are free text here
                  (unlike facts, they aren't validated).
        Returns the entry appended to summaries.jsonl. There is no duplicate check: a second summary of the same file
        is appended and becomes the current one. Raises KnowledgeError for an unknown file, an empty summary, or when
        the knowledge base hasn't been started (`kb.py init`).
        """
        self.require_project()
        source = self.resolve_source(file_ref)
        text = one_line(summary)
        if not text:
            raise KnowledgeError("The summary is empty.")
        entry = {
            "file": source.file, "path": source.path, "summary": text,
            "points": [one_line(p) for p in points if one_line(p)],
            "people": [one_line(p) for p in people if one_line(p)],
            "dates": [one_line(d) for d in dates if one_line(d)],
            "added": now(),
        }
        self._append(self.summaries_file, entry)
        return entry

    # --- facts ----------------------------------------------------------------------------------------------------

    def facts(self) -> list[dict]:
        """Every fact in facts.jsonl, in the order added, including superseded ones (see `superseded_ids`)."""
        return read_jsonl(self.facts_file)

    def superseded_ids(self, facts: list[dict] | None = None) -> set[str]:
        """Ids of facts that a newer fact corrects ({"fact-2", ...}): every value of a "supersedes" field.

        Pass `facts` when they're already loaded, to avoid reading the file again. A fact is "current" when its id
        is not in this set.
        """
        return {f["supersedes"] for f in (facts if facts is not None else self.facts()) if f.get("supersedes")}

    def add_fact(self, fact: str, sources: list[str], topics=(), date: str | None = None,
                 confidence: str = "high", key: bool = False, supersedes: str | None = None,
                 conflicts_with=()) -> tuple[str, dict]:
        """Record one fact, with at least one source.

        fact:           one statement, e.g. "The culvert is upsized to 36-inch RCP." (whitespace collapsed).
        sources:        source references (see `resolve_source`): ['<file id>@p.3', 'Documents\\minutes.docx',
                        'shared:tbc:note-2']. At least one is required; all must resolve.
        topics:         labels for search and the views: 'person:J. Smith', 'org:Acme Paving', 'place:Pond 2',
                        'doc:RFI 12' (see TYPED_TOPICS) or plain subjects ('culvert'). Stored de-duplicated and
                        sorted case-insensitively.
        date:           the date the fact is ABOUT (not when it was recorded): 'YYYY', 'YYYY-MM' or 'YYYY-MM-DD'.
        confidence:     'high' (default), 'medium' or 'low'.
        key:            True for the facts that matter most: they lead the overview and are what shared.py sends to
                        the suite's shared project.
        supersedes:     id of an existing fact this one corrects ('fact-3'); the old one stays, marked superseded.
        conflicts_with: ids of existing facts this one contradicts; both stay and ISSUES.md lists the conflict.

        Returns (action, fact entry), action being:
          "added"         a new line was appended to facts.jsonl;
          "source added"  the same statement (case-insensitive) already existed, so the new sources were added to it
                          and facts.jsonl was rewritten (no duplicate fact);
          "updated"       the same statement and sources existed, but this call adds something to it (see below);
          "unchanged"     nothing new; nothing written.
        When the statement exists already, what this call adds is merged into it: new sources, new topics, key=True,
        a date when it had none, a supersedes link when it had none, and new conflicts_with links. Nothing already on
        the fact is removed or replaced.
        Raises KnowledgeError for empty text, no sources, an unknown source, a bad confidence or date, an unknown
        id in supersedes / conflicts_with, or when the knowledge base hasn't been started (`kb.py init`). All checks
        run before anything is written.
        """
        self.require_project()
        text = one_line(fact)
        if not text:
            raise KnowledgeError("The fact is empty.")
        if not sources:
            raise KnowledgeError("Every fact needs at least one source (a file id or path from inventory.csv).")
        resolved = [self.resolve_source(s).as_dict() for s in sources]
        if confidence not in CONFIDENCE:
            raise KnowledgeError(f"confidence must be one of {', '.join(CONFIDENCE)}.")
        # Only the shape is checked (so '2026-13' would pass); views sort dates as text, which this shape keeps in
        # chronological order.
        if date and not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", date.strip()):
            raise KnowledgeError("date must be YYYY, YYYY-MM or YYYY-MM-DD (the date the fact is about).")
        facts = self.facts()
        known = {f["id"] for f in facts}
        # Links must point at facts that exist, so the views never show a dangling "supersedes fact-99".
        for ref in [supersedes, *conflicts_with]:
            if ref and ref not in known:
                raise KnowledgeError(f"No fact '{ref}'.")
        dup = next((f for f in facts if f["fact"].lower() == text.lower()), None)
        if dup:
            # Same statement again (another file, another person): merge into the existing fact, never duplicate it.
            # Sources are compared as whole dicts, so the same file with a different '@where' counts as new.
            new_sources = [s for s in resolved if s not in dup["sources"]]
            dup["sources"].extend(new_sources)
            changed = bool(new_sources)
            new_topics = {one_line(t) for t in topics if one_line(t)} - set(dup.get("topics", []))
            if new_topics:
                dup["topics"] = sorted(set(dup.get("topics", [])) | new_topics, key=str.lower)
                changed = True
            if key and not dup.get("key"):
                dup["key"] = changed = True
            if date and not dup.get("date"):
                dup["date"], changed = date.strip(), True
            if supersedes and supersedes != dup["id"] and not dup.get("supersedes"):
                dup["supersedes"], changed = supersedes, True
            new_conflicts = [c for c in conflicts_with if c and c != dup["id"] and c not in dup.get("conflicts_with", [])]
            if new_conflicts:
                dup["conflicts_with"] = dup.get("conflicts_with", []) + new_conflicts
                changed = True
            if not changed:
                return "unchanged", dup
            dup["updated"] = now()
            # The one in-place edit of facts.jsonl: the whole file is rewritten with the extended entry.
            write_jsonl(self.facts_file, facts)
            return ("source added" if new_sources else "updated"), dup
        entry = {
            "id": next_id(facts, "fact"),
            "fact": text,
            "topics": sorted({one_line(t) for t in topics if one_line(t)}, key=str.lower),
            "date": date.strip() if date else None,
            "sources": resolved,
            "confidence": confidence,
            "key": bool(key),
            "added": now(),
        }
        # Optional fields are only written when used, to keep lines short.
        if supersedes:
            entry["supersedes"] = supersedes
        if conflicts_with:
            # Recorded on the new fact only (one direction); ISSUES.md lists the pair under this (the later) fact.
            entry["conflicts_with"] = [c for c in conflicts_with if c]
        self._append(self.facts_file, entry)
        return "added", entry

    # --- questions ------------------------------------------------------------------------------------------------

    def questions(self) -> list[dict]:
        """Every question in questions.jsonl (open and answered), in the order added."""
        return read_jsonl(self.questions_file)

    def add_question(self, question: str, topics=(), sources=()) -> tuple[str, dict]:
        """Record something the files don't settle, for the user to answer.

        question: the question text (must not be empty).
        topics:   as for facts (stored de-duplicated and sorted).
        sources:  optional source references that raised the question (see `resolve_source`); may be empty.
        Returns ("added", entry) or ("unchanged", existing) when the same question (case-insensitive) exists.
        New questions get status "open". Raises KnowledgeError for empty text, an unknown source, or when the
        knowledge base hasn't been started (`kb.py init`).
        """
        self.require_project()
        text = one_line(question)
        if not text:
            raise KnowledgeError("The question is empty.")
        questions = self.questions()
        dup = next((q for q in questions if q["question"].lower() == text.lower()), None)
        if dup:
            return "unchanged", dup
        entry = {"id": next_id(questions, "q"), "question": text,
                 "topics": sorted({one_line(t) for t in topics if one_line(t)}, key=str.lower),
                 "sources": [self.resolve_source(s).as_dict() for s in sources],
                 "status": "open", "added": now()}
        self._append(self.questions_file, entry)
        return "added", entry

    def answer_question(self, question_id: str, answer: str) -> dict:
        """Mark question `question_id` ('q-3') answered, with `answer`, and return the updated entry.

        The question line is updated in place (status "answered", "answer", "answered" timestamp) and
        questions.jsonl rewritten. Answering again overwrites the earlier answer; an empty answer isn't rejected.
        An answer that is itself a fact about the project should also be recorded with `add_fact`.
        Raises KnowledgeError for an unknown id.
        """
        self.require_project()
        questions = self.questions()
        q = next((x for x in questions if x["id"] == question_id), None)
        if not q:
            raise KnowledgeError(f"No question '{question_id}'.")
        q.update(status="answered", answer=one_line(answer), answered=now())
        write_jsonl(self.questions_file, questions)
        return q

    # --- batch import ---------------------------------------------------------------------------------------------

    def import_jsonl(self, path: Path) -> dict:
        """One entry per line: {"type": "summary"|"fact"|"question"|"preference", ...same fields as the commands}.

        Lines that fail are reported and skipped; the rest are kept.

        Fields per type (optional ones in brackets; defaults as in the matching add_* method):
            summary     file, summary, [points], [people], [dates]
            fact        fact, sources (list), [topics], [date], [confidence], [key], [supersedes], [conflicts_with]
            question    question, [topics], [sources]
            preference  rule
        Example line: {"type": "fact", "fact": "CO 4 is $12,500.00.", "sources": ["<id>@p.2"], "key": true}

        Lines are applied in order, each written immediately, so a fact may supersede a fact added earlier in the
        same file. Lines that aren't valid JSON are skipped silently by `read_jsonl` (they aren't counted or reported).
        Returns {"counts": {"summary": 3, "fact added": 10, "fact source added": 1, ...}, "errors": ["line 4: ..."]}.
        Line numbers count only the lines that parsed (blank or damaged lines are not numbered).
        """
        counts: dict[str, int] = {}
        errors: list[str] = []
        for number, entry in enumerate(read_jsonl(path), start=1):
            kind = entry.get("type")
            try:
                if kind == "summary":
                    self.add_summary(entry["file"], entry["summary"], entry.get("points", ()),
                                     entry.get("people", ()), entry.get("dates", ()))
                    action = "summary"
                elif kind == "fact":
                    action, _ = self.add_fact(entry["fact"], entry.get("sources", []), entry.get("topics", ()),
                                              entry.get("date"), entry.get("confidence", "high"),
                                              entry.get("key", False), entry.get("supersedes"),
                                              entry.get("conflicts_with", ()))
                    action = f"fact {action}"
                elif kind == "question":
                    action, _ = self.add_question(entry["question"], entry.get("topics", ()), entry.get("sources", ()))
                    action = f"question {action}"
                elif kind == "preference":
                    action, _ = self.add_preference(entry["rule"])
                    action = f"preference {action}"
                else:
                    raise KnowledgeError(f"unknown type '{kind}'")
                counts[action] = counts.get(action, 0) + 1
            # KeyError = a required field missing from the line; reported as the missing field's name.
            except (KnowledgeError, KeyError) as error:
                errors.append(f"line {number}: {error}")
        return {"counts": counts, "errors": errors}

    # --- reading queue --------------------------------------------------------------------------------------------

    def reading_queue(self, order: str = "folder") -> list[dict]:
        """Extracted files not read yet.

        order="folder": folder by folder, each file followed by what was inside it; messages from a mailbox in date
        order so threads read in sequence.
        order="important": what matters most first, using the automatic connections (analyze.py intel): files behind a
        check, then files in story lines, then the most connected; folder order breaks ties.

        Which files: status 'done' or 'partial' with some extracted text, not archives or mailboxes (their content.txt
        is only a listing; the files inside them are queued instead), and no summary yet. Duplicates (status
        'duplicate') never appear: the copy that was extracted stands for all of them.
        Returns a list of dicts with id, path, kind, chars, doc_date, status, root_path (the top-level file it came
        from); with order="important" also "importance" (see `importance`) and "position" (its folder-order rank).
        Any order other than "important" gives folder order. Raises KnowledgeError for "important" when
        `analyze.py intel` hasn't been run.
        """
        read = set(self.summaries())
        placeholders = ",".join("?" for _ in NOT_READ_DIRECTLY)
        # Sort: by the top-level file's path (r = the root row) so a container and everything from inside it stay
        # together; `f.depth > 0` puts the top-level file itself (0 = false) before its contents; then by the date
        # inside the file (so a mailbox's messages read in date order), then by path.
        rows = self.store.query(
            "SELECT f.id, f.path, f.kind, f.chars, f.doc_date, f.status, r.path AS root_path FROM files f "
            "JOIN files r ON r.id = f.root_id "
            f"WHERE f.status IN ('done', 'partial') AND COALESCE(f.chars, 0) > 0 AND f.kind NOT IN ({placeholders}) "
            "ORDER BY r.path, f.depth > 0, COALESCE(f.doc_date, ''), f.path",
            NOT_READ_DIRECTLY,
        )
        queue = [dict(r) for r in rows if r["id"] not in read]
        if order == "important":
            weight = self.importance()
            for position, item in enumerate(queue):
                item["importance"] = weight.get(item["id"], 0)
                item["position"] = position
            # Highest importance first; the folder-order position breaks ties, so equally important files keep
            # their folder order.
            queue.sort(key=lambda i: (-i["importance"], i["position"]))
        return queue

    def importance(self) -> dict[str, float]:
        """How much each file matters for understanding the project, from the automatic connections.

        Returns {file id: weight}; files not mentioned anywhere are absent (weight 0). The weight adds up:
          - each check (intel_checks) the file is part of: high 100, medium 40, info (or anything else) 5, so a single
            'needs attention' check outranks almost any amount of ordinary connections;
          - 20 per step the file is in a story line (intel_story_steps: an RFI / change order from first to last
            mention);
          - 1 per person, organization, place or reference linked to the file (intel_entity_files).
        Raises KnowledgeError when those tables don't exist yet (`analyze.py intel` creates them).
        """
        tables = {r["name"] for r in self.store.query("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not {"intel_checks", "intel_story_steps", "intel_entity_files"} <= tables:
            raise KnowledgeError("No automatic connections yet: run `analyze.py intel` first, or use --order folder.")
        weight: dict[str, float] = {}
        # intel_checks.files is a JSON list of file ids.
        for row in self.store.query("SELECT severity, files FROM intel_checks"):
            for fid in json.loads(row["files"]):
                weight[fid] = weight.get(fid, 0) + {"high": 100, "medium": 40, "info": 5}.get(row["severity"], 5)
        for row in self.store.query("SELECT file_id, COUNT(*) n FROM intel_story_steps GROUP BY file_id"):
            weight[row["file_id"]] = weight.get(row["file_id"], 0) + 20 * row["n"]
        for row in self.store.query("SELECT file_id, COUNT(*) n FROM intel_entity_files GROUP BY file_id"):
            weight[row["file_id"]] = weight.get(row["file_id"], 0) + row["n"]
        return weight

    def progress(self) -> dict:
        """Counts for `kb.py status` and the overview.

        Returns {readable_files, readable_chars (files the reading queue can contain, read or not), files_read,
        chars_read (files with a summary), facts (all), facts_current (not superseded), key_facts (current and key),
        questions_open, questions_answered, preferences}. files_read counts every summarized file, so if a summary
        was written for a file outside the readable set (e.g. an archive) it can exceed readable_files.
        """
        placeholders = ",".join("?" for _ in NOT_READ_DIRECTLY)
        # Same filter as reading_queue, so "files read X of Y" matches what `kb.py next` offers.
        readable = self.store.query(
            f"SELECT COUNT(*) n, SUM(chars) c FROM files WHERE status IN ('done', 'partial') AND COALESCE(chars, 0) > 0 "
            f"AND kind NOT IN ({placeholders})", NOT_READ_DIRECTLY)[0]
        summaries = self.summaries()
        facts = self.facts()
        superseded = self.superseded_ids(facts)
        questions = self.questions()
        read_chars = 0
        if summaries:
            ids = list(summaries)
            # In chunks of 500 ids: SQLite limits how many '?' parameters one statement may have (999 in older
            # versions), and a big project can have thousands of summaries.
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                read_chars += self.store.query(
                    f"SELECT SUM(chars) c FROM files WHERE id IN ({','.join('?' for _ in chunk)})", tuple(chunk))[0]["c"] or 0
        return {
            "readable_files": readable["n"] or 0,
            "readable_chars": readable["c"] or 0,
            "files_read": len(summaries),
            "chars_read": read_chars,
            "facts": len(facts),
            "facts_current": len([f for f in facts if f["id"] not in superseded]),
            "key_facts": len([f for f in facts if f.get("key") and f["id"] not in superseded]),
            "questions_open": len([q for q in questions if q.get("status") == "open"]),
            "questions_answered": len([q for q in questions if q.get("status") == "answered"]),
            "preferences": len(self.preferences()),
        }

    # --- search (topic matches count most, as civil3d-mcp-unified's lessons) --------------------------------------

    def search(self, query: str, limit: int = 30) -> list[tuple[int, str, dict]]:
        """Facts and summaries matching the words of `query`, best first.

        Matching is case-insensitive substring matching per word ('culvert size' -> 'culvert', 'size'; 'pipe' also
        matches 'pipes'). Scores:
          fact:     per word, 3 if it appears in the fact's topics, +1 if in its text; a superseded fact loses 1, so
                    the current version of a statement ranks above the one it replaced;
          summary:  1 per word found in the summary, its points, people or the file's path.
        Anything that matched at least one word is kept (a superseded fact can end up with score 0 and still be
        listed). Ties keep their order: facts in the order added, then summaries.
        Returns at most `limit` tuples (score, "fact" | "summary", entry).
        """
        terms = [t for t in query.lower().split() if t]
        superseded = self.superseded_ids()
        results: list[tuple[int, str, dict]] = []
        for fact in self.facts():
            topics = " ".join(fact.get("topics", [])).lower()
            body = fact["fact"].lower()
            score = sum((3 if t in topics else 0) + (1 if t in body else 0) for t in terms)
            if score:
                if fact["id"] in superseded:
                    score -= 1
                results.append((score, "fact", fact))
        for summary in self.summaries().values():
            text = " ".join([summary["summary"], *summary.get("points", []), *summary.get("people", []),
                             summary["path"]]).lower()
            score = sum(1 for t in terms if t in text)
            if score:
                results.append((score, "summary", summary))
        # sort() is stable, so equal scores stay in the order collected above.
        results.sort(key=lambda r: -r[0])
        return results[:limit]

    # --- helpers --------------------------------------------------------------------------------------------------

    def _append(self, path: Path, entry: dict) -> None:
        """Add one entry as a new line at the end of a JSONL file (creating it if needed)."""
        # Rewrite-and-rename like civil3d-mcp-unified, so a crash never leaves half a line.
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        # A file edited by hand may lack its final newline; without this the new entry would be glued onto the last
        # line and both would become unreadable.
        if existing and not existing.endswith("\n"):
            existing += "\n"
        write_atomically(path, existing + json.dumps(entry, ensure_ascii=False) + "\n")
