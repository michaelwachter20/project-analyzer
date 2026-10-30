"""Phase 1 of the project intelligence: connections found automatically in the extracted text, before anyone reads it.

    mentions   every date, amount, document number, station, structure, sheet, person, organization and place, with
               the file, where in it (page, sheet, slide), and the words around it
    entities   people, organizations, places, document numbers, stations, structures and sheets, with their aliases
               merged (J. Smith = John Smith = jsmith@example.com) and the files they appear in
    events     an automatic timeline: emails sent, photos taken, document dates, dates written in the text, file dates
    threads    email conversations, rebuilt from Message-ID / In-Reply-To and from subjects
    versions   drafts, revisions and other formats of the same document, in order, with what changed
    drawing changes  versions of the same drawing in date order and what changed in their setup (layers, blocks,
               styles, Civil 3D objects, label formats; drawing_history.py): timeline kind 'drawing change', DRAWINGS.md
    changes    sentences that change or set how the work must be done ("going forward", "no longer", "revised spec",
               "please use"), dated by the email or document that says it: on the timeline as kind 'change', in
               CHANGES.md, and first in the reading queue, so the newest standard can be found and recorded

Everything is rebuilt from scratch on each run (`analyze.py intel`) and stored in the project database (intel_*
tables). Markdown reports and CSV files are written only on request, into a folder of the user's choosing
(render_reports, used by `kb.py report`). Facts checked by a person live in the `facts` table instead.

Where this sits in the pipeline
-------------------------------
Input: the `files` table filled by `analyze.py run` (analyzer/pipeline.py, see analyzer/store.py for the columns) and
each file's stored text (Store.get_text): a list of labelled parts, one per kind of content or place in the file
('Email', 'Text', 'Document properties', 'p.3' for a PDF page, 'Sheet Budget', 'Layout C-104' ...). Older ArtCraft
PDF text marks pages inside one part with '--- Page N ---' lines.

Output:
  - project database tables (all dropped and recreated on every build, see SCHEMA):
      intel_mentions        one row per detector hit or alias hit: (file_id, type, value, found, location, context).
                            `value` is the normalized value for dates ('2026-10-03|day'), money, docrefs, stations,
                            structures, sheets and places, but the ENTITY ID ('person:john-smith', 'org:acme-paving')
                            for person and org rows.
      intel_entities        one row per entity: id ('<type>:<slug>'), type, display name, aliases (JSON list), number
                            of files, number of mentions, first/last date of those files, related entity ids (JSON).
      intel_entity_files    which files mention which entity, with a count (0 = linked only through email headers or
                            document author, not seen in the text).
      intel_events          the automatic timeline (kind 'change' for requirement changes, see signals.find_changes):
                            (date, precision 'day'|'month', kind, confidence, title, file_id,
                            location).
      intel_threads / intel_thread_messages   email conversations and their messages in order.
      intel_versions        groups of files that are versions of one document, in order, with added/removed sentences.
  - meta key 'intel_built' = build time.
  - on request (render_reports): ENTITIES.md, TIMELINE.md, CHANGES.md, THREADS.md, VERSIONS.md, AMOUNTS.md (reports)
    and entities.csv, entity_files.csv, events.csv, threads.csv, versions.csv, mentions.csv (for Excel), in a folder
    the user names, with links that open the job's own files (links.py).
After that, Intel.build runs phase 2 (analyzer/insights.py), which reads these tables to build connections, story lines,
checks and HTML pages. insights.py also imports UnionFind, iso_day and version_rank from here.

How the build works (Intel.build)
---------------------------------
Pass 1 reads every file's text once and:
  - runs the regex detectors of analyzer/signals.py on each section (dates, money, document numbers, stations,
    structures, sheets, places), storing each hit as a mention;
  - collects evidence about people (names with credentials, sign-offs, email headers, document authors, addresses)
    and organizations (names with trade words or legal suffixes, email domains);
  - fingerprints the text of documents (a MinHash "sketch") for version detection.
Then people and organizations are resolved: records that refer to the same person/organization are merged with a
union-find (J. Smith + John Smith + john.smith@acme.com), giving each entity its aliases.
Pass 2 reads every file again and searches for all aliases of all people and organizations at once (one big regex),
so a person found in one place is linked to every file that names them.
Then: value entities (one per normalized place/docref/structure/station/sheet), entity statistics, the timeline,
email threads, and version groups (candidate pairs from similar file names and shared sketch hashes, confirmed by
estimated text similarity).

Design choices
--------------
- Precision over recall, as in signals.py: weak evidence (a bare 'J. Smith', an address found only in body text) never
  creates a person by itself; it can only attach to a person found from strong evidence, and only when exactly one
  candidate fits. Ambiguity means "don't merge".
- Deterministic: files are read in path order, union-find roots are chosen by string order, and the version sketches
  use a fixed hash (BLAKE2b), so the same files give the same results on every run.
- Memory: documents are not kept in memory between passes; their text is read (and decompressed) again instead, up
  to three times per file.

Known limits
------------
- Only files with status 'done' or 'partial' and some extracted text are read; archives and mailboxes themselves are
  skipped (their contents are separate rows). Exact duplicates (status 'duplicate') are skipped too.
- At most MAX_MENTIONS_PER_TYPE detector mentions per type per file are stored; later ones are counted but dropped,
  which also means a value seen only after that cap does not link the file to its entity.
- Organizations are merged with an email domain by substring match, so two firms whose names both contain the
  domain's name (smith.com: 'Smith Engineering', 'Smith Paving') can end up as one organization.

How to extend
-------------
- New mention type: write a finder in signals.py returning (found, value, start, end) and add it to the
  (kind, finder) loop in Intel.build. For it to become entities too, add the type to _value_entities' type list,
  ENTITY_TYPES and TYPE_TITLES.
- New table or column: change SCHEMA, _save, and the readers (insights.py, find()).
"""

from __future__ import annotations

import csv
import hashlib
import heapq
import json
import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from email.utils import getaddresses
from pathlib import Path

from . import projectdb, signals
from .links import Linker
from .store import Store, now

log = logging.getLogger("analyzer")

# Text parts that are generated metadata, not the file's own words: document properties, image EXIF details,
# and archive member listings. They are not scanned (dates in properties are handled through files.doc_date instead,
# and archive listings would make every file name a "mention"). The GPS line of "Image details" is the one exception.
SKIP_SECTIONS = ("Document properties", "Image details", "Files inside", "Layers", "Drawing setup", "Civil 3D objects",
                 "Document format")
# File kinds whose text is only a listing of what's inside; their members are separate rows with their own text.
NOT_READ_DIRECTLY = ("archive", "mailbox")
# File kinds that can have versions (drafts, revisions, other formats of the same text). Emails and images are excluded.
VERSION_KINDS = ("word", "pdf", "sheet", "slides", "visio", "publisher", "text", "cad", "landxml")
# Most detector mentions stored per mention type per file. Keeps a huge spreadsheet full of dates or amounts from
# flooding intel_mentions (and the timeline) with thousands of rows for one file. Mentions beyond this are counted but
# not stored. Alias mentions from pass 2 are not capped.
MAX_MENTIONS_PER_TYPE = 300
# Number of hashes kept in a document's MinHash sketch (bottom-k). More hashes = more accurate similarity estimates but
# more memory and comparison time; 128 gives a typical error of a few percentage points.
SKETCH_SIZE = 128
# Normalized, lowercased email subjects too generic to group messages into one conversation by subject alone.
GENERIC_SUBJECTS = {"", "hi", "hello", "test", "question", "questions", "update", "fyi", "info", "no subject",
                    "(no subject)", "meeting", "call", "thanks", "thank you", "follow up", "documents", "attachment"}
# Entity types in the order the ENTITIES.md report lists them.
ENTITY_TYPES = ("person", "org", "place", "docref", "structure", "station", "sheet")
# Entity type -> section heading in ENTITIES.md.
TYPE_TITLES = {"person": "People", "org": "Organizations", "place": "Places", "docref": "Document numbers",
               "structure": "Structures", "station": "Stations", "sheet": "Sheets"}

# The phase 1 tables. Executed as one script at the start of every save: existing tables are dropped, so each build
# replaces the previous one completely. Column meanings:
#   intel_mentions: file_id, type ('date', 'money', 'docref', 'station', 'structure', 'sheet', 'place', 'person',
#       'org'), value (normalized; 'YYYY-MM-DD|day' or 'YYYY-MM|month' for dates; entity id for person/org), found
#       (text as written), location ('p.3' or the section title), context (the words around it).
#   intel_entities: id, type, name, aliases (JSON list), files (count), mentions (count), first_date / last_date
#       ('YYYY-MM-DD' of the earliest/latest file mentioning it), related (JSON list of up to 8 entity ids).
#   intel_entity_files: entity_id, file_id, count (mentions in that file; 0 = header/author link only).
#   intel_events: date ('YYYY-MM-DD' or 'YYYY-MM'), precision, kind ('email', 'photo', 'document', 'modified',
#       'mentioned'), confidence ('high', 'medium', 'low'), title, file_id, location.
#   intel_threads: id ('t-1' ...), title, first_date, last_date, messages (count), participants (JSON list of names).
#   intel_thread_messages: thread_id, position (1-based), file_id, date, sender, recipients, subject, snippet.
#   intel_versions: group_id ('v-1' ...), position (1-based, oldest/draft first), file_id, label, similarity (to the
#       previous member, 0-1, NULL for the first), added / removed (JSON lists of up to 5 sentences each).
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


# --- reading a file's text -----------------------------------------------------------------------------------------


@dataclass
class Section:
    """One stored part of a file's text.

    Attributes:
        title: the part's label (e.g. 'Text', 'Email', 'p.3', 'Sheet Budget', 'Layout C-104'; 'Text' when unlabelled).
        text: the part's text, unmodified, except for email parts, whose text parse_parts replaces with
            'Subject: <subject>\\n\\n<body>'.
    """
    title: str
    text: str


