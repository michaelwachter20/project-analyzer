"""Phase 2 of the project intelligence, built on phase 1's tables (intel.py): how things connect, the story of each
issue, and things that look wrong.

    edges    who emails whom; which people, organizations, places and references keep appearing together; which
             documents are attachments, replies or versions of others
    stories  each RFI, change order, submittal... followed from first mention to last, with the references that travel
             with it merged into one story (RFI 12 -> CO 4), the people involved and the amounts mentioned
    checks   an RFI with no reply, a reference mentioned everywhere but with no document of its own, two different
             amounts for the same reference, a photo showing a date after it was taken, a version saved after the
             "final", long silences in the timeline

Stored in the project database (intel_edges, intel_stories, intel_story_steps, intel_checks). On request
(Insights.render, used by `kb.py report`) also written as STORIES.md, CHECKS.md, graph.html and timeline.html
(interactive, self-contained, work offline) and CSV files, into a folder of the user's choosing.

Where this sits in the pipeline
-------------------------------
Step 3, second half. `Intel.build()` (intel.py, phase 1) scans every extracted text with the regex detectors in
signals.py, writes its intel_* tables, and as its very last step runs `Insights(store).build()` (this module,
phase 2). So this runs on `analyze.py run` (unless --no-intel) and on `analyze.py intel`. It never reads the files'
text: everything comes from the tables, which makes it fast to rerun. Every table and page it writes
is dropped and rebuilt from scratch on each run.

What it reads (all from the project database)
------------------------------------
    files                 id, path, name, ext, kind, depth, parent_id, doc_date, mtime, author, summary, status
    refs                  references between files, after references.py has given each a status (found, found by
                          name, ambiguous, missing, support, ignored) and, when found, a target_id
    intel_entities        one row per person / org / place / docref (RFI 12, CO 4...) / structure / station / sheet,
                          with id like "person:robin-lee" or "docref:rfi-12", name, aliases (JSON list), files (count)
    intel_entity_files    which entity appears in which file
    intel_threads         email threads; intel_thread_messages: their messages in order (file_id, date, sender and
                          recipients as ", "-joined display names, subject, snippet = first real line of the body)
    intel_versions        groups of files that are versions of one document, ordered draft -> numbered -> final
    intel_mentions        only the money, date and docref mentions: value (normalized), found (text as written),
                          location, context (the passage around it)
    intel_events          the automatic timeline (date, kind, confidence, title, file_id, location)

What it writes
--------------
Tables (see SCHEMA):
    intel_edges        src, dst, kind, weight, first_date, last_date, evidence (JSON list of up to 20 file ids)
    intel_stories      one row per story: id "s-N", title "RFI 12 → CO 4", subject (most common email subject),
                       refs (JSON list of docref entity ids), first/last date, number of files, people, amounts (JSON)
    intel_story_steps  one row per file in a story, in date order: position, date, file_id, kind, who, what
    intel_checks       id "c-N", severity (high / medium / info), kind, title, detail, refs and files (JSON lists)
Files written by render() (see the Pages class): STORIES.md, CHECKS.md, edges.csv, stories.csv, checks.csv, graph.html,
timeline.html. Meta value "insights_built" is set to the build time. knowledge.py's reading queue ("important" order)
weighs files by intel_checks severity and intel_story_steps, so those tables are an interface, not just a report.

Key ideas
---------
Node ids. An edge joins two "nodes": an entity id ("person:robin-lee", "docref:rfi-12", "org:acme"...) or a file id
prefixed with "file:" ("file:3fa2c1..."). Entity edges and file edges share one table.

Edge kinds (built in Insights._edges):
    emailed     person -> person, directed: the sender of a thread message to each recipient. weight = messages.
    together    entity - entity, undirected (stored with src < dst): appear in the same files. weight = shared files.
                Pruned so the graph stays readable: a pair is kept if it shares 2+ files, or both are document
                references, or either entity appears in only 1-2 files in total (then one shared file is all the
                evidence there can be); then each entity keeps only its 20 strongest pairs (a pair survives if it is
                in the top 20 of either end).
    attached    container file -> file found inside it (email attachment, archive member; not emails in a mailbox).
    reply       message -> next message of the same email thread.
    version     version -> next version of the same document (in version-group order).
    references  file -> file it references (xref, linked image/workbook, path written in it), once references.py
                found the target in the analysed folder.

Story lines (Insights._stories). Every document reference (RFI 12, CO 4, Submittal 3...) starts as its own group.
Two references are merged (union-find, see intel.UnionFind) when they are mentioned in the same file, or anywhere in
the same email thread; merging is transitive, so RFI 12 + CO 4 in one email and CO 4 + PCO 7 in a letter make one
story "RFI 12 → CO 4 → PCO 7". A story's files are every file that mentions one of its references plus every message
of the threads those files belong to; its steps are those files in date order, each with who (email sender, else the
document author unless it is a placeholder like "User") and what (the email's first real line, else the passage that
mentions the reference, else the file's one-line summary, else its name). Amounts are the money mentions in those
files whose passage also names one of the story's references (or their aliases).

Checks (Insights._checks). Each check is a lead for a person, not a conclusion. Severity:
    high     conflicting amounts (the same reference with two different amounts in the passages around it);
             missing file that other files structurally need (xref, linked image, underlay, linked workbook/object),
             one check per file name
    medium   RFI asked by email (a message's subject names it) with no reply from anyone else in its thread(s);
             document reference mentioned in 2+ files with no file named for it; photo whose text shows a date more
             than a day after its camera date and not after the day the file was saved;
             a version dated after the one marked final/signed/executed/approved/issued; missing file only mentioned
             (path in text, hyperlink...), or a linked aerial / raster image tile (background imagery); a scanned
             PDF whose readers didn't agree on a number or a "not" (`analyze.py pdfs`, thorough.py: props
             pdf_crosscheck.doubts), one check per file
    info     document reference mentioned in only one file with no file named for it; reference that matches several
             files (ambiguous); quiet periods of more than GAP_DAYS days with no dated email, photo or document,
             once the job is under way (ACTIVE_DAYS)
Checks are sorted by severity, then kind, then title, and numbered c-1, c-2...; a story lists the checks that share one
of its references.

Graph layout. graph.html draws entities as dots on a canvas and lays them out in the browser with a simple force
simulation (dots push each other apart, links pull connected dots to a set distance, a weak pull keeps everything
near the centre, and the motion cools down until it stops). See the comment above GRAPH_SCRIPT.

Design choices
--------------
- Pages are single HTML files with the data embedded as JSON and no external scripts, fonts or libraries, so they
  open by double-click, offline, on a locked-down work PC, and can be copied with the rest of the output.
- Links open the job's own files (file:/// URLs into the job folder, links.Linker): no copies are kept, so the
  pages need the job folder's drive to be attached for a click to open a file.
- Everything is deterministic (regex detectors, sorted outputs, fixed thresholds): two runs on the same files give the
  same stories and checks, which makes them comparable and testable (selftest.py).
- Precision over recall, as in signals.py: thresholds (2 shared files, 80 characters, 60 days...) are set so that a
  flagged item is usually worth a look, accepting that some real issues are missed.

Known limits
------------
- Transitive merging can chain references into one large story when a single file (an RFI log, a meeting agenda)
  mentions many of them; such a story is still correct about which files are involved, just less focused.
- "No reply" only looks at emails: an RFI answered by letter, transmittal or in a meeting is still flagged.
- "Conflicting amounts" pairs an amount with a reference only when each is the other's nearest in the passage, so
  in a table ("CHANGE ORDER 008 $3,000.00 CONTRACT AMOUNT TO DATE $105,000.00") the total isn't CO 8's. So a
  passage giving an original and a revised amount ("CO 4 for $10,000, revised to $12,400") counts only the nearer
  one; the revised amount is flagged when another passage or file gives it next to the reference.
- "Together" edges look at no more than 80 entities per file: people, organizations and document references first,
  then structures and sheets, then stations and places, each by how many files they appear in. In very dense files
  (a spec naming hundreds of things) the least-mentioned stations and places can miss pairs.
- timeline.html keeps at most 20,000 "mentioned" events (dates written in text) to keep the page small; the rest are
  dropped from the page (they stay in the intel_events table and intel\\events.csv, written by intel.py). Each file's
  path and link is stored once in the page, and event titles are cut to TITLE_CHARS.
- graph.html shows the 400 entities that appear in the most files, and only emailed / together links between them.

How to extend
-------------
- A new check: add a block to Insights._checks that calls flag(severity, kind, title, detail, refs, files). severity
  must be a key of SEVERITY_ORDER; kind is a short label shown in CHECKS.md; refs are entity ids (they tie the check to
  the stories that contain those references); files are file ids (the first 30 are kept). CHECKS.md, checks.csv,
  intel_checks, timeline.html and the reading queue pick it up automatically.
- A new edge kind: call add(src, dst, kind, file_id, day) in Insights._edges (or build entries directly as "together"
  does). It lands in intel_edges and edges.csv automatically. To show it in graph.html, add it to the kinds filter in
  Pages.graph_html AND teach GRAPH_SCRIPT about it (visibleLink and the side-panel wording treat every kind other than
  'emailed' like 'together'), plus a checkbox in GRAPH_BODY.
- A new entity type (added in intel.py): give it a colour in TYPE_COLORS (otherwise it is drawn grey).
- A new page: build the data dict, write a BODY and SCRIPT constant, and call self.write(name, self._page(...)) from a
  new Pages method listed in write_all; add the file name to shared.INTEL_REPORTS if it should be shared.
"""

from __future__ import annotations

import csv
import json
import logging
import re
import urllib.parse
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from . import projectdb, signals
from .intel import UnionFind, base_name, iso_day, name_numbers, version_rank
from .links import Linker
from .store import Store, now

log = logging.getLogger("analyzer")

# The four tables this module owns. They are dropped and recreated on every build (executescript in Insights._save),
# so they always reflect the latest run only. JSON-encoded columns: intel_edges.evidence (file ids),
# intel_stories.refs / people / amounts, intel_checks.refs / files. Dates are "YYYY-MM-DD" text (or NULL).
# Node ids in src/dst are entity ids ("person:robin-lee") or "file:<file id>".
SCHEMA = """
DROP TABLE IF EXISTS intel_edges;
DROP TABLE IF EXISTS intel_stories;
DROP TABLE IF EXISTS intel_story_steps;
DROP TABLE IF EXISTS intel_checks;
CREATE TABLE intel_edges (src TEXT, dst TEXT, kind TEXT, weight INTEGER, first_date TEXT, last_date TEXT, evidence TEXT);
CREATE TABLE intel_stories (id TEXT PRIMARY KEY, title TEXT, subject TEXT, refs TEXT, first_date TEXT, last_date TEXT,
                            files INTEGER, people TEXT, amounts TEXT);
CREATE TABLE intel_story_steps (story_id TEXT, position INTEGER, date TEXT, file_id TEXT, kind TEXT, who TEXT, what TEXT);
CREATE TABLE intel_checks (id TEXT PRIMARY KEY, severity TEXT, kind TEXT, title TEXT, detail TEXT, refs TEXT, files TEXT);
"""

# References that normally have a document of their own (an RFI form, a change order...).
# These are the labels signals.find_docrefs gives (the reference's value is "<label> <number>", e.g. "Field Order 3");
# the "missing document" check only considers references whose value starts with one of them.
DOCUMENT_REFS = ("RFI", "CO", "PCO", "Submittal", "ASI", "Addendum", "Bulletin", "Field Order", "Work Directive",
                 "Pay App", "Transmittal", "Invoice", "PO", "Permit")
# The kinds of document that are often an email of their own: an email whose subject names one counts as its
# document. A change order, pay application or permit is a document; an email titled with it is usually about it.
SENT_AS_EMAIL = ("Transmittal", "RFI", "Submittal")
# A gap of more than this many days between two consecutive dated emails/photos/documents is reported as a "quiet
# period". Two months: shorter gaps are normal on a construction job (holidays, waiting on a review); longer ones
# often mean files are missing from the copy, or the work stopped.
GAP_DAYS = 60
# Quiet periods are looked for only once the job is under way: from the first day that starts ACTIVE_DAYS dated days
# within ACTIVE_WINDOW days. Older dated files (standards, earlier jobs' drawings, reference reports) are usually
# reference material, and the years between them aren't silences in this job. The one gap leading into that stretch
# still counts when it is at most LEAD_IN_DAYS long (a kickoff meeting months before the work started).
ACTIVE_DAYS, ACTIVE_WINDOW, LEAD_IN_DAYS = 5, 30, 365
# Sort order of check severities (and the only allowed values): most urgent first.
SEVERITY_ORDER = {"high": 0, "medium": 1, "info": 2}
# A timeline event's title in timeline.html is cut to this many characters (a "mentioned" event's title is the
# passage around the date, which can be long); the full text is in the file and in intel\\events.csv.
TITLE_CHARS = 300
# Event titles that are only a label and the file's name (intel.py's dated photos, documents and files): the page
# puts them back from the kind and the name, so they aren't stored (TIMELINE_SCRIPT has the same labels).
EVENT_TITLES = {"photo": "Photo taken: ", "document": "Document dated (in its properties): ",
                "modified": "File last modified: "}
# Dot colour per entity type in graph.html (embedded in the page as DATA.colors; unknown types are drawn grey #888).
TYPE_COLORS = {"person": "#2563eb", "org": "#7c3aed", "place": "#059669", "docref": "#dc2626", "structure": "#d97706",
               "station": "#0891b2", "sheet": "#db2777"}


def _most_common(counts: Counter, n: int) -> list:
    """The n most counted keys, most first, ties in sorted order. Counter.most_common leaves ties in the order they
    were counted, which changes from run to run when they came from a set.

    >>> _most_common(Counter({"b": 2, "a": 2, "c": 3}), 2)
    ['c', 'a']
    """
    return [key for key, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]


