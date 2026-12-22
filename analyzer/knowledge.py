"""The project knowledge base (step 2): what was learned from reading the job's files, in the project database.

Where it sits
-------------
Step 1 (`analyze.py run`, analyzer/pipeline.py) reads every file of a job folder and stores its text, compressed, in
the project database (<shared>\\projects\\<slug>.db, see store.py and docs/suite-knowledge.md). Step 2 is a person or
an AI reading that text (`kb.py next`, `kb.py read`) and writing down what it says. This module is the storage layer
for step 2; the command line on top of it is kb.py, and the Markdown views (written only on request) are views.py.
Civil 3D MCP and TBC MCP read the same tables and add their own notes as facts, so everything any tool learns about the
job is in one place.

Modeled on civil3d-mcp-unified's knowledge base (src/tools/knowledgeBase.ts, projectNotes.ts):

    meta.project_name / project_id / created      what `kb.py init` sets (project_id never changes; merges use it)
    rules       the user's standing rules for this job                                     (rule-N)
    summaries   one row per file read; the reading log, so reading resumes (latest per file wins)
    facts       one statement each, with topics, date and sources (fact-N), whoever wrote it (`tool`)
    questions   what the files don't settle, for the user to answer                        (q-N)

Rules carried over: small entries with ids and timestamps; duplicate check on add; add, never delete (a correction is
a new fact that `supersedes` the old one; removing a rule only marks it retired, so its id is never reused). Added
for analysis: every fact must cite a source, and contradictions are recorded (`conflicts_with`) instead of resolved.
Suite rules (docs/suite-knowledge.md): each row says which tool wrote it, and a tool changes only its own rows (any
tool may answer a question). This module writes as `project-analyzer`.

Times are UTC in JavaScript's toISOString() form ('2026-10-25T21:42:47.123Z'), see `now`.

Source references (what `--source` / `file_ref` accept, see `Knowledge.resolve_source`)
-------------------------------------------------------------------------------------
    '<file id>'                    the id column of the files table (`kb.py next` lists them)
    '<file id>@p.3'                the same, plus where in the file (page, sheet, message...) - free text after '@'
    'Documents\\minutes.docx'       an exact relative path (also with '@where')
    'user'                         something the user said (no file)

Key ideas
---------
- Facts are never deleted or edited in place except for one narrow case: the same statement again adds the new
  sources, topics, key mark, date or links to the existing fact (if it is the analyzer's own). A correction is a NEW
  fact with `supersedes`; the views strike the old one out. Answering a question updates its row.
- The reading queue lists every read file not summarized yet, in folder order or importance order (the latter uses the
  automatic connections that `analyze.py intel` builds).
- Writes are short transactions (BEGIN IMMEDIATE), so the MCPs can write to the same database at the same time.

Known limits
------------
- Duplicate checks are exact, case-insensitive text matches after whitespace is collapsed: "36-inch" and "36 inch"
  are different facts.
- A path that itself contains '@' can't be used as a source (everything after the first '@' is taken as "where");
  use the file id instead.

How to extend
-------------
- A new field on facts: add a column to schema/project-db.sql (and the contract), a keyword argument to `add_fact`,
  store it, pass it through `import_jsonl` and kb.py's add-fact.
- A new kind of source reference: extend `resolve_source` and teach views.py's `_link` how to show it.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import projectdb
from .store import Store

TOOL = projectdb.TOOL
# Allowed values of a fact's "confidence" field (also the choices of kb.py add-fact --confidence).
CONFIDENCE = ("high", "medium", "low")
# Kinds whose own text is just a list of what's inside; their contents are read instead.
NOT_READ_DIRECTLY = ("archive", "mailbox")
# Topic prefixes with a meaning in the views: person:J. Smith, org:City of Springfield, place:Pond 2, doc:RFI 12.
TYPED_TOPICS = ("person", "org", "place", "doc")
TOOL_LABELS = {"project-analyzer": "Project Analyzer", "civil3d": "Civil 3D", "tbc": "TBC"}


class KnowledgeError(Exception):
    """A problem the user can fix: bad input (empty text, unknown source or id, bad date) or a missing prerequisite
    (no analysis, no `kb.py init` yet, no automatic connections yet). kb.py prints the message as "error: ..." and
    exits with code 1; `import_jsonl` records it per line and carries on."""


def now() -> str:
    """The current UTC time in the suite's form: '2026-10-25T21:42:47.123Z'."""
    return projectdb.js_now()


