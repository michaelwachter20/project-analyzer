# Suite map: how the programs fit together

Four programs that work as one team, and a fifth, PDF Crosscheck, that only adds pages to Project Analyzer. This page is the map across all of them: what each one is, where it
runs, what it reads and writes, how they find each other, and which contracts hold them together. Start here, then
open the repository you need and read its `CLAUDE.md` (rules for changing it) and `docs/ARCHITECTURE.md` (how it
works inside). Every code file opens with a header saying what it is for and how it fits.

The repositories sit side by side (`Documents\GitHub\<name>`); each one's guide links here as
`../project-analyzer/docs/SUITE-MAP.md`, which assumes that layout.

| Program | Repository | Language, where it runs | Role |
|---|---|---|---|
| **Project Analyzer** | `project-analyzer` | Python 3.12, its own window, command line and AI connector | The project manager: reads a job folder (strictly read-only) and keeps everything it learns in the job's project database |
| **Outlook Classic Reader** | `outlook-classic-reader` | Python, a separate process with its own virtual environment | Reads Outlook Classic strictly read-only. A plug-in of Project Analyzer (its mail source) and an MCP server of its own |
| **PDF Crosscheck** | `pdf-crosscheck-plugin` | Python, a separate process with its own virtual environments | Reads the PDFs a person picks with every PDF reader and OCR engine, compares them word by word and writes Markdown. A plug-in of Project Analyzer that also works alone; it never opens a job database, and jobs are never read through it |
| **Civil 3D MCP** | `civil3d-mcp-unified` | TypeScript MCP server (Node.js) + C# plugin inside Autodesk Civil 3D 2027 | A worker: lets an AI do the work in the open Civil 3D drawing |
| **TBC MCP** | `tbc-mcp` | Python MCP server (CPython) + IronPython 3.4 bridge macro inside Trimble Business Center | A worker: lets an AI do the work in the open TBC project |

## The picture

```mermaid
flowchart LR
    J[("Job folder<br/>(often a network drive)<br/>READ ONLY")] --> PA
    OL[("Outlook Classic<br/>READ ONLY")] --> OR["Outlook Classic Reader<br/>(plug-in, own Python)"]
    OR -- "JSON lines over a pipe<br/>(mail_source)" --> PA["Project Analyzer<br/>analyze.py / kb.py / window / connector"]
    PA --> DB[("&lt;shared&gt;\projects\&lt;job&gt;.db<br/>one SQLite database per job")]
    PR[("&lt;shared&gt;\practices.json<br/>good practices")]
    UK[("&lt;shared&gt;\projects\&lt;job&gt;\User Knowledge\<br/>the user's own documents")] --> PA
    C3["Civil 3D MCP<br/>src/ (TS) + plugin (C#)"] <-- "reads; writes only its own facts/folders" --> DB
    TB["TBC MCP<br/>mcp_server/ + bridge"] <-- "reads; writes only its own facts/folders" --> DB
    C3 <--> PR
    TB <--> PR
    PA <--> PR
    C3 -- "JSON-RPC, TCP 127.0.0.1:8080" --> CAD["Civil 3D 2027<br/>(the open drawing)"]
    TB -- "token-protected TCP 127.0.0.1:47821+" --> TBC["Trimble Business Center<br/>(the open project)"]
    AI["AI app (Claude, any MCP client)"] -- "MCP stdio" --> C3
    AI -- "MCP stdio" --> TB
    AI -- "MCP stdio" --> PA
    AI -. "MCP stdio (optional)" .-> OR
```

## Each program in one paragraph