@dataclass
class Doc:
    """One read file, as loaded back for scanning: its `files` row plus its text parts.

    The first nine fields have exactly the names of the columns selected in Intel._docs, because _load builds a Doc
    with Doc(**row); changing that SELECT means changing these fields too.

    Attributes:
        id: the file id.
        path: path relative to the analysed folder; 'outer.zip::inner/file.pdf' for files inside other files.
        name: file name.
        kind: file kind from analyzer/kinds.py ('word', 'pdf', 'email', 'image', 'cad', 'text' ...).
        depth: 0 for files on the source, 1+ for files inside archives/emails.
        doc_date: date from inside the file (sent, taken, created), usually ISO text; may be None.
        author: author, sender or creator from inside the file; may be None.
        mtime: file modified time (ISO text), may be None.
        summary: one-line summary from extraction (pages, sheets ...), may be None.
        sections: its text parts, in order.
        headers: email headers with lowercased names ('from', 'to', 'subject', 'message-id' ...); empty for non-email.
        email_body: the email body without headers; '' for non-email.
    """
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
        """The file's best day, 'YYYY-MM-DD': the date inside the file if valid, else the modified date, else None."""
        return iso_day(self.doc_date) or iso_day(self.mtime)


def iso_day(value: str | None) -> str | None:
    """The 'YYYY-MM-DD' at the start of a value, if it is a real calendar date; otherwise None.

    Accepts any text that begins with an ISO date, so timestamps work: '2026-09-14T10:22:00+00:00' -> '2026-09-14'.
    None, '' and non-ISO text ('Sept 14') give None, as do impossible dates ('2026-02-30').
    Also used by insights.py.
    """
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(value or ""))
    if not m:
        return None
    try:
        date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    return m.group(0)


def parse_parts(parts: list[tuple[str | None, str]]) -> tuple[list[Section], dict[str, str], str]:
    """Turn a file's stored text parts into sections and, for emails, pull out the headers and body.

    Args:
        parts: [(label, text)] as Store.get_text returns them.

    Returns:
        (sections, headers, body):
          - sections: list of Section in file order (an unlabelled part is titled 'Text').
          - headers: for the first 'Email' (a .msg/.eml file) or 'Message' (one message from a mailbox) section, its
            leading 'Name: value' lines with lowercased names, e.g. {'from': 'Robin Lee <rl@acme.com>',
            'subject': 'RFI 12 - pipe class', 'message-id': '<abc@acme.com>', 'attachments': 'a.pdf'}; else {}.
          - body: that email's text after the header lines; '' if not an email.

    Side effect on the returned data: the email section's text is replaced by 'Subject: ...\\n\\n<body>', so the
    detectors see the subject and body but not the From/To/Cc lines (those are handled from `headers` instead, and
    scanning them as text would count every address twice). context() relies on this exact 'Subject: ' layout.
    """
    # A sheet stored before readers.py blanked its empty cells still has 'NaN' in them (signals.blank_cells).
    sections = [Section(label or "Text", signals.blank_cells(text) if (label or "").startswith("Sheet ") else text)
                for label, text in parts]
    headers: dict[str, str] = {}
    body = ""
    for s in sections:
        if s.title in ("Email", "Message"):
            lines = s.text.strip("\n").split("\n")
            i = 0
            # Header lines are 'Name: value' (mail.render writes them that way); the first line that doesn't look like
            # one (normally the blank line before the body) ends the headers.
            while i < len(lines) and (m := re.match(r"^([A-Za-z-]+): (.*)$", lines[i])):
                headers[m.group(1).lower()] = m.group(2).strip()
                i += 1
            body = "\n".join(lines[i:]).strip()
            # Scan the body and the subject ("RFI 12 - pipe class"); the other headers are used separately.
            s.text = f"Subject: {headers.get('subject', '')}\n\n{body}"
            break
    return sections, headers, body


def location(section: Section, offset: int) -> str:
    """Where in a file a match is, for reports: 'p.<n>' for paged text, else the section title.

    Args:
        section: the section the match was found in.
        offset: the match's character offset in section.text.

    Returns:
        The part's own label when it is a page ('p.3'); 'p.3' when a '--- Page 3 ---' marker (written by the
        ArtCraft PDF extractor) comes before the offset; otherwise the part's label ('Text', 'Email', 'Sheet Budget'...).
    """
    if re.fullmatch(r"p\.\d+", section.title):
        return section.title
    pages = [m for m in re.finditer(r"^--- Page (\d+) ---$", section.text, flags=re.M) if m.start() <= offset]
    if pages:
        return f"p.{pages[-1].group(1)}"
    return section.title


def context(text: str, start: int, end: int, width: int = 70) -> str:
    """The words around a match, cut at word boundaries ("…" where the passage continues).

    Args:
        text: the section text the match was found in.
        start, end: the match's span in text.
        width: characters to take on each side before trimming to whole words.

    Returns:
        One line (all whitespace runs collapsed to single spaces), with '…' at either end where text was cut.
        Example: context('abc def ghi jkl mno', 8, 11, 3) -> '…ghi…'.
    """
    lo, hi = max(0, start - width), min(len(text), end + width)
    if text.startswith("Subject: ") and (body := text.find("\n\n")) != -1 and start > body:
        lo = max(lo, body + 2)  # a match in an email's body: don't run back into its subject line
    head, tail = "", ""
    if lo > 0 and not text[lo - 1].isspace():
        # The window starts mid-word: move the start to just after the first whitespace before the match, so no
        # broken word is shown. If there is no whitespace between, keep the cut and just mark it.
        cut = re.search(r"\s", text[lo:start])
        lo, head = (lo + cut.end(), "…") if cut else (lo, "…")
    elif lo > 0:
        head = "…"
    if hi < len(text) and not text[hi].isspace():
        # The window ends mid-word: move the end back to the last whitespace after the match.
        cut = list(re.finditer(r"\s", text[end:hi]))
        hi, tail = (end + cut[-1].start(), "…") if cut else (hi, "…")
    elif hi < len(text):
        tail = "…"
    return head + re.sub(r"\s+", " ", text[lo:hi]).strip() + tail


class UnionFind:
    """Disjoint sets over string keys: union(a, b) puts a and b in the same group; find(x) names x's group.

    Used to merge records that refer to the same thing (people, organizations, email threads, document versions).
    Unknown keys are added on first use. The group's representative ("root") is always the smallest string in the group
    (union attaches the larger root under the smaller), which keeps results independent of the order of unions.
    Also imported by insights.py.
    """

    def __init__(self):
        # key -> parent key; a key that is its own parent is a root. Every key ever seen is in here, so
        # `x in uf.parent` tells whether x was added.
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        """The root of x's group (adds x as its own group if new). Uses path halving to keep chains short."""
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            # Point x at its grandparent, then move up: halves the path on every lookup.
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        """Merge the groups of a and b (adding either if new). The smaller root string becomes the root."""
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


# --- the build ------------------------------------------------------------------------------------------------------


