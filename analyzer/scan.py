"""Scanning one file for the connections, and remembering what was found so an update re-reads only what changed.

Two scans run over a file's stored text. Both give the same answer for the same text, whatever the rest of the job
holds, or nearly so, and that is what makes them worth keeping:

    pass 1  scan_file     the detectors of signals.py: dates, amounts, document numbers, stations, structures, sheets,
                          places, requirement changes; evidence about people and organizations; a fingerprint of the
                          text for finding versions. Depends only on the file.
    pass 2  scan_aliases  every name of every known person and organization. Depends on the file and on the list of
                          names, which changes when a new person turns up.

A full build reads every file twice, which is nearly all of its time (46 of 47 minutes on a 31,000-file job). What
comes after (merging people, the timeline, threads, story lines, checks) works from the results and takes minutes. So
the results are kept per file in the table intel_scan, and a build reads a file again only when:

  - the file is new or was read again (its stamp changed: fingerprint, finished time, kind, author, characters);
  - the code that scans changed (scan_code: comments and docstrings don't count, so editing one costs nothing);
  - for pass 2 only, a new name appears in it (the full-text index text_search finds those files without reading
    any), or a name it held is gone, since a shorter name may then match in the same place.

The result is the same as a full build's; selftest.py compares the two.

intel_scan is a cache and belongs to the analyzer alone. It holds the words around each mention, like intel_mentions,
and the emails' bodies, so an export without text leaves it out (transfer.py). It isn't part of the suite's schema:
no other program reads it, and deleting it only makes the next build a full one. ScanCache creates it.
"""

from __future__ import annotations

import ast
import hashlib
import heapq
import json
import logging
import re
import sqlite3
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from email.utils import getaddresses
from pathlib import Path

from . import projectdb, signals

log = logging.getLogger("analyzer")

# Text parts that are generated metadata, not the file's own words: document properties, image EXIF details,
# and archive member listings. They are not scanned (dates in properties are handled through files.doc_date instead,
# and archive listings would make every file name a "mention"). The GPS line of "Image details" is the one exception.
SKIP_SECTIONS = ("Document properties", "Image details", "Files inside", "Layers", "Drawing setup", "Civil 3D objects",
                 "Document format")
# File kinds that can have versions (drafts, revisions, other formats of the same text). Emails and images are excluded.
VERSION_KINDS = ("word", "pdf", "sheet", "slides", "visio", "publisher", "text", "cad", "landxml")
# Most detector mentions stored per mention type per file. Keeps a huge spreadsheet full of dates or amounts from
# flooding intel_mentions (and the timeline) with thousands of rows for one file. Mentions beyond this are counted but
# not stored. Alias mentions from pass 2 are not capped.
MAX_MENTIONS_PER_TYPE = 300
# Number of hashes kept in a document's MinHash sketch (bottom-k). More hashes = more accurate similarity estimates but
# more memory and comparison time; 128 gives a typical error of a few percentage points.
SKETCH_SIZE = 128
# A text in a drawing that is a label, not a note: a point or station label with fields ("UPDATED ALIGNMENT | STA:
# 12+40.50 | OFF: 0.000 | N: ... | E: ..."), or fewer than DRAWING_NOTE_WORDS words (an alignment's name on its
# station labels: "Revised Ditch Alignment: 5+00").
_LABEL_FIELDS = re.compile(r"\|| \b(?:STA|OFF|OFFSET|N|E|EL|ELEV|NORTHING|EASTING)\s*[:=]", re.I)
DRAWING_NOTE_WORDS = 5
# The dashes people and word processors type for a hyphen.
_DASHES = str.maketrans("‐‑‒–—−", "------")
# A private-use character (a PDF's Symbol bullet) touching a word.
_GLUED = re.compile(r"[\ue000-\uf8ff][^\W_]|[^\W_][\ue000-\uf8ff]")
# Files of new or changed scans written to intel_scan at a time. A build interrupted after a batch keeps those files'
# pass 1 results; another program's write waits for one batch at most.
SAVE_BATCH = 500
# Names looked up in the full-text index at a time (one query of that many ORs).
NAMES_PER_QUERY = 200
# Words kept from each side of where an email's subject meets its body (seam): more than any name has.
SEAM_WORDS = 8