class Insights:
    """Phase 2 of the project intelligence: connections (edges), story lines and checks, from phase 1's tables.

    Usage (as intel.py does at the end of Intel.build()):

        stats = Insights(store).build()
        # {"edges": 1234, "stories": 56, "checks": 78, "checks_high": 3}

    After build() the instance keeps everything it loaded (self.files, self.entities, self.threads...), which the
    Pages class reads to write the reports.
    """

    def __init__(self, store: Store):
        """Remember the database; nothing is loaded until build() or render().

        Args:
            store: the open project database, already holding phase 1's intel_* tables.
        """
        self.store = store

    # --- loading phase 1 ------------------------------------------------------------------------------------------

    def _load(self) -> None:
        """Read the files table, the refs table and phase 1's intel_* tables into memory.

        Sets these attributes (all later steps work only from them):
            files           {file id: row dict + "date"}; "date" is the file's own date (doc_date: sent / taken /
                            written, from inside the file) or else its modified date, as "YYYY-MM-DD", or None
            entities        {entity id: row of intel_entities with "aliases" decoded to a list}; row["files"] is the
                            number of files the entity appears in
            entity_files    {entity id: set of file ids}; file_entities: the reverse, {file id: set of entity ids}
            threads         {thread id: row of intel_threads + "messages": [message rows in thread order]}
            message_of      {file id: its message row}, for files that are emails in a thread
            versions        {version group id: [file ids in version order (draft ... final)]}
            mentions        money, date and docref mentions only (other types aren't needed here)
            events          every row of intel_events (the automatic timeline)
            refs            every reference between files that references.py has resolved (status not NULL)
            person_by_name  {lower-case name or alias: person entity id}, to turn email senders/recipients (display
                            names) back into person entities
            pdf_doubts      {file id: [{"page", "chosen", "others"}]}: numbers the PDF readers didn't agree on, from
                            a thorough reading of the file's scanned pages (thorough.py)
        """
        q = self.store.query
        self.files = {r["id"]: dict(r) for r in q(
            "SELECT id, path, name, ext, kind, depth, parent_id, doc_date, mtime, author, summary, status FROM files")}
        for f in self.files.values():
            # iso_day returns the leading YYYY-MM-DD of a timestamp, or None if there isn't a valid one.
            f["date"] = iso_day(f["doc_date"]) or iso_day(f["mtime"])
        self.entities = {r["id"]: {**dict(r), "aliases": json.loads(r["aliases"])} for r in q("SELECT * FROM intel_entities")}
        self.entity_files: dict[str, set[str]] = defaultdict(set)
        self.file_entities: dict[str, set[str]] = defaultdict(set)
        for r in q("SELECT entity_id, file_id FROM intel_entity_files"):
            self.entity_files[r["entity_id"]].add(r["file_id"])
            self.file_entities[r["file_id"]].add(r["entity_id"])
        self.threads: dict[str, dict] = {r["id"]: {**dict(r), "messages": []} for r in q("SELECT * FROM intel_threads")}
        self.message_of: dict[str, dict] = {}
        # ORDER BY position keeps each thread's messages in the order intel.py put them (by date, then path).
        for r in q("SELECT * FROM intel_thread_messages ORDER BY thread_id, position"):
            m = dict(r)
            self.threads[m["thread_id"]]["messages"].append(m)
            self.message_of[m["file_id"]] = m
        self.versions: dict[str, list[str]] = defaultdict(list)
        # Within a group, position follows intel.version_rank: drafts, unmarked, numbered (v2, rev B), then final.
        for r in q("SELECT group_id, file_id FROM intel_versions ORDER BY group_id, position"):
            self.versions[r["group_id"]].append(r["file_id"])
        self.mentions = [dict(r) for r in q(
            "SELECT file_id, type, value, found, location, context FROM intel_mentions WHERE type IN ('money', 'date', 'docref')")]
        # No ORDER BY: rows come back in insertion order in practice, which is intel.py's date order (timeline_html
        # relies on this when it caps the "mentioned" events).
        self.events = [dict(r) for r in q("SELECT * FROM intel_events")]
        self.refs = [dict(r) for r in q("SELECT * FROM refs WHERE status IS NOT NULL")]
        self.pdf_doubts: dict[str, list[dict]] = {}
        for r in q("SELECT file_id, value FROM props WHERE key = 'pdf_crosscheck.doubts'"):
            try:
                self.pdf_doubts[r["file_id"]] = [d for d in json.loads(r["value"]) if isinstance(d, dict)]
            except ValueError:
                continue
        self.person_by_name: dict[str, str] = {}
        for e in self.entities.values():
            if e["type"] == "person":
                # Every spelling of the person (name, "J. Smith", "jsmith@acme.com"...) points at the same entity.
                for name in [e["name"], *e["aliases"]]:
                    self.person_by_name[name.lower()] = e["id"]

    def name(self, eid: str) -> str:
        """The display name of an entity ("person:robin-lee" -> "Robin Lee"); the id itself if it isn't an entity."""
        return self.entities.get(eid, {}).get("name", eid)

    # --- build -------------------------------------------------------------------------------------------------------

    def build(self) -> dict:
        """Run phase 2 from start to finish: load, edges, stories, checks, save to the database, write the pages.

        Returns:
            Counts for the log and the caller: {"edges": n, "stories": n, "checks": n, "checks_high": n}.

        Side effects:
            Recreates intel_edges, intel_stories, intel_story_steps and intel_checks; sets meta "insights_built";
            logs the counts. Writes no files (render() does that, on request).

        The order matters: _checks() adds each story's "checks" list, which Pages.stories_md() needs.
        """
        self._load()
        edges = self._edges()
        stories = self._stories()
        checks = self._checks(stories)
        self._save(edges, stories, checks)
        stats = {"edges": len(edges), "stories": len(stories), "checks": len(checks),
                 "checks_high": sum(1 for c in checks if c["severity"] == "high")}
        log.info("insights: %s", stats)
        return stats

    def render(self, to_dir: Path) -> list[Path]:
        """Write STORIES.md, CHECKS.md, the CSV files, graph.html and timeline.html into `to_dir` from the phase 2
        tables (no rebuild). Returns the files written."""
        self._load()
        q = self.store.query
        edges = [{**dict(r), "evidence": json.loads(r["evidence"] or "[]")} for r in q("SELECT * FROM intel_edges")]
        checks = [{**dict(r), "refs": json.loads(r["refs"] or "[]"), "files": json.loads(r["files"] or "[]")}
                  for r in q("SELECT * FROM intel_checks")]
        stories = []
        for r in q("SELECT * FROM intel_stories"):
            s = {**dict(r), "refs": json.loads(r["refs"] or "[]"), "people": json.loads(r["people"] or "[]"),
                 "amounts": json.loads(r["amounts"] or "[]")}
            s["steps"] = [dict(st) for st in q("SELECT * FROM intel_story_steps WHERE story_id = ? ORDER BY position",
                                               (r["id"],))]
            s["checks"] = [c["id"] for c in checks if set(c["refs"]) & set(s["refs"])]
            stories.append(s)
        to_dir.mkdir(parents=True, exist_ok=True)
        pages = Pages(self, to_dir, Linker(self.store))
        pages.write_all(edges, stories, checks)
        return pages.written

    def _edges(self) -> list[dict]:
        """Build every connection between people/things and between files (see "Edge kinds" in the module docstring).

        Returns:
            A list of edge dicts, one per (src, dst, kind):
            {"src": node id, "dst": node id, "kind": "emailed" | "together" | "attached" | "reply" | "version" |
             "references", "weight": int, "first_date": "YYYY-MM-DD" | None, "last_date": ... | None,
             "evidence": [file ids, at most 20 (10 for "together")]}
            e.g. {"src": "person:robin-lee", "dst": "person:sam-okafor", "kind": "emailed", "weight": 7,
                  "first_date": "2023-02-01", "last_date": "2023-06-30", "evidence": ["3fa2...", ...]}

        Nothing is written here; _save() stores the list in intel_edges.
        """
        # Keyed by (src, dst, kind) so repeated sightings of the same connection add up in one edge.
        edges: dict[tuple[str, str, str], dict] = {}

        def add(src: str, dst: str, kind: str, file_id: str | None, day: str | None) -> None:
            """Count one more sighting of the connection src -> dst of this kind.

            Adds 1 to the edge's weight, widens its first/last date to include `day` (if known) and records file_id
            as evidence (no duplicates, at most 20 files, so a busy edge doesn't bloat the table).
            """
            e = edges.setdefault((src, dst, kind), {"src": src, "dst": dst, "kind": kind, "weight": 0,
                                                    "first_date": None, "last_date": None, "evidence": []})
            e["weight"] += 1
            if day:
                # filter(None, ...) drops the None of a new edge, so min/max compare real dates only.
                # ISO dates compare correctly as text.
                e["first_date"] = min(filter(None, [e["first_date"], day]))
                e["last_date"] = max(filter(None, [e["last_date"], day]))
            if file_id and file_id not in e["evidence"] and len(e["evidence"]) < 20:
                e["evidence"].append(file_id)

        # Who emails whom.
        # sender/recipients are display names joined with ", " by intel.py (recipients = To and Cc); each name is
        # looked up among the person entities' names and aliases. Names that aren't a known person (None) are skipped.
        # Weight = number of messages from that sender to that recipient; directed (A emailed B is not B emailed A).
        for t in self.threads.values():
            for m in t["messages"]:
                senders = [self.person_by_name.get(n.strip().lower()) for n in (m["sender"] or "").split(", ")]
                recipients = [self.person_by_name.get(n.strip().lower()) for n in (m["recipients"] or "").split(", ")]
                for s in filter(None, senders):
                    for r in filter(None, recipients):
                        # Copying oneself is not a connection.
                        if s != r:
                            add(s, r, "emailed", m["file_id"], m["date"])
        # What keeps appearing together.
        # pairs: {(a, b) with a < b: number of files both appear in}; evidence: the first 10 such files per pair;
        # span: [earliest, latest] date over ALL the files the pair shares (not just the 10 kept as evidence).
        pairs: Counter = Counter()
        evidence: dict[tuple[str, str], list[str]] = defaultdict(list)
        span: dict[tuple[str, str], list[str]] = {}
        # Which entities of a busy file to pair up first: people, organizations and document references (who and what
        # the file is about), then the rest; within each, the ones that appear in more files overall.
        priority = {"person": 0, "org": 0, "docref": 0, "structure": 1, "sheet": 1, "station": 2, "place": 2}
        rank = lambda e: (priority.get(e.split(":", 1)[0], 3), -self.entities.get(e, {}).get("files", 0), e)  # noqa: E731
        for fid, eids in self.file_entities.items():
            # The cap of 80 entities per file bounds the work (80 entities = 3,160 pairs; a big spec could name
            # thousands of things and produce millions of pairs that say little). The most important are kept (rank),
            # then sorting makes each pair come out as (smaller id, larger id), so (a, b) and (b, a) count as one.
            ids = sorted(sorted(eids, key=rank)[:80])
            day = self.files.get(fid, {}).get("date")
            for i, a in enumerate(ids):
                for b in ids[i + 1:]:
                    pairs[(a, b)] += 1
                    if len(evidence[(a, b)]) < 10:
                        evidence[(a, b)].append(fid)
                    if day:
                        s = span.get((a, b))
                        if s is None:
                            span[(a, b)] = [day, day]
                        else:
                            s[0], s[1] = min(s[0], day), max(s[1], day)
        # per_node: {entity id: [(shared files, pair), ...]} for the pairs that pass the first filter, listed under
        # both ends so each entity can keep its strongest pairs.
        per_node: dict[str, list[tuple[int, tuple[str, str]]]] = defaultdict(list)
        # How many files an entity appears in overall (intel_entities.files).
        files_of = lambda e: self.entities.get(e, {}).get("files", 0)  # noqa: E731
        for (a, b), n in pairs.items():
            # Two document references in one file is the signal story lines are built on, so it is always kept.
            both_refs = a.startswith("docref:") and b.startswith("docref:")
            # Two shared files show a real connection; for something mentioned once or twice, one is all there is.
            if n >= 2 or both_refs or min(files_of(a), files_of(b)) <= 2:
                per_node[a].append((n, (a, b)))
                per_node[b].append((n, (a, b)))
        # Each entity keeps its 20 strongest pairs (most shared files first; ties broken by the pair's ids, in
        # reverse alphabetical order). A pair is kept if EITHER end keeps it, so a rare entity keeps its link to a
        # busy one even if the busy one has 20 stronger links. 20 keeps the graph readable around busy people.
        kept: set[tuple[str, str]] = set()
        for node, items in per_node.items():
            for n, pair in sorted(items, reverse=True)[:20]:
                kept.add(pair)
        for a, b in sorted(kept):
            # The date range covers every shared file (span); undated files don't count. None when none is dated.
            first, last = span.get((a, b), [None, None])
            # Written directly (not through add()) because the weight is the shared-file count, already known.
            edges[(a, b, "together")] = {"src": a, "dst": b, "kind": "together", "weight": pairs[(a, b)],
                                         "first_date": first, "last_date": last, "evidence": evidence[(a, b)]}
        # Documents: attachments, replies, versions.
        # A file inside an email, archive or mailbox is joined to its container ("attached"), dated by the
        # container. Emails inside a mailbox (or attached to another email) are left out: a mailbox holding
        # thousands of messages isn't a useful connection, and the messages are linked through "reply" instead.
        for f in self.files.values():
            parent = self.files.get(f["parent_id"] or "")
            if parent and parent["kind"] in ("email", "archive", "mailbox") and f["kind"] not in ("email",):
                add("file:" + parent["id"], "file:" + f["id"], "attached", f["id"], parent["date"])
        # Each message to the next one in its thread (zip of the list with itself shifted by one = consecutive pairs).
        for t in self.threads.values():
            for prev, cur in zip(t["messages"], t["messages"][1:]):
                add("file:" + prev["file_id"], "file:" + cur["file_id"], "reply", cur["file_id"], cur["date"])
        # Each version to the next one in its group (group order: draft ... final, see _load).
        for members in self.versions.values():
            for prev, cur in zip(members, members[1:]):
                add("file:" + prev, "file:" + cur, "version", cur, self.files.get(cur, {}).get("date"))
        # A drawing's xrefs, a workbook's links, a path in an email: once found in the folder, they connect files.
        # "found by name" (same file name found elsewhere in the folder) is a weaker match but still kept. A file
        # referring to itself is skipped. Dated by the referring file.
        for r in self.refs:
            if r["target_id"] and r["target_id"] != r["file_id"] and r["status"] in ("found", "found by name"):
                add("file:" + r["file_id"], "file:" + r["target_id"], "references", r["file_id"],
                    self.files.get(r["file_id"], {}).get("date"))
        return list(edges.values())

    def _stories(self) -> list[dict]:
        """Follow each document reference (RFI, CO, submittal...) through the files, merging references that travel
        together into one story (see "Story lines" in the module docstring).

        Returns:
            Stories sorted by number of files (most first), then first date; each a dict:
            {"id": "s-N", "title": "RFI 12 → CO 4" (references in order of first appearance),
             "refs": ["docref:rfi-12", "docref:co-4"], "subject": most common email thread title or None,
             "first_date": ..., "last_date": ..., "people": [up to 8 person names, most frequent first],
             "amounts": [{"value": "12400.00", "file_id": ..., "context": passage}, ...],
             "steps": [{"date", "file_id", "kind", "who", "what"}, ...] in date order}
            _checks() later adds "checks": [check ids] to each story.

        A reference with no file left in the files table produces no story. Single-file stories are kept (listed
        separately in STORIES.md).
        """
        # Every document-reference entity id ("docref:rfi-12", ...).
        refs = [eid for eid, e in self.entities.items() if e["type"] == "docref"]
        uf = UnionFind()
        # Register every reference, so one that is never merged still forms a group of its own.
        for r in refs:
            uf.find(r)
        # References mentioned in the same file belong to the same story. Chaining consecutive ones (a-b, b-c...)
        # is enough to join them all into one group; the order doesn't matter.
        for fid, eids in self.file_entities.items():
            here = [e for e in eids if e.startswith("docref:")]
            for a, b in zip(here, here[1:]):
                uf.union(a, b)
        # ...and so do references mentioned anywhere in the same email thread (the RFI in the first message, the
        # change order it led to in the fourth).
        for t in self.threads.values():
            here = sorted({e for m in t["messages"] for e in self.file_entities.get(m["file_id"], ()) if e.startswith("docref:")})
            for a, b in zip(here, here[1:]):
                uf.union(a, b)
        # {group representative: [member reference ids]}: one entry per story.
        groups: dict[str, list[str]] = defaultdict(list)
        for r in refs:
            groups[uf.find(r)].append(r)

        # {(file id, reference entity id): the passage around the first mention of that reference in that file}.
        # The entity id is rebuilt from the mention's normalized value exactly as intel.py builds it
        # ("docref:" + slug of "RFI 12" = "docref:rfi-12"), so the two must stay in step.
        mention_ctx: dict[tuple[str, str], str] = {}
        for m in self.mentions:
            if m["type"] == "docref":
                key = (m["file_id"], "docref:" + _slug(m["value"]))
                mention_ctx.setdefault(key, m["context"])
        # {file id: its money mentions}.
        amounts_by_file: dict[str, list[dict]] = defaultdict(list)
        for m in self.mentions:
            if m["type"] == "money":
                amounts_by_file[m["file_id"]].append(m)

        stories = []
        for members in groups.values():
            # The story's files: every file that mentions one of its references...
            files: set[str] = set()
            for r in members:
                files |= self.entity_files.get(r, set())
            # ...plus every message of the email threads those files belong to (a reply often says "approved"
            # without repeating the RFI number). list(files) iterates over a copy because the set grows in the loop.
            for fid in list(files):
                if fid in self.message_of:
                    t = self.threads[self.message_of[fid]["thread_id"]]
                    files |= {m["file_id"] for m in t["messages"]}
            # Guard against ids no longer in the files table (e.g. the files table changed since phase 1 ran).
            files = {f for f in files if f in self.files}
            if not files:
                continue
            steps = []
            # Date order; undated files go last ("9999" sorts after any year), ties by path.
            for fid in sorted(files, key=lambda f: (self.files[f]["date"] or "9999", self.files[f]["path"])):
                f = self.files[fid]
                msg = self.message_of.get(fid)
                # Placeholder authors ("User", "Microsoft Office User"... see signals.NOT_PEOPLE) say nothing.
                author = f["author"] if (f["author"] or "").lower() not in signals.NOT_PEOPLE else ""
                # Who: the email's sender for a message in a thread, else the document's author, else nobody.
                who = (msg["sender"] if msg else None) or author or ""
                # Emails: their first real line. Documents: the passage that mentions the reference.
                # Fallbacks, in order: the passage around the first of the story's references found in this file,
                # the file's one-line summary from extraction, its file name.
                what = (msg["snippet"] if msg and msg["snippet"] else None) or next(
                    (mention_ctx[(fid, r)] for r in members if (fid, r) in mention_ctx), None) or f["summary"] or f["name"]
                steps.append({"date": f["date"], "file_id": fid, "kind": f["kind"], "who": who, "what": what})
            # {reference id: earliest date of the files mentioning it ("9999" when none is dated)}, so the title
            # lists references in the order they came up: "RFI 12 → CO 4". (default="9999" also covers a reference
            # whose files are all gone from the files table.)
            first_seen = {r: min(((self.files[f]["date"] or "9999") for f in self.entity_files.get(r, ()) if f in self.files),
                                 default="9999")
                          for r in members}
            ordered = sorted(members, key=lambda r: (first_seen.get(r, "9999"), self.name(r)))
            # People: how many of the story's files each person appears in (the 8 most frequent are kept below).
            people = Counter(e for f in files for e in self.file_entities.get(f, ()) if e.startswith("person:"))
            # Subject: the title (subject without RE:/FW:) of the thread most of the story's emails belong to.
            subjects = Counter(self.threads[self.message_of[f]["thread_id"]]["title"] for f in files if f in self.message_of)
            # Every spelling of every member reference, lower case ("rfi 12", "rfi #12", "rfi no. 12"...).
            aliases = {a.lower() for r in members for a in [self.name(r), *self.entities[r]["aliases"]]}
            amounts = []
            for fid in sorted(files):
                for m in amounts_by_file.get(fid, []):
                    # Only amounts whose surrounding passage names one of the story's references; an invoice total
                    # elsewhere in the same file is not this story's amount.
                    if any(a in m["context"].lower() for a in aliases):
                        amounts.append({"value": m["value"], "file_id": fid, "context": m["context"]})
            dates = [s["date"] for s in steps if s["date"]]
            stories.append({
                "title": " → ".join(self.name(r) for r in ordered), "refs": ordered,
                "subject": _most_common(subjects, 1)[0] if subjects else None,
                "first_date": min(dates) if dates else None, "last_date": max(dates) if dates else None,
                "people": [self.name(p) for p in _most_common(people, 8)], "amounts": amounts, "steps": steps,
            })
        # Biggest stories first; ids are given after sorting, so s-1 is the story with the most files.
        stories.sort(key=lambda s: (-len(s["steps"]), s["first_date"] or "9999"))
        for i, s in enumerate(stories, start=1):
            s["id"] = f"s-{i}"
        return stories

    # --- checks ------------------------------------------------------------------------------------------------------

    def _checks(self, stories: list[dict]) -> list[dict]:
        """Look for things that seem wrong or incomplete (see "Checks" in the module docstring for each rule).

        Args:
            stories: the output of _stories(); each story gets a "checks" list (ids of the checks that share one of
                its references), used by STORIES.md.

        Returns:
            Checks sorted by severity (high, medium, info), then kind, then title, each a dict:
            {"id": "c-N", "severity": "high" | "medium" | "info", "kind": short label such as "conflicting amounts",
             "title": one line, "detail": a sentence or two with the evidence, "refs": [entity ids],
             "files": [file ids, at most 30, no duplicates, in the order given]}

        Side effects: reads the refs table through references.missing_targets(); writes nothing.
        """
        checks: list[dict] = []

        def flag(severity: str, kind: str, title: str, detail: str, refs=(), files=()) -> None:
            """Record one check. Duplicate file ids are removed (keeping first-seen order) and at most 30 are kept. A
            set has no order of its own, and its order changes from run to run, so it is sorted: otherwise which 30
            are kept would change too."""
            ordered = sorted(files) if isinstance(files, (set, frozenset)) else files
            checks.append({"severity": severity, "kind": kind, "title": title, "detail": detail,
                           "refs": sorted(refs) if isinstance(refs, (set, frozenset)) else list(refs),
                           "files": list(dict.fromkeys(ordered))[:30]})

        # Two different amounts for the same reference (the amount nearest the reference, in the same passage).
        # amounts: {reference value such as "CO 4": {amount value such as "12400.00": [file ids where it appears]}}.
        amounts: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        for m in self.mentions:
            if m["type"] != "money":
                continue
            # The passage around the amount (about 70 characters each side, from intel.context) is searched again
            # for document references; positions are character offsets within this passage.
            ctx = m["context"]
            # Where the amount sits in the passage (its first occurrence, if the same text appears twice).
            at = ctx.find(m["found"])
            # [(text as found, value "CO 4", start, end), ...]
            refs = signals.find_docrefs(ctx)
            # at < 0 can happen when the amount as written spans a line break ("$\n12,400"): the passage has its
            # whitespace collapsed, so the original text isn't found in it. Such amounts are skipped.
            if at < 0 or not refs:
                continue
            here = (at, at + len(m["found"]))
            # The reference closest to the amount: the characters between them (0 when they touch), so the reference
            # can come before or after the amount.
            nearest = min(refs, key=lambda r: _gap(here, (r[2], r[3])))
            ref_at = (nearest[2], nearest[3])
            # The other amounts in the passage. The passage has its line breaks collapsed, so a table row reads
            # "ORIGINAL CONTRACT AMOUNT $100,000.00 CHANGE ORDER 007 $2,000.00 CHANGE ORDER 008 ...": CO 007's own
            # amount is the one touching it, and the contract amount before it isn't CO 7's.
            others = [(s, e) for _, _, s, e in signals.find_money(ctx) if (s, e) != here]
            # 80 characters is roughly one sentence: "CO 4 adds $12,400 for the extra headwall" pairs CO 4 with
            # the amount; a reference at the far end of the passage probably belongs to something else. And the
            # amount must be the reference's nearest too: none of the others closer to it.
            if _gap(here, ref_at) <= 80 and all(_gap(o, ref_at) >= _gap(here, ref_at) for o in others):
                amounts[nearest[1]][m["value"]].append(m["file_id"])
        for ref, values in amounts.items():
            # More than one distinct amount for the same reference. Values are normalized ("12400.00"), so
            # "$12,400" and "$12,400.00" are the same amount and don't trigger this.
            if len(values) > 1:
                # e.g. "$10,000.00 in Contracts\CO 4.pdf; $12,400.00 in Email\RE CO 4.msg", smallest amount first,
                # up to 3 files per amount.
                parts = [f"${float(v):,.2f} in {', '.join(self.files[f]['path'] for f in fs[:3] if f in self.files)}"
                         for v, fs in sorted(values.items(), key=lambda kv: float(kv[0]))]
                # "docref:" + slug rebuilds the reference's entity id, which ties the check to its story.
                flag("high", "conflicting amounts", f"{ref} has {len(values)} different amounts",
                     "; ".join(parts), ["docref:" + _slug(ref)], [f for fs in values.values() for f in fs])

        # An RFI that was asked by email but never answered by anyone else.
        for eid, e in self.entities.items():
            if e["type"] != "docref" or not e["name"].startswith("RFI "):
                continue
            files = self.entity_files.get(eid, set())
            # The email threads in which the RFI is mentioned.
            thread_ids = {self.message_of[f]["thread_id"] for f in files if f in self.message_of}
            # Only the threads that ask it: a message whose subject names the RFI ("RFI 12 - pipe class"). An email
            # that cites one ("accepted under RFI-0012", "the Government's response to RFI-0004") isn't a question
            # waiting for an answer. An RFI never asked by email can't be judged here (RFI forms and logs only).
            thread_ids = {t for t in thread_ids if any(
                e["name"] in {v for _, v, _, _ in signals.find_docrefs(m["subject"] or "")}
                for m in self.threads[t]["messages"])}
            if not thread_ids:
                continue
            # Answered = at least one of those threads has messages from two or more different senders. Senders are
            # compared as text (the ", "-joined names intel.py stored), so one person's message is never a reply.
            answered = any(len({m["sender"] for m in self.threads[t]["messages"] if m["sender"]}) > 1 for t in thread_ids)
            if not answered:
                # Every message of the threads involved: who asked, when the thread last moved, and the files.
                msgs = [m for t in thread_ids for m in self.threads[t]["messages"]]
                asker = ", ".join(sorted({m["sender"] for m in msgs if m["sender"]})) or "?"
                last = max((m["date"] for m in msgs if m["date"]), default="?")
                flag("medium", "no reply", f"{e['name']}: no reply found",
                     f"Asked by {asker} (last message {last}); no email from anyone else in its thread.",
                     [eid], [m["file_id"] for m in msgs])

        # A reference mentioned in files but with no document named for it.
        # named: every reference value that appears in some file name ("RFI_12 response.pdf" -> "RFI 12"), and, for
        # the kinds that are sent as an email of their own (SENT_AS_EMAIL: "Transmittal 334100-156 - shop drawings"),
        # in an email's subject. The extension is cut off and underscores become spaces so the same detectors as for
        # text work on names. Values are compared without a trailing ".0" (same_document).
        named: set[str] = set()
        for f in self.files.values():
            # A message from a mailbox: its "name" is its subject line.
            subject = f["kind"] == "email" and not f["ext"]
            for found, value, s, e in signals.find_docrefs(re.sub(r"[_]+", " ", f["name"] if subject else
                                                                  f["name"].rsplit(".", 1)[0])):
                if not subject or value.split(" ")[0] in SENT_AS_EMAIL:
                    named.add(same_document(value))
            if not subject:
                named.update(numbered_document(f["name"]))
        for subject in (m.get("subject") for t in self.threads.values() for m in t["messages"]):
            for found, value, s, e in signals.find_docrefs(subject or ""):
                if value.split(" ")[0] in SENT_AS_EMAIL:
                    named.add(same_document(value))
        # One check per document: "Transmittal 334100-156" and "Transmittal 334100-156.0" are the same one.
        missing: dict[str, list] = {}
        for eid, e in self.entities.items():
            # Python reads this as: not a docref, OR (its first word isn't a DOCUMENT_REFS label AND it doesn't start
            # with a two-word label like "Field Order "). So only document references of the listed kinds go on.
            if e["type"] != "docref" or e["name"].split(" ")[0] not in DOCUMENT_REFS and not any(
                    e["name"].startswith(p + " ") for p in DOCUMENT_REFS):
                continue
            # The entity name is the normalized value ("RFI 12"), the same form find_docrefs gives for file names.
            if same_document(e["name"]) in named:
                continue
            missing.setdefault(same_document(e["name"]), []).append(eid)
        for name, eids in missing.items():
            files = set().union(*(self.entity_files.get(eid, set()) for eid in eids))
            # Mentioned in 2+ files: probably a real document that should be in the folder (medium). In one file
            # only: could be a passing mention or a misread number (info).
            flag("medium" if len(files) >= 2 else "info", "missing document",
                 f"{name} is mentioned but has no document of its own",
                 f"Mentioned in {len(files)} file{'s' if len(files) != 1 else ''}; no file "
                 + ("and no email subject " if name.split(" ")[0] in SENT_AS_EMAIL else "")
                 + "is named for it. It may be on the drive under another name, or missing.", eids, files)

        # A photo showing a date after it was taken.
        # dates_by_file: {file id: ["YYYY-MM-DD", ...]} for full dates written in each file's text. Date mention
        # values are "<iso>|<precision>"; month-only dates ("October 2023") are too vague to compare and are skipped.
        dates_by_file: dict[str, list[str]] = defaultdict(list)
        for m in self.mentions:
            if m["type"] == "date" and m["value"].endswith("|day"):
                dates_by_file[m["file_id"]].append(m["value"].split("|")[0])
        for fid, f in self.files.items():
            # For an image, doc_date is the camera's "taken" date (EXIF); its text is what OCR read in the picture
            # (a dated form, a sign, a screen...).
            taken = iso_day(f["doc_date"])
            if f["kind"] != "image" or not taken:
                continue
            # More than one day later: a one-day margin allows for time zones and a slightly wrong camera clock.
            # And not after the day the file was saved: a photo saved before a date can't have been taken on it, so
            # such a date is something else (OCR misreading handwriting: "07/09/26" for 02/09/26, 2047 for 2024),
            # never a camera clock running early.
            saved = iso_day(f["mtime"])
            later = sorted(d for d in dates_by_file.get(fid, [])
                           if _days(taken, d) > 1 and (not saved or d <= saved))
            if later:
                flag("medium", "date conflict", f"{f['name']} shows a date after the photo was taken",
                     f"Taken {taken} (camera date) but shows {', '.join(later[:3])}"
                     + (f", and the file was saved {saved}" if saved else "")
                     + ": the camera clock may be wrong.", [], [fid])

        # A version dated after the one marked final.
        for members in self.versions.values():
            # version_rank(name)[0] == 3 means the file name says final, signed, executed, approved or issued.
            finals = [m for m in members if version_rank(self.files.get(m, {}).get("name", ""))[0] == 3]
            for fin in finals:
                fin_date = self.files[fin]["date"]
                # Any other member of the group (draft, numbered, or another "final") with a later date. ISO dates
                # compare correctly as text; an undated member ("") is never newer; an undated final is skipped.
                # Not a file whose name carries other numbers (transmittal 31 00 00-135 after -105, survey request
                # No.290 after a map): the group can join them through a file without numbers, but they are
                # different documents, as intel._versions never pairs them directly.
                own = name_numbers(self.files[fin]["name"])
                # And only the same document: its name without version words is the final's ("Report v3" after
                # "Report FINAL"), not a sub-report of the same set ("Test Pad 1 Grading" after "Test Pad 1 Report").
                newer = [m for m in members if m != fin and fin_date and (self.files[m]["date"] or "") > fin_date
                         and base_name(self.files[m]["name"]) == base_name(self.files[fin]["name"])
                         and not (own and name_numbers(self.files[m]["name"])
                                  and name_numbers(self.files[m]["name"]) != own)]
                for m in newer:
                    flag("medium", "after final", f"{self.files[m]['name']} is newer than {self.files[fin]['name']}",
                         f"{self.files[m]['name']} is dated {self.files[m]['date']}, after the final version "
                         f"({fin_date}). Check which one was issued.", [], [fin, m])

        # Files that other files need (xrefs, linked images and workbooks) or mention, but that aren't in the folder.
        # Imported here, as elsewhere in the project, rather than at the top of the module.
        from .references import missing_targets

        # One check per missing file name; which are high and which medium: missing_file_checks.
        for severity, title, detail, files in missing_file_checks(missing_targets(self.store)):
            flag(severity, "missing file", title, detail, [], files)
        # References that matched more than one file in the folder (same name in several places): one check per
        # referenced path, however many files refer to it. chr(92) is a backslash (a backslash can't be written
        # inside an f-string expression before Python 3.12), so the title shows just the file name. references.py
        # stores at most 10 candidates, but its `method` text holds the real count ("23 files have this name"),
        # which is used when present.
        unclear: dict[str, list] = defaultdict(list)  # lowercase referenced path -> its ambiguous refs rows
        for r in self.refs:
            if r["status"] == "ambiguous":
                unclear[r["normalized"].lower()].append(r)
        for rows in unclear.values():
            r = rows[0]
            candidates = json.loads(r["candidates"] or "[]")
            m = re.match(r"(\d+) files", r["method"] or "")
            count = int(m.group(1)) if m else len(candidates)
            more = f" (and {count - 5} more)" if count > 5 else ""
            by = sorted({x["file_id"] for x in rows})
            flag("info", "unclear reference", f"{r['normalized'].rsplit(chr(92), 1)[-1]} matches {count} files",
                 f"{r['kind']} {r['normalized']}, referred to by {len(by)} file{'s' if len(by) != 1 else ''}, "
                 f"could be any of: {', '.join(candidates[:5])}{more}.", [], by)

        # Long silences: no dated emails, photos or documents for a while.
        # Distinct days that have at least one email, photo or document dated by the file itself (high and medium
        # confidence events; dates merely written in text and file-modified dates are too noisy). len == 10 keeps
        # full YYYY-MM-DD dates only. Then every gap between consecutive days longer than GAP_DAYS is reported.
        days = sorted({e["date"] for e in self.events if e["kind"] in ("email", "photo", "document") and len(e["date"]) == 10})
        # Start where the job is under way (ACTIVE_DAYS / ACTIVE_WINDOW), or one day earlier for a lead-in gap of at
        # most LEAD_IN_DAYS; with no such stretch, all the days count.
        start = next((i for i in range(len(days) - ACTIVE_DAYS + 1)
                      if _days(days[i], days[i + ACTIVE_DAYS - 1]) <= ACTIVE_WINDOW), 0)
        if start and _days(days[start - 1], days[start]) <= LEAD_IN_DAYS:
            start -= 1
        days = days[start:]
        for a, b in zip(days, days[1:]):
            gap = _days(a, b)
            if gap > GAP_DAYS:
                flag("info", "quiet period", f"Nothing dated between {a} and {b} ({gap} days)",
                     "No emails, photos or dated documents in this period. Files from it may be missing from the drive, "
                     "or the work paused.")

        # A scanned PDF read thoroughly whose readers didn't agree on a number: the text has the likeliest reading,
        # but a person should look at the page ("p.2: 108.40 chosen; also read 108.48").
        for fid, doubts in sorted(self.pdf_doubts.items()):
            if fid not in self.files or not doubts:
                continue
            shown = "; ".join(f"p.{d.get('page')}: {d.get('chosen')} chosen, also read "
                              f"{' / '.join(str(o) for o in d.get('others') or [])}" for d in doubts[:5])
            flag("medium", "unsure reading",
                 f"{self.files[fid]['name']}: {len(doubts)} place{'s' if len(doubts) != 1 else ''} with a number the PDF "
                 "readers didn't agree on",
                 f"{shown}{'; ...' if len(doubts) > 5 else ''}. The text has the likeliest reading; look at the page "
                 "to be sure.", (), [fid])

        # Most urgent first; within a severity, grouped by kind, then alphabetical. A severity not in SEVERITY_ORDER
        # would raise KeyError here.
        checks.sort(key=lambda c: (SEVERITY_ORDER[c["severity"]], c["kind"], c["title"]))
        for i, c in enumerate(checks, start=1):
            c["id"] = f"c-{i}"
        # Tie checks to stories through shared reference ids (only checks with refs: conflicting amounts, no reply,
        # missing document). Not saved in intel_stories; used by STORIES.md.
        for s in stories:
            s["checks"] = [c["id"] for c in checks if set(c["refs"]) & set(s["refs"])]
        return checks

    def _save(self, edges, stories, checks) -> None:
        """Replace phase 2's tables with this run's edges, stories (with their steps) and checks.

        Args:
            edges: from _edges(); stories: from _stories(); checks: from _checks() (see their docstrings for shapes).

        Side effects:
            Drops and recreates intel_edges, intel_stories, intel_story_steps and intel_checks (SCHEMA), inserts the
            rows (lists and dicts as JSON text), commits, then sets meta "insights_built" to the current UTC time.
            All of it happens under the store's lock, so other threads using the same connection wait. Story steps
            are numbered from 1 in date order (the "position" column). intel_stories.files is the number of steps.
        """
        db = self.store.db
        with self.store.lock:
            db.executescript(SCHEMA)
            projectdb.ensure_indexes(db)   # the contract's indexes on these tables (story steps by story)
            # The big ones in committed batches (Store.insert_many), so other programs can write meanwhile.
            self.store.insert_many("INSERT INTO intel_edges VALUES (?, ?, ?, ?, ?, ?, ?)", (
                (e["src"], e["dst"], e["kind"], e["weight"], e["first_date"], e["last_date"], json.dumps(e["evidence"]))
                for e in edges))
            for s in stories:
                db.execute("INSERT INTO intel_stories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (s["id"], s["title"], s["subject"], json.dumps(s["refs"]), s["first_date"], s["last_date"],
                            len(s["steps"]), json.dumps(s["people"]), json.dumps(s["amounts"])))
                db.executemany("INSERT INTO intel_story_steps VALUES (?, ?, ?, ?, ?, ?, ?)", [
                    (s["id"], i, st["date"], st["file_id"], st["kind"], st["who"], st["what"])
                    for i, st in enumerate(s["steps"], start=1)])
            self.store.insert_many("INSERT INTO intel_checks VALUES (?, ?, ?, ?, ?, ?, ?)", (
                (c["id"], c["severity"], c["kind"], c["title"], c["detail"], json.dumps(c["refs"]), json.dumps(c["files"]))
                for c in checks))
            db.commit()
        self.store.set_meta("insights_built", now())


