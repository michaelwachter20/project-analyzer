"""Phase 1 of the project intelligence: connections found automatically in the extracted text, before anyone reads it.

    mentions   every date, amount, document number, station, structure, sheet, person, organization and place, with
               the file, where in it (page, sheet, slide), and the words around it
    entities   people, organizations, places, document numbers, stations, structures and sheets, with their aliases
               merged (J. Smith = John Smith = jsmith@example.com) and the files they appear in
    events     an automatic timeline: emails sent, photos taken, document dates, dates written in the text, file dates
    threads    email conversations, rebuilt from Message-ID / In-Reply-To and from subjects
    versions   drafts, revisions and other formats of the same document, in order, with what changed

Everything is rebuilt from scratch on each run (`analyze.py intel`), stored in analysis.db (intel_* tables), and
written to <out>\\intel\\ as Markdown reports and CSV files. Facts checked by a person live in knowledge\\ instead.
"""

from __future__ import annotations

import csv
import heapq
import json
import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from email.utils import getaddresses
from pathlib import Path, PurePosixPath

from . import signals
from .store import Store, now

log = logging.getLogger("analyzer")

SKIP_SECTIONS = ("Document properties", "Image details", "Files inside")
NOT_READ_DIRECTLY = ("archive", "mailbox")
VERSION_KINDS = ("word", "pdf", "sheet", "slides", "visio", "text", "cad")
MAX_MENTIONS_PER_TYPE = 300
SKETCH_SIZE = 128
GENERIC_SUBJECTS = {"", "hi", "hello", "test", "question", "questions", "update", "fyi", "info", "no subject",
                    "(no subject)", "meeting", "call", "thanks", "thank you", "follow up", "documents", "attachment"}
ENTITY_TYPES = ("person", "org", "place", "docref", "structure", "station", "sheet")
TYPE_TITLES = {"person": "People", "org": "Organizations", "place": "Places", "docref": "Document numbers",
               "structure": "Structures", "station": "Stations", "sheet": "Sheets"}

SCHEMA = """
DROP TABLE IF EXISTS intel_mentions;
DROP TABLE IF EXISTS intel_entities;
DROP TABLE IF EXISTS intel_entity_files;
DROP TABLE IF EXISTS intel_events;
DROP TABLE IF EXISTS intel_threads;
DROP TABLE IF EXISTS intel_thread_messages;
DROP TABLE IF EXISTS intel_versions;
CREATE TABLE intel_mentions (file_id TEXT, type TEXT, value TEXT, found TEXT, location TEXT, context TEXT);
CREATE TABLE intel_entities (id TEXT PRIMARY KEY, type TEXT, name TEXT, aliases TEXT, files INTEGER, mentions INTEGER,
                             first_date TEXT, last_date TEXT, related TEXT);
CREATE TABLE intel_entity_files (entity_id TEXT, file_id TEXT, count INTEGER);
CREATE TABLE intel_events (date TEXT, precision TEXT, kind TEXT, confidence TEXT, title TEXT, file_id TEXT, location TEXT);
CREATE TABLE intel_threads (id TEXT PRIMARY KEY, title TEXT, first_date TEXT, last_date TEXT, messages INTEGER,
                            participants TEXT);
CREATE TABLE intel_thread_messages (thread_id TEXT, position INTEGER, file_id TEXT, date TEXT, sender TEXT,
                                    recipients TEXT, subject TEXT, snippet TEXT);
CREATE TABLE intel_versions (group_id TEXT, position INTEGER, file_id TEXT, label TEXT, similarity REAL,
                             added TEXT, removed TEXT);
CREATE INDEX intel_mentions_value ON intel_mentions(type, value);
CREATE INDEX intel_entity_files_file ON intel_entity_files(file_id);
"""


# --- reading content.txt -------------------------------------------------------------------------------------------


@dataclass
class Section:
    title: str
    text: str


@dataclass
class Doc:
    id: str
    path: str
    name: str
    kind: str
    depth: int
    doc_date: str | None
    author: str | None
    mtime: str | None
    summary: str | None
    sections: list[Section] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)  # email headers
    email_body: str = ""

    @property
    def date(self) -> str | None:
        return iso_day(self.doc_date) or iso_day(self.mtime)


def iso_day(value: str | None) -> str | None:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(value or ""))
    if not m:
        return None
    try:
        date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    return m.group(0)


def parse_content(text: str) -> tuple[list[Section], dict[str, str], str]:
    parts = re.split(r"^## (.+)$", text, flags=re.M)
    sections = [Section(parts[i].strip(), parts[i + 1]) for i in range(1, len(parts) - 1, 2)]
    headers: dict[str, str] = {}
    body = ""
    for s in sections:
        if s.title in ("Email", "Message"):
            lines = s.text.strip("\n").split("\n")
            i = 0
            while i < len(lines) and (m := re.match(r"^([A-Za-z-]+): (.*)$", lines[i])):
                headers[m.group(1).lower()] = m.group(2).strip()
                i += 1
            body = "\n".join(lines[i:]).strip()
            # Scan the body and the subject ("RFI 12 - pipe class"); the other headers are used separately.
            s.text = f"Subject: {headers.get('subject', '')}\n\n{body}"
            break
    return sections, headers, body


def location(section: Section, offset: int) -> str:
    pages = [m for m in re.finditer(r"^--- Page (\d+) ---$", section.text, flags=re.M) if m.start() <= offset]
    if pages:
        return f"p.{pages[-1].group(1)}"
    return section.title