# --- a file's text --------------------------------------------------------------------------------------------------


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
    pages: list[tuple[int, str]] | None = field(default=None, repr=False, compare=False)  # see page_marks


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
        return best_day(self.doc_date, self.mtime)

def best_day(doc_date: str | None, mtime: str | None) -> str | None:
    """A file's best day, 'YYYY-MM-DD': the date inside the file if valid, else the modified date, else None."""
    return iso_day(doc_date) or iso_day(mtime)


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
    marks = page_marks(section)
    before = bisect_right(marks, (offset, "\uffff"))
    return f"p.{marks[before - 1][1]}" if before else section.title


def page_marks(section: Section) -> list[tuple[int, str]]:
    """Where each '--- Page N ---' line of a section is, as (offset, N) in order. Worked out once per section: searching
    the text again for every match took more time than all the detectors together on a big spreadsheet or drawing."""
    if section.pages is None:
        section.pages = [(m.start(), m.group(1)) for m in re.finditer(r"^--- Page (\d+) ---$", section.text, flags=re.M)]
    return section.pages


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


def drawing_label(sentence: str) -> bool:
    """True for a drawing text that is a label rather than a note (_LABEL_FIELDS, DRAWING_NOTE_WORDS).

    >>> drawing_label("UPDATED ALIGNMENT | STA: 12+40.50 | OFF: 0.000"), drawing_label("Revised Ditch Alignment: 5+00")
    (True, True)
    >>> drawing_label("Revised grades per RFI 12 at MH-3, see sheet C-104.")
    False
    """
    return bool(_LABEL_FIELDS.search(" " + sentence)) or len(re.findall(r"[A-Za-z]{2,}", sentence)) < DRAWING_NOTE_WORDS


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
    return set(heapq.nsmallest(SKETCH_SIZE, _run_hashes(words, n)))


def _run_hashes(words: list[str], n: int) -> set[int]:
    """The hash of every run of n words. 48 bits each (6 bytes): compact, and collisions at this size are negligible."""
    return {int.from_bytes(hashlib.blake2b(" ".join(words[i:i + n]).encode("utf-8"), digest_size=6).digest(), "big")
            for i in range(len(words) - n + 1)}


# Up to this many words a text's three-word runs are kept beside its sketch (_threes).
THREES_WORDS = 200


def _threes(text: str) -> set[int]:
    """Every three-word run of a short text, to compare one under 30 words with one over it: their sketches hold runs of
    different lengths, so a memo of 26 words and the same memo with a line more had nothing in common. Empty when the
    text is too long to be the next version of so short a one.

    >>> memo = "Use class III pipe at the crossing of Elm Street from now on, and call before the first load"
    >>> _threes(memo) == _sketch(memo), len(_threes("word " * 500))
    (True, 0)
    """
    words = re.findall(r"\w+", text.lower())
    return _run_hashes(words, 3) if 8 <= len(words) < THREES_WORDS else set()


# --- the two scans ---------------------------------------------------------------------------------------------------