class Intel:
    """Builds phase 1 (and then triggers phase 2) for one project database.

    Args:
        store: the open project database (analyzer/store.py).
    """

    def __init__(self, store: Store):
        self.store = store

    def _docs(self) -> list[dict]:
        """The `files` rows worth scanning, as dicts, ordered by path (so every run reads files in the same order).

        Selected: status 'done' or 'partial', at least one character of extracted text, not an archive or mailbox,
        and from the job folder (the user's own reference documents, user knowledge, aren't part of the job's people,
        timeline or checks). The dict keys match Doc's first nine fields.
        """
        placeholders = ",".join("?" for _ in NOT_READ_DIRECTLY)
        return [dict(r) for r in self.store.query(
            "SELECT id, path, name, kind, depth, doc_date, author, mtime, summary FROM files "
            f"WHERE status IN ('done', 'partial') AND COALESCE(chars, 0) > 0 AND kind NOT IN ({placeholders}) "
            f"AND {projectdb.job_files_only()} ORDER BY path",
            NOT_READ_DIRECTLY)]

    def _load(self, row: dict) -> Doc | None:
        """Load one file's text parts; None when no text is stored for it."""
        parts = self.store.get_text(row["id"])
        if not parts:
            return None
        sections, headers, body = parse_parts(parts)
        return Doc(**row, sections=sections, headers=headers, email_body=body)

    def build(self) -> dict:
        """Rebuild all phase 1 results, save them, then run phase 2 (insights.py). Writes no files. Meta
        'intel_started' is set first and 'intel_code' (code_fingerprint) last, so up_to_date can tell a complete build
        from one that was interrupted.

        Side effects: drops and recreates the intel_* tables of phase 1 (and phase 2's, via Insights), sets meta
        'intel_built'. Reads every scanned file's text two or three times.

        Returns:
            Counts for the log/console: {'files', 'mentions', 'entities', 'events', 'threads' (conversations with more
            than one message), 'version_groups'} plus whatever Insights.build() returns.
        """
        self.store.set_meta("intel_started", now())
        rows = self._docs()
        log.info("intel: scanning %d files", len(rows))
        # Detector and alias hits: (file_id, type, value, found, location, context), the intel_mentions row layout.
        mentions: list[tuple] = []
        person_records: list[tuple[str, str, str, bool]] = []  # (display name, email, file id, strong)
        org_records: list[tuple[str, str]] = []  # (name or @domain, file id)
        sketches: dict[str, set[int]] = {}  # file id -> MinHash sketch, for files of VERSION_KINDS with enough words
        emails: list[dict] = []  # one dict per email file: {'id', 'path', 'date', 'headers', 'body'}
        docs_meta: dict[str, dict] = {}  # file id -> its files row plus 'date' (Doc.date), for every file read

        # Pass 1: detectors, structured names, document fingerprints.
        for row in rows:
            doc = self._load(row)
            if doc is None:
                continue
            docs_meta[doc.id] = {**row, "date": doc.date}
            per_type: Counter = Counter()  # mentions seen in this file so far, per type (for the cap)

            def add(kind: str, value: str, found: str, where: str, ctx: str) -> None:
                """Store one detector mention for the current file, unless this type already hit the per-file cap."""
                if per_type[kind] < MAX_MENTIONS_PER_TYPE:
                    mentions.append((doc.id, kind, value, found, where, ctx))
                per_type[kind] += 1

            for section in doc.sections:
                if section.title in SKIP_SECTIONS:
                    # Metadata sections are not scanned, but a photo's GPS position is worth keeping as a place.
                    # extract.py writes it as 'gps: <lat>, <lon>' in decimal degrees.
                    if section.title == "Image details" and (m := re.search(r"^gps: (-?\d+\.\d+), (-?\d+\.\d+)",
                                                                            section.text, re.M)):
                        # Rounded to 3 decimals (about 100 m), so photos taken around the same spot share one place.
                        value = f"GPS {float(m.group(1)):.3f}, {float(m.group(2)):.3f}"
                        add("place", value, m.group(0), "Image details", value)
                    continue
                text = section.text
                # Dates are stored as 'ISO|precision' so the timeline knows whether it's a day or a month.
                for found, iso, precision, s, e in signals.find_dates(text):
                    add("date", f"{iso}|{precision}", found, location(section, s), context(text, s, e))
                for kind, finder in (("money", signals.find_money), ("docref", signals.find_docrefs),
                                     ("station", signals.find_stations), ("structure", signals.find_structures),
                                     ("sheet", signals.find_sheets), ("place", signals.find_places)):
                    for found, value, s, e in finder(text):
                        add(kind, value, found, location(section, s), context(text, s, e))
                        # An address ('123 Main Street') also counts as a mention of its street ('Main Street'), so the
                        # street links files that name it with or without a house number.
                        if kind == "place" and (m := re.match(r"\d+ (.+)$", value)):
                            add("place", m.group(1), found, location(section, s), context(text, s, e))
                for found, value, s, e in signals.find_emails(text):
                    # An address in running text is weak evidence: it may join a known person, never create one.
                    person_records.append(("", value, doc.id, False))
                    domain = value.split("@")[1]
                    # A company domain is evidence of an organization; webmail domains are not.
                    if domain not in signals.FREE_MAIL:
                        org_records.append(("@" + domain, doc.id))
                for found, name, s, e in signals.find_people(text):
                    # Credential, honorific, sign-off or title block: strong.
                    person_records.append((name, "", doc.id, True))
                for found, name, s, e in signals.find_initial_names(text):
                    # Bare 'J. Smith': weak, attaches only to a strong person with the same initial and surname.
                    if name:
                        person_records.append((name, "", doc.id, False))
                for found, name, s, e in signals.find_orgs(text):
                    org_records.append((name, doc.id))

            # Requirement changes: in an email only the sender's own words (not the quoted earlier messages), with
            # the 'please use' kind of wording; in a document, every section.
            if doc.kind == "email":
                own = signals.own_words(doc.email_body)
                for found, value, s, e in signals.find_changes(own, email=True):
                    add("change", value, found, "Message", found)
            else:
                for section in doc.sections:
                    if section.title not in SKIP_SECTIONS:
                        for found, value, s, e in signals.find_changes(section.text):
                            if doc.kind == "cad" and drawing_label(found):
                                continue
                            add("change", value, found, location(section, s), found)

            if doc.kind == "email":
                # Header addresses are strong evidence and pair a display name with an address
                # ('Robin Lee <rl@acme.com>'), which is what lets 'rl@acme.com' and 'Robin Lee' merge.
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
                # A document's author property counts as a person only when it looks like a full name (two or more
                # words); single words are too often login names ('jsmith', 'Owner').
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
        # entity id -> Counter(file id -> number of alias hits in that file).
        entity_files: dict[str, Counter] = defaultdict(Counter)
        # Alias text -> entity id, for every alias worth searching ("scan"). Organizations come second, so if a person
        # and an organization share an alias text, the organization wins.
        alias_index = {**{a: e["id"] for e in people for a in e["scan"]},
                       **{a: e["id"] for e in orgs for a in e["scan"]}}
        if alias_index:
            # One regex for all aliases: each alias is escaped and its words joined by \s+ (so a name broken across
            # lines or spaced twice still matches); longest aliases first so 'John Q Smith' wins over 'John Smith' at
            # the same position. The look-behind refuses a word character, '@' or '.' before (so 'acme.com' is not
            # found inside 'rl@acme.com' or 'www.acme.com'); the look-ahead refuses a word character or '@' after
            # (so 'Robin Lee' is not found in 'Robin Leeds'). Case-sensitive.
            pattern = re.compile(r"(?<![\w@.])(" + "|".join(
                r"\s+".join(re.escape(w) for w in a.split()) for a in sorted(alias_index, key=len, reverse=True))
                + r")(?![\w@])")
            # Lookup by the matched text, normalized to single spaces and lowercase.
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
                            kind = eid.split(":", 1)[0]  # 'person' or 'org'
                            # For person/org mentions the stored value is the entity id, not a normalized name.
                            mentions.append((doc.id, kind, eid, m.group(1), location(section, m.start()),
                                             context(section.text, m.start(), m.end())))
        for e in people + orgs:
            for file_id in e["files"]:
                entity_files[e["id"]][file_id] += 0  # header-only appearances still link the file

        entities = people + orgs + _value_entities(mentions, entity_files)
        _finish_entities(entities, entity_files, docs_meta)
        events = _events(mentions, docs_meta, emails)
        # Drawing versions that changed (drawing_history.py), from the drawings' stored setup.
        from .drawing_history import document_events
        from .drawing_history import events as drawing_events

        from .updates import events as file_change_events

        events = sorted(events + drawing_events(self.store) + document_events(self.store)
                        + file_change_events(self.store),
                        key=lambda e: (e[0], {"high": 0, "medium": 1, "low": 2}[e[3]]))
        threads = _threads(emails, people)
        rows_by_id = {r["id"]: r for r in rows}

        def body_sentences(file_id: str) -> list[str]:
            """The sentences of one file's text (metadata sections left out), for the versions' added/removed lists."""
            # Re-read only the files that turned out to be versions, instead of keeping every document in memory.
            doc = self._load(rows_by_id[file_id])
            return _sentences("\n".join(s.text for s in doc.sections if s.title not in SKIP_SECTIONS)) if doc else []

        versions = _versions(sketches, body_sentences, docs_meta)

        self._save(mentions, entities, entity_files, events, threads, versions)
        stats = {"files": len(docs_meta), "mentions": len(mentions), "entities": len(entities),
                 "events": len(events), "threads": len([t for t in threads if len(t["messages"]) > 1]),
                 "version_groups": len(versions)}
        # The latest version of every file series (series.py; imported here, it imports from this module).
        from .series import build as build_series

        stats["series"] = build_series(self.store)
        self.store.set_meta("intel_built", now())
        log.info("intel: %s", stats)
        # Phase 2: connections, story lines and checks, from the tables just written.
        # Imported here rather than at the top because insights.py imports from this module (circular import).
        from .insights import Insights

        stats.update(Insights(self.store).build())
        self.store.set_meta("intel_code", code_fingerprint())
        return stats

    def _save(self, mentions, entities, entity_files, events, threads, versions) -> None:
        """Replace the phase 1 tables with the given results under the store's lock, the big ones in batches.

        Args are the structures built in build(): mention tuples, finished entity dicts, entity id -> Counter of file
        ids, event tuples, thread dicts and version group dicts. Lists (aliases, related, participants, added, removed)
        are stored as JSON text. Thread and version positions are 1-based. The big tables are written in committed
        batches (Store.insert_many), so other programs can write meanwhile; readers see them fill up.
        """
        db = self.store.db
        with self.store.lock:
            db.executescript(SCHEMA)
            # The contract's indexes on these tables (the timeline by date and file, entities by name...).
            projectdb.ensure_indexes(db)
            self.store.insert_many("INSERT INTO intel_mentions VALUES (?, ?, ?, ?, ?, ?)", mentions)
            self.store.insert_many("INSERT INTO intel_entities VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                (e["id"], e["type"], e["name"], json.dumps(e["aliases"]), e["file_count"], e["mention_count"],
                 e["first_date"], e["last_date"], json.dumps(e["related"])) for e in entities))
            self.store.insert_many("INSERT INTO intel_entity_files VALUES (?, ?, ?)",
                                   ((eid, fid, n) for eid, files in entity_files.items() for fid, n in files.items()))
            self.store.insert_many("INSERT INTO intel_events VALUES (?, ?, ?, ?, ?, ?, ?)", events)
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


# The modules whose rules make the connections, story lines, checks and versions: a change to any of them (a newer
# analyzer) means the connections are rebuilt even when no file changed.
INTEL_MODULES = ("intel.py", "insights.py", "signals.py", "series.py", "references.py", "drawing_history.py",
                 "updates.py")


def code_fingerprint() -> str:
    """A short hash of INTEL_MODULES' source, stored as meta 'intel_code' after a complete build."""
    digest = hashlib.sha256()
    here = Path(__file__).parent
    for name in INTEL_MODULES:
        digest.update((here / name).read_bytes())
    return digest.hexdigest()[:16]


def up_to_date(store) -> bool:
    """True when the connections were built completely (not interrupted: 'insights_built' after 'intel_started') by
    this same code, and nothing about the job's files changed since: then a run that read nothing new needn't spend
    the time (about an hour on a big job) building them again."""
    started, built = store.get_meta("intel_started"), store.get_meta("insights_built")
    run_started = store.get_meta("last_run_started")
    if not (started and built and built >= started and store.get_meta("intel_code") == code_fingerprint()):
        return False
    # Emails read from Outlook (analyze.py outlook --no-intel), or signature pictures forgotten
    # (Store.drop_layout_pictures), since the last build.
    if max(store.get_meta("mail_added") or "", store.get_meta("files_forgotten") or "",
           store.get_meta("dates_changed") or "") > built:
        return False
    changed = store.query("SELECT count(*) AS n FROM file_changes WHERE seen >= ?", (run_started or "",))[0]["n"]
    return changed == 0


# --- people and organizations ---------------------------------------------------------------------------------------