# Reference kinds without which the referring file is incomplete (a drawing without its xref, a workbook without its
# linked workbook). Kinds that are only mentions (a path written in an email, a hyperlink) are not in this set, so a
# missing target referred to only that way is medium, not high.
STRUCTURAL_REFS = {"xref", "linked image", "PDF underlay", "DWF underlay", "DGN underlay", "underlay",
                   "linked workbook", "linked object"}
# Background imagery: a linked image in one of the formats aerial photos and orthophoto tiles come in, or under a
# folder named for them (G:\\raster\\tiles\\..., G:\\Aerials\\...). A drawing's own linework is complete without it,
# so such a missing image is medium.
IMAGERY_EXTS = {".sid", ".ecw", ".jp2", ".tif", ".tiff"}
IMAGERY_FOLDER = re.compile(r"aerial|raster|imagery|ortho|\bdoqq?\b", re.I)


# A path on someone's own computer: their user folder (Desktop, Downloads, Documents...) or a temporary folder.
# A file there was never part of the job folder, so its absence says little about the copy.
OWN_COMPUTER = re.compile(r"^(?:[a-z]:\\users\\[^\\]+\\|[a-z]:\\(?:temp|tmp)\\|(?:\.\.\\)+(?:desktop|downloads)\\)", re.I)