def scan_file(doc: Doc) -> dict:
    """Pass 1 on one file: everything found in its own text, in a form that can be stored as JSON.

    Returns:
        {'mentions': [[type, value, found, location, context]...] (an intel_mentions row without the file id),
         'people': [[display name, email, strong]...], 'orgs': [name or '@domain'...], and when they apply
         'sketch': [hashes...] (files of VERSION_KINDS with enough words), 'threes': [hashes...] (the short ones) and
         'email': {'headers', 'body'} (emails)}.
    """
    mentions: list[list] = []
    people: list[list] = []
    orgs: list[str] = []
    per_type: Counter = Counter()  # mentions seen in this file so far, per type (for the cap)

    def add(kind: str, value: str, found: str, where: str, ctx: str) -> None:
        """Store one detector mention for this file, unless this type already hit the per-file cap."""
        if per_type[kind] < MAX_MENTIONS_PER_TYPE:
            mentions.append([kind, value, found, where, ctx])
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
        # Typed dashes are hyphens to the detectors ('MH–3', 'Sheet C–104', 'RFI – 12'); same length, so offsets hold.
        text = section.text.translate(_DASHES)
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
            people.append(["", value, False])
            domain = value.split("@")[1]
            # A company domain is evidence of an organization; webmail domains are not.
            if domain not in signals.FREE_MAIL:
                orgs.append("@" + domain)
        for found, name, s, e in signals.find_people(text):
            # Credential, honorific, sign-off or title block: strong.
            people.append([name, "", True])
        for found, name, s, e in signals.find_initial_names(text):
            # Bare 'J. Smith': weak, attaches only to a strong person with the same initial and surname.
            if name:
                people.append([name, "", False])
        for found, name, s, e in signals.find_orgs(text):
            orgs.append(name)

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

    record: dict = {"mentions": mentions, "people": people, "orgs": orgs}
    # Where the search index can't vouch for a name: it joins a PDF's private-use bullet to the word after it. These
    # always get a name search.
    if any(_GLUED.search(s.text) for s in doc.sections):
        record["unindexed"] = True
    if doc.kind == "email":
        # An email's stored text has its header lines between the subject and the body, so the index never sees a
        # name that runs from one into the other ('for Dana' / 'Reyes, see RFI 12'). Only there can it miss one: the
        # words either side are kept (seam_naming), so a new name searches the emails it may join, not every email.
        record["seam"] = seam(doc.headers.get("subject", ""), doc.email_body)
        # Header addresses are strong evidence and pair a display name with an address
        # ('Robin Lee <rl@acme.com>'), which is what lets 'rl@acme.com' and 'Robin Lee' merge.
        for key in ("from", "to", "cc", "bcc"):
            for display, addr in getaddresses([doc.headers.get(key, "")]):
                name = signals.clean_person(display)
                addr = addr.lower() if "@" in addr else ""
                if name or addr:
                    people.append([name, addr, True])
                if addr and addr.split("@")[1] not in signals.FREE_MAIL:
                    orgs.append("@" + addr.split("@")[1])
        record["email"] = {"headers": doc.headers, "body": doc.email_body}
    elif doc.author:
        # A document's author property counts as a person only when it looks like a full name (two or more
        # words); single words are too often login names ('jsmith', 'Owner').
        name = signals.clean_person(doc.author)
        if name and " " in name:
            people.append([name, "", True])

    if doc.kind in VERSION_KINDS:
        text = "\n".join(s.text for s in doc.sections if s.title not in SKIP_SECTIONS)
        sketch = _sketch(text)
        if sketch:
            record["sketch"] = sorted(sketch)
            threes = _threes(text)
            if threes:
                record["threes"] = sorted(threes)
    return record


def alias_pattern(aliases) -> re.Pattern:
    """One regex for all names: each is escaped and its words joined by \\s+ (so a name broken across lines or spaced
    twice still matches); longest first so 'John Q Smith' wins over 'John Smith' at the same position. The look-behind
    refuses a word character, '@' or '.' before (so 'acme.com' is not found inside 'rl@acme.com' or 'www.acme.com');
    the look-ahead refuses a word character or '@' after (so 'Robin Lee' is not found in 'Robin Leeds'). Case-sensitive.
    """
    return re.compile(r"(?<![\w@.])(" + "|".join(
        r"\s+".join(re.escape(w) for w in a.split()) for a in sorted(aliases, key=len, reverse=True))
        + r")(?![\w@])")


def scan_aliases(doc: Doc, pattern: re.Pattern) -> list[list[str]]:
    """Pass 2 on one file: every name found, as [[text as written, location, context]...] in reading order."""
    hits = []
    for section in doc.sections:
        if section.title in SKIP_SECTIONS:
            continue
        for m in pattern.finditer(section.text):
            hits.append([m.group(1), location(section, m.start()), context(section.text, m.start(), m.end())])
    return hits