def context(text: str, start: int, end: int, width: int = 70) -> str:
    """The words around a match, cut at word boundaries ("…" where the passage continues)."""
    lo, hi = max(0, start - width), min(len(text), end + width)
    if text.startswith("Subject: ") and (body := text.find("\n\n")) != -1 and start > body:
        lo = max(lo, body + 2)  # a match in an email's body: don't run back into its subject line
    head, tail = "", ""
    if lo > 0 and not text[lo - 1].isspace():
        cut = re.search(r"\s", text[lo:start])
        lo, head = (lo + cut.end(), "…") if cut else (lo, "…")
    elif lo > 0:
        head = "…"
    if hi < len(text) and not text[hi].isspace():
        cut = list(re.finditer(r"\s", text[end:hi]))
        hi, tail = (end + cut[-1].start(), "…") if cut else (hi, "…")
    elif hi < len(text):
        tail = "…"
    return head + re.sub(r"\s+", " ", text[lo:hi]).strip() + tail


class UnionFind:
    def __init__(self):
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


# --- the build ------------------------------------------------------------------------------------------------------


class Intel:
    def __init__(self, store: Store, out: Path):
        self.store = store
        self.out = out
        self.dir = out / "intel"

    def content_path(self, file_id: str) -> Path:
        return self.out / "files" / file_id[:2] / file_id / "content.txt"

    def _docs(self) -> list[dict]:
        placeholders = ",".join("?" for _ in NOT_READ_DIRECTLY)
        return [dict(r) for r in self.store.query(
            "SELECT id, path, name, kind, depth, doc_date, author, mtime, summary FROM files "
            f"WHERE status IN ('done', 'partial') AND COALESCE(chars, 0) > 0 AND kind NOT IN ({placeholders}) ORDER BY path",
            NOT_READ_DIRECTLY)]

    def _load(self, row: dict) -> Doc | None:
        path = self.content_path(row["id"])
        if not path.exists():
            return None
        sections, headers, body = parse_content(path.read_text(encoding="utf-8", errors="replace"))
        return Doc(**row, sections=sections, headers=headers, email_body=body)

    def build(self) -> dict:
        rows = self._docs()
        log.info("intel: scanning %d files", len(rows))
        mentions: list[tuple] = []
        person_records: list[tuple[str, str, str, bool]] = []  # (display name, email, file id, strong)
        org_records: list[tuple[str, str]] = []  # (name or @domain, file id)
        sketches: dict[str, set[int]] = {}
        emails: list[dict] = []
        docs_meta: dict[str, dict] = {}

        # Pass 1: detectors, structured names, document fingerprints.
        for row in rows:
            doc = self._load(row)
            if doc is None:
                continue
            docs_meta[doc.id] = {**row, "date": doc.date}
            per_type: Counter = Counter()

            def add(kind: str, value: str, found: str, where: str, ctx: str) -> None:
                if per_type[kind] < MAX_MENTIONS_PER_TYPE:
                    mentions.append((doc.id, kind, value, found, where, ctx))
                per_type[kind] += 1

            for section in doc.sections:
                if section.title in SKIP_SECTIONS:
                    if section.title == "Image details" and (m := re.search(r"^gps: (-?\d+\.\d+), (-?\d+\.\d+)",
                                                                            section.text, re.M)):
                        value = f"GPS {float(m.group(1)):.3f}, {float(m.group(2)):.3f}"
                        add("place", value, m.group(0), "Image details", value)
                    continue
                text = section.text
                for found, iso, precision, s, e in signals.find_dates(text):
                    add("date", f"{iso}|{precision}", found, location(section, s), context(text, s, e))
                for kind, finder in (("money", signals.find_money), ("docref", signals.find_docrefs),
                                     ("station", signals.find_stations), ("structure", signals.find_structures),
                                     ("sheet", signals.find_sheets), ("place", signals.find_places)):
                    for found, value, s, e in finder(text):
                        add(kind, value, found, location(section, s), context(text, s, e))
                        if kind == "place" and (m := re.match(r"\d+ (.+)$", value)):
                            add("place", m.group(1), found, location(section, s), context(text, s, e))
                for found, value, s, e in signals.find_emails(text):
                    person_records.append(("", value, doc.id, False))
                    domain = value.split("@")[1]
                    if domain not in signals.FREE_MAIL:
                        org_records.append(("@" + domain, doc.id))
                for found, name, s, e in signals.find_people(text):
                    person_records.append((name, "", doc.id, True))
                for found, name, s, e in signals.find_initial_names(text):
                    if name:
                        person_records.append((name, "", doc.id, False))
                for found, name, s, e in signals.find_orgs(text):
                    org_records.append((name, doc.id))

            if doc.kind == "email":
                for key in ("from", "to", "cc", "bcc"):
                    for display, addr in getaddresses([doc.headers.get(key, "")]):
                        name = signals.clean_person(display)
                        addr = addr.lower() if "@" in addr else ""
                        if name or addr:
                            person_records.append((name, addr, doc.id, True))
                        if addr and addr.split("@")[1] not in signals.FREE_MAIL:
                            org_records.append(("@" + addr.split("@")[1], doc.id))
                emails.append({"id": doc.id, "path": doc.path, "date": iso_day(doc.doc_date), "headers": doc.headers,
                               "body": doc.email_body})
            elif doc.author:
                name = signals.clean_person(doc.author)
                if name and " " in name:
                    person_records.append((name, "", doc.id, True))

            if doc.kind in VERSION_KINDS:
                body = "\n".join(s.text for s in doc.sections if s.title not in SKIP_SECTIONS)
                sketch = _sketch(body)
                if sketch:
                    sketches[doc.id] = sketch

        people = _resolve_people(person_records)
        orgs = _resolve_orgs(org_records)

        # Pass 2: find every alias of every person and organization in every file.
        entity_files: dict[str, Counter] = defaultdict(Counter)
        alias_index = {**{a: e["id"] for e in people for a in e["scan"]},
                       **{a: e["id"] for e in orgs for a in e["scan"]}}
        if alias_index:
            pattern = re.compile(r"(?<![\w@.])(" + "|".join(
                r"\s+".join(re.escape(w) for w in a.split()) for a in sorted(alias_index, key=len, reverse=True))
                + r")(?![\w@])")
            lower_aliases = {a.lower(): eid for a, eid in alias_index.items()}
            for row in rows:
                doc = self._load(row)
                if doc is None:
                    continue
                for section in doc.sections:
                    if section.title in SKIP_SECTIONS:
                        continue
                    for m in pattern.finditer(section.text):
                        eid = lower_aliases.get(re.sub(r"\s+", " ", m.group(1)).lower())
                        if eid:
                            entity_files[eid][doc.id] += 1
                            kind = eid.split(":", 1)[0]
                            mentions.append((doc.id, kind, eid, m.group(1), location(section, m.start()),
                                             context(section.text, m.start(), m.end())))
        for e in people + orgs:
            for file_id in e["files"]:
                entity_files[e["id"]][file_id] += 0  # header-only appearances still link the file

        entities = people + orgs + _value_entities(mentions, entity_files)
        _finish_entities(entities, entity_files, docs_meta)
        events = _events(mentions, docs_meta, emails)
        threads = _threads(emails, people)
        rows_by_id = {r["id"]: r for r in rows}

        def body_sentences(file_id: str) -> list[str]:
            # Re-read only the files that turned out to be versions, instead of keeping every document in memory.
            doc = self._load(rows_by_id[file_id])
            return _sentences("\n".join(s.text for s in doc.sections if s.title not in SKIP_SECTIONS)) if doc else []

        versions = _versions(sketches, body_sentences, docs_meta)

        self._save(mentions, entities, entity_files, events, threads, versions)
        self.dir.mkdir(parents=True, exist_ok=True)
        reports = Reports(self, docs_meta)
        reports.write_all(entities, entity_files, events, threads, versions, mentions)
        stats = {"files": len(docs_meta), "mentions": len(mentions), "entities": len(entities),
                 "events": len(events), "threads": len([t for t in threads if len(t["messages"]) > 1]),
                 "version_groups": len(versions)}
        self.store.set_meta("intel_built", now())
        log.info("intel: %s", stats)
        # Phase 2: connections, story lines and checks, from the tables just written.
        from .insights import Insights

        stats.update(Insights(self.store, self.out).build())
        return stats

    def _save(self, mentions, entities, entity_files, events, threads, versions) -> None:
        db = self.store.db
        with self.store.lock:
            db.executescript(SCHEMA)
            db.executemany("INSERT INTO intel_mentions VALUES (?, ?, ?, ?, ?, ?)", mentions)
            db.executemany("INSERT INTO intel_entities VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [
                (e["id"], e["type"], e["name"], json.dumps(e["aliases"]), e["file_count"], e["mention_count"],
                 e["first_date"], e["last_date"], json.dumps(e["related"])) for e in entities])
            db.executemany("INSERT INTO intel_entity_files VALUES (?, ?, ?)",
                           [(eid, fid, n) for eid, files in entity_files.items() for fid, n in files.items()])
            db.executemany("INSERT INTO intel_events VALUES (?, ?, ?, ?, ?, ?, ?)", events)
            for t in threads:
                db.execute("INSERT INTO intel_threads VALUES (?, ?, ?, ?, ?, ?)",
                           (t["id"], t["title"], t["first_date"], t["last_date"], len(t["messages"]),
                            json.dumps(t["participants"])))
                db.executemany("INSERT INTO intel_thread_messages VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
                    (t["id"], i, m["id"], m["date"], m["sender"], m["recipients"], m["subject"], m["snippet"])
                    for i, m in enumerate(t["messages"], start=1)])
            for g in versions:
                db.executemany("INSERT INTO intel_versions VALUES (?, ?, ?, ?, ?, ?, ?)", [
                    (g["id"], i, m["id"], m["label"], m["similarity"], json.dumps(m["added"]), json.dumps(m["removed"]))
                    for i, m in enumerate(g["members"], start=1)])
            db.commit()