def _resolve_people(records: list[tuple[str, str, str, bool]]) -> list[dict]:
    """Merge person records into people, with their aliases and files.

    Args:
        records: (display name or '', lowercased email address or '', file id, strong) from pass 1. Strong records
            (credentials, honorifics, sign-offs, title blocks, email headers, document authors) can create people;
            weak ones (bare 'J. Smith', addresses in body text) can only attach to existing ones.

    How (union-find over nodes 'n:<person_key>' for names and 'e:<address>' for addresses):
      1. Strong records add their name and address nodes; a record with both (an email header 'Robin Lee <rl@x.com>')
         joins them.
      2. 'j smith' joins the one strong full name with first initial j and surname smith (none or several: no merge).
      3. An address never seen with a name joins a full name when its local part fits exactly one person:
         john.smith@, johnsmith@, jsmith@, john.s@, johns@ (digits, '_' and '-' are ignored first).
      4. Weak names add their file to a matching strong name, or join through the initial rule; otherwise dropped.
         Weak addresses (body text) that never matched in step 3 are dropped.

    Returns:
        One dict per person: {'id': 'person:<slug>', 'type': 'person', 'name': best display name, 'aliases': sorted
        names and addresses, 'scan': aliases worth searching in pass 2 (multi-word names and addresses only, since a
        lone 'Smith' would match far too much), 'files': set of file ids from strong records and attached weak names}.
        Ids are unique (duplicates get '-2', '-3' ...).
    """
    uf = UnionFind()
    display: dict[str, Counter] = defaultdict(Counter)  # node -> display names seen
    files: dict[str, set[str]] = defaultdict(set)  # node -> files that gave strong evidence for it
    strong_names: set[str] = set()  # person keys of names from strong records
    weak: list[tuple[str, str]] = []  # (person key, file id) of weak name records
    emails_seen: set[str] = set()  # every address seen, strong or weak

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
            uf.find(node)  # registers the node
            files[node].add(file_id)
        if len(nodes) == 2:
            uf.union(*nodes)

    # "j smith" -> the one full name with that first initial and surname.
    # Full names: two or more words and a first word longer than one letter (so 'j smith' itself is not "full").
    full = [k for k in strong_names if len(k.split()) >= 2 and len(k.split()[0]) > 1]

    def match_initial(key: str) -> str | None:
        """For an initial+surname key ('j smith'), the root of the single full name that fits; None otherwise."""
        parts = key.split()
        if len(parts) < 2 or len(parts[0]) != 1:
            return None
        # Roots, not names: two full names already merged into one person count once ('john smith', 'john q smith').
        hits = {uf.find("n:" + k) for k in full if k.split()[-1] == parts[-1] and k[0] == parts[0]}
        return next(iter(hits)) if len(hits) == 1 else None

    for key in list(strong_names):
        target = match_initial(key)
        if target:
            uf.union("n:" + key, target)
    # Email addresses that never came with a name: john.smith@ / jsmith@ -> John Smith when there's exactly one.
    for addr in emails_seen:
        node = "e:" + addr
        # Skip addresses already in a group that has a name.
        if node in uf.parent and any(uf.find(n) == uf.find(node) for n in uf.parent if n.startswith("n:")):
            continue
        local = re.sub(r"[^a-z.]", "", addr.split("@")[0])
        hits = set()
        for k in full:
            first, last = k.split()[0], k.split()[-1]
            if local in (f"{first}.{last}", f"{first}{last}", f"{first[0]}{last}", f"{first}.{last[0]}", f"{first}{last[0]}"):
                hits.add(uf.find("n:" + k))
        if len(hits) == 1:
            # This may add a body-text-only address to the person (no files recorded for it here; pass 2 finds them).
            uf.union(node, hits.pop())
    # Weak mentions ("J. Smith" in running text) only attach to people found some other way.
    for key, file_id in weak:
        node = "n:" + key
        if key in strong_names:
            files[node].add(file_id)
        elif (target := match_initial(key)) is not None:
            uf.union(node, target)
            files[node].add(file_id)

    # Collect the groups: root -> all its nodes.
    groups: dict[str, list[str]] = defaultdict(list)
    for node in list(uf.parent):
        groups[uf.find(node)].append(node)
    people = []
    for nodes in groups.values():
        names = Counter()  # display name -> times seen, over the whole group
        for n in nodes:
            names.update(display.get(n, Counter()))
            if n.startswith("n:") and not display.get(n):
                # A name node with no display spelling (it came only from weak records): use its key, title-cased
                # ('j smith' -> 'J Smith'), with count 0 so any real spelling is preferred as the name.
                names[n[2:].title()] += 0
        addrs = sorted(n[2:] for n in nodes if n.startswith("e:"))
        aliases = sorted(set(names) | set(addrs), key=str.lower)
        if not aliases:
            continue
        if not names and all(_group_address(a) for a in addrs):
            continue  # an inbox of many people (everyone@, noreply@), not a person
        if addrs and all(_automated_address(a) for a in addrs):
            continue  # a service writing from noreply@ under a name of its own ("Survey Processing"), not a person
        from_address = "" if names else next(filter(None, (_name_from_address(a) for a in addrs)), "")
        if from_address:
            aliases = sorted(set(aliases) | {from_address}, key=str.lower)
        name = _best_name(names) or from_address or addrs[0]
        people.append({
            "id": "person:" + _slug(name), "type": "person", "name": name, "aliases": aliases,
            # Only names of two or more words and full addresses are searched for, to avoid false matches.
            "scan": [a for a in aliases if " " in a or "@" in a],
            "files": set().union(*(files.get(n, set()) for n in nodes)),
        })
    return _dedupe_ids(people)


def _name_from_address(address: str) -> str:
    """The name an address spells out when its part before "@" is first.last or first.m.last: 'jordan.reyes@x.mil'
    -> 'Jordan Reyes', 'lee.k.ortiz@x.mil' -> 'Lee K. Ortiz'; '' otherwise ('jsmith@', 'smith26pat@').

    >>> _name_from_address("jordan.reyes@example.mil"), _name_from_address("lee.k.ortiz@example.mil")
    ('Jordan Reyes', 'Lee K. Ortiz')
    >>> _name_from_address("dana.parker-hill@example.mil"), _name_from_address("jsmith@x.com")
    ('Dana Parker-Hill', '')
    """
    parts = address.split("@")[0].split(".")
    if len(parts) not in (2, 3) or not all(re.fullmatch(r"[a-z]+(?:-[a-z]+)?", p) for p in parts):
        return ""
    if len(parts[0]) < 2 or len(parts[-1]) < 2 or (len(parts) == 3 and len(parts[1]) != 1):
        return ""
    words = [p.title() if len(p) > 1 else p.upper() + "." for p in parts]
    return " ".join("-".join(w.title() for w in word.split("-")) if "-" in word else word for word in words)


def _group_address(address: str) -> bool:
    """True for an inbox of many people rather than a person: everyone@, all-staff@, noreply@, info@, team@."""
    return bool(re.search(r"everyone|all[-_.]?staff|^(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|info|admin|support|team|"
                          r"office|dispatch|accounting|billing)\b", address.split("@")[0]))


def _automated_address(address: str) -> bool:
    """True for an address no one person writes from, whatever name it gives: noreply@, do-not-reply@, everyone@.

    >>> _automated_address("no-reply.processing@example.com"), _automated_address("info@leesurvey.com")
    (True, False)
    """
    return bool(re.search(r"everyone|all[-_.]?staff|^(?:no[-_.]?reply|do[-_.]?not[-_.]?reply)\b",
                          address.split("@")[0]))


def _best_name(names: Counter) -> str:
    """Pick the display name for a person from {spelling: times seen}.

    Prefers full names (two or more words, not starting with an initial like 'J.'), then the most frequent, then the
    longest. Falls back to any spelling when there is no full name; '' when `names` is empty.
    Example: {'J. Smith': 5, 'John Smith': 2, 'Smith': 1} -> 'John Smith'.
    """
    full = [(n, c) for n, c in names.items() if len(n.split()) >= 2 and not re.match(r"^[A-Z]\.", n)]
    pool = full or list(names.items())
    if not pool:
        return ""
    return max(pool, key=lambda nc: (nc[1], len(nc[0])))[0]


