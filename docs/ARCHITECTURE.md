# Architecture

How Project Analyzer works, end to end: what each part does, where data lives, and how to change it safely. Read this
first; then the module docstrings at the top of each file go deeper. The rules shared with Civil 3D MCP and TBC MCP
are in [suite-knowledge.md](suite-knowledge.md).

## In one paragraph

A job folder (usually a **copy** of a civil-engineering job from another drive, possibly terabytes) is **only read**.
Every file is copied to a private temporary folder, read there with the best reader for it (pandoc, markitdown,
pdfplumber, ezdxf, the civil-format readers; ArtCraft as the fallback; 7-Zip, Outlook readers, Pillow, OCR), and the
copy is deleted. What it says goes into **one SQLite database per job**: its text as Markdown, compressed and
searchable, its details, its references. Files inside files are opened too. A guard refuses any write into the job
folder, and at the end every file is checked to be unchanged. References between files are resolved relative to the
analysed folder. A program pass then finds connections: people, organizations, places, document numbers, a timeline,
email threads, versions, story lines and problems worth checking. A person or an AI reads the text (in order of
importance) and records **checked facts with sources** in the same database, where Civil 3D MCP and TBC MCP read
everything and add their own notes while they work.

## The stages

```
                         analyze.py run --project NAME  (asks: copy? from where?)
 job folder ──read only──► pipeline.py ──► readers.py / extract.py / mail.py
 (protected by readonly.py)    │  walk, temp copy + hash, dedupe,
 then the job's User Knowledge │  (same Runner, user_knowledge=True)
                               │  children, resume
                               ▼
              <shared>\projects\<slug>.db  (store.py + projectdb.py: files, text, props, refs, meta, log)
                               │
                references.py  │  resolve refs relative to the top folder
                intel.py       │  phase 1: mentions, entities + aliases, events, threads, versions
                insights.py    │  phase 2: edges, stories, checks
                               ▼
         kb.py + knowledge.py  │  checked knowledge: summaries, facts (with sources), questions, rules
                               ▼
     Civil 3D MCP, TBC MCP     │  read everything; add their own facts (other repositories)
                               ▼
       report.py, views.py ... │  on request only: REPORT.md, CHECKS.md, graph.html, OVERVIEW.md ... in a folder
```