# --- people and organizations ---------------------------------------------------------------------------------------


def _resolve_people(records: list[tuple[str, str, str, bool]]) -> list[dict]:
    uf = UnionFind()
    display: dict[str, Counter] = defaultdict(Counter)  # node -> display names seen
    files: dict[str, set[str]] = defaultdict(set)
    strong_names: set[str] = set()
    weak: list[tuple[str, str]] = []
    emails_seen: set[str] = set()

    for name, addr, file_id, strong in records:
        key = signals.person_key(name) if name else ""
        if addr:
            emails_seen.add(addr)
        if not strong:
            if key:
                weak.append((key, file_id))
            continue
        nodes = []
        if key:
            nodes.append("n:" + key)
            display["n:" + key][name] += 1
            strong_names.add(key)
        if addr:
            nodes.append("e:" + addr)
        for node in nodes:
            uf.find(node)
            files[node].add(file_id)
        if len(nodes) == 2:
            uf.union(*nodes)

    # "j smith" -> the one full name with that first initial and surname.
    full = [k for k in strong_names if len(k.split()) >= 2 and len(k.split()[0]) > 1]

    def match_initial(key: str) -> str | None:
        parts = key.split()
        if len(parts) < 2 or len(parts[0]) != 1:
            return None
        hits = {uf.find("n:" + k) for k in full if k.split()[-1] == parts[-1] and k[0] == parts[0]}
        return next(iter(hits)) if len(hits) == 1 else None

    for key in list(strong_names):
        target = match_initial(key)
        if target:
            uf.union("n:" + key, target)
    # Email addresses that never came with a name: john.smith@ / jsmith@ -> John Smith when there's exactly one.
    for addr in emails_seen:
        node = "e:" + addr
        if node in uf.parent and any(uf.find(n) == uf.find(node) for n in uf.parent if n.startswith("n:")):
            continue
        local = re.sub(r"[^a-z.]", "", addr.split("@")[0])
        hits = set()
        for k in full:
            first, last = k.split()[0], k.split()[-1]
            if local in (f"{first}.{last}", f"{first}{last}", f"{first[0]}{last}", f"{first}.{last[0]}", f"{first}{last[0]}"):
                hits.add(uf.find("n:" + k))
        if len(hits) == 1:
            uf.union(node, hits.pop())
    # Weak mentions ("J. Smith" in running text) only attach to people found some other way.
    for key, file_id in weak:
        node = "n:" + key
        if key in strong_names:
            files[node].add(file_id)
        elif (target := match_initial(key)) is not None:
            uf.union(node, target)
            files[node].add(file_id)

    groups: dict[str, list[str]] = defaultdict(list)
    for node in list(uf.parent):
        groups[uf.find(node)].append(node)
    people = []
    for nodes in groups.values():
        names = Counter()
        for n in nodes:
            names.update(display.get(n, Counter()))
            if n.startswith("n:") and not display.get(n):
                names[n[2:].title()] += 0
        addrs = sorted(n[2:] for n in nodes if n.startswith("e:"))
        aliases = sorted(set(names) | set(addrs), key=str.lower)
        if not aliases:
            continue
        name = _best_name(names) or addrs[0]
        people.append({
            "id": "person:" + _slug(name), "type": "person", "name": name, "aliases": aliases,
            # Only names of two or more words and full addresses are searched for, to avoid false matches.
            "scan": [a for a in aliases if " " in a or "@" in a],
            "files": set().union(*(files.get(n, set()) for n in nodes)),
        })
    return _dedupe_ids(people)