# A file named for a transmittal or submittal by its spec-section number alone, at the start of its name:
# "334100-105.0_Signed 1180.pdf", "33 41 00-16 response.pdf". Six digits (the section), then the item number.
SECTION_NUMBERED = re.compile(r"^(\d{2}) ?(\d{2}) ?(\d{2})[-_ ](\d+(?:\.\d+)?)(?![\d])")


def numbered_document(name: str) -> set[str]:
    """The transmittal and submittal a file is named for by its spec-section number alone (SECTION_NUMBERED), as
    same_document values; empty for other names.

    >>> sorted(numbered_document("334100-105.0_Signed 1180.pdf"))
    ['Submittal 334100-105', 'Transmittal 334100-105']
    >>> numbered_document("1234-24-05-10.zip"), numbered_document("Plan 334100-105.pdf")
    (set(), set())
    """
    m = SECTION_NUMBERED.match(name)
    if not m:
        return set()
    number = "".join(m.group(1, 2, 3)) + "-" + m.group(4)
    return {same_document(f"{label} {number}") for label in ("Transmittal", "Submittal")}


def same_document(value: str) -> str:
    """A document reference as the "missing document" check compares it: without a trailing ".0", which some writers
    add to a transmittal or submittal number.

    >>> same_document("Transmittal 334100-156.0"), same_document("Transmittal 334100-156.1"), same_document("RFI 12")
    ('Transmittal 334100-156', 'Transmittal 334100-156.1', 'RFI 12')
    """
    return re.sub(r"\.0$", "", value)