def one_line(value: str) -> str:
    """`value` as a single trimmed line: every run of whitespace (including newlines and tabs) becomes one space.
    None and '' give ''. Used on all user text so duplicate checks aren't fooled by extra spaces."""
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _json(value) -> str:
    """JSON with accented letters as they are, not as escapes, so a search with LIKE finds 'person:Inés Muñoz'."""
    return json.dumps(value, ensure_ascii=False)


def read_jsonl(path: Path) -> list[dict]:
    """All entries of a JSON-lines file, in file order (for `import_jsonl`). A missing file gives []; blank and damaged
    lines are skipped. Read with BOM tolerance."""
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
            continue
    return entries


@dataclass
class Source:
    """One resolved source of a fact, question or summary.

    file:  the file id, 'user' for something the user said, or (from the MCPs) 'drawing:<path>' / 'tbc:<path>'.
    path:  a readable label: the file's path relative to the job folder.
    where: optional position inside the file, free text ('p.3', 'Sheet2', 'message 4'); None when not given.
    """
    file: str
    path: str
    where: str | None = None

    def as_dict(self) -> dict:
        """The stored form: {"file", "path"} plus "where" only when it is set."""
        d = {"file": self.file, "path": self.path}
        if self.where:
            d["where"] = self.where
        return d


def _fact(row) -> dict:
    """A facts row as a dict, JSON columns decoded, key as a bool, empty optional fields left out."""
    d = dict(row)
    for k in ("topics", "conflicts_with", "sources", "confirmed_by"):
        d[k] = json.loads(d[k]) if d.get(k) else []
    d["origin"] = json.loads(d["origin"]) if d.get("origin") else None
    d["key"] = bool(d["key"])
    return {k: v for k, v in d.items() if v not in (None, []) or k in ("topics", "sources", "date")}