def _resolve_orgs(records: list[tuple[str, str]]) -> list[dict]:
    """Merge organization records into organizations.

    Args:
        records: (name or '@domain', file id) from pass 1. Names come from signals.find_orgs; '@domain' entries from
            company email addresses (webmail domains already excluded).

    How: names with the same signals.org_key merge (node 'o:<key>'); each domain is a node of its own ('@acme.com').
    A domain then joins every name whose compact key (spaces removed) contains the domain's first label or is
    contained in it, when the contained part has at least 4 characters: '@acmepaving.com' + 'Acme Paving'
    ('acmepaving'), '@acme.com' + 'Acme Paving Group' ('acme' in 'acmepavinggroup').

    Returns:
        One dict per organization: {'id': 'org:<slug>', 'type': 'org', 'name': most frequent spelling (ties: longest;
        the domain without '@' if no name), 'aliases': names and '@domains', 'scan': names and bare domains to search
        for in pass 2, 'files': set of file ids}. Ids are unique.
    """
    uf = UnionFind()
    display: dict[str, Counter] = defaultdict(Counter)  # node -> spellings seen ('@acme.com' for domain nodes)
    files: dict[str, set[str]] = defaultdict(set)  # node -> files
    for name, file_id in records:
        node = name.lower() if name.startswith("@") else "o:" + signals.org_key(name)
        uf.find(node)
        display[node][name] += 1
        files[node].add(file_id)
    names = [n for n in uf.parent if n.startswith("o:")]
    for domain in [n for n in uf.parent if n.startswith("@")]:
        label = domain[1:].split(".")[0]  # '@acme-paving.com' -> 'acme-paving'
        for n in names:
            compact = n[2:].replace(" ", "")
            if len(compact) >= 4 and (compact in label or (len(label) >= 4 and label in compact)):
                uf.union(domain, n)
    groups: dict[str, list[str]] = defaultdict(list)
    for node in list(uf.parent):
        groups[uf.find(node)].append(node)
    orgs = []
    for nodes in groups.values():
        named = Counter()  # real name spellings in the group -> times seen
        domains = []  # '@domain' nodes in the group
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
    """Places, document numbers, structures, stations and sheets: one entity per normalized value.

    The entity id is '<type>:<slug of the normalized value>' ('docref:rfi-12', 'station:12-50'), so values that differ
    only in punctuation or case share an entity ('123 N. Main Street' and '123 N Main Street'); the first value seen
    becomes the name.

    Args:
        mentions: all mention tuples (person/org/date/money rows are ignored here).
        entity_files: updated in place: each mention adds 1 to entity_files[entity id][file id].

    Returns:
        Entity dicts {'id', 'type', 'name', 'aliases' (up to 30 distinct spellings as found, sorted), 'files' (empty
        set, removed later by _finish_entities)}.
    """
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
    """Add counts, date range and related entities to every entity, in place, and drop the build-only keys.

    Adds 'file_count' (files linked), 'mention_count' (sum of mention counts; header-only links count 0),
    'first_date' / 'last_date' (earliest/latest Doc.date of those files, 'YYYY-MM-DD' or None) and 'related' (up to 8
    entity ids that share the most files with it). Removes 'scan' and 'files'.

    Args:
        entities: entity dicts from _resolve_people, _resolve_orgs and _value_entities.
        entity_files: entity id -> Counter(file id -> mentions).
        docs: file id -> files row with 'date' (docs_meta from build()).
    """
    by_file: dict[str, list[str]] = defaultdict(list)  # file id -> entity ids linked to it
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
        together: Counter = Counter()  # other entity id -> number of files shared
        for fid in files:
            # Only the first 200 entities of each file are considered: a file naming thousands of things (a big
            # spreadsheet) would otherwise make this slow and make everything look related to everything.
            for other in by_file[fid][:200]:
                if other != e["id"]:
                    together[other] += 1
        e["related"] = [eid for eid, _ in together.most_common(8)]
        e.pop("scan", None)
        e.pop("files", None)


def _slug(value: str) -> str:
    """A lowercase, dash-separated id part: 'RFI 12' -> 'rfi-12', '12+50' -> '12-50'; at most 80 chars; 'x' if empty."""
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:80] or "x"


def _dedupe_ids(entities: list[dict]) -> list[dict]:
    """Make entity ids unique within the list, in place: the second 'person:john-smith' becomes 'person:john-smith-2'.

    Different groups can produce the same slug (e.g. 'Anne-Marie Lee' and 'Anne Marie Lee' have different person keys
    but both slug to 'anne-marie-lee'), hence the need. Returns the same list.
    """
    seen: Counter = Counter()
    for e in entities:
        seen[e["id"]] += 1
        if seen[e["id"]] > 1:
            e["id"] += f"-{seen[e['id']]}"
    return entities


# --- timeline ----------------------------------------------------------------------------------------------------------


def _events(mentions: list[tuple], docs: dict[str, dict], emails: list[dict]) -> list[tuple]:
    """Build the automatic timeline.

    Event sources and confidence:
      - email sent (its date header)                          kind 'email',     'high'
      - photo taken (EXIF date, stored as the file's doc_date)  kind 'photo',     'high'
      - document date from its properties (Office, PDF, CAD)   kind 'document',  'medium'
      - file modified date, only for files on the source (depth 0; dates of files inside archives/emails are less
        meaningful)                                            kind 'modified',  'low'
      - every date written in the text (from the mentions)     kind 'mentioned', 'low'; title = the words around it
      - a requirement change (signals.find_changes), dated by the email or document that says it
                                                               kind 'change',    'medium'; title = who: the sentence,
                                                               and what it's about (stations, structures, sheets...)

    Args:
        mentions: all mention tuples (only 'date' rows are used).
        docs: file id -> files row plus 'date' (docs_meta).
        emails: the email dicts from build(), for subjects and addresses.

    Returns:
        Tuples (date, precision, kind, confidence, title, file_id, location), the intel_events row layout, sorted by
        date then confidence (high first). Dates are 'YYYY-MM-DD', or 'YYYY-MM' for month-only mentions (which therefore
        sort before the days of that month). location is '' except for mentioned dates.
    """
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
    # Standard text: the same change sentence in STANDARD_TEXT_FILES or more files that aren't emails.
    spread: dict[str, set] = defaultdict(set)
    for fid, kind, value, found, where, ctx in mentions:
        if kind == "change" and fid in docs and docs[fid]["kind"] != "email":
            spread[found.lower()].add(fid)
    standard = {s for s, fids in spread.items() if len(fids) >= STANDARD_TEXT_FILES}
    for fid, kind, value, found, where, ctx in mentions:
        if kind == "change" and found.lower() in standard and docs.get(fid, {}).get("kind") != "email":
            continue
        if kind == "date":
            iso, precision = value.split("|")  # stored as 'YYYY-MM-DD|day' / 'YYYY-MM|month' in build()
            events.append((iso, precision, "mentioned", "low", ctx, fid, where))
        elif kind == "change" and fid in docs and docs[fid]["date"]:
            d = docs[fid]
            sender = email_by_id.get(fid, {}).get("headers", {}).get("from", "")
            who = (getaddresses([sender])[0][0] or getaddresses([sender])[0][1]) if sender else (d["author"] or d["name"])
            events.append((docs[fid]["date"], "day", "change", "medium", f"{who}: {found}{_about(found)}", fid, where))
    events.sort(key=lambda e: (e[0], {"high": 0, "medium": 1, "low": 2}[e[3]]))
    return events


# A text in a drawing that is a label, not a note: a point or station label with fields ("UPDATED ALIGNMENT | STA:
# 12+40.50 | OFF: 0.000 | N: ... | E: ..."), or fewer than DRAWING_NOTE_WORDS words (an alignment's name on its
# station labels: "Revised Ditch Alignment: 5+00").
_LABEL_FIELDS = re.compile(r"\|| \b(?:STA|OFF|OFFSET|N|E|EL|ELEV|NORTHING|EASTING)\s*[:=]", re.I)
DRAWING_NOTE_WORDS = 5
# The same "change" sentence in this many files (not emails) is standard text: a sheet's legend note, a spec
# clause, a layer name. It isn't on the timeline.
STANDARD_TEXT_FILES = 5


def drawing_label(sentence: str) -> bool:
    """True for a drawing text that is a label rather than a note (_LABEL_FIELDS, DRAWING_NOTE_WORDS).

    >>> drawing_label("UPDATED ALIGNMENT | STA: 12+40.50 | OFF: 0.000"), drawing_label("Revised Ditch Alignment: 5+00")
    (True, True)
    >>> drawing_label("Revised grades per RFI 12 at MH-3, see sheet C-104.")
    False
    """
    return bool(_LABEL_FIELDS.search(" " + sentence)) or len(re.findall(r"[A-Za-z]{2,}", sentence)) < DRAWING_NOTE_WORDS


def _about(sentence: str) -> str:
    """' (about 12+50, MH-3, Sheet C-104)': the stations, structures, sheets and document numbers a change names."""
    values = []
    for finder in (signals.find_stations, signals.find_structures, signals.find_sheets, signals.find_docrefs):
        values += [value for _found, value, _s, _e in finder(sentence) if value not in values]
    return f" (about {', '.join(values[:6])})" if values else ""


# --- email threads ------------------------------------------------------------------------------------------------------

# One reply/forward prefix or external-mail tag at the start of a subject, with surrounding spaces:
#   re, fw, fwd (English), aw (German "Antwort"), wg (German "Weitergeleitet"), sv (Scandinavian "Svar"),
#   tr (French "Transféré"), antw (Dutch "Antwoord"), each optionally with a counter like 'RE[2]', followed by ':';
#   or the '[EXTERNAL]' / '*EXTERNAL*' tags mail servers add. Case-insensitive.
# norm_subject applies it repeatedly, so 'RE: FW: [EXTERNAL] RFI 12' -> 'RFI 12'. Not removed: prefixes in the middle,
# or words like 'Reply' without a colon.
_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|wg|sv|tr|antw)\s*(?:\[\d+\])?\s*:\s*|\[external\]\s*|\*external\*\s*)", re.I)


def norm_subject(subject: str) -> str:
    """An email subject without reply/forward prefixes and with single spaces; case is kept.

    Example: 'RE: Fwd:  RFI 12 -  pipe class' -> 'RFI 12 - pipe class'. Callers lowercase it to compare subjects.
    """
    previous = None
    # Strip one prefix at a time until nothing changes (prefixes can be stacked in any order).
    while previous != subject:
        previous = subject
        subject = _PREFIX.sub("", subject)
    return re.sub(r"\s+", " ", subject).strip()