def on_own_computer(path: str) -> bool:
    r"""True for a path on someone's own computer (OWN_COMPUTER).

    >>> on_own_computer(r"C:\Users\jsmith\Desktop\grid.dxf"), on_own_computer(r"..\Downloads\x.jpg")
    (True, True)
    >>> on_own_computer(r"P:\Jobs\1234\CAD\Base.dwg"), on_own_computer(r"C:\GLO\job.dc")
    (False, False)
    """
    return bool(OWN_COMPUTER.match(path.replace("/", "\\")))


# A path inside another company's ProjectWise: its working folder ("PW_WORKDIR:d0765432\Base.dwg") or the numbered
# folders ProjectWise copies each document to ("..\d0123456\Base.dwg", "..\dms12345\Base.dwg"). The file was
# never in this job's folder; whoever sent the drawing has it.
PROJECTWISE = re.compile(r"PW_WORKDIR:|(?:^|\\)(?:d\d{6,8}|dms\d{4,6})\\", re.I)


def in_projectwise(path: str) -> bool:
    r"""True for a path inside someone's ProjectWise (PROJECTWISE).

    >>> in_projectwise(r"PW_WORKDIR:d0765432\Base.dwg"), in_projectwise(r"..\dms12345\Base.dwg")
    (True, True)
    >>> in_projectwise(r"..\Xrefs\Base.dwg"), in_projectwise(r"P:\Jobs\1234\d2026\Base.dwg")
    (False, False)
    """
    return bool(PROJECTWISE.search(path.replace("/", "\\")))


def is_imagery(path: str) -> bool:
    """True for a path that looks like background imagery (IMAGERY_EXTS, or a folder matching IMAGERY_FOLDER)."""
    parts = path.replace("/", "\\").split("\\")
    return (Path(parts[-1]).suffix.lower() in IMAGERY_EXTS
            or any(IMAGERY_FOLDER.search(p) for p in parts[:-1]))


def missing_file_checks(groups: list[dict]) -> list[tuple[str, str, str, list[str]]]:
    """The 'missing file' checks, one per file name.

    groups: references.missing_targets(store), one per referenced path ({"original", "expected", "kinds", "by"}).
    The same file missing from a drawing and from its copy in a zip, or from a superseded copy, is one problem even
    though each copy expects it in a different folder, so the groups are merged by file name (case-insensitive).
    Returns [(severity, title, detail, file ids of the referring files)], most-referenced first:
      high    something structurally needs it (STRUCTURAL_REFS), unless every reference is a linked image of
              background imagery (is_imagery), which is medium;
      medium  only mentioned (path in text, hyperlink...), or background imagery;
    one level lower (high -> medium, medium -> info) when every way it is written is on someone's own computer
    (on_own_computer: their Desktop, Downloads...) or inside another company's ProjectWise (in_projectwise), a file
    that was never in the job folder; info when ProjectWise marks it deleted ("dms_deleted.<name>"), taken out on
    purpose.
    """
    by_name: dict[str, list[dict]] = defaultdict(list)
    for g in groups:
        # The file name alone (paths may use either slash).
        by_name[g["original"].replace("/", "\\").rsplit("\\", 1)[-1].lower()].append(g)
    out = []
    for same in by_name.values():
        name = same[0]["original"].replace("/", "\\").rsplit("\\", 1)[-1]
        kinds: Counter = Counter()
        for g in same:
            kinds.update(g["kinds"])
        users = list(dict.fromkeys(b["file_id"] for g in same for b in g["by"]))
        needed = bool(set(kinds) & STRUCTURAL_REFS)
        imagery = needed and set(kinds) == {"linked image"} and all(is_imagery(g["original"]) for g in same)
        # e.g. "xref ×3, path in text"
        kind_text = ", ".join(f"{k} ×{n}" if n > 1 else k for k, n in kinds.items())
        # Each way it's written, once (copies of a drawing write the same relative path but expect it in different
        # folders).
        ways = list({g["original"].lower(): g["original"] for g in same}.values())
        written = "; ".join(ways[:3]) + (f" and {len(ways) - 3} more" if len(ways) > 3 else "")
        expected = list(dict.fromkeys(g["expected"] for g in same if g["expected"]))
        own = all(on_own_computer(w) for w in ways)
        projectwise = not own and all(in_projectwise(w) for w in ways)
        deleted = name.lower().startswith("dms_deleted.")
        if projectwise:
            expected = []  # a folder of the sender's ProjectWise, not a place in this job's folder
        if deleted:
            effect = ". ProjectWise marks it deleted (its name starts with dms_deleted.): it was taken out on purpose."
        elif projectwise:
            effect = (". It was in the sending company's ProjectWise (a PW_WORKDIR or numbered working folder), never "
                      "in this job's folder: ask them for it if the drawing must be complete.")
        elif own:
            effect = (". It was on someone's own computer (their Desktop, Downloads or another personal folder), never "
                      "in the job folder.")
        elif imagery:
            effect = ". Background imagery (an aerial or raster tile): the drawings' own linework is complete without it."
        elif needed:
            effect = ". Files that use it are incomplete without it."
        else:
            effect = "."
        detail = (f"Referenced as {written} ({kind_text}) by {len(users)} file{'s' if len(users) != 1 else ''}"
                  + (f"; expected in this folder at {', '.join(expected[:3])}" if expected else "")
                  + effect + " It may still be at the original location, or under another name.")
        severity = "high" if needed and not imagery else "medium"
        if own or projectwise:
            severity = {"high": "medium", "medium": "info"}[severity]
        if deleted:
            severity = "info"
        out.append((severity, f"Referenced file not found: {name}", detail, users))
    out.sort(key=lambda c: -len(c[3]))
    return out


def _gap(a: tuple[int, int], b: tuple[int, int]) -> int:
    """Characters between two (start, end) spans of the same text; 0 when they touch or overlap."""
    return max(0, max(a[0], b[0]) - min(a[1], b[1]))


def _slug(value: str) -> str:
    """A reference value as the slug used in entity ids: "RFI 12" -> "rfi-12", "Field Order 3" -> "field-order-3".

    Lower case, every run of characters other than a-z and 0-9 becomes one "-", no leading/trailing "-", at most 80
    characters, and "x" if nothing is left. This must stay identical to intel._slug, because "docref:" + _slug(value)
    is used here to find the entity id intel.py gave the same reference.
    """
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:80] or "x"


def _days(a: str, b: str) -> int:
    """Days from date a to date b (negative if b is earlier), using the first 10 characters of each (YYYY-MM-DD).

    Returns 0 if either isn't a valid ISO date, so a bad date never triggers a check. e.g. _days("2023-01-31",
    "2023-03-01") -> 29.
    """
    try:
        return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days
    except ValueError:
        return 0


# --- pages -------------------------------------------------------------------------------------------------------------