def seam(subject: str, body: str) -> str:
    """Where an email's subject meets its body, as pass 2 sees it (parse_parts): the last SEAM_WORDS words of the
    subject, the blank line, the first SEAM_WORDS words of the body.

    >>> seam("RFI 12 - for Dana", "Reyes, see below.")
    'RFI 12 - for Dana\\n\\nReyes, see below.'
    """
    return " ".join(subject.split()[-SEAM_WORDS:]) + "\n\n" + " ".join(body.split()[:SEAM_WORDS])


def seam_naming(seams: dict[str, str], names) -> set[str]:
    """The emails (of `seams`: {file id: seam}) where one of these names may run from the subject into the body,
    which the full-text index can't tell (scan_file). A name longer than SEAM_WORDS words could reach past what was
    kept: then every email is taken."""
    names = list(names)
    if not names or not seams:
        return set()
    if any(len(n.split()) > SEAM_WORDS for n in names):
        return set(seams)
    pattern = alias_pattern(names)
    return {file_id for file_id, text in seams.items() if pattern.search(text)}


def spoken(found: str) -> str:
    """A name as written, its spaces normalized: 'John   Smith' -> 'John Smith', the alias the regex matched."""
    return re.sub(r"\s+", " ", found)


# --- which code the results depend on --------------------------------------------------------------------------------


def code_shape(source: str) -> str:
    """Python source without what can't change a result: comments, docstrings, spacing, line endings.

    >>> code_shape('x = 1  # a note') == code_shape('x = 1\\n\\n')
    True
    >>> code_shape('def f():\\n    "Says hello."\\n    return 1') == code_shape('def f():\\n    return 1')
    True
    >>> code_shape('x = 1') == code_shape('x = 2')
    False
    """
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                node.body = node.body[1:] or [ast.Pass()]
    return ast.dump(tree)


def fingerprint(names) -> str:
    """A short hash of the working code of these modules of this package (code_shape), for telling whether results
    made by an earlier version still stand."""
    digest = hashlib.sha256()
    here = Path(__file__).parent
    for name in names:
        digest.update(code_shape((here / name).read_text(encoding="utf-8")).encode("utf-8"))
    return digest.hexdigest()[:16]


def scan_code() -> str:
    """The fingerprint of the code a file's scan depends on: when it differs, every kept scan is dropped."""
    return fingerprint(("scan.py", "signals.py"))


# --- remembering the scans -------------------------------------------------------------------------------------------