def _best_name(names: Counter) -> str:
    full = [(n, c) for n, c in names.items() if len(n.split()) >= 2 and not re.match(r"^[A-Z]\.", n)]
    pool = full or list(names.items())
    if not pool:
        return ""
    return max(pool, key=lambda nc: (nc[1], len(nc[0])))[0]


def _resolve_orgs(records: list[tuple[str, str]]) -> list[dict]:
    uf = UnionFind()
    display: dict[str, Counter] = defaultdict(Counter)
    files: dict[str, set[str]] = defaultdict(set)
    for name, file_id in records:
        node = name.lower() if name.startswith("@") else "o:" + signals.org_key(name)
        uf.find(node)
        display[node][name] += 1
        files[node].add(file_id)
    names = [n for n in uf.parent if n.startswith("o:")]
    for domain in [n for n in uf.parent if n.startswith("@")]:
        label = domain[1:].split(".")[0]
        for n in names:
            compact = n[2:].replace(" ", "")
            if len(compact) >= 4 and (compact in label or (len(label) >= 4 and label in compact)):
                uf.union(domain, n)
    groups: dict[str, list[str]] = defaultdict(list)
    for node in list(uf.parent):
        groups[uf.find(node)].append(node)
    orgs = []
    for nodes in groups.values():
        named = Counter()
        domains = []
        for n in nodes:
            if n.startswith("@"):
                domains.append(n)
            else:
                named.update(display[n])
        aliases = sorted(set(named) | set(domains), key=str.lower)
        name = max(named.items(), key=lambda nc: (nc[1], len(nc[0])))[0] if named else domains[0][1:]
        orgs.append({
            "id": "org:" + _slug(name), "type": "org", "name": name, "aliases": aliases,
            "scan": [a for a in named] + [d[1:] for d in domains],
            "files": set().union(*(files[n] for n in nodes)),
        })
    return _dedupe_ids(orgs)


def _value_entities(mentions: list[tuple], entity_files: dict[str, Counter]) -> list[dict]:
    """Places, document numbers, structures, stations and sheets: one entity per normalized value."""
    found: dict[str, dict] = {}
    for file_id, kind, value, text, where, ctx in mentions:
        if kind not in ("place", "docref", "structure", "station", "sheet"):
            continue
        eid = f"{kind}:{_slug(value)}"
        e = found.setdefault(eid, {"id": eid, "type": kind, "name": value, "aliases": set(), "files": set()})
        e["aliases"].add(text.strip())
        entity_files[eid][file_id] += 1
    for e in found.values():
        e["aliases"] = sorted(e["aliases"], key=str.lower)[:30]
    return list(found.values())