class Pages:
    """Writes the human-readable output of phase 2 into a folder from an Insights instance that has been loaded.

    Files: STORIES.md, CHECKS.md (Markdown), edges.csv, stories.csv, checks.csv (UTF-8 with BOM, for Excel),
    graph.html and timeline.html (self-contained interactive pages). Every file is overwritten on each run.
    """

    def __init__(self, insights: Insights, dir: Path, linker: Linker):
        """Keep the built Insights (its files, entities, events... are read directly) and make the page stamp.

        The stamp (generation time in UTC, and that nothing here was checked by a person) heads the Markdown pages
        and is the footer of the HTML pages, so it is plain text (no Markdown) and names the step, not one command
        (it runs both from `analyze.py run` and `analyze.py intel`).
        """
        self.i = insights
        self.dir = dir
        self.linker = linker
        self.written: list[Path] = []
        self.stamp = (f"Found automatically on {now()} by Project Analyzer's connections step, from the extracted text; "
                      "not checked by a person. Rebuilt on every run.")

    def href(self, file_id: str) -> str:
        """file:/// URL of the file in the job folder (or of the file holding it); "" when unknown."""
        return self.linker.url(file_id) or ""

    def link(self, file_id: str) -> str:
        """A Markdown link to the file in the job folder, labelled with its path (links.Linker.md)."""
        return self.linker.md(file_id)

    def write(self, name: str, text: str) -> None:
        """Write text to <dir>\\<name> as UTF-8 (text mode: line breaks become CRLF on Windows)."""
        (self.dir / name).write_text(text, encoding="utf-8")
        self.written.append(self.dir / name)

    def write_all(self, edges, stories, checks) -> None:
        """Write every phase 2 output file. stories must already carry their "checks" lists (set by _checks)."""
        self.stories_md(stories, checks)
        self.checks_md(checks)
        self.csvs(edges, stories, checks)
        self.graph_html(edges)
        self.timeline_html(stories, checks)

    def stories_md(self, stories, checks) -> None:
        """Write STORIES.md: one section per story with two or more files, then a list of single-file references.

        Each section: "## RFI 12 → CO 4: <email subject>", a line with the number of files, date range and people,
        the distinct amounts mentioned (smallest first), any checks on its references as quotes, then the numbered
        steps: date (kind) **who**: "what (first 220 characters)" — link to the file.
        """
        by_id = {c["id"]: c for c in checks}
        lines = ["# Story lines", "", f"*{self.stamp}*", "",
                 "Each RFI, change order, submittal and other reference, followed from first mention to last. References "
                 "that appear in the same files or email threads are told as one story.", ""]
        # Stories are already sorted biggest first (by _stories), so the busiest issues lead the page.
        long = [s for s in stories if len(s["steps"]) > 1]
        for s in long:
            lines += [f"## {s['title']}" + (f": {s['subject']}" if s["subject"] else ""), "",
                      f"{len(s['steps'])} files, {s['first_date'] or '?'} to {s['last_date'] or '?'}"
                      + (f"; people: {', '.join(s['people'])}" if s["people"] else ""), ""]
            if s["amounts"]:
                # Distinct amounts only (a set of floats), so one amount repeated in five emails shows once.
                values = sorted({float(a["value"]) for a in s["amounts"]})
                lines += ["Amounts mentioned: " + ", ".join(f"${v:,.2f}" for v in values), ""]
            for cid in s["checks"]:
                lines += [f"> **Check ({by_id[cid]['severity']}):** {by_id[cid]['title']}. {by_id[cid]['detail']}", ""]
            for n, st in enumerate(s["steps"], start=1):
                who = f" **{st['who']}**:" if st["who"] else ""
                lines.append(f"{n}. {st['date'] or '(no date)'} ({st['kind']}){who} \"{st['what'][:220]}\" — {self.link(st['file_id'])}")
            lines.append("")
        # References seen in a single file: listed briefly at the end, one line each.
        single = [s for s in stories if len(s["steps"]) == 1]
        if single:
            lines += ["## Mentioned in one file only", ""]
            lines += [f"- {s['title']}: {self.link(s['steps'][0]['file_id'])}" for s in single]
        if not stories:
            lines.append("(no document references found)")
        self.write("STORIES.md", "\n".join(lines).rstrip() + "\n")

    def checks_md(self, checks) -> None:
        """Write CHECKS.md: checks grouped by severity (Needs attention / Worth checking / For information).

        Each check: "### title", then "*kind* — detail", then links to its first 10 files. Severities with no checks
        get no heading.
        """
        titles = {"high": "Needs attention", "medium": "Worth checking", "info": "For information"}
        lines = ["# Checks", "", f"*{self.stamp}*", "",
                 "Things in the files that look inconsistent or incomplete. Each is a lead to check against the files, "
                 "not a conclusion.", ""]
        for severity in ("high", "medium", "info"):
            # checks is already sorted by severity, kind, title, so each group keeps that order.
            group = [c for c in checks if c["severity"] == severity]
            if not group:
                continue
            lines += [f"## {titles[severity]} ({len(group)})", ""]
            for c in group:
                lines += [f"### {c['title']}", "", f"*{c['kind']}* — {c['detail']}", ""]
                if c["files"]:
                    lines.append("Files: " + "; ".join(self.link(f) for f in c["files"][:10]))
                    lines.append("")
        if not checks:
            lines.append("(nothing found)")
        self.write("CHECKS.md", "\n".join(lines).rstrip() + "\n")

    def csvs(self, edges, stories, checks) -> None:
        """Write edges.csv, stories.csv and checks.csv, the same data as the tables, with readable names added.

            edges.csv    from, to (file path or entity name), kind, weight, first_date, last_date, from_id, to_id
            stories.csv  one row per step: story, title, subject, position, date, kind, who, what, file, file_id
            checks.csv   check, severity, kind, title, detail, files (paths joined with "; ")
        """
        def table(name, header, rows):
            """Write one CSV (UTF-8 with BOM so Excel detects the encoding; newline="" as the csv module needs)."""
            self.written.append(self.dir / name)
            with open(self.dir / name, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(header)
                w.writerows(rows)

        # Readable label for a node id: "file:<id>" -> the file's path (n[5:] strips the "file:" prefix);
        # an entity id -> its name; anything unknown -> the id itself.
        label = lambda n: self.i.files[n[5:]]["path"] if n.startswith("file:") and n[5:] in self.i.files else self.i.name(n)  # noqa: E731
        table("edges.csv", ["from", "to", "kind", "weight", "first_date", "last_date", "from_id", "to_id"],
              [(label(e["src"]), label(e["dst"]), e["kind"], e["weight"], e["first_date"], e["last_date"], e["src"], e["dst"])
               for e in edges])
        table("stories.csv", ["story", "title", "subject", "position", "date", "kind", "who", "what", "file", "file_id"],
              [(s["id"], s["title"], s["subject"], n, st["date"], st["kind"], st["who"], st["what"],
                self.i.files[st["file_id"]]["path"], st["file_id"]) for s in stories for n, st in enumerate(s["steps"], start=1)])
        table("checks.csv", ["check", "severity", "kind", "title", "detail", "files"],
              [(c["id"], c["severity"], c["kind"], c["title"], c["detail"],
                "; ".join(self.i.files[f]["path"] for f in c["files"] if f in self.i.files)) for c in checks])

    # Interactive pages: plain HTML + JavaScript with the data embedded, so they open from disk with no internet.

    def _page(self, title: str, data: dict, body: str, script: str) -> str:
        """Fill PAGE_TEMPLATE: the page title, its body HTML, its data (as JSON) and its script.

        Args:
            title: text for <title>.
            data: anything json.dumps can encode; the page reads it back as the global DATA.
            body: HTML for the page's header controls and content (GRAPH_BODY / TIMELINE_BODY).
            script: the page's JavaScript (GRAPH_SCRIPT / TIMELINE_SCRIPT).

        Returns:
            The complete HTML document as a string.

        The JSON sits inside a <script> element, so any "</" in it (e.g. "</script>" in an email snippet) is written
        as "<\\/": the browser would otherwise end the script element there. "\\/" is a valid JSON escape for "/", so
        JSON.parse reads the text back unchanged. ensure_ascii=False keeps accented names readable and the file
        smaller. Placeholders are replaced in order, so text inside DATA that happened to contain "{{SCRIPT}}" or
        "{{STAMP}}" would be replaced as well (not expected in real files).
        """
        payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
        return (PAGE_TEMPLATE.replace("{{TITLE}}", title).replace("{{BODY}}", body)
                .replace("{{DATA}}", payload).replace("{{SCRIPT}}", script).replace("{{STAMP}}", self.stamp))

    def graph_html(self, edges) -> None:
        """Write graph.html, the interactive map of who and what is connected.

        Args:
            edges: from Insights._edges(); only "emailed" and "together" edges between shown entities are used
                (file-to-file edges would swamp the picture; they are in edges.csv).

        Embedded data (DATA in the page; see the comment above GRAPH_SCRIPT for how it is used):
            {"nodes": [{"id": entity id, "label": name, "type": "person" | "org" | ..., "files": number of files,
                        "first": first date, "last": last date, "aliases": [up to 12 other spellings],
                        "links": [[path, href, date], ... up to 40 files, undated first, then oldest first]}],
             "links": [{"s": src id, "t": dst id, "k": "emailed" | "together", "w": weight}],
             "colors": TYPE_COLORS}

        Only the 400 entities that appear in the most files are shown: more dots than that make the layout slow (the
        simulation compares every pair of dots) and unreadable.
        """
        ents = sorted(self.i.entities.values(), key=lambda e: -e["files"])[:400]
        keep = {e["id"] for e in ents}
        nodes = []
        for e in ents:
            # The entity's files by date ("" for undated, so those come first), for the side panel's file list. Ties by
            # id: the list is cut at 40, so otherwise which files make it would change from run to run.
            files = sorted(self.i.entity_files.get(e["id"], ()),
                           key=lambda f: (self.i.files.get(f, {}).get("date") or "", f))
            nodes.append({"id": e["id"], "label": e["name"], "type": e["type"], "files": e["files"],
                          "first": e["first_date"], "last": e["last_date"],
                          "aliases": [a for a in e["aliases"] if a != e["name"]][:12],
                          "links": [[self.i.files[f]["path"], self.href(f), self.i.files[f]["date"]]
                                    for f in files[:40] if f in self.i.files]})
        # Short keys (s, t, k, w) keep the embedded JSON small; both ends must be among the shown entities.
        links = [{"s": e["src"], "t": e["dst"], "k": e["kind"], "w": e["weight"]}
                 for e in edges if e["src"] in keep and e["dst"] in keep and e["kind"] in ("emailed", "together")]
        data = {"nodes": nodes, "links": links, "colors": TYPE_COLORS}
        self.write("graph.html", self._page("Project connections", data, GRAPH_BODY, GRAPH_SCRIPT))

    def timeline_html(self, stories, checks) -> None:
        """Write timeline.html, the filterable timeline of every dated event, with a per-month histogram.

        Args:
            stories: from _stories(); stories with 2+ files become entries of the "focus" drop-down.
            checks: from _checks(); high and medium ones are shown at the top of the page.

        Embedded data (DATA in the page; see the comment above TIMELINE_SCRIPT):
            {"base": the job folder's file:/// address ending in "/" ("" when unknown),
             "files": [each file once: its path when its link is "base" plus the path written as links.Linker does,
                       else [path, file:/// link]]: events and filters point at it by its position,
             "events": [{"d": "YYYY-MM-DD" or "YYYY-MM", "k": "email" | "photo" | "document" | "mentioned" |
                         "modified", "c": "high" | "medium" | "low", "t": title (for "mentioned": the passage, at
                         most TITLE_CHARS; left out when it is only EVENT_TITLES' label and the file's name), "f": the
                         file's position in "files", "w": location in the file (left out when there is none)}],
             "filters": [{"id": story or entity id, "label": "Story: RFI 12 → CO 4" or "Person: Robin Lee",
                          "files": [sorted positions in "files"]}],
             "checks": [{"s": severity, "t": title, "d": detail}]}
        The page puts each event's path and URL back from "files" when it loads.

        Events keep intel_events' order (by date, then confidence high first). Dates written in text ("mentioned")
        can run to hundreds of thousands on a big job, so only the first 20,000 (the earliest, given that order)
        are embedded; the other kinds are always all included.
        """
        events = []
        mentioned = 0
        # Each file once, events and filters refer to it by its position: its path when its link is the job folder's
        # address ("base") plus the path (the page builds it, as links.Linker does), else [path, link].
        files: list = []
        position: dict[str, int] = {}
        root = self.linker.root
        base = ("file:///" + urllib.parse.quote(Path(root).as_posix().rstrip("/"), safe="/:") + "/") if root else ""

        def at(fid: str) -> int:
            """The position of file `fid` in the page's list of files, adding it the first time: its path alone when its
            link is the job folder's address plus the path (the page rebuilds that), else [path, link]."""
            if fid not in position:
                position[fid] = len(files)
                path, href = self.i.files.get(fid, {}).get("path", ""), self.href(fid)
                top = path.split("::")[0]
                built = base + "/".join(urllib.parse.quote(seg, safe="") for seg in top.split("\\")) if base else None
                files.append(path if href == built else [path, href])
            return position[fid]

        for e in self.i.events:
            if e["kind"] == "mentioned":
                mentioned += 1
                if mentioned > 20000:
                    continue
            title = e["title"] or ""
            f = at(e["file_id"])
            path = files[f] if isinstance(files[f], str) else files[f][0]
            # "Photo taken: IMG_1234.jpeg": the page puts the title back from the kind and the file's name.
            if e["kind"] in EVENT_TITLES and title == EVENT_TITLES[e["kind"]] + re.split(r"[\\/]", path.split("::")[-1])[-1]:
                title = ""
            event = {"d": e["date"], "k": e["kind"], "c": e["confidence"], "f": f}
            if title:
                event["t"] = title if len(title) <= TITLE_CHARS else title[:TITLE_CHARS - 1] + "…"
            if e["location"]:
                event["w"] = e["location"]
            events.append(event)
        # Positions as a sorted list (JSON has no sets; the page turns the list back into a Set when it filters). Taken
        # in sorted order because at() gives a new file the next position, so a set's order would renumber the files.
        files_of = lambda fids: sorted(at(f) for f in sorted(fids))  # noqa: E731
        filters = [{"id": s["id"], "label": f"Story: {s['title']}", "files": files_of({st['file_id'] for st in s['steps']})}
                   for s in stories if len(s["steps"]) > 1]
        # Then the 300 entities that appear in the most files ("Person: Robin Lee", "Docref: RFI 12"...).
        top = sorted(self.i.entities.values(), key=lambda e: -e["files"])[:300]
        filters += [{"id": e["id"], "label": f"{e['type'].title()}: {e['name']}",
                     "files": files_of(self.i.entity_files.get(e["id"], ()))} for e in top]
        data = {"base": base, "files": files, "events": events, "filters": filters,
                "checks": [{"s": c["severity"], "t": c["title"], "d": c["detail"]} for c in checks]}
        self.write("timeline.html", self._page("Project timeline", data, TIMELINE_BODY, TIMELINE_SCRIPT))


# --- page templates ------------------------------------------------------------------------------------------------
#
# PAGE_TEMPLATE: the HTML skeleton shared by graph.html and timeline.html. Pages._page() fills five placeholders by
# plain text replacement (not a template engine, so no escaping happens; the values are trusted constants except DATA,
# which is JSON made safe for a <script> element):
#     {{TITLE}}   the <title> text ("Project connections" / "Project timeline")
#     {{BODY}}    the page-specific header controls, extra <style> and content (GRAPH_BODY / TIMELINE_BODY)
#     {{STAMP}}   the "found automatically on ..." line, shown in the <footer>
#     {{DATA}}    the embedded data as JSON, inside <script id="data" type="application/json">. A script element of
#                 that type is not executed by the browser; it is just a safe place to keep text
#     {{SCRIPT}}  the page-specific JavaScript (GRAPH_SCRIPT / TIMELINE_SCRIPT)
# Structure: <head> with the shared CSS, then <body>: BODY, footer, the data element, and one inline <script> that
# first defines two globals for the page script and then runs it:
#     DATA     the parsed JSON (JSON.parse of the data element's text)
#     esc(s)   HTML-escapes a value (& < > " become entities; null/undefined become "") before it is put into
#              innerHTML, so names and passages from the files can't inject markup
# CSS: colours are CSS variables on :root (--bg, --panel, --text, --muted, --line, --accent, and --high / --medium /
# --info for check severities), with a dark set under @media (prefers-color-scheme: dark), so the page follows the
# system's light/dark setting. Shared styles: the header bar (flex row that wraps on narrow screens), search boxes and
# selects, checkbox labels (label.chk), .muted text, links and the footer.
# Offline: there are no external files at all (no CDN scripts, web fonts or images; system-ui font), so the page
# works from a USB stick or a network share with no internet. Links open the job's own files (file:/// URLs) in a new
# tab, as long as the job folder's drive is attached.
PAGE_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title>
<style>
:root { --bg:#f7f7f5; --panel:#ffffff; --text:#1f2328; --muted:#5b6370; --line:#d9dce1; --accent:#2563eb;
        --high:#b42318; --medium:#b54708; --info:#475467; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#16181d; --panel:#1f2229; --text:#e6e8eb; --muted:#9aa3ae; --line:#353a44; --accent:#6ea0ff;
          --high:#f97066; --medium:#fdb022; --info:#98a2b3; }
}
* { box-sizing: border-box; }
body { margin:0; font:14px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; background:var(--bg); color:var(--text); }
header { padding:12px 16px; border-bottom:1px solid var(--line); background:var(--panel); display:flex; gap:12px;
         flex-wrap:wrap; align-items:center; }
header h1 { font-size:16px; margin:0 12px 0 0; }
input[type=search], select { font:inherit; padding:5px 8px; border:1px solid var(--line); border-radius:6px;
         background:var(--bg); color:var(--text); min-width:200px; }
label.chk { display:inline-flex; gap:4px; align-items:center; color:var(--muted); cursor:pointer; }
.muted { color:var(--muted); }
a { color:var(--accent); }
footer { padding:8px 16px; color:var(--muted); font-size:12px; }
</style>
</head>
<body>
{{BODY}}
<footer>{{STAMP}}</footer>
<script id="data" type="application/json">{{DATA}}</script>
<script>
const DATA = JSON.parse(document.getElementById('data').textContent);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
{{SCRIPT}}
</script>
</body>
</html>
"""

# GRAPH_BODY: the visible part of graph.html (goes into {{BODY}}).
#     <header>  title; #q search box (find a person, place, RFI...); #types, an empty <span> that GRAPH_SCRIPT fills
#               with one checkbox per entity type present (with its colour dot); #kEmailed and #kTogether checkboxes
#               to show/hide each link kind; #minw range slider 1-10 ("min shared files": hides "together" links with
#               a lower weight) with #minwv showing its current value.
#     <style>   #wrap is a two-column grid: the canvas #c (fills the space; height = window height minus 110px left for
#               the header and footer, at least 420px) and the side panel #side (340px, scrolls). Below 760px wide
#               the columns stack: canvas 60% of the screen height, panel under it. .dot is the small coloured
#               circle used in labels.
#     content   <canvas id="c"> where the graph is drawn; <div id="side"> with usage help until a dot is clicked.
GRAPH_BODY = """
<header>
  <h1>Project connections</h1>
  <input type="search" id="q" placeholder="Find a person, place, RFI, sheet...">
  <span id="types"></span>
  <label class="chk"><input type="checkbox" id="kEmailed" checked> emailed</label>
  <label class="chk"><input type="checkbox" id="kTogether" checked> appear together</label>
  <label class="chk">min shared files <input type="range" id="minw" min="1" max="10" value="1"><span id="minwv">1</span></label>
</header>
<style>
#wrap { display:grid; grid-template-columns: 1fr 340px; height: calc(100vh - 110px); min-height:420px; }
#c { width:100%; height:100%; display:block; cursor:grab; }
#side { border-left:1px solid var(--line); background:var(--panel); padding:12px 14px; overflow:auto; }
#side h2 { font-size:16px; margin:0 0 4px; }
#side ul { padding-left:18px; margin:6px 0 12px; }
.dot { display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:4px; vertical-align:middle; }
@media (max-width: 760px) { #wrap { grid-template-columns: 1fr; height:auto; } #c { height:60vh; } #side { border-left:0; border-top:1px solid var(--line); } }
</style>
<div id="wrap"><canvas id="c"></canvas><div id="side"><p class="muted">Click a dot to see who or what it is, its files and its
connections. Drag dots to rearrange, drag the background to move, scroll to zoom. Bigger dots appear in more files.</p></div></div>
"""

# GRAPH_SCRIPT: the JavaScript of graph.html (goes into {{SCRIPT}}; a raw string so the backslashes in it stay as
# written). It draws the entities as dots on a <canvas> and lays them out with a small force-directed simulation,
# written out by hand so the page needs no library.
#
# Data it reads: DATA.nodes, DATA.links, DATA.colors (shape documented in Pages.graph_html).
#
# Set-up (top of the script):
#     nodes    copies of DATA.nodes with a position (x, y), a velocity (vx, vy) and a radius r. Start positions lie on
#              a "sunflower" spiral (angle i * 2.399 rad, the golden angle; distance 40 + 6 * sqrt(i)), which spreads
#              the dots evenly without randomness, so the layout is the same every time the page opens. The radius
#              grows with the square root of the number of files (4 + 2.2 * sqrt(files), at most 24), so area roughly
#              follows how often the entity appears.
#     byId     {id: node}; links: DATA.links whose both ends exist, with direct references a / b to the two nodes.
#     typeOn   {type: shown?}; one checkbox per type is added to #types; changing one updates typeOn and reheats.
#     view     {x, y, k}: pan offset in screen pixels from the canvas centre, and zoom factor.
#     state    selected (the clicked node or null), query (lower-case search text), alpha (the simulation's
#              "temperature": how much the dots still move), W / H (canvas size in CSS pixels).
#
# Functions:
#     visibleNode(n)  its type's checkbox is ticked.
#     visibleLink(l)  both ends visible, its kind's checkbox ticked, and for "together" links a weight of at least
#                     the slider value. (Any kind other than "emailed" follows the "appear together" checkbox.)
#     resize()        sizes the canvas to its on-screen box, times devicePixelRatio, so lines stay sharp on high-DPI
#                     screens; drawing then uses CSS pixels through setTransform.
#     heat()          raises alpha to at least 0.5 so the layout starts moving again after a change (filter, drag).
#     step()          one tick of the force simulation, over visible nodes only:
#                     - repulsion: every pair of dots pushes apart with force 2600 / distance^2 (like charges);
#                       pairs more than 400px apart (distance^2 > 160000) are skipped to save time. This is the
#                       O(n^2) part, which is why the page shows at most 400 dots.
#                     - springs: each visible link pulls (or pushes) its two ends toward a distance of 120px, with
#                       stiffness 0.015 times min(3, 1 + ln(weight)): stronger links hold tighter, capped at 3x.
#                     - gravity: every dot is pulled gently toward the centre (0.003 x position), so separate
#                       clusters don't drift off screen.
#                     - motion: velocity is added to position, then damped (x 0.6 per tick, heavy friction so the
#                       layout settles instead of oscillating). The dot being dragged is left where the pointer is.
#                     All forces are multiplied by alpha, which shrinks by 1.5% per tick (x 0.985): the layout
#                     "cools" and stops.
#     neighbors(n)    the visible links touching n.
#     draw()          clears and redraws everything each frame, in world coordinates (translate to the canvas centre
#                     plus pan, scale by zoom). Colours for lines and text are read from the CSS variables each frame,
#                     so a light/dark switch applies at once. Links: grey (--line), or the selected dot's colour when
#                     they touch it (others fade to 25%); width grows with log(weight); "emailed" links are dashed.
#                     Dots: type colour; faded when something is selected and they aren't it or its neighbour, or when
#                     a search is typed and they don't match (name or alias contains the text); the selected dot and
#                     matches get an outline. Labels are drawn only when they won't clutter: 60 dots or fewer in all,
#                     big dots (r > 9), the selected dot, its neighbours, search matches, or zoomed in past 1.6x.
#                     Line widths and font size are divided by the zoom so they look the same at any zoom.
#     loop()          the animation loop (requestAnimationFrame): runs step() while alpha > 0.02, and draws every
#                     frame (also when the layout is still, so highlights follow the controls immediately).
#     toWorld(px, py) screen position in the canvas -> world (layout) coordinates, undoing pan and zoom.
#     hit(px, py)     the visible dot under the pointer: the nearest one whose centre is within its radius + 3px.
#     select(n)       makes n the selected dot (null clears it) and fills the side panel: name with colour dot, type,
#                     number of files, date range, other spellings; "Connections": one line per connected entity
#                     (all links to it merged: "together in 3 files · emailed them 5× · emailed by them 2×"), sorted by
#                     total weight, first 40, each clickable; "Files": the up to 40 files embedded for the node
#                     (links to the files in the job folder, opened in a new tab), plus "… N more: analyze.py find" if the
#                     entity has more files than were embedded.
#     fit()           zooms (0.15x to 2.5x) and pans so all visible dots fit in the canvas, with some margin.
#
# Pointer and keyboard:
#     pointerdown on a dot starts dragging it; on empty space starts panning. pointermove moves the dragged dot (and
#     reheats, so its neighbours follow) or pans the view; any movement at all marks the gesture as a drag, not a
#     click. pointerup without movement selects the dot under it, or clears the selection on empty space. The wheel
#     zooms by 15% per notch between 0.15x and 6x, keeping the point under the cursor fixed. Clicking a connection in
#     the side panel selects that entity. Typing in the search box highlights matches as you type; Enter selects the
#     first visible match and centres the view on it. The kind checkboxes and the slider update the slider's number and
#     reheat the layout.
#
# Start-up: size the canvas, run 400 simulation steps at once before anything is shown (so the page opens on a
# settled layout instead of an explosion of dots; alpha falls from 1 to about 0.002), then set alpha to 0.2 so it
# eases into place on screen, fit the view, and start the loop. Window resizes re-size the canvas (the view is not
# re-fitted).
GRAPH_SCRIPT = r"""
const canvas = document.getElementById('c'), ctx = canvas.getContext('2d'), side = document.getElementById('side');
const kEmailed = document.getElementById('kEmailed'), kTogether = document.getElementById('kTogether');
const minw = document.getElementById('minw'), minwv = document.getElementById('minwv');
const nodes = DATA.nodes.map((n, i) => ({...n, x: Math.cos(i * 2.399) * (40 + 6 * Math.sqrt(i)) , y: Math.sin(i * 2.399) * (40 + 6 * Math.sqrt(i)), vx: 0, vy: 0,
  r: Math.min(24, 4 + 2.2 * Math.sqrt(n.files || 1))}));
const byId = Object.fromEntries(nodes.map(n => [n.id, n]));
const links = DATA.links.filter(l => byId[l.s] && byId[l.t]).map(l => ({...l, a: byId[l.s], b: byId[l.t]}));
const typeOn = {}; const typesEl = document.getElementById('types');
[...new Set(nodes.map(n => n.type))].forEach(t => { typeOn[t] = true;
  typesEl.insertAdjacentHTML('beforeend', `<label class="chk"><input type="checkbox" data-t="${t}" checked><span class="dot" style="background:${DATA.colors[t] || '#888'}"></span>${t}</label> `); });
typesEl.addEventListener('change', e => { typeOn[e.target.dataset.t] = e.target.checked; heat(); });
let view = {x: 0, y: 0, k: 1}, selected = null, query = '', alpha = 1, W = 0, H = 0;
const visibleNode = n => typeOn[n.type];
const visibleLink = l => visibleNode(l.a) && visibleNode(l.b) && (l.k === 'emailed' ? kEmailed.checked : kTogether.checked) && (l.k !== 'together' || l.w >= +minw.value);
function resize() { const r = canvas.getBoundingClientRect(), d = devicePixelRatio || 1; W = r.width; H = r.height; canvas.width = W * d; canvas.height = H * d; ctx.setTransform(d, 0, 0, d, 0, 0); }
function heat() { alpha = Math.max(alpha, 0.5); }
function step() {
  const vis = nodes.filter(visibleNode);
  for (let i = 0; i < vis.length; i++) for (let j = i + 1; j < vis.length; j++) {
    const a = vis[i], b = vis[j]; let dx = b.x - a.x, dy = b.y - a.y, d2 = dx * dx + dy * dy || 0.01;
    if (d2 > 160000) continue; const f = 2600 / d2 * alpha, d = Math.sqrt(d2); dx /= d; dy /= d;
    a.vx -= dx * f; a.vy -= dy * f; b.vx += dx * f; b.vy += dy * f; }
  for (const l of links) { if (!visibleLink(l)) continue; const a = l.a, b = l.b; const dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) || 1;
    const f = (d - 120) * 0.015 * alpha * Math.min(3, 1 + Math.log(l.w)); a.vx += dx / d * f; a.vy += dy / d * f; b.vx -= dx / d * f; b.vy -= dy / d * f; }
  for (const n of vis) { if (n === drag) continue; n.vx -= n.x * 0.003 * alpha; n.vy -= n.y * 0.003 * alpha; n.x += n.vx; n.y += n.vy; n.vx *= 0.6; n.vy *= 0.6; }
  alpha *= 0.985;
}
function neighbors(n) { return links.filter(l => visibleLink(l) && (l.a === n || l.b === n)); }
function draw() {
  ctx.clearRect(0, 0, W, H); ctx.save(); ctx.translate(W / 2 + view.x, H / 2 + view.y); ctx.scale(view.k, view.k);
  const css = getComputedStyle(document.documentElement), line = css.getPropertyValue('--line'), text = css.getPropertyValue('--text');
  const near = selected ? new Set(neighbors(selected).flatMap(l => [l.a, l.b])) : null;
  for (const l of links) { if (!visibleLink(l)) continue; const hot = selected && (l.a === selected || l.b === selected);
    ctx.strokeStyle = hot ? (DATA.colors[selected.type] || '#888') : line; ctx.globalAlpha = selected && !hot ? 0.25 : 0.9;
    ctx.lineWidth = Math.min(5, 0.6 + Math.log(1 + l.w)) / view.k * (hot ? 1.6 : 1); if (l.k === 'emailed') ctx.setLineDash([4 / view.k, 3 / view.k]); else ctx.setLineDash([]);
    ctx.beginPath(); ctx.moveTo(l.a.x, l.a.y); ctx.lineTo(l.b.x, l.b.y); ctx.stroke(); }
  ctx.setLineDash([]);
  for (const n of nodes) { if (!visibleNode(n)) continue; const match = query && (n.label.toLowerCase().includes(query) || n.aliases.some(a => a.toLowerCase().includes(query)));
    ctx.globalAlpha = (near && !near.has(n) && n !== selected) || (query && !match) ? 0.25 : 1;
    ctx.fillStyle = DATA.colors[n.type] || '#888'; ctx.beginPath(); ctx.arc(n.x, n.y, n.r, 0, 7); ctx.fill();
    if (n === selected || match) { ctx.lineWidth = 3 / view.k; ctx.strokeStyle = text; ctx.stroke(); }
    if (nodes.length <= 60 || n.r > 9 || n === selected || match || (near && near.has(n)) || view.k > 1.6) { ctx.fillStyle = text; ctx.font = `${12 / view.k}px system-ui, sans-serif`; ctx.fillText(n.label, n.x + n.r + 3 / view.k, n.y + 4 / view.k); } }
  ctx.restore(); ctx.globalAlpha = 1;
}
function loop() { if (alpha > 0.02) step(); draw(); requestAnimationFrame(loop); }
const toWorld = (px, py) => [(px - W / 2 - view.x) / view.k, (py - H / 2 - view.y) / view.k];
function hit(px, py) { const [x, y] = toWorld(px, py); let best = null; for (const n of nodes) { if (!visibleNode(n)) continue; const d = Math.hypot(n.x - x, n.y - y); if (d <= n.r + 3 / view.k && (!best || d < best.d)) best = {n, d}; } return best && best.n; }
let drag = null, pan = null, moved = false;
canvas.addEventListener('pointerdown', e => { const r = canvas.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top; drag = hit(px, py); moved = false;
  if (!drag) pan = {x: e.clientX - view.x, y: e.clientY - view.y}; canvas.setPointerCapture(e.pointerId); });
canvas.addEventListener('pointermove', e => { moved = true; if (drag) { const r = canvas.getBoundingClientRect(); [drag.x, drag.y] = toWorld(e.clientX - r.left, e.clientY - r.top); drag.vx = drag.vy = 0; heat(); }
  else if (pan) { view.x = e.clientX - pan.x; view.y = e.clientY - pan.y; } });
canvas.addEventListener('pointerup', e => { if (drag && !moved) select(drag); else if (!drag && !moved) select(null); drag = null; pan = null; });
canvas.addEventListener('wheel', e => { e.preventDefault(); const r = canvas.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top, [wx, wy] = toWorld(px, py);
  view.k = Math.min(6, Math.max(0.15, view.k * (e.deltaY < 0 ? 1.15 : 1 / 1.15))); view.x = px - W / 2 - wx * view.k; view.y = py - H / 2 - wy * view.k; }, {passive: false});
function select(n) { selected = n; if (!n) { side.innerHTML = '<p class="muted">Click a dot to see its files and connections.</p>'; return; }
  // One line per connected person or thing, with every way they're connected.
  const per = new Map();
  for (const l of neighbors(n)) { const o = l.a === n ? l.b : l.a, e = per.get(o) || {o, score: 0, parts: []};
    e.score += l.w; e.parts.push(l.k === 'together' ? `together in ${l.w} file${l.w === 1 ? '' : 's'}` : (l.a === n ? `emailed them ${l.w}×` : `emailed by them ${l.w}×`)); per.set(o, e); }
  const nb = [...per.values()].sort((a, b) => b.score - a.score);
  side.innerHTML = `<h2><span class="dot" style="background:${DATA.colors[n.type]}"></span>${esc(n.label)}</h2>
    <div class="muted">${esc(n.type)} · ${n.files} file${n.files === 1 ? '' : 's'} · ${esc(n.first || '?')} to ${esc(n.last || '?')}</div>
    ${n.aliases.length ? `<p>Also written: ${n.aliases.map(esc).join(', ')}</p>` : ''}
    <h3>Connections (${nb.length})</h3><ul>${nb.slice(0, 40).map(({o, parts}) =>
      `<li><a href="#" data-id="${esc(o.id)}">${esc(o.label)}</a> <span class="muted">${parts.join(' · ')}</span></li>`).join('')}</ul>
    <h3>Files</h3><ul>${n.links.map(([p, h, d]) => `<li><a href="${esc(h)}" target="_blank">${esc(p)}</a> <span class="muted">${esc(d || '')}</span></li>`).join('')}</ul>
    ${n.files > n.links.length ? `<p class="muted">… ${n.files - n.links.length} more: analyze.py find</p>` : ''}`; }
side.addEventListener('click', e => { const id = e.target.dataset && e.target.dataset.id; if (id) { e.preventDefault(); select(byId[id]); } });
const q = document.getElementById('q');
q.addEventListener('input', () => { query = q.value.trim().toLowerCase(); });
q.addEventListener('keydown', e => { if (e.key === 'Enter') { const m = nodes.find(n => visibleNode(n) && (n.label.toLowerCase().includes(query) || n.aliases.some(a => a.toLowerCase().includes(query)))); if (m) { select(m); view.x = -m.x * view.k; view.y = -m.y * view.k; } } });
[kEmailed, kTogether, minw].forEach(el => el.addEventListener('input', () => { minwv.textContent = minw.value; heat(); }));
function fit() { const vis = nodes.filter(visibleNode); if (!vis.length) return;
  const xs = vis.map(n => n.x), ys = vis.map(n => n.y), x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  view.k = Math.min(2.5, Math.max(0.15, Math.min(W / (x1 - x0 + 160), H / (y1 - y0 + 120))));
  view.x = -(x0 + x1) / 2 * view.k; view.y = -(y0 + y1) / 2 * view.k; }
addEventListener('resize', resize); resize(); for (let i = 0; i < 400; i++) step(); alpha = 0.2; fit(); loop();
"""

# TIMELINE_BODY: the visible part of timeline.html (goes into {{BODY}}).
#     <header>  title; #q text filter (matches event text and file path); #focus drop-down ("Everything", then one
#               option per story / top entity from DATA.filters, added by TIMELINE_SCRIPT); #conf and #kinds, empty
#               spans that TIMELINE_SCRIPT fills with confidence (high / medium / low) and kind checkboxes.
#     <style>   centred column (max 1100px); #hist bar chart 90px high (bars use the accent colour, clickable);
#               .check boxes with a coloured left border by severity; h2 = month, h3 = day; .ev rows are a grid of a
#               88px badge (event kind) and the text; #more button.
#     <main>    #checks (high/medium checks), svg#hist (events per month), #count (number of matching events),
#               #list (the events), #more ("Show more", hidden until there are more events than shown).
TIMELINE_BODY = """
<header>
  <h1>Project timeline</h1>
  <input type="search" id="q" placeholder="Filter text...">
  <select id="focus"><option value="">Everything</option></select>
  <span id="conf"></span>
  <span id="kinds"></span>
</header>
<style>
main { max-width: 1100px; margin: 0 auto; padding: 12px 16px; }
#hist { width:100%; height:90px; display:block; margin: 4px 0 8px; }
#hist rect { fill: var(--accent); opacity: .75; cursor: pointer; } #hist rect:hover { opacity: 1; }
#checks { margin: 8px 0 16px; }
.check { border-left: 3px solid var(--info); padding: 4px 10px; margin: 6px 0; background: var(--panel); }
.check.high { border-color: var(--high); } .check.medium { border-color: var(--medium); }
h2 { font-size: 15px; margin: 18px 0 6px; padding-top: 6px; border-top: 1px solid var(--line); }
h3 { font-size: 13px; margin: 10px 0 4px; color: var(--muted); }
.ev { display: grid; grid-template-columns: 88px 1fr; gap: 8px; padding: 3px 0; }
.badge { font-size: 11px; padding: 1px 6px; border-radius: 10px; border: 1px solid var(--line); color: var(--muted); text-align:center; height: fit-content; }
.badge.high { color: var(--text); border-color: var(--accent); }
.ev .src { color: var(--muted); font-size: 12px; }
#more { margin: 12px 0; font: inherit; padding: 6px 12px; border-radius: 6px; border: 1px solid var(--line); background: var(--panel); color: var(--text); cursor: pointer; }
</style>
<main>
  <div id="checks"></div>
  <svg id="hist" role="img" aria-label="Events per month"></svg>
  <div class="muted" id="count"></div>
  <div id="list"></div>
  <button id="more" hidden>Show more</button>
</main>
"""

# TIMELINE_SCRIPT: the JavaScript of timeline.html (goes into {{SCRIPT}}; raw string). It filters the embedded events
# and redraws a histogram and a list on every change; no library, no network.
#
# Data it reads: DATA.events, DATA.filters, DATA.checks (shape documented in Pages.timeline_html).
#
# Set-up:
#     KINDS / CONF  the event kinds (email, photo, document, the four change kinds, mentioned, modified, plus any other
#                   kind the embedded events have) and confidences (high, medium, low).
#     on            {k: {kind: shown?}, c: {confidence: shown?}}. Everything is on except "modified": file modified
#                   dates are low-confidence (they change when a file is re-saved) and would crowd the list.
#     box(...)      builds one checkbox label carrying data-g (group "k" or "c") and data-v (the value), so a single
#                   listener can handle all of them; the #conf and #kinds spans are filled with these.
#     #focus        gets one option per DATA.filters entry, "label (number of files)"; the option value is the index.
#     #checks       shows every non-"info" check (title in bold, detail muted, border coloured by severity), plus a
#                   note pointing to CHECKS.md for the full list (plain text, not a link).
#     limit         how many matching events the list shows (1,500 at a time) so a big job doesn't freeze the page.
#
# Functions:
#     filtered()    the events that pass every filter: kind and confidence ticked, the event's file is in the chosen
#                   focus (story or entity file list, turned into a Set for fast lookups), and the search text (lower
#                   case) appears in the event text or file path. Keeps DATA.events' order (by date).
#     render()      redraws everything from filtered():
#                   - the count ("12,345 events");
#                   - the histogram: events per month ("YYYY-MM" from each date; month-only dates count too), with
#                     every month from the first to the last included, empty ones too, so quiet periods show as gaps
#                     (at most 600 months = 50 years, a guard against a stray far-off date). Bar width = SVG width /
#                     months; height proportional to the busiest month (at least 2px); each bar has a hover tooltip
#                     "YYYY-MM: n" and data-m for clicks; the first and last month are written under the axis;
#                   - the list: the first `limit` events, with a month heading (h2, id "m-YYYY-MM", the scroll target
#                     for histogram clicks) and a day heading (h3; "(month only)" for dates known only to the month).
#                     Each event: a kind badge; its text (a "mentioned" event's text is the passage, shown in quotes);
#                     then a link to the file in the job folder (new tab), the location in the file if known, and the
#                     confidence. "No events match." when nothing passes;
#                   - the "Show more" button, visible only when more events match than are shown.
#
# Events and behaviour:
#     Any input inside the header (search typing, focus change, a checkbox) updates `on` if it was a checkbox, resets
#     the list to 1,500 events and re-renders. Clicking a histogram bar scrolls smoothly to that month's heading (only
#     if that month is within the events currently listed; otherwise nothing happens). "Show more" adds 1,500 events.
#     Resizing the window re-renders, so the histogram matches the new width. render() runs once at load.
TIMELINE_SCRIPT = r"""
// Each event's file path, link and title, from DATA.files (each file stored once: its path, whose link is
// DATA.base plus the path as links.Linker writes it, or [path, link]) and EVENT_TITLES (insights.py).
const TITLED = {photo: 'Photo taken: ', document: 'Document dated (in its properties): ', modified: 'File last modified: '};
const enc = s => encodeURIComponent(s).replace(/[!'()*]/g, c => '%' + c.charCodeAt(0).toString(16).toUpperCase());
DATA.events.forEach(e => {
  const f = DATA.files[e.f] ?? '';
  const [p, h] = Array.isArray(f) ? f : [f, DATA.base ? DATA.base + f.split('::')[0].split('\\').map(enc).join('/') : ''];
  e.p = p; e.h = h; e.w = e.w || '';
  e.t = e.t || (TITLED[e.k] || '') + p.split('::').pop().split(/[\\/]/).pop();
});
const KINDS = ['email', 'photo', 'document', 'change', 'drawing change', 'document change', 'file change', 'mentioned', 'modified'], CONF = ['high', 'medium', 'low'];
// A kind the list above doesn't know still gets its checkbox: an event whose kind had none was never shown.
DATA.events.forEach(e => { if (!KINDS.includes(e.k)) KINDS.push(e.k); });
const on = {k: Object.fromEntries(KINDS.map(k => [k, k !== 'modified'])), c: Object.fromEntries(CONF.map(c => [c, true]))};
const box = (grp, v, label) => `<label class="chk"><input type="checkbox" data-g="${grp}" data-v="${v}" ${on[grp][v] ? 'checked' : ''}>${label}</label> `;
document.getElementById('conf').innerHTML = CONF.map(c => box('c', c, c)).join('');
document.getElementById('kinds').innerHTML = KINDS.map(k => box('k', k, k)).join('');
const focus = document.getElementById('focus');
DATA.filters.forEach((f, i) => focus.insertAdjacentHTML('beforeend', `<option value="${i}">${esc(f.label)} (${f.files.length})</option>`));
document.getElementById('checks').innerHTML = DATA.checks.filter(c => c.s !== 'info').map(c => `<div class="check ${c.s}"><b>${esc(c.t)}</b> <span class="muted">${esc(c.d)}</span></div>`).join('')
  + (DATA.checks.length ? '<div class="muted">All checks: CHECKS.md</div>' : '');
let limit = 1500;
function filtered() { const q = document.getElementById('q').value.trim().toLowerCase(); const f = focus.value === '' ? null : new Set(DATA.filters[+focus.value].files);
  return DATA.events.filter(e => on.k[e.k] && on.c[e.c] && (!f || f.has(e.f)) && (!q || (e.t + ' ' + e.p).toLowerCase().includes(q))); }
function render() {
  const evs = filtered(); document.getElementById('count').textContent = `${evs.length.toLocaleString()} events`;
  const months = {}; evs.forEach(e => { const m = e.d.slice(0, 7); months[m] = (months[m] || 0) + 1; });
  // Every month from first to last, empty ones included, so quiet periods show as gaps.
  const have = Object.keys(months).sort(), keys = [];
  if (have.length) { let [y, m] = have[0].split('-').map(Number); const [ly, lm] = have[have.length - 1].split('-').map(Number);
    while ((y < ly || (y === ly && m <= lm)) && keys.length < 600) { keys.push(`${y}-${String(m).padStart(2, '0')}`); m++; if (m > 12) { m = 1; y++; } } }
  const svg = document.getElementById('hist'), w = svg.clientWidth || 800, h = 90, max = Math.max(1, ...Object.values(months));
  const bw = keys.length ? w / keys.length : w;
  svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
  svg.innerHTML = keys.map((k, i) => { const n = months[k] || 0; if (!n) return ''; const bh = Math.max(2, (h - 16) * n / max); return `<rect x="${i * bw + 1}" y="${h - 14 - bh}" width="${Math.max(1, bw - 2)}" height="${bh}" data-m="${k}"><title>${k}: ${n}</title></rect>`; }).join('')
    + (keys.length ? `<text x="0" y="${h - 2}" font-size="11" fill="currentColor">${keys[0]}</text><text x="${w}" y="${h - 2}" font-size="11" text-anchor="end" fill="currentColor">${keys[keys.length - 1]}</text>` : '');
  let html = '', month = '', day = '';
  evs.slice(0, limit).forEach(e => { const m = e.d.slice(0, 7);
    if (m !== month) { month = m; html += `<h2 id="m-${m}">${m}</h2>`; day = ''; }
    if (e.d !== day) { day = e.d; html += `<h3>${esc(e.d)}${e.d.length === 7 ? ' (month only)' : ''}</h3>`; }
    html += `<div class="ev"><span class="badge ${e.c}">${esc(e.k)}</span><div>${e.k === 'mentioned' ? '“' + esc(e.t) + '”' : esc(e.t)}
      <div class="src"><a href="${esc(e.h)}" target="_blank">${esc(e.p)}</a>${e.w ? ' · ' + esc(e.w) : ''} · ${esc(e.c)} confidence</div></div></div>`; });
  document.getElementById('list').innerHTML = html || '<p class="muted">No events match.</p>';
  document.getElementById('more').hidden = evs.length <= limit;
}
document.querySelector('header').addEventListener('input', e => { if (e.target.dataset.g) on[e.target.dataset.g][e.target.dataset.v] = e.target.checked; limit = 1500; render(); });
document.getElementById('hist').addEventListener('click', e => { const m = e.target.dataset && e.target.dataset.m; if (m) { const el = document.getElementById('m-' + m); if (el) el.scrollIntoView({behavior: 'smooth'}); } });
document.getElementById('more').addEventListener('click', () => { limit += 1500; render(); });
addEventListener('resize', render); render();
"""
