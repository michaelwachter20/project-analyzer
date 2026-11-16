# Suite knowledge (contract)

Project Analyzer, [civil3d-mcp-unified](https://github.com/michaelwachter20/civil3d-mcp-unified) and TBC MCP work as
one team and keep what they know in the same places. This page is the contract all three follow; the exact table
layout of the project database is [`schema/project-db.sql`](../schema/project-db.sql). A tool needs nothing from
another tool's code.

Outlook Classic Reader is not a party to this contract: it is a plug-in of Project Analyzer that never opens a job
database. How the four repositories relate is in [SUITE-MAP.md](SUITE-MAP.md).

## Roles

| Tool | Role | Does |
|---|---|---|
| **Project Analyzer** | The project manager | **Only reads** a job folder (often a copy on an external drive, possibly terabytes) and learns everything it can: every file's text, details, references, people, timeline, problems to check, and the facts a person or AI confirms. It never changes, creates or deletes anything in the job folder, and never does work on the job's files. |
| **Civil 3D MCP** | A worker | Does the work in Civil 3D / AutoCAD drawings, using what the project database says; adds what it learns while working as notes. |
| **TBC MCP** | A worker | Does the work in Trimble Business Center, the same way. |

## Each tool works alone; together they share

Each tool is installed, updated and used on its own: none needs another one installed, running, or at a matching
version. When several are on the same PC they meet in `<shared>` (below) and share everything there without any setup.

| Installed | What you get |
|---|---|
| Project Analyzer alone | The whole job folder read into the project database, the reports, `kb.py` to read and record what's learned |
| An MCP alone | Its program's tools, project notes in the project database (it creates the database), practices, the job's user knowledge (text, Word, Excel and PowerPoint files read directly) |
| An MCP + Project Analyzer | Also every job document and every user-knowledge document (PDFs and scans too) searchable and readable, plus the people, timeline, checks and references the analyzer found |
| Both MCPs | Notes one adds are seen by the other; practices are shared |

Rules that keep it that way:

- **Nothing is required.** A tool works with no database, an empty one, or one another tool made; every table may be
  empty. It never imports, calls or starts another tool, and never needs its repository.
- **Whoever comes first creates.** The first tool to need a job's database or folders creates them (below); the
  others use what is there.
- **Versions don't have to match.** Schema 1 only ever grows: new tables, new columns at the end, new `meta` keys,
  new values in text columns. Readers ignore what they don't know and never fail on it. A change a reader can't
  ignore raises `schema_version`, and a tool refuses to *write* (never to read) a database newer than it knows.
- **Tests stand alone.** Each tool's tests use its own copy of `schema/fixture.db` and skip (never fail) the checks
  that compare it with a sibling repository that isn't there.

## Three kinds of knowledge

| Kind | What it is | Where | Who reads / writes |
|---|---|---|---|
| **Project knowledge** | Everything about one job | `<shared>\projects\<slug>.db` (one SQLite database per job) | The analyzer fills it; all three read it; each tool adds and changes only its own facts |
| **Good practices** | Engineering and company practice that doesn't depend on a program: "storm pipe minimum slope 0.5%", "label structures MH-n", "survey in NAD83 Illinois East" | `<shared>\practices.json` | All three read; each tool adds and changes only its own entries; ask the user first |
| **Software know-how** | How to drive one program: lessons, skills, scripts, preferences, panel memory | Built-ins: in that tool's repository (shipped). Learned on this PC: that tool's own area (below) | Only that tool |

Deciding where something goes: about *this job* → project knowledge. About *how we design or survey*, true on every
job → good practices. About *how a program behaves or how to make it do something* → that program's know-how.

## Where

`<shared>`, the suite's folder, is the first of:

1. the `PROJECT_KNOWLEDGE_DIR` environment variable;
2. the `CIVIL3D_KNOWLEDGE_DIR` environment variable (its earlier name, still honoured);
3. `Documents\Project Knowledge`, if it exists;
4. an earlier default that exists, used as it is: `Documents\Civil3DMcp-KnowledgeBase`, then `Documents\Civil3DMcp`;
5. `Documents\Project Knowledge` (created when first needed).

No tool renames or moves the folder: a tool of an older version on the same PC would then lose it and start an
empty one. To give an existing folder the new name, the user closes the tools and renames it to `Project Knowledge`
after updating every tool they use; each tool finds it there on its next start.

It must be on a local disk: SQLite databases can't safely be shared over a network folder. (To share a job with
someone, use Project Analyzer's `kb.py export` / `merge`.) No tool owns it: each tool keeps its own know-how in its
own subfolder.

```
<shared>\
  practices.json            good practices (all tools)
  projects\
    <slug>.db               project knowledge, one database per job
    <slug>.backups\         checked backups of <slug>.db (the newest 3): Project Analyzer's, or an MCP's of a database it made itself
    <slug>\
      User Knowledge\       the user's own reference documents for this job (below). No tool copies job files here.
  civil3d\                  Civil 3D MCP's learned know-how (preferences, lessons, skills, scripts)
  tbc\                      TBC MCP's learned know-how (lessons, skills, scripts, commands, preferences)
```

(Civil 3D MCP before 2.4.0 kept its know-how directly in `<shared>` — `preferences.json`, `memory\`, `skills\`,
`scripts\` — and moves it into `civil3d\` itself; only Civil 3D MCP reads those.)

`<slug>` = the job name lowercased, every run of characters other than a-z and 0-9 replaced by `-`, `-` trimmed from
both ends, at most 64 characters: "Elm Street Drainage" → `elm-street-drainage`.

## User knowledge (per job)

`<shared>\projects\<slug>\User Knowledge\` holds documents the **user** adds for one job: proposal guidelines,
requirements for a building type, a client's standards, design manuals, code books. Subfolders are fine. They are
not the job's files (those stay in the job folder); they say how this job must be done.

- **Created** (empty) by whichever tool first lists or opens the job; that is the only thing a tool ever writes there.
  No tool changes, moves, renames or deletes anything in it; Project Analyzer protects it like the job folder.
- **Project Analyzer** reads it into the job's database at the end of every `run`, and alone with
  `analyze.py knowledge`. Each document is a `files` row like a job file, with `path` = `<user knowledge>\` + its
  path relative to the folder (`<user knowledge>\Guidelines\Proposal guide.pdf`; `<` and `>` can't occur in a Windows
  file name, so this never collides with a job file). Its text is stored and indexed like any other, so `search`
  finds it. `meta.user_knowledge_root` is the folder it read and `meta.user_knowledge_read` when. A document removed
  from the folder is removed from the database the next time the folder is read. User knowledge is left out of the
  job's own automatic connections (people, timeline, threads, versions, checks, references) and the job-folder counts.
- **The MCPs** show it in `overview` (how many documents, their names), list it (`files`) and read it (`read`):
  1. if the database has the document with the same size and modified time (`files.size`, `files.mtime` of the
     `<user knowledge>\…` row), its stored text;
  2. otherwise straight from the file: plain text formats, and Word / Excel / PowerPoint (`.docx`, `.xlsx`, `.pptx`,
     read from their XML with built-in libraries);
  3. otherwise (PDF, scans, drawings, old Office formats) say that Project Analyzer reads them
     (`analyze.py knowledge --project "<name>"`), or that the AI app can open the file itself.

  `search` covers user knowledge in the database (hits whose path starts with `<user knowledge>\`), plus the
  documents of the folder the database doesn't have yet that the MCP can read directly.
- **Using it.** When a user-knowledge document applies to the task (a guideline, a requirement), follow it and name
  the document. When it conflicts with a fact, a practice or the drawings, tell the user rather than choose.

Files put directly in `<slug>\` by earlier versions (before User Knowledge) aren't read; the MCPs list them and
suggest moving them into `User Knowledge\`.

## No copies of job files

No tool keeps a copy of a job's files, or of their contents outside the project database. Temporary copies are
allowed only while a file is being read (for example so an external program never touches the original) and are
deleted as soon as that file is done; tests may keep test files. Everything learned goes into the database, which
stores text compressed (below), so it stays a small fraction of the job's size.

## The project database

### Opening

- Connection settings: `PRAGMA journal_mode = WAL`, `PRAGMA busy_timeout = 30000`. Writes in short
  `BEGIN IMMEDIATE` transactions, so two tools (an 8-hour analyzer run and an MCP adding a note) can share it. The
  analyzer commits at least every 2 seconds while it runs, and writes its big rebuilds in committed batches, so a
  note never waits more than a few seconds (measured under a real run).
- `meta.schema_version` is `1`. Read a database with a higher version as far as you understand it, but never write
  to it; tell the user to update the tool.
- A tool that needs a database that doesn't exist yet (an MCP adding the first note for a job) creates it by running
  `schema/project-db.sql` (a copy ships with each tool), then sets `schema_version`, `project_name`, `project_id`
  (12 random hex characters) and `created`.
- **Indexes:** the "CREATE INDEX IF NOT EXISTS" lines at the end of `schema/project-db.sql` are the ones readers rely
  on (the timeline by date and by file, entities by name, story steps by story, case-insensitive paths and series
  keys). Any tool may run them on a database it can write; they only ever add an index. Write case-insensitive
  lookups as `col = ? COLLATE NOCASE` so those indexes answer them, and filter in SQL rather than reading a whole
  table: a big job has hundreds of thousands of events and mentions.
- **Missing columns:** a column added to schema 1 reaches an existing database only when a tool that knows it adds it.
  Select the columns you need by name and treat a missing one as empty; never fail on it.
- **A damaged database** (`PRAGMA quick_check` not `ok`, or an unreadable `meta`) is never written or "re-created":
  say so, and point to `analyze.py restore` (backups in `<shared>\projects\<slug>.backups\`, which every tool may
  add to in the analyzer's format).
- Times are UTC in JavaScript `toISOString()` form: `2026-10-25T21:42:47.123Z`. Dates about the job are `YYYY`,
  `YYYY-MM` or `YYYY-MM-DD`.

### Finding the job a file belongs to

A drawing or TBC project belongs to the job whose folder contains it: `meta.source_root`, every row of `folders` and
every folder in `meta.job_folders` (below), compared case-insensitively on normalized absolute paths; the deepest matching folder wins across all
`<shared>\projects\*.db`. If none matches, ask the user which job it is (and add the folder with `tool` set to your
tool). Cache the answer; don't reopen every database on every call. Project Analyzer does the same when a run's
`--project` names a job that doesn't exist yet: a folder another tool already linked is read into that job's database,
not into a second one.

### Ownership and writing

- `files`, `props`, `text_*`, `refs`, `intel_*` and `log` are written by Project Analyzer only (the job folder and
  the job's user knowledge).
- `facts`, `summaries`, `questions`, `rules`, `folders` carry a `tool` column. A tool changes only its own rows. To
  correct another tool's fact, add a new fact with `supersedes` set to it. Exception: any tool may answer an open
  question (`answered_by` = the tool or the person).
- Removing your own fact or rule sets `retired` (it is then hidden, kept, and its id is never reused). Nothing is
  deleted.
- New ids: `fact-N`, `q-N`, `rule-N` with N = the highest existing N + 1, read and inserted in the same
  `BEGIN IMMEDIATE` transaction.
- A fact is one line, one statement. Before adding, check for the same text (case-insensitive) among current facts:
  if it exists, add your source to it instead of a duplicate (only if it's your own fact; otherwise leave it).
- Sources (`facts.sources`, JSON list): `{"file": "<file id>", "path": "<relative path>", "where": "p.3"}` for a file
  in the database; `{"file": "drawing:<absolute path>", "path": "..."}` for something seen in a drawing,
  `{"file": "tbc:<absolute path>", ...}` in a TBC project, `{"file": "user", "path": "said by the user"}`.
- **Ask the user** before adding a fact, rule or practice on your own initiative. Project Analyzer's automatic
  findings are in the `intel_*` tables, not in `facts`.
- **Privacy**: no licensee or company names from software licenses, no user-profile paths, no passwords or tokens.
  People and organizations of the job are fine.
- **No job data in any repository.** Repositories hold code and general know-how only; each tool refuses to save
  general know-how that names a job, its folders or its files.

### Reading text

A file's text is Markdown, split into parts (`text_parts`: a page, sheet, layout, slide or message, in `seq` order,
with a `label` such as `p.3`). Parts are packed into compressed blocks (`text_blocks`):

1. Read the part's `block_id`, `offset`, `length`.
2. Decompress the block's `data` by its `codec`: `zstd` (a zstd frame: Python `zstandard`, Node
   `zlib.zstdDecompressSync`), `zlib` (Python `zlib.decompress`, Node `zlib.inflateSync`), or `none`.
3. The part is bytes `[offset, offset + length)` of the result, as UTF-8.

Cache a decompressed block while reading several parts of the same file. A block may hold the parts of several
small files (they compress far better together); its `file_id` is then `''`. Always go part → block, never
`text_blocks.file_id` → text.

### Searching

`text_search` is an FTS5 index of every part (`rowid` = `text_parts.id`). It stores words and positions, not text.

- Quote each user word or code as a phrase: `"culvert" "36 inch"`; a structure, station or sheet becomes a phrase of
  its pieces: `MH-3` → `"MH 3"`, `12+50` → `"12 50"`, `C-104` → `"C 104"`.
- `SELECT rowid FROM text_search WHERE text_search MATCH ? ORDER BY rank LIMIT 20`, then load each part and show a
  short snippet around the first match.
- Facts are few: search them with `LIKE` on `fact` and `topics`.

### What to tell the AI (recommended read actions)

| Action | Built from |
|---|---|
| overview | `meta` (name, source_root, copy status), counts of files by status, current key facts (`key = 1`, not superseded, not retired), the 10 newest facts, open questions, rules, `intel_checks` with severity `high`, people (`intel_entities` type person, top by files), practices, user knowledge (folder, count, names) |
| search | `text_search` + facts `LIKE` (+ user-knowledge documents the database doesn't have yet) |
| files / read | the job's User Knowledge folder (above) |
| file | `files` row, `props`, the summary, `refs` from and to it, facts citing it, the first ~4,000 characters of its text |
| entity | `intel_entities` by name or alias (case-insensitive), its files (`intel_entity_files`), events, stories that mention it, facts whose topics name it |
| timeline | `intel_events` plus dated facts, in date order, optionally between two dates. Events of kind `drawing change` are versions of a drawing whose setup changed (layers, blocks, styles, Civil 3D objects, label formats, title-block revision). Events of kind `file change` are what an update found: a file changed in place (title block, lines added and removed, format), removed, moved or back; the table `file_changes` has the details (JSON), and a removed file keeps its knowledge with the props key `gone`. A file that moved or was renamed has props `moved_to` = the id of the file at its new path: follow it (its text, details and the analyzer's facts are there now; a tool's own notes keep the old id until that tool updates them). Events of kind `change` are requirement changes ("going forward", "no longer", "revised spec", "please use"), found by wording and dated by the email or document that says them; the newest one about a thing is the one to follow, unless a fact says otherwise |
| locate | translate a path written in a file (below) |
| latest | `intel_series` by file name, path or part of a name (analyzer/series.py `lookup`): the series, oldest first, the latest (`latest = 1`, the one modified last) last, with `note` when a higher revision in the names is older. Optional words about the folder ("phase 2 area b") keep only members whose path has all of them as whole words. The full path on this PC is `meta.source_root` + `path` |

**Which file to use when the user names one** ("open C-101", "look at C-101 and do the same here"), in this order:
1. **A drawing that is already open** (the user has usually opened what matters): use it, or switch to it.
2. Otherwise **the latest version** from `latest`. When one file name sits in folders that look like different areas
   (phases, areas, sites) rather than dated deliveries of one drawing, ask which, or use the user's words
   about the folder.
3. Say which file was used and when it was modified. If an open drawing isn't the newest version on the drive, still
   use it, and mention the newer one once.

A job file can have status `online`: kept only online by OneDrive, so it was listed but not read (no text yet).

### Emails read from Outlook

Emails can also come straight from an Outlook folder (`analyze.py outlook`): each folder is one top-level `files` row
of kind `mailbox` whose path starts with `<outlook>\` (`<outlook>\Inbox\Projects\1234 Elm St`), with its messages
(kind `email`, the same text layout as a `.pst`'s messages, first line `Folder: ...`) and their attachments inside
it. They are job files for search, people, threads and checks, but **not on the drive**: a reader never looks for
them in the job folder (no `locate`, no `latest`, no link to open), and an update never takes them as removed.
A scanned PDF read thoroughly (`analyze.py pdfs`, the PDF Crosscheck plug-in) has `files.reader` ending in
`+ pdf-crosscheck`, and `props` `pdf_crosscheck.pages` (the pages whose text is the cross-checked reading) and
`pdf_crosscheck.doubts` (JSON: `[{"page", "chosen", "others"}]`, the numbers the readers didn't agree on; each such
file is also a check of kind `unsure reading`). The text has the likeliest reading: before using such a number, look
at the page.
Every email's Message-ID is in `props` (`email.message_id`), so a tool can tell a message it already has. A job's
Outlook folders are in `meta.outlook_folders` (a JSON list, "Inbox/Projects/1234 Elm St"); one Outlook folder belongs
to one job.

### Reference only: for finding things, never as data for edits

The project database is a **snapshot** of the job folder as of the last analyzer run (`meta.last_run_finished`), and
the files may have changed since. Every tool, and every AI using one, keeps to this:

- **Use it to find and understand things:** what a file says, where it is, which version is the latest, who did what
  and when, what to check.
- **Never use it as data for an edit or an import.** Coordinates, elevations, points, stations, dimensions,
  quantities and text that go into a drawing or a TBC project come from the **current source file the user names**
  (a drawing, survey file or document in the job folder), opened and read for the task. A `latest` or `locate`
  answer points at that file; it doesn't stand in for it.
- **No source named: ask** which file is current before changing anything. When a source's saved date looks old,
  say so.

How the MCPs carry it: the rule is in their server instructions, their project-notes tool description and their
"working safely" skill; every read answer from the database repeats it with the snapshot's date (`reference_only`
in TBC MCP, `referenceOnly` in Civil 3D MCP; wording in `REFERENCE_ONLY`); and their import paths refuse files inside
`<shared>` (the databases, their backups and exports, User Knowledge), with TBC MCP's import scan showing each
file's saved date. An AI can still copy a value it read; these keep the rule in front of it at every step.

### More than one folder per job

Besides its job folder (`meta.source_root`), a job can have more folders that Project Analyzer reads (`run --also`):
`meta.job_folders`, a JSON list of `{"name": "1234", "path": "S:\\Survey\\1234"}`. The `files.path` of their files
starts with `<job folder: NAME>\` (`<job folder: 1234>\CP.job`); the job folder's paths have no prefix. A file's place
on this computer: for a path starting with `<job folder: NAME>\`, that folder's `path` plus the rest; for any other
path not starting with `<`, `source_root` plus the path. Every tool computes it this way (for `locate`, `latest`,
`file`, links), and a drawing in any of the folders belongs to the job.

### Copied job folders

Job folders are usually **copies** of a project from elsewhere, unless the user says otherwise; files in them still
point at the original location. To translate a path: look for it in `refs.normalized` (case-insensitive) and use its
`target_path` (relative to `meta.source_root`) and `status` (found, found by name, ambiguous, missing); else apply
`meta.reference_roots` (a path starting with `original` is, in the copy, `<source_root>\<in_copy>\<rest>`); if
neither helps, say so to the user rather than guess. A tool that finds or fixes a reference itself should record it
as a fact (`TOPO xref of CAD\Site.dwg is CAD\Topo.dwg in the copy`).

### Moving from the JSON notes files (before schema 1)

Earlier versions kept a job's notes in `<shared>\projects\<slug>.json`
(`{"name", "folders": [...], "notes": [{"id": "note-N", "note", "added", "updated"?, "source"?}]}`). The first tool to
open or create `<slug>.db` while `<slug>.json` exists imports it once, in one transaction: `project_name` from `name`
(if not set); each folder into `folders` (`tool` = `civil3d`); each note as a new fact with `tool` = the note's
`source` (missing = `civil3d`), `added`/`updated` kept, `sources` = `[{"file": "user", "path": "project note"}]`, and
`origin` = `{"note_id": "note-N"}`. Then it renames the JSON file to `<slug>.json.imported`.

## `practices.json`

```json
{
  "practices": [
    {"id": "practice-1", "practice": "Storm pipe minimum slope is 0.5%.", "topics": ["storm", "slope"],
     "source": "civil3d", "added": "2026-10-26T14:00:00.000Z"}
  ]
}
```

Rules: `practice-N` ids never reused (removing sets `"retired": "<time>"`); one line each; duplicate check
(case-insensitive) before adding; a tool changes only entries whose `source` is its own; keep fields you don't know;
write atomically (temp file in the same folder, then rename), UTF-8 without BOM, LF, 2-space indent; re-read right
before writing; never rewrite a file that doesn't parse. Show the current practices to the AI at the start of a
session, next to the tool's own preferences.

## Reference formats

Write references the same way in every tool, so the analyzer's connections tie a fact to every document that
mentions the same thing:

| Thing | Write it as | Not |
|---|---|---|
| Dates | `2026-10-03` (ISO) | 10/3/26, Oct 3rd |
| Stations | `12+50` (decimals only when they matter: `12+50.25`) | Sta. 1250, 12.50 |
| Structures | `MH-3`, `CB-12`, `FES-1` (prefix, hyphen, number) | manhole 3, MH #3 |
| Sheets | `C-104` | sheet C104, Sht 104 |
| Document numbers | `RFI 12`, `CO 4`, `PCO 7`, `Submittal 3`, `ASI 2`, `Addendum 1`, `Pay App 5` | RFI-012, Change Order #4 |
| Amounts | `$12,500.00` | 12.5k |
| People | Full name, then initials if that's how the files write it: `John Smith (J. Smith)` | |

## Tests

`schema/fixture.db` is a small project database built by `schema/make_fixture.py` from made-up data (no real job).
Each tool tests its database code against a copy of it. Rebuild it after changing the schema
(`python schema/make_fixture.py`); the result is the same on every run. Then `python schema/sync_copies.py` copies
`project-db.sql`, `fixture.db` and `fixture-practices.json` into the MCP checkouts next to this one and prints their
SHA-256. Each MCP's tests check its copies against those hashes recorded in its own tests (so drift is caught even
where this repository isn't checked out), and against this repository's files when it is.