def _finish_entities(entities: list[dict], entity_files: dict[str, Counter], docs: dict[str, dict]) -> None:
    by_file: dict[str, list[str]] = defaultdict(list)
    for eid, files in entity_files.items():
        for fid in files:
            by_file[fid].append(eid)
    for e in entities:
        files = entity_files.get(e["id"], Counter())
        dates = sorted(d for fid in files if (d := docs.get(fid, {}).get("date")))
        e["file_count"] = len(files)
        e["mention_count"] = sum(files.values())
        e["first_date"] = dates[0] if dates else None
        e["last_date"] = dates[-1] if dates else None
        together: Counter = Counter()
        for fid in files:
            for other in by_file[fid][:200]:
                if other != e["id"]:
                    together[other] += 1
        e["related"] = [eid for eid, _ in together.most_common(8)]
        e.pop("scan", None)
        e.pop("files", None)


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:80] or "x"


def _dedupe_ids(entities: list[dict]) -> list[dict]:
    seen: Counter = Counter()
    for e in entities:
        seen[e["id"]] += 1
        if seen[e["id"]] > 1:
            e["id"] += f"-{seen[e['id']]}"
    return entities


# --- timeline ----------------------------------------------------------------------------------------------------------


def _events(mentions: list[tuple], docs: dict[str, dict], emails: list[dict]) -> list[tuple]:
    events: list[tuple] = []
    email_by_id = {e["id"]: e for e in emails}
    for fid, d in docs.items():
        doc_day = iso_day(d["doc_date"])
        if d["kind"] == "email" and doc_day:
            h = email_by_id.get(fid, {}).get("headers", {})
            title = f"Email \"{h.get('subject', '')}\" from {h.get('from', '?')}" + (f" to {h['to']}" if h.get("to") else "")
            events.append((doc_day, "day", "email", "high", title, fid, ""))
        elif d["kind"] == "image" and doc_day:
            events.append((doc_day, "day", "photo", "high", f"Photo taken: {d['name']}", fid, ""))
        elif doc_day and d["kind"] in ("word", "pdf", "slides", "visio", "sheet", "cad"):
            events.append((doc_day, "day", "document", "medium", f"Document dated (in its properties): {d['name']}", fid, ""))
        if d["depth"] == 0 and (m := iso_day(d["mtime"])):
            events.append((m, "day", "modified", "low", f"File last modified: {d['name']}", fid, ""))
    for fid, kind, value, found, where, ctx in mentions:
        if kind == "date":
            iso, precision = value.split("|")
            events.append((iso, precision, "mentioned", "low", ctx, fid, where))
    events.sort(key=lambda e: (e[0], {"high": 0, "medium": 1, "low": 2}[e[3]]))
    return events


# --- email threads ------------------------------------------------------------------------------------------------------

_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|wg|sv|tr|antw)\s*(?:\[\d+\])?\s*:\s*|\[external\]\s*|\*external\*\s*)", re.I)


def norm_subject(subject: str) -> str:
    previous = None
    while previous != subject:
        previous = subject
        subject = _PREFIX.sub("", subject)
    return re.sub(r"\s+", " ", subject).strip()


def _threads(emails: list[dict], people: list[dict]) -> list[dict]:
    uf = UnionFind()
    by_message_id: dict[str, str] = {}
    for e in emails:
        uf.find(e["id"])
        mid = e["headers"].get("message-id", "").strip()
        if mid:
            by_message_id[mid] = e["id"]

    def participants(e: dict) -> set[str]:
        found = set()
        for key in ("from", "to", "cc"):
            for display, addr in getaddresses([e["headers"].get(key, "")]):
                found.add(addr.lower() if "@" in addr else signals.person_key(display))
        return {p for p in found if p}

    for e in emails:
        refs = re.findall(r"<[^>]+>", e["headers"].get("in-reply-to", "") + " " + e["headers"].get("references", ""))
        for ref in refs:
            if ref in by_message_id:
                uf.union(e["id"], by_message_id[ref])
    by_subject: dict[str, list[dict]] = defaultdict(list)
    for e in emails:
        key = norm_subject(e["headers"].get("subject", "")).lower()
        if len(key) >= 4 and key not in GENERIC_SUBJECTS:
            by_subject[key].append(e)
    for group in by_subject.values():
        group.sort(key=lambda e: e["date"] or "9999")
        people_so_far = set()
        last_day = None
        for i, e in enumerate(group):
            p = participants(e)
            day = e["date"]
            if i and (p & people_so_far or not day or not last_day or
                      abs((date.fromisoformat(day) - date.fromisoformat(last_day)).days) <= 60):
                uf.union(e["id"], group[i - 1]["id"])
            else:
                people_so_far = set()
            people_so_far |= p
            last_day = day or last_day

    name_of: dict[str, str] = {}
    for person in people:
        for alias in person["aliases"]:
            name_of[alias.lower()] = person["name"]
            name_of[signals.person_key(alias)] = person["name"]

    def who(display: str, addr: str) -> str:
        return name_of.get(addr.lower()) or name_of.get(signals.person_key(display)) or display or addr

    clusters: dict[str, list[dict]] = defaultdict(list)
    for e in emails:
        clusters[uf.find(e["id"])].append(e)
    threads = []
    for members in clusters.values():
        members.sort(key=lambda e: (e["date"] or "9999", e["path"]))
        names: list[str] = []
        messages = []
        for e in members:
            h = e["headers"]
            sender = ", ".join(n for d, a in getaddresses([h.get("from", "")]) if (n := who(d, a)))
            recipients = ", ".join(n for d, a in getaddresses([h.get("to", ""), h.get("cc", "")]) if (n := who(d, a)))
            for n in [sender, *recipients.split(", ")]:
                if n and n not in names:
                    names.append(n)
            # The first real line, skipping greetings like "Robin," or "Hi all,".
            lines = [l.strip() for l in e["body"].splitlines() if l.strip()]
            first_line = next((l for l in lines if not re.fullmatch(r"(?:\w+[ \t]?){1,3}[,!:]", l)), lines[0] if lines else "")
            messages.append({"id": e["id"], "date": e["date"], "sender": sender, "recipients": recipients,
                             "subject": h.get("subject", ""), "snippet": first_line[:160]})
        dates = [m["date"] for m in messages if m["date"]]
        threads.append({"title": norm_subject(members[0]["headers"].get("subject", "")) or "(no subject)",
                        "first_date": min(dates) if dates else None, "last_date": max(dates) if dates else None,
                        "participants": names, "messages": messages})
    threads.sort(key=lambda t: (-len(t["messages"]), t["first_date"] or "9999"))
    for i, t in enumerate(threads, start=1):
        t["id"] = f"t-{i}"
    return threads