def _threads(emails: list[dict], people: list[dict]) -> list[dict]:
    """Group emails into conversations.

    Two emails are in the same thread when either:
      1. one names the other's Message-ID in its In-Reply-To or References header (exact, when the headers survived), or
      2. they have the same normalized subject (at least 4 characters, not in GENERIC_SUBJECTS) and, taken in date
         order, each message is chained to the previous one if it shares a participant with the run so far, or it is
         undated, or no earlier message of the group is dated, or it is at most 60 days from the latest dated one.
         A gap of more than 60 days with no shared participant starts a separate thread, so two unrelated 'Weekly report' series don't merge.

    Args:
        emails: the email dicts from build(): {'id', 'path', 'date' ('YYYY-MM-DD' or None), 'headers', 'body'}.
        people: resolved people, used to show senders/recipients by their canonical names.

    Returns:
        Thread dicts sorted by number of messages (largest first), then first date; ids 't-1', 't-2' ... in that order.
        Each: {'id', 'title' (normalized subject of the first message or '(no subject)'), 'first_date', 'last_date',
        'participants' (names in order of first appearance), 'messages': [{'id' (file id), 'date', 'sender',
        'recipients' (comma-separated names), 'subject', 'snippet' (first real line of the body, max 160 chars)}]}.
        Every email is in exactly one thread; a single email forms a thread of one.
    """
    uf = UnionFind()
    by_message_id: dict[str, str] = {}  # '<message-id>' -> file id
    for e in emails:
        uf.find(e["id"])
        mid = e["headers"].get("message-id", "").strip()
        if mid:
            by_message_id[mid] = e["id"]

    def participants(e: dict) -> set[str]:
        """Who is on an email (From/To/Cc): lowercase addresses, or name keys for entries without an address."""
        found = set()
        for key in ("from", "to", "cc"):
            for display, addr in getaddresses([e["headers"].get(key, "")]):
                found.add(addr.lower() if "@" in addr else signals.person_key(display))
        return {p for p in found if p}

    # Rule 1: header links. Message ids are written in angle brackets; References can hold several.
    for e in emails:
        refs = re.findall(r"<[^>]+>", e["headers"].get("in-reply-to", "") + " " + e["headers"].get("references", ""))
        for ref in refs:
            if ref in by_message_id:
                uf.union(e["id"], by_message_id[ref])
    # Rule 2: same subject, close in time or among the same people.
    by_subject: dict[str, list[dict]] = defaultdict(list)
    for e in emails:
        key = norm_subject(e["headers"].get("subject", "")).lower()
        if len(key) >= 4 and key not in GENERIC_SUBJECTS:
            by_subject[key].append(e)
    for group in by_subject.values():
        group.sort(key=lambda e: e["date"] or "9999")  # undated messages last
        people_so_far = set()  # participants of the current run of chained messages
        last_day = None  # date of the latest dated message seen in this subject group
        for i, e in enumerate(group):
            p = participants(e)
            day = e["date"]
            if i and (p & people_so_far or not day or not last_day or
                      abs((date.fromisoformat(day) - date.fromisoformat(last_day)).days) <= 60):
                uf.union(e["id"], group[i - 1]["id"])
            else:
                # First message, or a break: start a new run.
                people_so_far = set()
            people_so_far |= p
            last_day = day or last_day

    # Any alias (lowercased address or name, and its person key) -> the person's canonical name.
    name_of: dict[str, str] = {}
    for person in people:
        for alias in person["aliases"]:
            name_of[alias.lower()] = person["name"]
            name_of[signals.person_key(alias)] = person["name"]

    def who(display: str, addr: str) -> str:
        """Canonical name for a header entry: by address, then by display name, else the display name or address."""
        return name_of.get(addr.lower()) or name_of.get(signals.person_key(display)) or display or addr

    clusters: dict[str, list[dict]] = defaultdict(list)  # union-find root -> emails in that thread
    for e in emails:
        clusters[uf.find(e["id"])].append(e)
    threads = []
    for members in clusters.values():
        members.sort(key=lambda e: (e["date"] or "9999", e["path"]))
        names: list[str] = []  # participants in order of first appearance
        messages = []
        for e in members:
            h = e["headers"]
            sender = ", ".join(n for d, a in getaddresses([h.get("from", "")]) if (n := who(d, a)))
            recipients = ", ".join(n for d, a in getaddresses([h.get("to", ""), h.get("cc", "")]) if (n := who(d, a)))
            # Note: splitting on ', ' would split a name that itself contains ', ' (an unrecognised 'Smith, John').
            for n in [sender, *recipients.split(", ")]:
                if n and n not in names:
                    names.append(n)
            # The first real line, skipping greetings like "Robin," or "Hi all,".
            # A greeting here is a whole line of one to three words ending in ',', '!' or ':' ('Hi all,', 'Thanks!').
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
    """A bottom-k MinHash sketch of a text: the SKETCH_SIZE smallest hashes of its word shingles.

    The text is lowercased and split into words; every run of n consecutive words (a "shingle") is hashed; the 128
    smallest hashes are kept. Two texts that share many shingles share many of their smallest hashes, so comparing
    sketches (see _similarity) estimates how much text two documents share without keeping the texts.
    n is 5 for texts of 30+ words and 3 for shorter ones. Texts under 8 words give an empty set (too short to compare).

    The hash is a fixed one (BLAKE2b, 48 bits), not Python's hash(), which changes from one run to the next: with a
    fixed hash the same files always give the same sketches, so version groups are the same on every run.
    """
    words = re.findall(r"\w+", text.lower())
    if len(words) < 8:
        return set()
    n = 5 if len(words) >= 30 else 3  # short documents (a two-line memo) compare on three-word runs
    # 48 bits per shingle (6 bytes): compact, and collisions at this size are negligible.
    hashes = {int.from_bytes(hashlib.blake2b(" ".join(words[i:i + n]).encode("utf-8"), digest_size=6).digest(), "big")
              for i in range(len(words) - n + 1)}
    return set(heapq.nsmallest(SKETCH_SIZE, hashes))


def _similarity(a: set[int], b: set[int]) -> float:
    """Estimated share of text two sketches have in common (Jaccard similarity of their shingle sets), 0.0 to 1.0.

    Standard bottom-k estimate: take the SKETCH_SIZE smallest hashes of the union of both sketches and count the
    fraction that is in both. 1.0 = (almost certainly) the same text; 0.0 = nothing in common or an empty sketch.
    """
    union = heapq.nsmallest(SKETCH_SIZE, a | b)
    if not union:
        return 0.0
    return sum(1 for h in union if h in a and h in b) / len(union)


def _sentences(text: str) -> list[str]:
    """Split a document's text into sentences for the versions' "added" / "removed" lists.

    Page markers are removed, single line breaks joined (PDF line wrapping), and the text split at sentence ends
    ('.', '!' or '?' followed by whitespace, except after a single capital initial like 'J.') and at blank lines.
    Pieces shorter than 20 characters (headings, page numbers, table cells) are dropped. Whitespace is collapsed.
    """
    text = re.sub(r"^--- Page \d+ ---$", "\n", text, flags=re.M)
    # PDFs wrap lines mid-sentence: join single line breaks, keep blank lines as paragraph breaks.
    text = re.sub(r"(?<!\n)\n(?!\n)", " ", text)
    # Sentence ends, but not after initials or abbreviations like "J." or "P.E.".
    # (?<!\b[A-Z]\.) refuses a split right after a lone capital and a dot (which covers the final 'E.' of 'P.E.'); other
    # abbreviations ('Inc.', 'No.') still end a sentence.
    parts = re.split(r"(?<!\b[A-Z]\.)(?<=[.!?])\s+|\n{2,}", text)
    return [re.sub(r"\s+", " ", p).strip() for p in parts if len(p.strip()) >= 20]


# Parts of a file name that mark a version rather than the document itself; base_name removes them.
#   1. Revision markers: 'v2', 'ver 3', 'version-4', 'rev B', 'r1', preceded by the start or a separator (space, '_',
#      '.', '-') and followed by the end or a separator; the revision is digits or one letter.
#   2. Status words: draft, final, revised, updated, signed, executed, approved, copy, old, new, latest, current,
#      clean, redline.
#   3. Windows copy counters: '(1)', '(2)'.
#   4. Dates: '2026-01-05', '2026_01_05', '20260105' (any 8-digit number, so an 8-digit job number is removed too).
#   5. Dates: '1-5-26', '01.05.2026'.
# Case-insensitive. Words and dates are bounded by "not a letter or digit" (_NB / _NA) rather than \b, because \b
# treats '_' as part of a word: with \b, 'Report_final' would keep 'final' and 'Plan_2026-01-05' its date.
# Roman numerals can look like revision markers ('Phase VI' -> 'v' + 'i').
_NB = r"(?<![A-Za-z0-9])"  # not preceded by a letter or digit ('_', '-', ' ', '.' or the start are fine)
_NA = r"(?![A-Za-z0-9])"  # not followed by a letter or digit
_VERSION_TOKENS = re.compile(
    r"(?:^|[\s_.-])(?:v|ver|version|rev|r)[\s_.-]?(\d+|[a-z])(?=$|[\s_.-])|"
    + _NB + r"(draft|final|revised|updated|signed|executed|approved|copy|old|new|latest|current|clean|redline)" + _NA
    + r"|\(\d+\)|" + _NB + r"\d{4}[-_.]?\d{2}[-_.]?\d{2}" + _NA + r"|" + _NB + r"\d{1,2}[-_.]\d{1,2}[-_.]\d{2,4}" + _NA,
    re.I)


def base_name(name: str) -> str:
    """A file name reduced to what identifies the document, for grouping versions.

    Drops any folder part, the extension, and version markers (_VERSION_TOKENS), then lowercases and turns every run
    of other characters into one space. Examples: 'Drainage Report v2 (1).docx' -> 'drainage report';
    'Drainage Report FINAL 2026-01-05.pdf' -> 'drainage report'; 'Drainage_Report_final.pdf' -> 'drainage report'.
    """
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name.rsplit("/", 1)[-1])
    stem = _VERSION_TOKENS.sub(" ", stem)
    return re.sub(r"[^a-z0-9]+", " ", stem.lower()).strip()


# A date written in a file name, the same forms _VERSION_TOKENS drops ('2026-01-05', '20260105', '1-5-26').
_NAME_DATE = re.compile(_NB + r"(\d{4}[-_.]?\d{2}[-_.]?\d{2}|\d{1,2}[-_.]\d{1,2}[-_.]\d{2,4})" + _NA)
# A base name with this many different dates in its files' names is a recurring document (a daily report, weekly
# minutes), not one document in versions: its files with different dates are kept apart.
SERIES_DATES = 5


def name_numbers(name: str) -> frozenset[str]:
    """The words with a digit in a file's base_name: its document number, station range, sheet, area
    ('T-104 Signed form.pdf' -> {'104'}). Two files whose names both have such words,
    but not the same ones, are different documents (another transmittal, another station range) even when their
    text is alike (a filled-in form)."""
    return frozenset(t for t in base_name(name).split() if any(c.isdigit() for c in t))


# A month written in a file name, with the year after it if there is one: 'June', 'Mar 26', 'MAR26', 'Sept 2026'.
_NAME_MONTH = re.compile(_NB + r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*?\.?[\s_-]?(\d{2,4})?" + _NA, re.I)
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
           "december")