| Stage | Command | Code | Writes |
|---|---|---|---|
| The window | `Project Analyzer.pyw` | `window.py` (draws), `actions.py` (every command in plain words; starts it as a background process, its output in a file), `tray.py` (the icon by the clock: X hides the window there) | only the commands write; its settings and their output files go to `%LOCALAPPDATA%\\Project Analyzer` |
| Working on the open window | `control.py` | `analyzer/control.py` (a loopback link into the window, `window.App._link_*`) | a port-and-token file per open window in the settings folder |
| The connector for Claude | `connector.py` (started by an AI app), `analyze.py claude` | `connector.py` (MCP on stdin and stdout, over `actions.py`) | only the commands write; `claude` changes the Claude app's and Claude Code's settings files, its own entry only |
| Plug-ins | `analyze.py plugins`, the Plug-ins page | `plugins.py` | `%LOCALAPPDATA%\Project Analyzer\plug-ins\` (the list, copies, each plug-in's own Python) |
| Emails from Outlook | `analyze.py outlook`, (in `update` when Outlook is open) | `outlook.py` (over the Outlook Classic Reader plug-in's `mail_source`), `mail.py`, `pipeline.Runner` for attachments | `files` rows under `<outlook>\`, meta `outlook_folders` / `outlook_read`; `<shared>\outlook-reader-folders.json` (the job list the reader's own connector is limited to) |
| Scanned PDF pages read thoroughly | `analyze.py pdfs`, (in `update --thorough-pdfs MINUTES`) | `thorough.py` (over the PDF Crosscheck plug-in's `pdf_reader`) | the PDF's parts `p.N` for its scanned pages replaced; props `pdf_pages.*` (each page's kind, by sha256) and `pdf_crosscheck.*` (version, pages, places marked, `doubts`: the numbers the readers didn't agree on, made checks by `insights.py`) |
| Check tools | `analyze.py check` | `analyze.py`, `tools.py` | nothing |
| Estimate | `analyze.py survey <src>` | `analyze.py`, `kinds.py` | nothing |
| User knowledge | (end of `run`), `analyze.py knowledge` | `pipeline.py` (`Runner(user_knowledge=True)`), `analyze.py` | `files` rows under `<user knowledge>\` |
| Read | `analyze.py run <src> --project NAME` | `pipeline.py`, `readers.py`, `extract.py`, `mail.py`, `dxftext.py`, `store.py`, `projectdb.py`, `job.py`, `kinds.py`, `tools.py`, `readonly.py` | the database |
| References | (end of `run`), `analyze.py references` | `references.py` | `refs` |
| Connections | (end of `run`), `analyze.py intel` | `scan.py` (one file's scan, kept), `intel.py`, `signals.py`, `insights.py` | `intel_*`, `intel_scan` |
| Lookup | `analyze.py find`, `kb.py search`, `kb.py read` | `intel.py`, `knowledge.py`, `projectdb.py` | nothing |
| Reading + facts | `kb.py init/next/read/add-*/import/status` | `kb.py`, `knowledge.py` | `facts`, `summaries`, `questions`, `rules` |
| Practices | `kb.py practices` | `practices.py` | `<shared>\practices.json` |
| Reports | `analyze.py report` / `kb.py report --to DIR` | `report.py`, `references.py`, `intel.py`, `insights.py`, `views.py`, `links.py` | files in DIR |
| Proof | (end of `run`), `analyze.py verify-source` | `readonly.py` | meta `source_unchanged` |
| Backups, limits | (every 3 hours and at the end of `run`), `analyze.py backup / restore`; `run --retry-failed / --no-limits / --backup-to` | `backups.py`, `pipeline.py` (`_check_limits`, `Stopping`), `store.py` (`resume_children`) | `<slug>.backups\`, meta `last_backup` / `backup_to` / `last_stop_reason` |
| Keeping a job up to date | `analyze.py update`, `schedule`; `kb.py whats-new` | `updates.py` (save_version, after_read, mark_gone, find_moves), `store.upsert_discovered`, `pipeline.Runner.discover` / `_process_top_safe`, `mail.message_key` | `file_changes`, `file_versions` (until compared), props `gone`, `intel_events` kind `file change` |
| Drawings over time | (during `run` and `analyze.py intel`); `analyze.py show` | `drawings.py` (ODA conversion, Civil 3D objects, profile), `dxfstream.py` (drawings too big to load: read as a stream), `sections.py` (how section views are annotated, `kb.py sections`), `dwgsections.py` (drawings no converter can read: their properties and needed files, a page at a time), `drawing_history.py` (also Word and Excel versions), `render.py`, `readers._read_cad`, `word_format.py`, `sheet_format.py` | props `drawing`, text parts "Civil 3D objects" / "Civil 3D labels" / "Drawing setup", `intel_events` kind `drawing change`, `DRAWINGS.md` |
| Requirement changes | (end of `run`), `analyze.py intel`; `kb.py changes` | `signals.py` (`find_changes`, `own_words`), `intel.py` | `intel_mentions` type `change`, `intel_events` kind `change`, `CHANGES.md` |
| Look at a file | `analyze.py show FILE` | `analyze.py` | a temporary PNG |
| Transfer, merge | `kb.py export`, `import-package`, `merge` | `transfer.py` | a package; merged rows ([tutorial](TRANSFER-AND-MERGE.md)) |
| Self-test | `python selftest.py` | `selftest.py` | `_work\selftest\` and `%TEMP%\project-analyzer-selftest\` |
| Resilience on real files | `python stress.py FOLDER ...` | `stress.py` (kills, restarts, updates, moves, a damaged database) | `%TEMP%\pa-stress\` (deleted after a clean pass) |
| The suite's tools together | `python suitetest.py` | `suitetest.py` (both MCPs' notes under the analyzer's writes, damaged and newer databases, each MCP alone) | `%TEMP%\pa-suitetest\` (deleted afterwards) |

## Rules the whole design follows

1. **The job folder is only read.** Every program and library works on a temporary copy; `readonly.protect` installs
   a Python audit hook that refuses, for the rest of the process, any write, delete, rename, mkdir, date or permission
   change, database open, or program start that names a path inside the job folder (or the original folders the user
   named); `tools.run` checks every program's arguments and working folder; ids are checked before any path is built
   from them; the end of every run re-checks sizes and dates, and `verify-source` re-hashes everything. Who turns
   it on: `pipeline.Runner` (the job folder and its extra folders, in every reader process too: `_reader_start`),
   `analyze.protect_job` (analyze.py commands that open a job's database, through `_open` or themselves) and `kb.py`
   (every command that works on a job's database, before it runs). **Nothing is ever written to a network drive**
   either: the same hook refuses any write to a `\\server\share` path or a mapped drive from the moment
   `readonly.py` is imported (every command imports it), so the database, backups, temporary copies and reports are
   always on this computer.
2. **Nothing is kept but the database.** No copies of files, no text files, no previews. Temporary copies are
   deleted as soon as each file is done; leftovers of killed runs are cleared at the next start. Reports are written
   only on request.
3. **No job data in this repository.** `analyze.py run` refuses a job folder or database inside the repo; packages
   can't be written there; `.gitignore` blocks job file types. Only code, docs, the made-up self-test and the made-up
   fixture live here.
4. **Resume anywhere.** A file's row is `running` while it's processed; a crash leaves it `running`, and the next run
   redoes it from scratch (its children, text and references are deleted first). Finished, unchanged files are skipped.
5. **Precision over recall** in automatic detection: a missed mention is better than a wrong connection.
6. **Automatic findings are leads, not facts.** `intel_*` tables are rebuilt on every run. Checked facts live in
   `facts`, and **every fact must cite a source**.
7. **Add, never delete** in the knowledge: a correction is a new fact that `supersedes` the old one; removing marks
   `retired`; another tool's rows are never changed.
8. **Files are copies** unless the user says otherwise: references are translated to the copy, never assumed gone.
9. **The user's documents aren't the job's files.** User knowledge (`<shared>\projects\<slug>\User Knowledge\`) is
   read and searchable like the job, under `files.path` starting with `<user knowledge>\` (`projectdb.USER_PREFIX`);
   every job-only query uses `projectdb.job_files_only()` (connections, references, change checks, counts), and
   duplicates are only matched within the same area.
10. **Works alone.** Nothing here imports or needs Civil 3D MCP or TBC MCP; they share the database through the
    contract only.

## Where data lives

### The project database (`<shared>\projects\<slug>.db`)

`<shared>` = `PROJECT_KNOWLEDGE_DIR`, else `Documents\Project Knowledge` (or an earlier folder: suite-knowledge.md); `--db PATH` picks any file. The exact
layout is [`schema/project-db.sql`](../schema/project-db.sql); the rules are in [suite-knowledge.md](suite-knowledge.md).

| Table | Written by | One row per | Key columns |
|---|---|---|---|
| `meta` | several | setting | `project_name`, `project_id`, `schema_version`, `source_root`, `copy_status`, `original_roots`, `reference_roots`, `last_run_started/finished` (finished: only by a run that wasn't stopped), `source_unchanged`, `intel_built`, `user_knowledge_root`, `user_knowledge_read` |
| `files` | `pipeline.py` | file (in the job folder, in User Knowledge, or inside another) | `id`, `root_id`, `parent_id`, `depth`, `path`, `kind`, `size`, `mtime`, `sha256`, `status`, `duplicate_of`, `reader`, `chars`, `summary`, `doc_date`, `author`, `error` |
| `text_blocks`, `text_parts` | `store.py` / `projectdb.py` | compressed block / labelled part of a file's text | `codec` (zstd), `data`; `label` (`p.3`, `Sheet Budget`, `Layout C-104`), `block_id`, `offset`, `length` |
| `text_search` | `projectdb.py` | part (FTS5, words only) | `body` |
| `props` | `pipeline.py` | detail of a file | `key` (`title_block.sheet`, `photo.taken`, `landxml.units`...), `value` |
| `refs` | `pipeline.py` (collect), `references.py` (resolve) | reference from a file to another | `kind`, `raw`, `normalized`, `status`, `target_path`, `expected_path` |
| `intel_*` | `intel.py`, `insights.py` | mention, entity, event, thread, version, edge, story, check | see the docstrings |
| `intel_scan` | `scan.py` | file | what each file's scan found, kept so an update reads only what changed. A cache: the analyzer's alone, not in the suite's schema, safe to delete, left out of exports without text |
| `facts`, `summaries`, `questions`, `rules` | `knowledge.py`, Civil 3D MCP, TBC MCP | what was learned | `tool` (who wrote it), `origin` (merged from whom) |
| `folders` | the MCPs | folder of the job on this PC | `path`, `tool` |
| `merges`, `log` | `transfer.py`, the pipeline | merge / log line | |

**Text storage** (`projectdb.py`): a file's text is a list of labelled parts in Markdown. Parts of many files are
packed in order into blocks of about 256 KB; each block is one zstd frame. Packing many small texts together is what
makes them compress well. Every part is also in the FTS5 index (words and positions, no text), so searching never
decompresses; showing a hit decompresses one block. The pipeline's worker threads queue text in the Store, which
packs it at every commit, so a file's text and its `done` status are committed together.

### File ids and logical paths

- `files.id` = first 16 hex characters of SHA-1 of the logical path (lower-cased); children add `#<parent id>` so the
  same inner name in two archives gets two ids.