# --- versions ----------------------------------------------------------------------------------------------------------


def _sketch(text: str) -> set[int]:
    words = re.findall(r"\w+", text.lower())
    if len(words) < 8:
        return set()
    n = 5 if len(words) >= 30 else 3  # short documents (a two-line memo) compare on three-word runs
    hashes = {hash(tuple(words[i:i + n])) & 0xFFFFFFFFFFFF for i in range(len(words) - n + 1)}
    return set(heapq.nsmallest(SKETCH_SIZE, hashes))


def _similarity(a: set[int], b: set[int]) -> float:
    union = heapq.nsmallest(SKETCH_SIZE, a | b)
    if not union:
        return 0.0
    return sum(1 for h in union if h in a and h in b) / len(union)


def _sentences(text: str) -> list[str]:
    text = re.sub(r"^--- Page \d+ ---$", "\n", text, flags=re.M)
    # PDFs wrap lines mid-sentence: join single line breaks, keep blank lines as paragraph breaks.
    text = re.sub(r"(?<!\n)\n(?!\n)", " ", text)
    # Sentence ends, but not after initials or abbreviations like "J." or "P.E.".
    parts = re.split(r"(?<!\b[A-Z]\.)(?<=[.!?])\s+|\n{2,}", text)
    return [re.sub(r"\s+", " ", p).strip() for p in parts if len(p.strip()) >= 20]


_VERSION_TOKENS = re.compile(
    r"(?:^|[\s_.-])(?:v|ver|version|rev|r)[\s_.-]?(\d+|[a-z])(?=$|[\s_.-])|"
    r"\b(draft|final|revised|updated|signed|executed|approved|copy|old|new|latest|current|clean|redline)\b|"
    r"\(\d+\)|\b\d{4}[-_.]?\d{2}[-_.]?\d{2}\b|\b\d{1,2}[-_.]\d{1,2}[-_.]\d{2,4}\b", re.I)


def base_name(name: str) -> str:
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name.rsplit("/", 1)[-1])
    stem = _VERSION_TOKENS.sub(" ", stem)
    return re.sub(r"[^a-z0-9]+", " ", stem.lower()).strip()


def version_rank(name: str) -> tuple[int, int]:
    lower = name.lower()
    if re.search(r"\b(final|signed|executed|approved|issued)\b", lower):
        return (3, 0)
    if m := re.search(r"(?:^|[\s_.-])(?:v|ver|version|rev|r)[\s_.-]?(\d+)(?=$|[\s_.-])", lower):
        return (2, int(m.group(1)))
    if m := re.search(r"(?:^|[\s_.-])rev[\s_.-]?([a-z])(?=$|[\s_.-])", lower):
        return (2, ord(m.group(1)) - 96)
    if re.search(r"\bdraft\b", lower):
        return (0, 0)
    return (1, 0)


def _versions(sketches: dict[str, set[int]], load_sentences, docs: dict[str, dict]) -> list[dict]:
    ids = list(sketches)
    pairs: set[tuple[str, str]] = set()
    by_base: dict[str, list[str]] = defaultdict(list)
    for fid in ids:
        key = base_name(docs[fid]["name"])
        if len(key) >= 3:
            by_base[key].append(fid)
    for group in by_base.values():
        for i, a in enumerate(group[:60]):
            for b in group[i + 1:60]:
                pairs.add((a, b))
    postings: dict[int, list[str]] = defaultdict(list)
    for fid, sketch in sketches.items():
        for h in sketch:
            postings[h].append(fid)
    shared: Counter = Counter()
    for fids in postings.values():
        if 1 < len(fids) <= 50:
            for i, a in enumerate(fids):
                for b in fids[i + 1:]:
                    shared[(min(a, b), max(a, b))] += 1
    pairs |= {p for p, n in shared.items() if n >= 6}

    uf = UnionFind()
    sim: dict[tuple[str, str], float] = {}
    for a, b in pairs:
        s = _similarity(sketches[a], sketches[b])
        same_base = base_name(docs[a]["name"]) == base_name(docs[b]["name"])
        if s >= 0.5 or (same_base and s >= 0.15):
            uf.union(a, b)
            sim[(a, b)] = sim[(b, a)] = s
    groups: dict[str, list[str]] = defaultdict(list)
    for fid in ids:
        if fid in uf.parent:
            groups[uf.find(fid)].append(fid)
    result = []
    for members in groups.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda f: (version_rank(docs[f]["name"]), docs[f]["date"] or "", docs[f]["name"].lower()))
        sentences = {fid: load_sentences(fid) for fid in members}
        out = []
        for i, fid in enumerate(members):
            prev = members[i - 1] if i else None
            s = _similarity(sketches[fid], sketches[prev]) if prev else None
            label = ""
            if prev and s is not None and s >= 0.95:
                label = "same text as the previous one" + (
                    " (other format)" if docs[fid]["name"].rsplit(".", 1)[-1] != docs[prev]["name"].rsplit(".", 1)[-1] else "")
            added = removed = []
            if prev and (s is None or s < 0.95):
                before, after = set(sentences.get(prev, [])), set(sentences.get(fid, []))
                added = [x for x in sentences.get(fid, []) if x not in before][:5]
                removed = [x for x in sentences.get(prev, []) if x not in after][:5]
            out.append({"id": fid, "label": label, "similarity": round(s, 2) if s is not None else None,
                        "added": added, "removed": removed})
        result.append({"members": out, "title": docs[members[-1]]["name"]})
    result.sort(key=lambda g: g["title"].lower())
    for i, g in enumerate(result, start=1):
        g["id"] = f"v-{i}"
    return result


