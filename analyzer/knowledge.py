"""The project knowledge base (step 2): what was learned from reading the extracted files.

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
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .store import Store

CONFIDENCE = ("high", "medium", "low")
# Kinds whose own text is just a list of what's inside; their contents are read instead.
NOT_READ_DIRECTLY = ("archive", "mailbox")
# Topic prefixes with a meaning in the views: person:J. Smith, org:City of Springfield, place:Pond 2, doc:RFI 12.
TYPED_TOPICS = ("person", "org", "place", "doc")


class KnowledgeError(Exception):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def one_line(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    # LF line endings on every platform, as civil3d-mcp-unified and TBC MCP write the shared files.
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def read_jsonl(path: Path) -> list[dict]:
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
    write_atomically(path, "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))


def next_id(entries: list[dict], prefix: str) -> str:
    numbers = [int(m.group(1)) for e in entries if (m := re.fullmatch(rf"{prefix}-(\d+)", str(e.get("id", ""))))]
    return f"{prefix}-{max(numbers, default=0) + 1}"


@dataclass
class Source:
    file: str
    path: str
    where: str | None = None

    def as_dict(self) -> dict:
        d = {"file": self.file, "path": self.path}
        if self.where:
            d["where"] = self.where
        return d


class Knowledge:
    def __init__(self, out: Path):
        self.out = out
        self.dir = out / "knowledge"
        db = out / "analysis.db"
        if not db.exists():
            raise KnowledgeError(f"No analysis in {out} (run analyze.py run first).")
        self.store = Store(db)

    # --- files -----------------------------------------------------------------------------------------------------

    @property
    def project_file(self) -> Path:
        return self.dir / "project.json"

    @property
    def preferences_file(self) -> Path:
        return self.dir / "preferences.json"

    @property
    def summaries_file(self) -> Path:
        return self.dir / "summaries.jsonl"

    @property
    def facts_file(self) -> Path:
        return self.dir / "facts.jsonl"

    @property
    def questions_file(self) -> Path:
        return self.dir / "questions.jsonl"

    def close(self) -> None:
        self.store.close()

    # --- project ---------------------------------------------------------------------------------------------------

    def init(self, name: str) -> dict:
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
        project = {"name": name, "source": self.store.get_meta("source"), "created": now()}
        write_atomically(self.project_file, json.dumps(project, indent=2) + "\n")
        return project

    def project(self) -> dict | None:
        if not self.project_file.exists():
            return None
        return json.loads(self.project_file.read_text(encoding="utf-8-sig"))

    def require_project(self) -> dict:
        project = self.project()
        if not project:
            raise KnowledgeError("No knowledge base yet: run `kb.py init --project NAME` first.")
        return project

    # --- sources ---------------------------------------------------------------------------------------------------

    def resolve_source(self, ref: str) -> Source:
        """'<file id>', '<file id>@p.3', an exact path from inventory.csv (optionally '@where'), or
        'shared:<tool>:note-N' (a note another tool wrote in the shared project; see shared.py)."""
        ref = ref.strip()
        if m := re.fullmatch(r"shared:([\w-]+):(note-\d+)|civil3d:(note-\d+)", ref):
            tool, note = (m.group(1), m.group(2)) if m.group(1) else ("civil3d", m.group(3))
            label = {"civil3d": "Civil 3D", "tbc": "TBC"}.get(tool, tool)
            return Source(f"shared:{tool}:{note}", f"{label} project note {note}")
        target, _, where = ref.partition("@") if "@" in ref and not ref.startswith("@") else (ref, "", "")
        rows = self.store.query("SELECT id, path FROM files WHERE id = ?", (target,))
        if not rows:
            rows = self.store.query("SELECT id, path FROM files WHERE path = ?", (target,))
        if not rows:
            raise KnowledgeError(f"Unknown source '{target}': use a file id or path from inventory.csv.")
        return Source(rows[0]["id"], rows[0]["path"], where.strip() or None)

    def content_path(self, file_id: str) -> Path:
        return self.out / "files" / file_id[:2] / file_id / "content.txt"

    # --- preferences (as civil3d-mcp-unified) ---------------------------------------------------------------------

    def preferences(self) -> list[dict]:
        if not self.preferences_file.exists():
            return []
        return json.loads(self.preferences_file.read_text(encoding="utf-8-sig")).get("preferences", [])

    def add_preference(self, rule: str) -> tuple[str, dict]:
        text = one_line(rule)
        if not text:
            raise KnowledgeError("The preference is empty.")
        prefs = self.preferences()
        dup = next((p for p in prefs if p["rule"].lower() == text.lower()), None)
        if dup:
            return "unchanged", dup
        pref = {"id": next_id(prefs, "pref"), "rule": text, "added": now()}
        write_atomically(self.preferences_file, json.dumps({"preferences": prefs + [pref]}, indent=2) + "\n")
        return "added", pref

    def remove_preference(self, pref_id: str) -> dict:
        prefs = self.preferences()
        pref = next((p for p in prefs if p["id"] == pref_id), None)
        if not pref:
            raise KnowledgeError(f"No preference '{pref_id}'.")
        write_atomically(self.preferences_file,
                         json.dumps({"preferences": [p for p in prefs if p["id"] != pref_id]}, indent=2) + "\n")
        return pref

    # --- summaries (the reading log) ------------------------------------------------------------------------------

    def summaries(self) -> dict[str, dict]:
        """Latest summary per file (re-reading a file adds a newer entry; older ones stay in the log)."""
        latest: dict[str, dict] = {}
        for entry in read_jsonl(self.summaries_file):
            latest[entry["file"]] = entry
        return latest

    def add_summary(self, file_ref: str, summary: str, points=(), people=(), dates=()) -> dict:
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
        return read_jsonl(self.facts_file)

    def superseded_ids(self, facts: list[dict] | None = None) -> set[str]:
        return {f["supersedes"] for f in (facts if facts is not None else self.facts()) if f.get("supersedes")}

    def add_fact(self, fact: str, sources: list[str], topics=(), date: str | None = None,
                 confidence: str = "high", key: bool = False, supersedes: str | None = None,
                 conflicts_with=()) -> tuple[str, dict]:
        text = one_line(fact)
        if not text:
            raise KnowledgeError("The fact is empty.")
        if not sources:
            raise KnowledgeError("Every fact needs at least one source (a file id or path from inventory.csv).")
        resolved = [self.resolve_source(s).as_dict() for s in sources]
        if confidence not in CONFIDENCE:
            raise KnowledgeError(f"confidence must be one of {', '.join(CONFIDENCE)}.")
        if date and not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", date.strip()):
            raise KnowledgeError("date must be YYYY, YYYY-MM or YYYY-MM-DD (the date the fact is about).")
        facts = self.facts()
        known = {f["id"] for f in facts}
        for ref in [supersedes, *conflicts_with]:
            if ref and ref not in known:
                raise KnowledgeError(f"No fact '{ref}'.")
        dup = next((f for f in facts if f["fact"].lower() == text.lower()), None)
        if dup:
            # Same statement from another file: add the source to the existing fact instead of a duplicate.
            new_sources = [s for s in resolved if s not in dup["sources"]]
            if not new_sources:
                return "unchanged", dup
            dup["sources"].extend(new_sources)
            dup["updated"] = now()
            write_jsonl(self.facts_file, facts)
            return "source added", dup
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
        if supersedes:
            entry["supersedes"] = supersedes
        if conflicts_with:
            entry["conflicts_with"] = [c for c in conflicts_with if c]
        self._append(self.facts_file, entry)
        return "added", entry

    # --- questions ------------------------------------------------------------------------------------------------

    def questions(self) -> list[dict]:
        return read_jsonl(self.questions_file)

    def add_question(self, question: str, topics=(), sources=()) -> tuple[str, dict]:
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
        """Extracted files not read yet.

        order="folder": folder by folder, each file followed by what was inside it; messages from a mailbox in date
        order so threads read in sequence.
        order="important": what matters most first, using the automatic connections (analyze.py intel): files behind a
        check, then files in story lines, then the most connected; folder order breaks ties.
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
        """How much each file matters for understanding the project, from the automatic connections."""
        tables = {r["name"] for r in self.store.query("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not {"intel_checks", "intel_story_steps", "intel_entity_files"} <= tables:
            raise KnowledgeError("No automatic connections yet: run `analyze.py intel` first, or use --order folder.")
        weight: dict[str, float] = {}
        for row in self.store.query("SELECT severity, files FROM intel_checks"):
            for fid in json.loads(row["files"]):
                weight[fid] = weight.get(fid, 0) + {"high": 100, "medium": 40, "info": 5}.get(row["severity"], 5)
        for row in self.store.query("SELECT file_id, COUNT(*) n FROM intel_story_steps GROUP BY file_id"):
            weight[row["file_id"]] = weight.get(row["file_id"], 0) + 20 * row["n"]
        for row in self.store.query("SELECT file_id, COUNT(*) n FROM intel_entity_files GROUP BY file_id"):
            weight[row["file_id"]] = weight.get(row["file_id"], 0) + row["n"]
        return weight

    def progress(self) -> dict:
        placeholders = ",".join("?" for _ in NOT_READ_DIRECTLY)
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

    # --- helpers --------------------------------------------------------------------------------------------------

    def _append(self, path: Path, entry: dict) -> None:
        # Rewrite-and-rename like civil3d-mcp-unified, so a crash never leaves half a line.
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        if existing and not existing.endswith("\n"):
            existing += "\n"
        write_atomically(path, existing + json.dumps(entry, ensure_ascii=False) + "\n")
