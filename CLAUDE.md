# Working on Project Analyzer (guide for AI assistants and developers)

This file is for whoever changes this repository: an AI coding assistant or a person. It says where to read first,
how the code is laid out, how to check a change, and the rules that keep a job's files and data safe. For what the
tool does for its users, read [README.md](README.md); for how it works inside, read
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Every module starts with a docstring that goes deeper.

## What this is

A Windows command-line tool (Python 3.12) that reads everything in a civil-engineering job folder (drawings, PDFs,
Office files, emails and mailboxes, survey and TBC data, archives, photos) into **one SQLite database per job**, then
finds the connections: people, document numbers, a timeline, email threads, versions, stories and checks worth a
look. Civil 3D MCP and TBC MCP (sibling repositories) read the same database and add their own notes. Each of the
three programs installs and works alone; none imports another.

```
job folder (read only) -> pipeline.py -> readers.py / extract.py / mail.py -> <shared>\projects\<slug>.db
                                         references.py, intel.py, insights.py -> intel_* tables -> kb.py, reports, MCPs
```

## Read first

| To understand | Read |
|---|---|
| The stages, each module's job, where data lives | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| The rules shared with the two MCPs (database layout, locking, who writes what) | [docs/suite-knowledge.md](docs/suite-knowledge.md) and [schema/project-db.sql](schema/project-db.sql) |
| Moving a job or the whole knowledge base to another computer, merging | [docs/TRANSFER-AND-MERGE.md](docs/TRANSFER-AND-MERGE.md) |
| Every command a user runs | [README.md](README.md), `python analyze.py --help`, `python kb.py --help` |
| What changed and why | [CHANGELOG.md](CHANGELOG.md) |

## Where things are