# --- reports -----------------------------------------------------------------------------------------------------------


class Reports:
    def __init__(self, intel: Intel, docs: dict[str, dict]):
        self.intel = intel
        self.docs = docs
        self.stamp = (f"*Found automatically on {now()} by `analyze.py intel`, from the extracted text; not checked by "
                      "a person. Rebuilt on every run.*")

    def link(self, file_id: str, where: str = "") -> str:
        d = self.docs.get(file_id, {})
        label = (d.get("path") or file_id) + (f" ({where})" if where else "")
        label = label.replace("[", "(").replace("]", ")")
        target = PurePosixPath("..", "files", file_id[:2], file_id, "content.txt")
        return f"[{label}]({target})"

    def write(self, name: str, lines: list[str]) -> None:
        (self.intel.dir / name).write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")

    def write_all(self, entities, entity_files, events, threads, versions, mentions) -> None:
        names = {e["id"]: e["name"] for e in entities}
        self.entities(entities, entity_files, names)
        self.timeline(events)
        self.threads(threads)
        self.versions(versions)
        self.amounts(mentions)
        self.csvs(entities, entity_files, events, threads, versions, mentions)

    def entities(self, entities, entity_files, names) -> None:
        lines = ["# People, organizations, places and references", "", self.stamp, ""]
        lines.append("Each entry lists its other spellings, how many files mention it, the date range of those files, "
                     "and what it most often appears with. `analyze.py find --out <folder> \"name\"` lists every file.")
        for kind in ENTITY_TYPES:
            group = sorted([e for e in entities if e["type"] == kind], key=lambda e: (-e["file_count"], e["name"].lower()))
            if not group:
                continue
            lines += ["", f"## {TYPE_TITLES[kind]} ({len(group)})", ""]
            for e in group[:500]:
                span = f"{e['first_date']} to {e['last_date']}" if e["first_date"] else "no dates"
                others = [a for a in e["aliases"] if a != e["name"]]
                lines.append(f"### {e['name']}")
                lines.append("")
                if others:
                    lines.append(f"- Also written: {', '.join(others[:15])}")
                lines.append(f"- {e['file_count']} files, {span}")
                if e["related"]:
                    lines.append("- Often with: " + ", ".join(names.get(r, r) for r in e["related"]))
                files = sorted(entity_files.get(e["id"], {}), key=lambda f: self.docs.get(f, {}).get("date") or "")
                lines.append("- Files: " + "; ".join(self.link(f) for f in files[:12]) + (" ..." if len(files) > 12 else ""))
                lines.append("")
            if len(group) > 500:
                lines.append(f"... {len(group) - 500} more in entities.csv")
        self.write("ENTITIES.md", lines)

    def timeline(self, events) -> None:
        lines = ["# Timeline (automatic)", "", self.stamp, "",
                 "High: emails and photos (dated by the file itself). Medium: dates in document properties. "
                 "Low: dates written in the text, and file modified dates.", ""]
        by_day: dict[str, list[tuple]] = defaultdict(list)
        for e in events:
            by_day[e[0]].append(e)
        month = None
        for day in sorted(by_day):
            if day[:7] != month:
                month = day[:7]
                lines += ["", f"## {month}", ""]
            day_events = by_day[day]
            lines.append(f"### {day}" + (" (month only)" if len(day) == 7 else ""))
            lines.append("")
            for e in [e for e in day_events if e[2] in ("email", "photo", "document")]:
                lines.append(f"- **{e[2]}** ({e[3]}): {e[4]} — {self.link(e[5])}")
            mentioned = [e for e in day_events if e[2] == "mentioned"]
            for e in mentioned[:8]:
                lines.append(f"- mentioned: \"{e[4]}\" — {self.link(e[5], e[6])}")
            if len(mentioned) > 8:
                lines.append(f"- ... mentioned in {len(mentioned) - 8} more places (events.csv)")
            modified = [e for e in day_events if e[2] == "modified"]
            if modified:
                lines.append(f"- {len(modified)} file{'s' if len(modified) != 1 else ''} last modified: " +
                             ", ".join(self.link(e[5]) for e in modified[:6]) + (" ..." if len(modified) > 6 else ""))
            lines.append("")
        if not by_day:
            lines.append("(no dates found)")
        self.write("TIMELINE.md", lines)

    def threads(self, threads) -> None:
        multi = [t for t in threads if len(t["messages"]) > 1]
        lines = ["# Email threads", "", self.stamp, "", f"{len(multi)} conversations with more than one message "
                 f"({sum(1 for t in threads if len(t['messages']) == 1)} single emails not listed).", ""]
        for t in multi:
            lines += [f"## {t['title']}", "",
                      f"{len(t['messages'])} messages, {t['first_date'] or '?'} to {t['last_date'] or '?'}; "
                      f"{', '.join(t['participants'][:12])}", ""]
            for m in t["messages"]:
                lines.append(f"1. {m['date'] or '(no date)'}: **{m['sender'] or '?'}** to {m['recipients'] or '?'}: "
                             f"\"{m['snippet']}\" — {self.link(m['id'])}")
            lines.append("")
        self.write("THREADS.md", lines)

    def versions(self, versions) -> None:
        lines = ["# Versions of the same document", "", self.stamp, "",
                 "Drafts, revisions and copies in other formats, found by file name and by matching text. Ordered "
                 "draft → numbered revisions → final, then by date. Exact copies are listed as duplicates in the "
                 "inventory instead.", ""]
        for g in versions:
            lines += [f"## {g['title']}", ""]
            for i, m in enumerate(g["members"], start=1):
                d = self.docs.get(m["id"], {})
                sim = f", {m['similarity']:.0%} same text as the previous" if m["similarity"] is not None else ""
                lines.append(f"{i}. {self.link(m['id'])} — {d.get('date') or 'no date'}{sim}"
                             + (f"; {m['label']}" if m["label"] else ""))
                for s in m["added"]:
                    lines.append(f"   - added: \"{s[:200]}\"")
                for s in m["removed"]:
                    lines.append(f"   - removed: \"{s[:200]}\"")
            lines.append("")
        if not versions:
            lines.append("(none found)")
        self.write("VERSIONS.md", lines)

    def amounts(self, mentions) -> None:
        money = sorted([m for m in mentions if m[1] == "money"], key=lambda m: -float(m[2]))
        lines = ["# Amounts", "", self.stamp, "", f"{len(money)} dollar amounts found; the largest 300:", "",
                 "| Amount | Where | Context |", "|---:|---|---|"]
        for fid, kind, value, found, where, ctx in money[:300]:
            lines.append(f"| ${float(value):,.2f} | {self.link(fid, where)} | {ctx.replace('|', '/')} |")
        self.write("AMOUNTS.md", lines)

    def csvs(self, entities, entity_files, events, threads, versions, mentions) -> None:
        def table(name, header, rows):
            with open(self.intel.dir / name, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(header)
                w.writerows(rows)

        path = lambda fid: self.docs.get(fid, {}).get("path", fid)  # noqa: E731
        table("entities.csv", ["id", "type", "name", "aliases", "files", "mentions", "first_date", "last_date", "often_with"],
              [(e["id"], e["type"], e["name"], "; ".join(e["aliases"]), e["file_count"], e["mention_count"],
                e["first_date"], e["last_date"], "; ".join(e["related"])) for e in entities])
        table("entity_files.csv", ["entity_id", "file", "mentions", "file_id"],
              [(eid, path(fid), n, fid) for eid, files in entity_files.items() for fid, n in files.items()])
        table("events.csv", ["date", "precision", "kind", "confidence", "description", "file", "where", "file_id"],
              [(e[0], e[1], e[2], e[3], e[4], path(e[5]), e[6], e[5]) for e in events])
        table("threads.csv", ["thread", "title", "position", "date", "from", "to", "subject", "file", "file_id"],
              [(t["id"], t["title"], i, m["date"], m["sender"], m["recipients"], m["subject"], path(m["id"]), m["id"])
               for t in threads for i, m in enumerate(t["messages"], start=1)])
        table("versions.csv", ["group", "position", "file", "similarity_to_previous", "note", "file_id"],
              [(g["id"], i, path(m["id"]), m["similarity"], m["label"], m["id"])
               for g in versions for i, m in enumerate(g["members"], start=1)])
        table("mentions.csv", ["type", "value", "found", "file", "where", "context", "file_id"],
              [(m[1], m[2], m[3], path(m[0]), m[4], m[5], m[0]) for m in mentions])


# --- lookup --------------------------------------------------------------------------------------------------------------


def find(store: Store, query: str) -> list[dict]:
    """Entities whose name or any alias contains the query, with every file they appear in."""
    q = query.lower().strip()
    results = []
    for row in store.query("SELECT * FROM intel_entities"):
        aliases = json.loads(row["aliases"])
        if q in row["name"].lower() or any(q in a.lower() for a in aliases) or q == row["id"]:
            files = store.query(
                "SELECT f.id, f.path, f.kind, f.doc_date, f.mtime, ef.count FROM intel_entity_files ef "
                "JOIN files f ON f.id = ef.file_id WHERE ef.entity_id = ? ORDER BY COALESCE(f.doc_date, f.mtime)",
                (row["id"],))
            threads = store.query(
                "SELECT id, title, messages, first_date, last_date FROM intel_threads WHERE participants LIKE ?",
                (f"%{row['name']}%",))
            results.append({**dict(row), "aliases": aliases, "related": json.loads(row["related"]),
                            "file_list": [dict(f) for f in files], "threads": [dict(t) for t in threads]})
    results.sort(key=lambda r: -r["files"])
    return results