- Logical path: relative to the job folder for top-level files (`Email\RE culvert.eml`); `outer::inner` for files
  inside files (`Archives\submittal.zip::Submittal 3/inner.zip::deep/notes.txt`, `mail.pst::Inbox/000042 Subject`).
- `depth` 0 = in the job folder; `root_id` = the top-level file a child came from (used to redo a whole tree on resume).

`files.status`: `pending` → `running` → one of `done`, `partial` (read with warnings), `failed`, `password`,
`no_reader`, `duplicate` (same SHA-256 as a file already read), `ignored` (Thumbs.db, Office lock files).

### Temporary folder

`%TEMP%\project-analyzer\run-<time>-<pid>\` (or `PROJECT_ANALYZER_TEMP`): one subfolder per file being read, deleted
when it's done; the run folder is deleted at the end. `analyze.py show` uses `%TEMP%\project-analyzer\show\`.

## How the main algorithms work

- **Choosing the reader** (`kinds.py` → `readers.py` / `extract.py` / `mail.py`): by extension; unknown extensions are
  read as text if the bytes look like text, and `.xml` / `.jxl` are recognised as LandXML / JobXML by their content.
  `readers.py` runs first for most kinds and falls back to the ArtCraft handler in `extract.py` when it can't read a
  file (the reason is kept in the props, `reader.fallback`). Old Office formats go through LibreOffice first.
- **PDFs**: pdfplumber text and tables per page; pages under 30 characters are OCR'd with PdfCraft, then Tesseract.
- **Drawings**: CADCraft converts DWG to DXF in the temporary folder; ezdxf reads every layout's text, dimension text,
  block attributes (title-block fields), xrefs, images and underlays, layers and Civil 3D object counts.
- **Children**: handlers call `job.add_child(...)`; the pipeline reads each child immediately in its own temporary
  folder (streaming), so a 100,000-message mailbox never sits in memory or on disk. Depth is capped (`--max-depth`).
- **Duplicates**: a file whose SHA-256 matches an already-read file is marked `duplicate`; its text is stored once.
  When the original changes, a copy still in the job folder is read itself, and any other (a removed copy, the old
  place of a moved one, an attachment or archive member) keeps the old text as its own, in the same stored blocks
  (`store.Store._release_copies`, `projectdb.share_text`). When a container is read again from the same content
  (asked for, a better reader, --retry-failed), what was found inside it is deleted and made again; copies of those
  files elsewhere set their text aside first (`_set_aside_copies`, noted in `kept.*` details). At the end of the run
  (`settle_kept_copies`), once the container has been read: a copy whose original came back drops what it set aside
  and is a plain duplicate again; one whose original didn't keeps it as a file of its own.
- **References** (`references.py`): resolved in this order: the user's original folder (placed where the files show it
  landed), original locations *learned* from path-suffix matches, relative to the containing file, by path ending, by
  file name. Program files (fonts, plot styles) are ignored.
- **People** (`intel.py` + `signals.py`): strong evidence (email headers, document authors, title blocks, credentials,
  sign-offs) creates people; "J. Smith" in running text only attaches to someone already known.
- **Versions, stories, checks**: see the docstrings of `intel.py` and `insights.py`.

## How to extend

| To add | Do this | Test it |
|---|---|---|
| A file type | Map its extension in `kinds.py`; write a reader in `readers.py` (`job.add_text(label, markdown)`, `job.facts`, `job.summary`, `job.reader`, `job.add_child`, `job.add_ref`; raise `PasswordProtected` / `Skip`), wrap it with `_with_fallback` if an ArtCraft handler can stand in, register it in `HANDLERS` | A sample in `selftest.build_readers` and an `EXPECT` row plus a `check_readers` case |
| A document-number type | A `(label, regex)` pair in `_DOCREFS` (`signals.py`); for its own document, `DOCUMENT_REFS` in `insights.py` | `check_intel` |
| A detector | A `find_*` function in `signals.py`; call it in `Intel.build` pass 1 | `check_intel` |
| A check | A block in `Insights._checks` calling `flag(...)` | Plant the problem in `selftest.build_connected`; assert it in `check_insights` |
| A kb command | A `cmd_*` function and a `command(...)` entry in `kb.py`, logic in `knowledge.py` | `check_knowledge` |
| A command or an option, in the window | An `Action` or a `Field` in `actions.ACTIONS`, in plain words; no window code | `check_window` fails until it is there |
| A database column or table | Change `schema/project-db.sql` and the contract, rebuild the fixture (`python schema/make_fixture.py`), and tell the other two tools (they ship a copy of the schema and the fixture) | every check group |

After changing code, run `python selftest.py` (all checks must pass).

## The window

`Project Analyzer.pyw` opens `analyzer/window.py`, a thin layer over the commands. It never imports `analyze.py` or `kb.py`
and never changes a database: each thing a person can do is an `Action` in `actions.py`, and starting one runs the command
as its own process. That is what keeps the design's rules true: `readonly.protect` lasts for the rest of a process, which
a window that opens many jobs can't have; a crash in a reader can't take the window down; and the window stays small.

- **Output goes to a file, not a pipe,** so a run outlives the window: a closed pipe would end it with an error. `Task`
  reads the new lines four times a second and never waits. A run the window didn't start is seen from its run lock
  (`<slug>.db.run`) and followed through the database's `log` table, read-only.
- **Beside the AI and the MCPs.** Every five seconds a thread compares the sizes and dates of the job's `.db` and `-wal`
  files (`job_stamp`, nothing opened) and lists the job databases. A change from outside refreshes the Overview, at most
  once a minute during a run, and marks what other pages show as possibly out of date without replacing it. What the
  window's own commands write isn't news. Before a long job starts, `clash` looks for a run lock: `run`, `update`,
  `compact`, `intel`, `restore`, `outlook`, `knowledge`, `references` and `merge` all hold it now, so they refuse each
  other from the command line too. The lock file is one line, `PID CREATIONTIME` (the process id and when Windows
  started that process, `pipeline.take_run_lock`), so a lock left by a killed run is free once its id goes to another
  process; a lock from an older version, the id alone, is still read.
- **A record of anything that goes wrong.** A `.pyw` has no console. `window.keep_records` and `watch_over` write crashes
  (`faulthandler`), uncaught errors on any thread and hangs (with every thread's stack) to `window-problems.txt`, and
  `Project Analyzer.pyw` runs the window as a child so it can note any exit code but a normal close.
- **Working together.** `control.py` drives the open window through its own pages and buttons (`analyzer/control.py`):
  the window listens on 127.0.0.1, on a port Windows picks, with a random token in a file only this user can read.
  Requests wait in a queue for the window's thread. `App.history` records who did what, for both sides.
- **Any screen.** Everything is measured in characters of the font, so it follows Windows' scale. `fit_window` opens it
  within the work area, and `App._adapt` shortens, moves or folds what doesn't fit. `layout_problems` finds what's cut
  off. `PROJECT_ANALYZER_SCALE` and `PROJECT_ANALYZER_SCREEN` stand in for other displays in the tests.
- **Inside a packaged app** (the Claude desktop app, say) a process sees a private copy of AppData (`tools.private_view`).
  Python packages installed from there are invisible to a double-click, a scheduled task and any other terminal, though
  everything seems to work from inside. `check` and `install` warn about it, and `control.py open-window` opens the window
  through File Explorer, so it's the person's real one. To test what a person really gets, start it the same way.
- **Nothing can ask a question nobody sees.** A command's input is closed, so `analyze.interactive()` is false. The
  questions a console run asks are fields on the page ("These files aren't copies") or asked before starting.
- **Words:** `actions.plain` turns the commands' messages into the names on screen, from `ACTIONS` itself, and `outcome`
  never shows an error nothing caught; its details stay in the output file.
- **A new computer:** `actions.py` imports only the standard library (and `tools`, `readonly`, which do too), because
  `analyze.py` can't start until zstandard is installed. That's why the list of Python modules is in `tools.py`.
- **The look** is [The Monospace Web](https://owickstrom.github.io/the-monospace-web/) in dark mode, drawn with plain
  tkinter parts, since Windows' own controls can't look like that. No dependency: tkinter comes with Python, and the
  font, JetBrains Mono, ships in `analyzer\\fonts` with its licence and is loaded for the window alone (`FR_PRIVATE`), so
  it works on every computer with nothing installed.

## The connector for Claude

`connector.py` is an MCP server, so an AI app (the Claude app's chats, Claude Code, any MCP client) can do everything the
window can. It is built on the window's own `actions.ACTIONS`, not on `analyze.py` or `kb.py` directly, so the two can't
drift apart: each group of pages is one tool (`analyzer_find`, ...), with an `action` (the page) and its `values`, and a
page added to the window is a tool at once. The self-test proves every page and field is reachable and described.

- **The window's path for every call:** `actions.problems` checks the fields, `actions.clash` and one long job at a time
  keep two big ones apart, a page's `confirm` question comes back unless `confirmed: true` is passed, and the command
  runs as an `actions.Task`, its output in a file.
- **Long jobs are tasks.** An AI app gives up on a tool call after a minute or so, and a read takes hours. A quick page
  is waited for (`WAIT_QUICK`). A long one is answered with a task id, followed and stopped with `analyzer_task`, which
  also follows a read started elsewhere through its run lock and the `log` table. While a call waits, MCP progress
  notifications carry the read's progress line, when the app asked for them.
- **Outliving the chat.** `Task` starts its command out of the starter's Windows job where the job allows it
  (`CREATE_BREAKAWAY_FROM_JOB`), so an app that ends its connectors' processes doesn't end a read with them. The Claude
  app's job lets child processes leave by themselves (`SILENT_BREAKAWAY_OK`).
- **Side by side.** Each tool call has a thread of its own (`MOST_CALLS` at a time): the Claude app shares one connector
  between its chats. `notifications/cancelled` ends a call's wait at once. Task ids start with letters of this
  connector's own, so an old chat's id can't name a new command.
- **One long job at a time, across programs.** A long `Task` leaves a note in `%LOCALAPPDATA%\Project Analyzer\long
  jobs` (its process id and start time); `clash` refuses while another live one is there, so two windows, or the
  window and a chat, can't each start one. A note whose process ended is removed when looked at.
- **Words:** messages name `analyze.py` commands and options; `ai_words` puts the connector's own messages, and the
  commands' real options, in its terms. The pages that show the job's text (`TEXT_PAGES`) come back exactly as read.
- **The environment.** MCP libraries start a connector with a short list of the person's environment; `fill_environment`
  reads what's missing (PROJECT_KNOWLEDGE_DIR set for the user, ProgramData...) from the registry, so Claude sees the
  same jobs and programs as the window.
- **Civil 3D MCP's conventions:** tools named after the program, with titles and hints (read only, asks first), and the
  suite's good practices sent with the rules when an app connects.
- **Adding it to Claude** (`analyze.py claude`, *Set up > Use it from Claude*) writes one `mcpServers` entry into the
  Claude app's settings (`%APPDATA%\Claude`, and the Microsoft Store app's own copies) and Claude Code's
  `~/.claude.json`, after a backup. Both rewrite those files while they run, so with Claude open a waiter
  (`python -m analyzer.connector --when-claude-closes add`) makes the change once it closes; the newest wish wins. From
  inside the Claude app the waiter is started through WMI, outside the app's private view of AppData, since the app's
  processes end with it; that's why the wish goes on its command line rather than in a file. The waiter's pid file has
  a heartbeat, so one a restart left behind is taken over, and what goes wrong is written to `claude-change.log`.
  `check` reports where Claude has the connector, and when it names a Python or folder that has moved since.
- **Only the standard library**, like `actions.py`: it starts, and says what's missing, before the packages are there.

## Plug-ins

`analyzer/plugins.py` (standard library only): a plug-in is a folder with a `plugin.json`, listed in
`%LOCALAPPDATA%\Project Analyzer\plug-ins\plugins.json` (a copy in `plug-ins\<name>`, or a developer's checkout linked
where it is).

- **Its pages are `actions.Action`s** in the "Plug-ins" group with `program` set: `command_line` runs `<its Python> -m
  <module> <command> [options]` instead of a script of this repo, as its own process (`Task`), with the window's checks
  and questions. They never join `actions.ACTIONS`, the contract with analyze.py and kb.py that `check_window` holds to
  exactly; `plugins.all_actions()` and `plugins.by_key()` give both, for the window's list, `control.py` and the
  connector's `analyzer_plugins` tool.
- **Its own Python** (a venv in its folder) holds its packages, so the analyzer's own stay as they are; setting it up
  (`plugins setup`, a button on the Plug-ins page) downloads them from pypi.org after a yes.
- **Nothing a plug-in does can stop the analyzer:** a damaged manifest, one needing a newer analyzer, or a page whose
  key is taken is listed with its problem and adds nothing.
- **Capabilities:** `mcp_server` (its own connector, added to Claude with `connector.change_claude(name=, wanted=)`;
  the waiter keeps a wish per connector), `mail_source` (what reads Outlook folders linked to jobs) and `pdf_reader`
  (what reads a job's scanned PDF pages thoroughly: its `pages` command sorts pages, its `read` command reads the
  chosen ones; `thorough.py`).

## How this fits the suite

The whole suite, and how its four repositories relate, is drawn in [SUITE-MAP.md](SUITE-MAP.md). Project Analyzer
is the hub:

- **The job's project database** (`<shared>\projects\<slug>.db`) is its output and the suite's meeting place. The
  contract is [suite-knowledge.md](suite-knowledge.md) and [`schema/project-db.sql`](../schema/project-db.sql);
  Civil 3D MCP and TBC MCP ship byte-for-byte copies of the schema and of `schema/fixture.db` /
  `fixture-practices.json`, refreshed by `python schema/sync_copies.py` and checked by hash in their tests.
- **Civil 3D MCP and TBC MCP** read everything in it (`civil3d_project_notes`, TBC MCP's `projects.py`) and write
  only their own `facts` and `folders` rows (`tool = 'civil3d'` / `'tbc'`). All three share `<shared>\practices.json`
  (`practices.py`). Nothing here imports or starts them; `suitetest.py` runs their project-notes code against one
  database, when their checkouts are next to this one.
- **Outlook Classic Reader** is a plug-in (`plugins.py`): its `mail_source` (`outlook_reader_mcp.export`) streams a
  job's linked Outlook folders as JSON lines into `outlook.py`, and its pages and its own MCP server join the window,
  `control.py` and Claude. The job list its connector is limited to is `<shared>\outlook-reader-folders.json`.
- **PDF Crosscheck** is a plug-in too: its `pdf_reader` reads a job's scanned PDF pages with every reader and OCR
  engine on the computer (`analyze.py pdfs`, `thorough.py`), on a temporary copy, about a minute a page. Its text
  replaces those pages' text; the numbers its readers didn't agree on become checks.
- **Claude** reaches the analyzer through `connector.py` (`analyzer_*` tools, Civil 3D MCP's conventions), built on
  the window's own `actions.ACTIONS`.

## Known limits

- Civil 3D objects in drawings are listed by type and count only; Civil 3D MCP reads them.
- No reader for video/audio, Revit, GIS formats: listed and fingerprinted; paths inside them are still collected.
- OCR is weaker on handwriting, angled photos and low-resolution faxes.
- The audit hook sees everything Python does; it can't see inside external programs (they only get temporary
  copies). Marking the drive read-only in Windows covers that too (README).
- The database must be on a local disk.
- Everything has been tested on built test data and public Outlook test files; not yet on a real project.