class Knowledge:
    """The knowledge base of one project database: reads and writes the knowledge tables and looks files up.

    Every method reads the rows it needs, so several short-lived Knowledge objects (or an MCP writing meanwhile) never
    work from stale data. Call `close()` when done.
    """

    def __init__(self, store: Store):
        """Work on the open project database `store` (it is closed by close())."""
        self.store = store
        self.db = store.db

    def close(self) -> None:
        """Close the database (commits first; see Store.close)."""
        self.store.close()

    @contextmanager
    def _write(self):
        """One short write transaction (BEGIN IMMEDIATE: the database is locked for writing from the start, so ids
        read inside it can't be taken by another tool meanwhile). Commits at the end, rolls back on an error."""
        with self.store.lock:
            if self.db.in_transaction:
                self.db.commit()
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.db.rollback()
                raise
            self.db.commit()

    # --- project ---------------------------------------------------------------------------------------------------

    def init(self, name: str) -> dict:
        """Name the project (meta.project_name), or rename it. Returns the project dict (see `project`).
        Raises KnowledgeError for an empty name."""
        name = one_line(name)
        if not name:
            raise KnowledgeError("Give the project a name.")
        self.store.set_meta("project_name", name)
        return self.project()

    def identity(self) -> str:
        """This knowledge base's permanent id (meta.project_id; merges use it to recognise what was merged before)."""
        return self.store.get_meta("project_id") or ""

    def project(self) -> dict | None:
        """{"name", "id", "source", "created", "merges", "imported"?}; None when the project has no name yet."""
        name = self.store.get_meta("project_name")
        if not name:
            return None
        merges = [dict(r) for r in self.store.query("SELECT * FROM merges ORDER BY at")]
        for m in merges:
            m["counts"] = json.loads(m["counts"] or "{}")
        project = {"name": name, "id": self.identity(), "source": self.store.get_meta("source_root"),
                   "created": self.store.get_meta("created"), "merges": merges}
        imported = self.store.get_meta("imported_from")
        if imported:
            project["imported"] = json.loads(imported)
        return project

    def require_project(self) -> dict:
        """Like `project`, but raises KnowledgeError (telling the user to run `kb.py init`) when there is none."""
        project = self.project()
        if not project:
            raise KnowledgeError("No knowledge base yet: run `kb.py init --project NAME` first.")
        return project

    # --- sources ---------------------------------------------------------------------------------------------------

    def resolve_source(self, ref: str) -> Source:
        """'<file id>', '<file id>@p.3', an exact path (optionally '@where'), or 'user'. Returns a Source.

        Lookup order for files: by id first, then by exact relative path (case-sensitive, backslashes,
        'outer.zip::inner/file' for files inside other files). Any file in the database counts, whatever its status.
        Raises KnowledgeError when no file has that id or path.
        """
        ref = ref.strip()
        if ref.lower() == "user":
            return Source("user", "said by the user")
        # Split off '@where' at the FIRST '@'. A leading '@' is not a separator.
        target, _, where = ref.partition("@") if "@" in ref and not ref.startswith("@") else (ref, "", "")
        rows = self.store.query("SELECT id, path FROM files WHERE id = ?", (target,))
        if not rows:
            rows = self.store.query("SELECT id, path FROM files WHERE path = ?", (target,))
        if not rows:
            raise KnowledgeError(f"Unknown source '{target}': use a file id or path (`kb.py next` lists them).")
        return Source(rows[0]["id"], rows[0]["path"], where.strip() or None)

    def read(self, file_ref: str) -> tuple[str, list[tuple[str | None, str]]]:
        """(path, text parts) of a file, for reading it (`kb.py read`); a duplicate gives its original's text.
        Raises KnowledgeError for an unknown file or one with no text stored."""
        source = self.resolve_source(file_ref)
        parts = self.store.get_text(source.file)
        if not parts:
            raise KnowledgeError(f"No text is stored for {source.path} (see its status in `analyze.py status`).")
        return source.path, parts

    # --- rules (the user's standing rules for this job; "preferences" in civil3d-mcp-unified) ----------------------

    def preferences(self) -> list[dict]:
        """Current standing rules, in the order added: [{"id": "rule-N", "rule": "...", "added", "tool"}]."""
        rows = self.store.query("SELECT * FROM rules WHERE retired IS NULL ORDER BY added, id")
        return [{k: v for k, v in dict(r).items() if v is not None} for r in rows]

    def add_preference(self, rule: str, extra: dict | None = None) -> tuple[str, dict]:
        """Add a standing rule ("The 2019 folder holds superseded drafts"). extra: {"origin": {...}} for a merged one.
        Returns ("added", entry) or ("unchanged", existing) for the same rule (case-insensitive). Ids are never reused.
        Raises KnowledgeError for an empty rule or when the knowledge base hasn't been started."""
        self.require_project()
        text = one_line(rule)
        if not text:
            raise KnowledgeError("The preference is empty.")
        dup = next((p for p in self.preferences() if p["rule"].lower() == text.lower()), None)
        if dup:
            return "unchanged", dup
        origin = json.dumps((extra or {}).get("origin")) if (extra or {}).get("origin") else None
        with self._write():
            rule_id = projectdb.next_id(self.db, "rules", "rule")
            self.db.execute("INSERT INTO rules(id, rule, tool, origin, added) VALUES (?, ?, ?, ?, ?)",
                            (rule_id, text, TOOL, origin, now()))
        return "added", next(p for p in self.preferences() if p["id"] == rule_id)

    def remove_preference(self, pref_id: str) -> dict:
        """Retire the rule `pref_id` ('rule-2'): hidden from now on, kept, its id never reused. Only this tool's own
        rules. Raises KnowledgeError for an unknown id or another tool's rule."""
        pref = next((p for p in self.preferences() if p["id"] == pref_id), None)
        if not pref:
            raise KnowledgeError(f"No preference '{pref_id}'.")
        if pref.get("tool") != TOOL:
            raise KnowledgeError(f"{pref_id} was added by {TOOL_LABELS.get(pref.get('tool'), pref.get('tool'))}; "
                                 "only that tool can remove it.")
        with self._write():
            self.db.execute("UPDATE rules SET retired = ? WHERE id = ?", (now(), pref_id))
        return pref

    # --- summaries (the reading log) ------------------------------------------------------------------------------

    def summaries(self) -> dict[str, dict]:
        """Latest summary per file: {file id: {"file", "path", "summary", "points", "people", "dates", "added",
        "tool", "origin"?}}. A file counts as "read" (and leaves the reading queue) once it has one."""
        latest: dict[str, dict] = {}
        for r in self.store.query("SELECT s.*, f.path FROM summaries s LEFT JOIN files f ON f.id = s.file_id "
                                  "ORDER BY s.id"):
            entry = {"file": r["file_id"], "path": r["path"] or r["file_id"], "summary": r["summary"],
                     "points": json.loads(r["points"] or "[]"), "people": json.loads(r["people"] or "[]"),
                     "dates": json.loads(r["dates"] or "[]"), "added": r["added"], "tool": r["tool"]}
            if r["origin"]:
                entry["origin"] = json.loads(r["origin"])
            latest[r["file_id"]] = entry
        return latest

    def add_summary(self, file_ref: str, summary: str, points=(), people=(), dates=(), origin: dict | None = None,
                    file_id: str | None = None) -> dict:
        """Record that a file was read, with what it says. file_ref: a file id or exact path (any '@where' ignored).
        Returns the entry. Raises KnowledgeError for an unknown file, an empty summary, or no `kb.py init` yet."""
        self.require_project()
        source = self.resolve_source(file_id or file_ref)
        text = one_line(summary)
        if not text:
            raise KnowledgeError("The summary is empty.")
        clean = lambda values: [one_line(v) for v in values if one_line(v)]  # noqa: E731
        with self._write():
            self.db.execute(
                "INSERT INTO summaries(file_id, summary, points, people, dates, tool, origin, added) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (source.file, text, json.dumps(clean(points)), json.dumps(clean(people)), json.dumps(clean(dates)),
                 TOOL, json.dumps(origin) if origin else None, now()))
        return self.summaries()[source.file]

    # --- facts ----------------------------------------------------------------------------------------------------

    def facts(self, include_retired: bool = False) -> list[dict]:
        """Every fact, in the order added (any tool), including superseded ones (see `superseded_ids`); retired ones
        only with include_retired."""
        rows = self.store.query("SELECT * FROM facts" + ("" if include_retired else " WHERE retired IS NULL")
                                + " ORDER BY added, CAST(SUBSTR(id, 6) AS INTEGER)")
        return [_fact(r) for r in rows]

    def superseded_ids(self, facts: list[dict] | None = None) -> set[str]:
        """Ids of facts that a newer fact corrects: every value of a "supersedes" field."""
        return {f["supersedes"] for f in (facts if facts is not None else self.facts()) if f.get("supersedes")}

    def add_fact(self, fact: str, sources: list[str], topics=(), date: str | None = None,
                 confidence: str = "high", key: bool = False, supersedes: str | None = None,
                 conflicts_with=(), resolved: list[dict] | None = None, origin: dict | None = None) -> tuple[str, dict]:
        """Record one fact, with at least one source.

        fact:           one statement, e.g. "The culvert is upsized to 36-inch RCP." (whitespace collapsed).
        sources:        source references (see `resolve_source`); at least one; all must resolve. (Or pass
                        `resolved`, already-resolved source dicts, as merges do.)
        topics:         'person:J. Smith', 'org:Acme Paving', 'place:Pond 2', 'doc:RFI 12' or plain subjects.
        date:           the date the fact is ABOUT: 'YYYY', 'YYYY-MM' or 'YYYY-MM-DD'.
        confidence:     'high' (default), 'medium' or 'low'.
        key:            True for the facts that matter most (they lead the overview and every tool's summary).
        supersedes:     id of an existing fact this one corrects; the old one stays, marked superseded.
        conflicts_with: ids of existing facts this one contradicts; both stay and ISSUES.md lists the conflict.
        origin:         where a merged fact came from (transfer.py).

        Returns (action, fact): "added"; "source added" / "updated" when the same statement (case-insensitive)
        already existed as this tool's fact and this call added sources / something else to it; "unchanged" when
        nothing was new, or when the same statement is another tool's fact (the suite rule: never change another
        tool's rows). A statement that was superseded and is true again (back to the first pipe size) is added anew when
        the call says what it supersedes; the two facts would otherwise strike each other out.
        Raises KnowledgeError for empty text, no sources, an unknown source, a bad confidence or date, an unknown id in
        supersedes / conflicts_with, or no `kb.py init` yet. All checks run before anything is written.
        """
        self.require_project()
        text = one_line(fact)
        if not text:
            raise KnowledgeError("The fact is empty.")
        if resolved is None:
            if not sources:
                raise KnowledgeError("Every fact needs at least one source (a file id or path, or 'user').")
            resolved = [self.resolve_source(s).as_dict() for s in sources]
        if confidence not in CONFIDENCE:
            raise KnowledgeError(f"confidence must be one of {', '.join(CONFIDENCE)}.")
        if date and not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", date.strip()):
            raise KnowledgeError("date must be YYYY, YYYY-MM or YYYY-MM-DD (the date the fact is about).")
        topics = sorted({one_line(t) for t in topics if one_line(t)}, key=str.lower)
        conflicts_with = [c for c in conflicts_with if c]
        with self._write():
            known = {r[0] for r in self.db.execute("SELECT id FROM facts")}
            for ref in [supersedes, *conflicts_with]:
                if ref and ref not in known:
                    raise KnowledgeError(f"No fact '{ref}'.")
            struck = "id IN (SELECT supersedes FROM facts WHERE retired IS NULL AND supersedes IS NOT NULL)"
            row = self.db.execute(f"SELECT * FROM facts WHERE retired IS NULL AND LOWER(fact) = LOWER(?) "
                                  f"ORDER BY {struck}, tool != ? LIMIT 1", (text, TOOL)).fetchone()
            if row and not (supersedes and supersedes != row["id"]
                            and self.db.execute(f"SELECT {struck} FROM facts WHERE id = ?", (row["id"],)).fetchone()[0]):
                dup = _fact(row)
                if dup["tool"] != TOOL:
                    return "unchanged", dup
                new_sources = [s for s in resolved if s not in dup["sources"]]
                dup["sources"] += new_sources
                changed = bool(new_sources)
                new_topics = set(topics) - set(dup.get("topics", []))
                if new_topics:
                    dup["topics"] = sorted(set(dup.get("topics", [])) | new_topics, key=str.lower)
                    changed = True
                if key and not dup.get("key"):
                    dup["key"] = changed = True
                if date and not dup.get("date"):
                    dup["date"], changed = date.strip(), True
                if supersedes and supersedes != dup["id"] and not dup.get("supersedes"):
                    dup["supersedes"], changed = supersedes, True
                new_conflicts = [c for c in conflicts_with if c != dup["id"] and c not in dup.get("conflicts_with", [])]
                if new_conflicts:
                    dup["conflicts_with"] = dup.get("conflicts_with", []) + new_conflicts
                    changed = True
                if not changed:
                    return "unchanged", dup
                dup["updated"] = now()
                self.db.execute(
                    "UPDATE facts SET sources = ?, topics = ?, key = ?, date = ?, supersedes = ?, conflicts_with = ?, "
                    "updated = ? WHERE id = ?",
                    (json.dumps(dup["sources"]), _json(dup["topics"]), int(dup["key"]), dup.get("date"),
                     dup.get("supersedes"), json.dumps(dup.get("conflicts_with", [])), dup["updated"], dup["id"]))
                return ("source added" if new_sources else "updated"), dup
            fact_id = projectdb.next_id(self.db, "facts", "fact")
            self.db.execute(
                "INSERT INTO facts(id, fact, topics, date, confidence, key, supersedes, conflicts_with, sources, tool, "
                "origin, added) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (fact_id, text, _json(topics), date.strip() if date else None, confidence, int(bool(key)),
                 supersedes, json.dumps(conflicts_with), json.dumps(resolved), TOOL,
                 json.dumps(origin) if origin else None, now()))
        return "added", next(f for f in self.facts() if f["id"] == fact_id)

    # --- questions ------------------------------------------------------------------------------------------------

    def questions(self) -> list[dict]:
        """Every question (open and answered), in the order added."""
        out = []
        for r in self.store.query("SELECT * FROM questions ORDER BY added, CAST(SUBSTR(id, 3) AS INTEGER)"):
            q = {k: v for k, v in dict(r).items() if v is not None}
            q["topics"] = json.loads(q.get("topics") or "[]")
            q["sources"] = json.loads(q.get("sources") or "[]")
            if q.get("origin"):
                q["origin"] = json.loads(q["origin"])
            out.append(q)
        return out

    def add_question(self, question: str, topics=(), sources=(), resolved: list[dict] | None = None,
                     origin: dict | None = None) -> tuple[str, dict]:
        """Record something the files don't settle. Returns ("added", entry) or ("unchanged", existing) when the same
        question (case-insensitive) exists. Raises KnowledgeError for empty text, an unknown source, or no init."""
        self.require_project()
        text = one_line(question)
        if not text:
            raise KnowledgeError("The question is empty.")
        dup = next((q for q in self.questions() if q["question"].lower() == text.lower()), None)
        if dup:
            return "unchanged", dup
        if resolved is None:
            resolved = [self.resolve_source(s).as_dict() for s in sources]
        with self._write():
            qid = projectdb.next_id(self.db, "questions", "q")
            self.db.execute("INSERT INTO questions(id, question, topics, sources, tool, origin, added) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (qid, text, _json(sorted({one_line(t) for t in topics if one_line(t)}, key=str.lower)),
                             json.dumps(resolved), TOOL, json.dumps(origin) if origin else None, now()))
        return "added", next(q for q in self.questions() if q["id"] == qid)

    def answer_question(self, question_id: str, answer: str, by: str = TOOL) -> dict:
        """Mark question `question_id` ('q-3') answered (any tool may answer). Returns the updated entry.
        Raises KnowledgeError for an unknown id."""
        self.require_project()
        if not self.store.query("SELECT 1 FROM questions WHERE id = ?", (question_id,)):
            raise KnowledgeError(f"No question '{question_id}'.")
        with self._write():
            self.db.execute("UPDATE questions SET status = 'answered', answer = ?, answered = ?, answered_by = ? "
                            "WHERE id = ?", (one_line(answer), now(), by, question_id))
        return next(q for q in self.questions() if q["id"] == question_id)

    # --- batch import ---------------------------------------------------------------------------------------------

    def import_jsonl(self, path: Path) -> dict:
        """One entry per line: {"type": "summary"|"fact"|"question"|"preference", ...same fields as the commands}.

        Fields per type (optional ones in brackets):
            summary     file, summary, [points], [people], [dates]
            fact        fact, sources (list), [topics], [date], [confidence], [key], [supersedes], [conflicts_with]
            question    question, [topics], [sources]
            preference  rule
        Lines are applied in order, each written immediately. Returns {"counts": {...}, "errors": ["line 4: ..."]}.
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
            except (KnowledgeError, KeyError) as error:
                errors.append(f"line {number}: {error}")
        return {"counts": counts, "errors": errors}

    # --- reading queue --------------------------------------------------------------------------------------------

    def reading_queue(self, order: str = "folder") -> list[dict]:
        """Read files not summarized yet.

        order="folder": folder by folder, each file followed by what was inside it; messages from a mailbox in date
        order. order="important": files behind a check first, then files in story lines, then the most connected.
        Which files: status 'done' or 'partial' with some text, not archives or mailboxes (their contents are queued
        instead), no summary yet. Returns dicts with id, path, kind, chars, doc_date, status, root_path; with
        "important" also "importance" and "position". Raises KnowledgeError for "important" before `analyze.py intel`.
        """
        read = set(self.summaries())
        placeholders = ",".join("?" for _ in NOT_READ_DIRECTLY)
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
            queue.sort(key=lambda i: (-i["importance"], i["position"]))
        return queue

    def importance(self) -> dict[str, float]:
        """How much each file matters, from the automatic connections: each check it is part of (high 100, medium 40,
        info 5), 50 per requirement change it states (the newest standard must be found), 20 per story-line step, 1
        per entity linked to it. Raises KnowledgeError before `analyze.py intel`."""
        if not self.store.get_meta("intel_built"):
            raise KnowledgeError("No automatic connections yet: run `analyze.py intel` first, or use --order folder.")
        weight: dict[str, float] = {}
        for row in self.store.query("SELECT severity, files FROM intel_checks"):
            for fid in json.loads(row["files"]):
                weight[fid] = weight.get(fid, 0) + {"high": 100, "medium": 40, "info": 5}.get(row["severity"], 5)
        for row in self.store.query("SELECT file_id, COUNT(*) n FROM intel_mentions WHERE type = 'change' "
                                    "GROUP BY file_id"):
            weight[row["file_id"]] = weight.get(row["file_id"], 0) + 50 * row["n"]
        for row in self.store.query("SELECT file_id, COUNT(*) n FROM intel_story_steps GROUP BY file_id"):
            weight[row["file_id"]] = weight.get(row["file_id"], 0) + 20 * row["n"]
        for row in self.store.query("SELECT file_id, COUNT(*) n FROM intel_entity_files GROUP BY file_id"):
            weight[row["file_id"]] = weight.get(row["file_id"], 0) + row["n"]
        return weight

    def progress(self) -> dict:
        """Counts for `kb.py status`: readable_files, readable_chars, files_read, chars_read, facts, facts_current,
        key_facts, facts_by_tool, questions_open, questions_answered, preferences."""
        placeholders = ",".join("?" for _ in NOT_READ_DIRECTLY)
        readable = self.store.query(
            f"SELECT COUNT(*) n, SUM(chars) c FROM files WHERE status IN ('done', 'partial') AND COALESCE(chars, 0) > 0 "
            f"AND kind NOT IN ({placeholders})", NOT_READ_DIRECTLY)[0]
        read = self.store.query("SELECT COUNT(DISTINCT s.file_id) n, (SELECT SUM(chars) FROM files WHERE id IN "
                                "(SELECT DISTINCT file_id FROM summaries)) c FROM summaries s")[0]
        facts = self.facts()
        superseded = self.superseded_ids(facts)
        questions = self.questions()
        by_tool: dict[str, int] = {}
        for f in facts:
            by_tool[f["tool"]] = by_tool.get(f["tool"], 0) + 1
        return {
            "readable_files": readable["n"] or 0,
            "readable_chars": readable["c"] or 0,
            "files_read": read["n"] or 0,
            "chars_read": read["c"] or 0,
            "facts": len(facts),
            "facts_current": len([f for f in facts if f["id"] not in superseded]),
            "key_facts": len([f for f in facts if f.get("key") and f["id"] not in superseded]),
            "facts_by_tool": by_tool,
            "questions_open": len([q for q in questions if q.get("status") == "open"]),
            "questions_answered": len([q for q in questions if q.get("status") == "answered"]),
            "preferences": len(self.preferences()),
        }

    # --- search ---------------------------------------------------------------------------------------------------

    def search(self, query: str, limit: int = 30) -> list[tuple[int, str, dict]]:
        """Facts and summaries matching the words of `query`, best first (case-insensitive substrings per word).
        Fact: per word 3 if in its topics, +1 if in its text, -1 if superseded. Summary: 1 per word found.
        Returns at most `limit` tuples (score, "fact" | "summary", entry). For the files' own text see `search_text`."""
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
        results.sort(key=lambda r: -r[0])
        return results[:limit]

    def search_text(self, query: str, limit: int = 20) -> list[dict]:
        """The files' own text: [{"file_id", "path", "label", "snippet"}], best first (projectdb.search_text)."""
        with self.store.lock:
            hits = projectdb.search_text(self.db, query, limit)
        paths = {r["id"]: r["path"] for r in self.store.query(
            f"SELECT id, path FROM files WHERE id IN ({','.join('?' for _ in hits)})", tuple(h["file_id"] for h in hits))
        } if hits else {}
        return [{**h, "path": paths.get(h["file_id"], h["file_id"])} for h in hits]