def _pack(value) -> bytes:
    """A value as compressed JSON: one byte for the codec, then the data."""
    codec, blob = projectdb.compress(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return codec[0].encode("ascii") + blob


def _unpack(data: bytes):
    """The value _pack stored."""
    return json.loads(projectdb.decompress({"z": "zstd", "n": "none"}[chr(data[0])], data[1:]))


class ScanCache:
    """The kept scans of one job's files (table intel_scan): see the module docstring.

    The columns are file_id, stamp (what the file was when scanned), data (pass 1, scan_file's record) and hits (pass
    2, scan_aliases' list). hits is NULL until the end of a build's pass 2, when all of them are written in one
    transaction with the names they were made with (meta 'intel_scan_names'): every non-NULL hits belongs to that list.
    """

    def __init__(self, store):
        """Make the table if it isn't there, and empty it (and meta intel_scan_names) when the scanning code has
        changed since the kept scans were made (meta intel_scan_code = scan_code()): every file is then scanned again.
        Then read each file's current stamp and each kept scan's stamp."""
        self.store = store
        self.pending: list[tuple] = []
        self.read_pass1 = 0
        self.read_pass2 = 0
        code = scan_code()
        with store.lock:
            store.db.execute("CREATE TABLE IF NOT EXISTS intel_scan (file_id TEXT PRIMARY KEY, stamp TEXT NOT NULL, "
                             "data BLOB NOT NULL, hits BLOB)")
            store.db.commit()
        if store.get_meta("intel_scan_code") != code:
            with store.lock:
                store.db.execute("DELETE FROM intel_scan")
                store.db.commit()
            store.set_meta("intel_scan_names", "")
            store.set_meta("intel_scan_code", code)
        self.stamps = {r["id"]: "|".join(str(r[k]) for k in ("sha256", "finished", "kind", "author", "chars"))
                       for r in store.query("SELECT id, sha256, finished, kind, author, chars FROM files")}
        self.kept = {r["file_id"]: r["stamp"] for r in store.query("SELECT file_id, stamp FROM intel_scan")}

    def record(self, row: dict, load) -> dict | None:
        """A file's pass 1 record: the kept one when the file is unchanged, else scanned now. None when it has no text.

        Args:
            row: the file's row from Intel._docs.
            load: callable(row) -> Doc or None.
        """
        file_id = row["id"]
        if self.kept.get(file_id) == self.stamps.get(file_id):
            found = self.store.query("SELECT data FROM intel_scan WHERE file_id = ?", (file_id,))
            return _unpack(found[0]["data"])
        doc = load(row)
        if doc is None:
            return None
        self.read_pass1 += 1
        record = scan_file(doc)
        self.pending.append((file_id, self.stamps.get(file_id, ""), _pack(record)))
        self.kept.pop(file_id, None)  # its hits are out of date with its text
        if len(self.pending) >= SAVE_BATCH:
            self._save_pending()
        return record

    def _save_pending(self) -> None:
        """Write the batch of new pass 1 records. Their hits go back to NULL: pass 2 hasn't seen the new text."""
        with self.store.lock:
            self.store.db.executemany("INSERT OR REPLACE INTO intel_scan (file_id, stamp, data, hits) "
                                      "VALUES (?, ?, ?, NULL)", self.pending)
            self.store.db.commit()
        self.pending = []

    def finish_pass1(self, rows: list[dict]) -> None:
        """Save what's left of pass 1, and forget the files that are no longer scanned (removed, or without text)."""
        if self.pending:
            self._save_pending()
        wanted = {r["id"] for r in rows}
        gone = [(i,) for i in (r["file_id"] for r in self.store.query("SELECT file_id FROM intel_scan"))
                if i not in wanted]
        if gone:
            with self.store.lock:
                self.store.db.executemany("DELETE FROM intel_scan WHERE file_id = ?", gone)
                self.store.db.commit()

    def names(self) -> set[str]:
        """The names the kept hits were made with."""
        raw = self.store.get_meta("intel_scan_names")
        return set(json.loads(raw)) if raw else set()

    def files_naming(self, names) -> set[str] | None:
        """The files whose text may hold one of these names, from the full-text index, without reading any of them.

        The index folds case and punctuation, so this finds at least every file the case-sensitive regex would. None
        when it can't tell (a name with no letters or digits, no index): every file then has to be read.
        """
        names = sorted(names)
        if any(not re.search(r"[^\W_]", n) for n in names):
            return None
        files: set[str] = set()
        try:
            for i in range(0, len(names), NAMES_PER_QUERY):
                query = " OR ".join('"' + n.replace('"', '""') + '"' for n in names[i:i + NAMES_PER_QUERY])
                files.update(r["file_id"] for r in self.store.query(
                    "SELECT DISTINCT p.file_id AS file_id FROM text_parts p WHERE p.id IN "
                    "(SELECT rowid FROM text_search WHERE text_search MATCH ?)", (query,)))
        except sqlite3.Error as error:
            log.info("intel: the text index can't say which files hold new names (%s); reading them all", error)
            return None
        return files

    def hits(self, file_id: str) -> list | None:
        """A file's kept pass 2 hits; None when it needs scanning (new text, or never scanned)."""
        if file_id not in self.kept:
            return None
        found = self.store.query("SELECT hits FROM intel_scan WHERE file_id = ?", (file_id,))
        return _unpack(found[0]["hits"]) if found and found[0]["hits"] is not None else None

    def save_hits(self, fresh: dict[str, list], names) -> None:
        """Pass 2 is done: write the files scanned in it and the names they were made with, all or nothing, so a build
        stopped halfway leaves kept hits and names that belong together."""
        with self.store.lock:
            self.store.db.executemany("UPDATE intel_scan SET hits = ? WHERE file_id = ?",
                                      ((_pack(h), f) for f, h in fresh.items()))
            self.store.db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('intel_scan_names', ?)",
                                  (json.dumps(sorted(names), ensure_ascii=False),))
            self.store.db.commit()