**Project Analyzer** walks a job folder, copies each file to a temporary folder, reads it (PDF, Word, Excel, DWG/DXF,
LandXML, survey formats, emails, archives...) and stores the text, details, references, people, timeline, versions and
checks in the job's database. `analyzer/readonly.py` refuses any write into the job folder or onto any network drive,
and every run ends by proving the job folder is unchanged. Front ends: `analyze.py` (commands), `kb.py` (the checked
knowledge base: facts, questions, rules), `analyzer/window.py` (the desktop window, with a tray icon), and
`analyzer/connector.py` (an MCP server exposing the window's commands to an AI). Plug-ins (`analyzer/plugins.py`) add
pages and sources; the Outlook reader is the first. Start with its `CLAUDE.md` and `docs/ARCHITECTURE.md`.

**Outlook Classic Reader** talks to Outlook Classic over COM and never changes anything in Outlook. Project Analyzer
runs it as `<its Python> -m outlook_reader_mcp.export` to bring a job's emails and attachments into the job database
(`analyzer/outlook.py`: linked Outlook folders, read by Message-ID so nothing is read twice). It can be limited to the
folders linked to jobs: Project Analyzer writes that list to `<shared>\outlook-reader-folders.json` and hands its path
to the reader. On its own it is also an MCP server an AI can use to read mail, calendar and contacts. Project Analyzer
never imports the package: it installs the repository as a plug-in with its own `.venv` and runs its modules as child
processes (`export folders`, `export messages --folder F --known-stdin`, and the window pages `pages check|folders`).
The reader never opens a job database, job folder or network path; the only file it writes is its own audit log
(`%LOCALAPPDATA%\outlook-classic-reader\audit.log`), and attachments travel base64 in memory, never saved to disk.
Start with its `CLAUDE.md` and `docs/ARCHITECTURE.md`.

**Civil 3D MCP** has two halves. The TypeScript server (`src/`) speaks MCP to the AI, validates every call against
a schema, enforces approval for anything destructive (single-use tokens bound to the parameters and the drawing),
keeps the know-how (preferences, lessons, skills, scripts) and reads the job database. The C# plugin
(`Civil3D-MCP-Plugin/`) is the only code that touches a drawing: it listens on 127.0.0.1:8080 only after the user
turns the AI connection on, and runs every request through one host gate (`CivilExecution`: reads on the main thread,
writes as one transaction and one undo step). It also runs AI-written C# through Roslyn in a sandbox. Start with its
`CLAUDE.md` and `docs/ARCHITECTURE.md`.

**TBC MCP** follows the same pattern for Trimble Business Center: the CPython server (`mcp_server/tbc_mcp_server.py`)
speaks MCP and holds the safety layer; the bridge macro (`tbc_macro/TbcMcpBridge.py`, IronPython inside TBC) runs a
token-protected socket server and executes requests on TBC's UI thread; larger TBC-side logic is sent per call from
`mcp_server/ipy/`. They exchange one JSON line per request over TCP on 127.0.0.1 (from port 47821), with the key the
bridge writes to `%LOCALAPPDATA%\TBC-MCP\sessions\<pid>.json` (one file per TBC window with the connection on). It reads the same job database and practices
(`projects.py`, `practices.py`): it finds the job of the open `.vce` through `meta.source_root` and the `folders`
rows (deepest folder wins), opens the database read-only to read, writes only `tool='tbc'` facts and folders, and
corrects another tool's fact by adding one with `supersedes`. Without Project Analyzer it reads a job's Word, Excel
and PowerPoint user-knowledge files itself (`office_text.py`). Start with its `CLAUDE.md` and `docs/ARCHITECTURE.md`.

## What they share (and nothing else)

No program imports, starts or needs another one. Each works alone; when several are on one PC they meet in the
**shared folder**, `<shared>` = `Documents\Project Knowledge` (or `PROJECT_KNOWLEDGE_DIR`; full rules in
[suite-knowledge.md](suite-knowledge.md)). It must be on a local disk.

| Place | What | Who writes | Who reads |
|---|---|---|---|
| `<shared>\projects\<slug>.db` | The job's project database (files, text, facts, people, timeline, checks, emails...) | Project Analyzer fills it; each MCP adds and changes only its own `facts` and `folders` rows | All |
| `<shared>\projects\<slug>\User Knowledge\` | The user's own reference documents for a job (guidelines, standards) | Only the user (a tool only creates the empty folder) | All |
| `<shared>\practices.json` | Good practices true on every job | Each tool only its own entries, after asking the user | All |
| `<shared>\civil3d\`, `<shared>\tbc\` | Each MCP's learned know-how (preferences, lessons, skills, scripts) | That MCP only | That MCP only |
| `<shared>\outlook-reader-folders.json` | The Outlook folders linked to jobs | Project Analyzer | Outlook Classic Reader |
| `%LOCALAPPDATA%\Project Analyzer\plug-ins\` | Installed plug-ins (copies or linked checkouts) | Project Analyzer | Project Analyzer |

Three kinds of knowledge, kept apart on purpose: **about this job** goes in the project database; **true on every
job** (engineering practice) goes in `practices.json`; **how to drive one program** goes in that program's know-how.
None of the repositories may hold job data: code, tests, skills and docs use made-up examples only, and each
repository has a test that audits its shipped know-how for job names, paths and people.

## Contracts and where they are guarded

| Contract | Source of truth | Copies | Guarded by |
|---|---|---|---|
| Project database layout | `project-analyzer/schema/project-db.sql` | `civil3d-mcp-unified/src/tools/project-db.sql`, `tbc-mcp/mcp_server/project-db.sql` (byte for byte) | Hash checks in each MCP's tests (`tests/project_notes.test.ts`, `tests/test_project_knowledge.py`); `schema/sync_copies.py` makes new copies |
| Made-up test job | `project-analyzer/schema/fixture.db`, `fixture-practices.json` (`schema/make_fixture.py`) | each MCP's `tests/fixtures/` | The same hash checks |
| Rules for the shared folder | [suite-knowledge.md](suite-knowledge.md) | - | Each tool's tests of its own reading and writing |
| Plug-in manifest | `project-analyzer/analyzer/plugins.py` (docstring) | `outlook-classic-reader/plugin.json`, `pdf-crosscheck-plugin/plugin.json` | Project Analyzer's self-test; each plug-in's tests |
| Mail export (JSON lines: one line per message, `{"seen"}` / `{"skipped"}` lines, a final `{"done", ...}`, or one `{"error", "code"}` line; codes `not_running`, `new_outlook`, `unsigned` mean "Outlook closed") | `outlook-classic-reader/src/outlook_reader_mcp/export.py` | read by `project-analyzer/analyzer/outlook.py` (`_stream`, `sync_folder`) | Both repositories' tests |

A schema only ever grows (new tables, new columns at the end); a reader ignores what it doesn't know, and a tool
refuses to *write* a database newer than it knows.

Who writes which tables: Project Analyzer alone writes `files`, `props`, `text_*`, `refs`, `intel_*` and `log`; the
MCPs write only their own `facts` and `folders` rows (`tool = 'civil3d'` / `'tbc'`), retire rather than delete, and
correct another tool's fact by adding one that `supersedes` it. The MCPs lean on what the analyzer found: `refs` and
`meta.reference_roots` for `locate` (translating paths written in copied job files), `intel_series` for `latest`,
and the `<outlook>\` file rows for emails. Outlook Classic Reader is not a party to the database contract (it never
opens a job database); that is why [suite-knowledge.md](suite-knowledge.md) speaks of three tools.

Testing across the suite: `project-analyzer/suitetest.py` runs TBC MCP's `mcp_server/projects.py` and Civil 3D
MCP's `build/tools/projectNotes.js` against one fixture database while the analyzer writes to it (when the sibling
repositories are checked out), and `testjob.py` builds a made-up job for Civil 3D MCP's live test plan. Each
repository's own offline checks are listed in its `CLAUDE.md`; several need git on PATH.

## Safety rules that hold across the suite

- **Job folders and network drives are read-only** for every program. Project Analyzer enforces it in
  `analyzer/readonly.py`; the MCPs never write there either (Civil 3D MCP's plugin writes files only through
  `FileBoundary.cs`). The one exception is a file the user explicitly asks to save or edit there.
- **Outlook is read-only**: the reader never sends, moves, deletes or marks anything.
- **Drawings and TBC projects change only through the worker's own path**: Civil 3D's plugin and its host gate; TBC's
  bridge on the UI thread. Destructive actions need the user's approval.
- **Collected survey data is never changed** (point coordinates, elevations, descriptions, numbers); labels may move.
- **Each MCP listens on loopback only** (127.0.0.1), and only while the user has the connection turned on.

## Ports and entry points

| Program | How an AI or a person starts it | Listens on |
|---|---|---|
| Project Analyzer | `python analyze.py ...`, `python kb.py ...`, the window (double-click `Project Analyzer.pyw`), `python connector.py` (MCP stdio) | the open window: TCP 127.0.0.1, a port Windows picks, with a token (`control.py`); the connector: stdio |
| Outlook Classic Reader | `python -m outlook_reader_mcp` (MCP stdio); `-m outlook_reader_mcp.export` / `.pages` from Project Analyzer | nothing (stdio, pipes) |
| Civil 3D MCP | the AI app starts `build/index.js` (MCP stdio); the user turns on the plugin with `C3DMCPSTART` or the ribbon | plugin: TCP 127.0.0.1:8080; server: HTTP bridge 127.0.0.1:3000 |
| TBC MCP | the AI app starts `mcp_server/tbc_mcp_server.py` (MCP stdio); the user starts the bridge from TBC's ribbon (Macros > MCP) | bridge: TCP 127.0.0.1:47821 and up, with a session token |

## Typical flows

1. **A job is read.** Project Analyzer reads the job folder (and the user knowledge folder, and the job's linked
   Outlook folders through the reader) into `<shared>\projects\<slug>.db`, proving afterwards that the job folder is
   unchanged.
2. **Work in Civil 3D or TBC.** The MCP finds the job from the open drawing's or project's folder, reads the overview
   and facts from the database for context (reference only: never as data for edits), does the work in the program,
   and, after asking the user, records what it learned: job facts as its own `facts` rows, general practice in
   `practices.json`, how-to know-how in its own folder.
3. **The other tools see it.** A fact one MCP adds is seen by the other MCP and by Project Analyzer's `kb.py`.