| Path | What |
|---|---|
| `Project Analyzer.pyw`, `Project Analyzer.bat`, `analyzer/window.py`, `analyzer/actions.py`, `analyzer/tray.py` | The desktop window (double-click the first; the .bat starts it with Python where .pyw isn't associated). `actions.py` lists every command in plain words and starts them in the background; `window.py` only draws; `tray.py` is its icon by the clock (X hides the window there). A new command or option also goes in `actions.ACTIONS`: `selftest.check_window` fails until it does |
| `control.py`, `analyzer/control.py` | Work on the open window from the command line while the user watches: `python control.py --help`. It goes through the window's own pages and questions |
| `connector.py`, `analyzer/connector.py` | The connector for Claude (an MCP server) over `actions.ACTIONS`: every page is a tool. `analyze.py claude` adds it to Claude. Follows Civil 3D MCP's conventions (`analyzer_*` tools) |
| `analyzer/plugins.py` | Plug-ins: folders with a `plugin.json`, installed in `%LOCALAPPDATA%\Project Analyzer\plug-ins`, whose pages run in their own Python and join the window, `control.py` and the connector. `analyze.py plugins` manages them |
| `analyze.py` | Reading a job: `run`, `update`, `intel`, `status`, `backup` / `restore`, `report`, `check`, `install`, `schedule`... |
| `kb.py` | Using what was read: `search`, `read`, `people`, `latest`, `changes`, `sections`, facts, practices, export / import / merge |
| `analyzer/pipeline.py` | The run: walk the folder, temporary copy, hash, deduplicate, read, open files inside files, resume after a crash |
| `analyzer/readers.py`, `extract.py`, `mail.py`, `survey_formats.py`, `drawings.py`, `dxfstream.py`, `dwgsections.py`, `dxftext.py`, `word_format.py`, `sheet_format.py` | The readers, one per kind of file (`kinds.py` decides the kind; `job.py` is the contract between the pipeline and a reader; `tools.py` runs the outside programs) |
| `analyzer/outlook.py` | `analyze.py outlook`: emails from Outlook folders linked to a job, through the Outlook Classic Reader plug-in's `mail_source`, or from a drop folder of .msg / .eml |
| `analyzer/thorough.py` | `analyze.py pdfs`: a job's scanned PDF pages read again by a plug-in offering `pdf_reader` (PDF Crosscheck), the shortest PDFs first, for the minutes given; the numbers its readers didn't agree on become checks |
| `analyzer/store.py`, `projectdb.py`, `backups.py`, `memory.py` | The database: writes during a run, opening read-only, the schema contract; checked backups; waiting when the PC is short of memory |
| `analyzer/readonly.py` | The guard that refuses any write into the job folder and any write to a network drive (an audit hook, for the rest of the process), and the end-of-run proof the job folder is unchanged |
| `analyzer/references.py` | References between files (xrefs, links, paths in text), resolved inside the job folder |
| `analyzer/signals.py` | Text detectors: people, document numbers, stations, amounts, requirement changes |
| `analyzer/intel.py`, `scan.py`, `insights.py`, `series.py`, `drawing_history.py`, `updates.py` | The connections: mentions, entities, events, threads, versions, stories, checks; `scan.py` scans one file and keeps the result, so an update reads only what changed |
| `analyzer/people.py`, `knowledge.py`, `practices.py`, `transfer.py` | Who worked when; checked facts; the suite's practices; moving and merging |
| `analyzer/sections.py` | How section views are annotated (read with each drawing; `kb.py sections`) |
| `analyzer/report.py`, `views.py`, `links.py`, `render.py` | Reports and pages, written only on request into a folder outside the repo (`render.py`: pictures of drawings for `analyze.py show`) |
| `schema/` | The suite's database layout (`project-db.sql`), the made-up test job (`fixture.db`, `fixture-practices.json`), `sync_copies.py` |
| `selftest.py`, `stress.py`, `suitetest.py`, `testjob.py` | The tests (below); `testjob.py` builds a made-up job for live testing with Civil 3D MCP |
| `release_files.txt`, `.github/workflows/release.yml` | What the release zip holds; pushing a tag `v<version>` publishes it (steps in the workflow's header) |

## How this fits the suite

Project Analyzer is the suite's hub: it fills each job's project database, which Civil 3D MCP and TBC MCP read and
add their own notes to, and it loads Outlook Classic Reader as a plug-in for a job's email. How the four repositories
relate is in [docs/SUITE-MAP.md](docs/SUITE-MAP.md); the rules they share are
[docs/suite-knowledge.md](docs/suite-knowledge.md); the details are in docs/ARCHITECTURE.md, "How this fits the suite".

## Checking a change

```bash
python selftest.py
```

Builds a made-up job folder with one of every kind of file, reads it, and checks everything end to end: exit code 0
and "ALL PASSED". It runs `git ls-files` for its job-data check, so `git` must be on PATH (with only GitHub Desktop
installed, it uses that copy), and with no git at all that one check FAILs with a clear message and the run goes on. Run it before every commit;
add a case for every fix (most groups are a list of `(condition, label)` pairs). Doctests in the modules run with `python -c "import doctest, analyzer.signals as m; print(doctest.testmod(m))"`.

`stress.py FOLDER...` (kills runs at random moments, long paths, locked databases) and `suitetest.py` (all three
programs on one database at once; needs the MCP checkouts next to this one) are for changes to the pipeline, the
store or the suite contract. Each file's docstring says what it needs.

**Claude desktop sessions:** the app is a packaged Windows app, so a session sees a private copy of AppData. A test that
passes from a session can fail for a person: to check what a double-click really does, start it from outside with
`explorer.exe <file>`.

**Memory:** the reference PC has 7 GB. Don't run the self-test or a stress test while a big job is being read: the
two together ran it out of memory once and crashed both.

## Rules

1. **The job folder is only ever read.** Every file is copied to a temporary folder and read there; `readonly.py`
   refuses writes into the job folder and the run proves it unchanged at the end. No command, test or tool may write
   there, rename, or leave a lock or temp file in it. Nothing is written to a network drive at all (a `\\server`
   path or a mapped drive): `readonly.py` refuses it from import on, so databases, backups and reports stay local.
2. **No job data in the repository**, ever: not in code, comments, tests, docs or commit messages. Examples are made
   up ("Elm Street Drainage", `P:\Jobs\1234 Elm St`, "RFI 12", "CO 4", John Smith, Robin Lee). Databases, reports and
   copies of job files live outside the repo; `.gitignore` blocks job file types; never `git add -f` one.
3. **The suite contract** ([docs/suite-knowledge.md](docs/suite-knowledge.md)): the analyzer owns the tables it
   builds; the MCPs write only their own `facts` and `folders` rows. A change to `schema/project-db.sql` or the
   fixtures is copied to both MCPs with `python schema/sync_copies.py`; readers must tolerate missing columns; a
   database with a newer `schema_version` is read, never written.
4. **Know what a change makes the next run do.** Working code in `intel.INTEL_MODULES` makes the next run rebuild the
   connections from the kept scans (minutes). Working code in `scan.py` or `signals.py` also drops the kept scans, so
   every file is read again (under an hour on a 30,000-file job). Comments and docstrings cost nothing
   (`scan.code_shape`). Don't edit those files while a rebuild is running.
5. **No Autodesk license use.** Drawings are read with ODA File Converter and ezdxf; never start AutoCAD, Civil 3D or
   `accoreconsole` from this repo or its tests.
6. **Comments say why**, in plain words, with a made-up example where it helps (`'Transmittal No. 02 41 00-12.0' ->
   'Transmittal 024100-12'`). Every module, class and function that isn't trivial has a docstring; keep them true
   when the code changes.
7. **Write files with UTF-8.** Mind the shell: a bash heredoc can halve backslashes, so write regexes and Windows
   paths with an editor or a script file, and check them after.