def name_date(name: str) -> str:
    """The first date written in a file's name, separators removed ('Report_07-03-25.pdf' -> '070325'), else its month
    and year ('Quantities June 2026.pdf' -> 'jun2026', 'Quant (MAR26).pdf' -> 'mar26'), or ''.

    >>> name_date("Report_07-03-25.pdf"), name_date("Elm-June-Quantities.docx"), name_date("Quant (MAR26).pdf")
    ('070325', 'jun', 'mar26')
    >>> name_date("Maybe later.pdf"), name_date("Marsh Road.dwg")
    ('', '')
    """
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name.rsplit("/", 1)[-1])
    if m := _NAME_DATE.search(stem):
        return re.sub(r"[-_.]", "", m.group(1))
    for m in _NAME_MONTH.finditer(stem):
        word = re.match(r"[a-z]+", m.group(0).lower()).group(0)
        # The whole word must be the month or its short form ('Marsh' isn't March, 'Maybe' isn't May).
        if any(full.startswith(word) for full in _MONTHS) and (len(word) == 3 or word in _MONTHS or word == "sept"):
            return m.group(1).lower() + (m.group(2) or "")
    return ""


# 'Final' followed by one of these names a kind of work, not the final version of a document: a final grade survey,
# a final inspection, a final payment. 'Elm Street Final Grade Survey Map.pdf' isn't the final of anything.
_FINAL_WORK = re.compile(_NB + r"final[\s_.-]+(?:grades?|grading|surveys?|inspections?|walk-?through|walk|"
                         r"stabili[sz]ation|lifts?|course|surface|elevations?|payment|pay|completion|acceptance)" + _NA)


def version_rank(name: str) -> tuple[int, int]:
    """Where a file name places it in a version sequence: a sort key, lower = earlier.

    Returns:
        (0, 0) a draft; (1, 0) no marker; (2, n) numbered revision n ('v3', 'rev 3' -> 3) or lettered revision
        ('rev B' -> 2, a=1); (3, 0) final, signed, executed, approved or issued. Checked in that priority: a name with
        both 'final' and 'v3' ranks as final.
    Words count when not joined to other letters or digits, so 'Report_final' and 'Report-FINAL' are final too; but
    'final' before a kind of work (_FINAL_WORK: 'Final Grade Survey', 'Final Inspection') doesn't count.
    Also used by insights.py.
    """
    lower = name.lower()
    if re.search(_NB + r"(signed|executed|approved|issued)" + _NA, lower) or (
            re.search(_NB + r"final" + _NA, _FINAL_WORK.sub(" ", lower))):
        return (3, 0)
    # Numbered revision, same marker rules as _VERSION_TOKENS part 1.
    if m := re.search(r"(?:^|[\s_.-])(?:v|ver|version|rev|r)[\s_.-]?(\d+)(?=$|[\s_.-])", lower):
        return (2, int(m.group(1)))
    # Lettered revision ('rev a', 'rev_c'): only after 'rev', to avoid reading 'v' or 'r' + a letter as a revision.
    if m := re.search(r"(?:^|[\s_.-])rev[\s_.-]?([a-z])(?=$|[\s_.-])", lower):
        return (2, ord(m.group(1)) - 96)  # 'a' -> 1, 'b' -> 2 ...
    if re.search(_NB + r"draft" + _NA, lower):
        return (0, 0)
    return (1, 0)


# Words of a base name that say nothing about which document it is.
_NAME_FILLER = {"the", "and", "for", "with", "from", "copy", "new", "old", "dwg", "pdf"}


def _name_words(base: str) -> set[str]:
    """The words of a base_name that name the document: 3+ letters, no digits, not filler ('border sheet' ->
    {'border', 'sheet'})."""
    return {w for w in base.split() if len(w) >= 3 and not any(c.isdigit() for c in w) and w not in _NAME_FILLER}


def _versions(sketches: dict[str, set[int]], load_sentences, docs: dict[str, dict]) -> list[dict]:
    """Find groups of files that are versions of the same document and describe what changed between them.

    Steps:
      1. Candidate pairs: files with the same base_name (at least 3 characters; only the first 60 files per name, to
         bound the pair count), plus files sharing at least 6 of their 128 sketch hashes (hashes shared by more than 50
         files are ignored as boilerplate, e.g. a standard disclaimer).
      2. A pair is confirmed when its estimated similarity is at least 0.5, or at least 0.15 with the same base name
         (a heavily edited draft keeps its name). Never paired: files whose names carry different numbers
         (name_numbers: another transmittal, station range or sheet of a filled-in form); files of a recurring
         document (SERIES_DATES dates under one base name: a daily report) whose names carry different dates, or two
         different names with different dates or months (name_date: 'June Quantities', 'July Quantities'); two
         different names with no word in common (_name_words: drawings share a title block, reports boilerplate).
         Logs (.log) take no part.
      2b. Confirmed pairs are merged with union-find, most alike first, and only while the merged group still has at
         most one set of name numbers and no two different issues: so a file without a number in its name can't
         join every numbered sheet it resembles into one group.
      3. Each group (2+ files) is ordered by version_rank, then date, then name. Each member is compared with the one
         before it: 95%+ similar is labelled 'same text as the previous one' (+ ' (other format)' when the extension
         differs, e.g. the .docx and its .pdf); otherwise up to 5 added and 5 removed sentences are listed.

    Args:
        sketches: file id -> sketch, for every fingerprinted file.
        load_sentences: callable(file id) -> list of sentences (build()'s body_sentences; reads the stored text again).
        docs: file id -> files row with 'date' and 'name'.

    Returns:
        Group dicts sorted by title, ids 'v-1', 'v-2' ...: {'id', 'title' (name of the last member, normally the final
        one), 'members': [{'id' (file id), 'label', 'similarity' (to the previous member, rounded to 2 decimals; None
        for the first), 'added', 'removed'}]}.
    """
    # A log (a plot log, an install log) is written again each time, not a document in versions.
    ids = [fid for fid in sketches if not docs[fid]["name"].lower().endswith(".log")]
    pairs: set[tuple[str, str]] = set()  # candidate (file id, file id) pairs to compare
    by_base: dict[str, list[str]] = defaultdict(list)  # base name -> file ids
    for fid in ids:
        key = base_name(docs[fid]["name"])
        if len(key) >= 3:
            by_base[key].append(fid)
    for group in by_base.values():
        for i, a in enumerate(group[:60]):
            for b in group[i + 1:60]:
                pairs.add((a, b))
    # Inverted index: hash -> files whose sketch contains it.
    postings: dict[int, list[str]] = defaultdict(list)
    for fid in ids:
        for h in sketches[fid]:
            postings[h].append(fid)
    shared: Counter = Counter()  # (smaller id, larger id) -> number of sketch hashes the two files share
    for fids in postings.values():
        if 1 < len(fids) <= 50:
            for i, a in enumerate(fids):
                for b in fids[i + 1:]:
                    shared[(min(a, b), max(a, b))] += 1
    pairs |= {p for p, n in shared.items() if n >= 6}

    # Base names of recurring documents: SERIES_DATES or more different dates in their files' names.
    series = {key for key, fids in by_base.items() if len({name_date(docs[f]["name"]) for f in fids} - {""}) >= SERIES_DATES}
    numbers = {fid: name_numbers(docs[fid]["name"]) for fid in ids}
    bases = {fid: base_name(docs[fid]["name"]) for fid in ids}
    dates = {fid: name_date(docs[fid]["name"]) for fid in ids}

    def apart(base_a: str, date_a: str, base_b: str, date_b: str) -> bool:
        """Two dated names that are different issues: a recurring document's other day, or another name's other date
        ('Elm June Quantities' and 'Elm July Quantities')."""
        return bool(date_a and date_b and date_a != date_b and (base_a != base_b or base_a in series))

    confirmed = []
    for a, b in pairs:
        if numbers[a] and numbers[b] and numbers[a] != numbers[b]:
            continue
        if apart(bases[a], dates[a], bases[b], dates[b]):
            continue
        same_base = bases[a] == bases[b]
        # Two names with no word in common ('Border Sheet' and 'Asbuilt 424-450') are different documents even when
        # their text is alike: drawings share their title block and notes, reports their boilerplate.
        if not same_base and not (_name_words(bases[a]) & _name_words(bases[b])):
            continue
        s = _similarity(sketches[a], sketches[b])
        if s >= 0.5 or (same_base and s >= 0.15):
            confirmed.append((s, a, b))
    # Most alike first, and a group never takes in two different numbers or two issues (see apart): otherwise one
    # file without a number in its name would join every numbered sheet it resembles into one "document".
    uf = UnionFind()
    held: dict[str, tuple[set, set]] = {}  # group root -> (its name numbers, its (base name, date) pairs)
    for s, a, b in sorted(confirmed, key=lambda c: (-c[0], c[1], c[2])):
        ra, rb = uf.find(a), uf.find(b)
        if ra == rb:
            continue
        nums_a, dated_a = held.get(ra, ({numbers[a]} - {frozenset()}, {(bases[a], dates[a])} if dates[a] else set()))
        nums_b, dated_b = held.get(rb, ({numbers[b]} - {frozenset()}, {(bases[b], dates[b])} if dates[b] else set()))
        if len(nums_a | nums_b) > 1 or any(apart(*x, *y) for x in dated_a for y in dated_b):
            continue
        uf.union(a, b)
        held.pop(ra, None)
        held.pop(rb, None)
        held[uf.find(a)] = (nums_a | nums_b, dated_a | dated_b)
    groups: dict[str, list[str]] = defaultdict(list)
    for fid in ids:
        if fid in uf.parent:  # only files that took part in at least one confirmed pair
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
                # Sentence-level difference: sentences in this version but not the previous (added), and vice versa.
                # Kept in document order; at most 5 of each for the report.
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


def render_reports(store: Store, to_dir: Path) -> list[Path]:
    """Write the phase 1 reports and CSV files into `to_dir` from the intel tables (no rebuild). Returns the files.

    Used by `kb.py report`. The structures build() makes are read back from the tables: entities, entity files,
    events, threads (with messages), version groups and mentions.
    """
    q = store.query
    docs = {}
    for r in q("SELECT id, path, name, kind, depth, doc_date, author, mtime, summary FROM files"):
        docs[r["id"]] = {**dict(r), "date": iso_day(r["doc_date"]) or iso_day(r["mtime"])}
    entities = [{"id": r["id"], "type": r["type"], "name": r["name"], "aliases": json.loads(r["aliases"] or "[]"),
                 "file_count": r["files"], "mention_count": r["mentions"], "first_date": r["first_date"],
                 "last_date": r["last_date"], "related": json.loads(r["related"] or "[]")}
                for r in q("SELECT * FROM intel_entities")]
    entity_files: dict[str, Counter] = defaultdict(Counter)
    for r in q("SELECT entity_id, file_id, count FROM intel_entity_files"):
        entity_files[r["entity_id"]][r["file_id"]] = r["count"]
    events = [tuple(r) for r in q("SELECT date, precision, kind, confidence, title, file_id, location FROM intel_events")]
    threads = {r["id"]: {"id": r["id"], "title": r["title"], "first_date": r["first_date"], "last_date": r["last_date"],
                         "participants": json.loads(r["participants"] or "[]"), "messages": []}
               for r in q("SELECT * FROM intel_threads")}
    for r in q("SELECT * FROM intel_thread_messages ORDER BY thread_id, position"):
        if r["thread_id"] in threads:
            threads[r["thread_id"]]["messages"].append(
                {"id": r["file_id"], "date": r["date"], "sender": r["sender"], "recipients": r["recipients"],
                 "subject": r["subject"], "snippet": r["snippet"]})
    groups: dict[str, list] = defaultdict(list)
    for r in q("SELECT * FROM intel_versions ORDER BY group_id, position"):
        groups[r["group_id"]].append({"id": r["file_id"], "label": r["label"], "similarity": r["similarity"],
                                      "added": json.loads(r["added"] or "[]"), "removed": json.loads(r["removed"] or "[]")})
    versions = sorted(({"id": gid, "members": members, "title": docs.get(members[-1]["id"], {}).get("name", gid)}
                       for gid, members in groups.items()), key=lambda g: g["title"].lower())
    mentions = [tuple(r) for r in q("SELECT file_id, type, value, found, location, context FROM intel_mentions")]
    to_dir.mkdir(parents=True, exist_ok=True)
    reports = Reports(to_dir, docs, Linker(store))
    reports.write_all(entities, entity_files, events, list(threads.values()), versions, mentions)
    from .drawing_history import render as render_drawings
    from .drawing_history import render_documents

    reports.written.append(render_drawings(store, to_dir, reports.linker))
    reports.written.append(render_documents(store, to_dir, reports.linker))
    return reports.written


class Reports:
    """Writes the phase 1 Markdown reports and CSV files into a folder.

    Args:
        dir: where to write them.
        docs: file id -> files row plus 'date', for paths and dates in the reports.
        linker: makes the links to the job's files (links.Linker).
    """

    def __init__(self, dir: Path, docs: dict[str, dict], linker: Linker):
        self.dir = dir
        self.docs = docs
        self.linker = linker
        self.written: list[Path] = []
        # Line put at the top of every report, so nobody mistakes it for checked facts.
        self.stamp = (f"*Found automatically on {now()} by `analyze.py intel`, from the extracted text; not checked by "
                      "a person. Rebuilt on every run.*")

    def link(self, file_id: str, where: str = "") -> str:
        """A Markdown link to the file in the job folder, labelled with its path (and location, e.g. 'p.3')."""
        return self.linker.md(file_id, where)

    def write(self, name: str, lines: list[str]) -> None:
        """Write lines as <dir>\\<name> (UTF-8, trailing blank lines trimmed, one final newline)."""
        (self.dir / name).write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        self.written.append(self.dir / name)

    def write_all(self, entities, entity_files, events, threads, versions, mentions) -> None:
        """Write every report and CSV (arguments are build()'s finished structures)."""
        names = {e["id"]: e["name"] for e in entities}
        self.entities(entities, entity_files, names)
        self.timeline(events)
        self.changes(events)
        self.threads(threads)
        self.versions(versions)
        self.amounts(mentions)
        self.csvs(entities, entity_files, events, threads, versions, mentions)

    def changes(self, events) -> None:
        """CHANGES.md: requirement changes (timeline kind 'change'), newest first, so the current way of doing each
        thing is on top; each with who said it, the sentence and a link to the email or document."""
        changes = sorted((e for e in events if e[2] == "change"), key=lambda e: e[0], reverse=True)
        lines = ["# Requirement changes, newest first", "", self.stamp, "",
                 "Sentences that change or set how the work must be done (\"going forward\", \"no longer\", \"revised "
                 "spec\", \"please use\"). Found by their wording, not understood: read each one, and record the current "
                 "standard as a fact (`kb.py add-fact ... --supersedes fact-N` when it replaces an earlier one).", ""]
        if not changes:
            lines.append("None found.")
        month = None
        for date, _precision, _kind, _confidence, title, file_id, where in changes:
            if date[:7] != month:
                month = date[:7]
                lines += ["", f"## {month}", ""]
            lines.append(f"- **{date}** {title} ({self.link(file_id, where)})")
        self.write("CHANGES.md", lines)

    def entities(self, entities, entity_files, names) -> None:
        """ENTITIES.md: per entity type, entities by number of files (max 500 per type), with spellings, date range,
        related entities and up to 12 file links (oldest first). `names` maps entity id -> name for the related list."""
        lines = ["# People, organizations, places and references", "", self.stamp, ""]
        lines.append("Each entry lists its other spellings, how many files mention it, the date range of those files, "
                     "and what it most often appears with. `analyze.py find --project NAME \"name\"` lists every file.")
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
        """TIMELINE.md: events grouped by month and day. Emails, photos and document dates are listed in full; dates
        mentioned in text are capped at 8 per day and modified files are summarised on one line (6 links max).
        Month-only dates get their own '### YYYY-MM (month only)' heading."""
        lines = ["# Timeline (automatic)", "", self.stamp, "",
                 "High: emails and photos (dated by the file itself). Medium: dates in document properties. "
                 "Low: dates written in the text, and file modified dates.", ""]
        by_day: dict[str, list[tuple]] = defaultdict(list)  # 'YYYY-MM-DD' or 'YYYY-MM' -> events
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
            # Event tuple: (date, precision, kind, confidence, title, file_id, location).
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
        """THREADS.md: every conversation with more than one message, with its messages in order (single emails are
        only counted)."""
        multi = [t for t in threads if len(t["messages"]) > 1]
        lines = ["# Email threads", "", self.stamp, "", f"{len(multi)} conversations with more than one message "
                 f"({sum(1 for t in threads if len(t['messages']) == 1)} single emails not listed).", ""]
        for t in multi:
            lines += [f"## {t['title']}", "",
                      f"{len(t['messages'])} messages, {t['first_date'] or '?'} to {t['last_date'] or '?'}; "
                      f"{', '.join(t['participants'][:12])}", ""]
            for m in t["messages"]:
                # '1.' on every line: Markdown numbers an ordered list itself.
                lines.append(f"1. {m['date'] or '(no date)'}: **{m['sender'] or '?'}** to {m['recipients'] or '?'}: "
                             f"\"{m['snippet']}\" — {self.link(m['id'])}")
            lines.append("")
        self.write("THREADS.md", lines)

    def versions(self, versions) -> None:
        """VERSIONS.md: each version group in order, with date, similarity to the previous member, label, and the
        added/removed sentences (each cut to 200 characters)."""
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
        """AMOUNTS.md: the 300 largest dollar amounts found, as a table with file link and context.

        Every mention is listed separately, so an amount repeated in several files (or several times) appears more
        than once. '|' in the context is replaced by '/' so it can't break the table.
        """
        money = sorted([m for m in mentions if m[1] == "money"], key=lambda m: -float(m[2]))
        lines = ["# Amounts", "", self.stamp, "", f"{len(money)} dollar amounts found; the largest 300:", "",
                 "| Amount | Where | Context |", "|---:|---|---|"]
        for fid, kind, value, found, where, ctx in money[:300]:
            lines.append(f"| ${float(value):,.2f} | {self.link(fid, where)} | {ctx.replace('|', '/')} |")
        self.write("AMOUNTS.md", lines)

    def csvs(self, entities, entity_files, events, threads, versions, mentions) -> None:
        """Write the full data as CSV files (no row limits), each with the file's path and its id.

        Encoding is UTF-8 with a byte-order mark ('utf-8-sig') so Excel opens accented characters correctly.
        Files: entities.csv, entity_files.csv, events.csv, threads.csv, versions.csv, mentions.csv.
        """
        def table(name, header, rows):
            """Write one CSV file into the reports folder."""
            with open(self.dir / name, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(header)
                w.writerows(rows)
            self.written.append(self.dir / name)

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
    """Entities whose name or any alias contains the query, with every file they appear in.

    Used by `analyze.py find` (and selftest). Reads the tables of the last intel build; it does not rebuild anything.

    Args:
        store: the open project database.
        query: text to look for, case-insensitive, as a substring of the name or of any alias ('smith' finds
            'John Smith' and 'jsmith@acme.com'), or an exact entity id ('person:john-smith'). An empty query matches
            every entity.

    Returns:
        One dict per matching entity, most files first: the intel_entities columns ('id', 'type', 'name', 'files',
        'mentions', 'first_date', 'last_date') with 'aliases' and 'related' decoded from JSON, plus
        'file_list': [{'id', 'path', 'kind', 'doc_date', 'mtime', 'count'}] ordered by date, and
        'threads': [{'id', 'title', 'messages', 'first_date', 'last_date'}] whose participants contain the entity's
        name (a plain substring test on the JSON text, so 'John Smith' would also match 'John Smithson').
    """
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
