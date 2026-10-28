# Changelog

The version is in `analyzer/__init__.py` (`__version__`); `python analyze.py --version` and `python kb.py --version`
print it. Each release is tagged `vX.Y.Z` in Git.

## v0.3.0 (2026-10-27)

### Installing what it needs
- New `analyze.py install`: for each missing Python package group and program it asks y/N. pip installs the
  packages; winget opens each program's own installer, so you choose the folder and accept its licence yourself
  (no `--accept-*` flags). WordCraft isn't in winget, so its link is printed. Without a terminal nothing is
  installed and the commands are printed.
- Programs are found wherever they are installed. The analyzer looks first in a folder you typed when `install`
  asked (remembered in `%LOCALAPPDATA%\Project Analyzer\programs.json`), then in the usual folder, then in the
  folder Windows recorded (Apps & features). It still never looks on PATH.
- A warning when something is missing, after `install` and at the start of every `run`: which files won't be read,
  that the analyzer might not work correctly, and that a later run doesn't retry them.
- `check` also checks Python 3.12+. For a missing program it says what that program reads, what happens without
  it, and how to install it.
- README Setup lists every program and Python package: what each reads, what happens without it, and its winget
  command.

### User Knowledge, per job
- Each job has a User Knowledge folder, `<shared>\projects\<slug>\User Knowledge\`, for the user's own documents
  about how the job must be done (proposal guidelines, requirements for a building type, standards, code books).
- `analyze.py run` reads it after the job folder; new `analyze.py knowledge` reads only it (also without a job
  folder). It's protected like the job folder; documents removed from it drop out of the database.
- Its documents are stored and searchable like job files, under paths starting with `<user knowledge>\`, and kept
  out of the job's people, timeline, checks, references, change checks and counts. `status` and REPORT.md show them
  separately; report links open them in the User Knowledge folder.

### Each tool works on its own
- The contract (`docs/suite-knowledge.md`) now says so: no tool needs another installed or at a matching version;
  schema 1 only grows (readers ignore what they don't know); whoever comes first creates the database and folders.
- `schema/fixture.db` has one user-knowledge document, for the MCPs' tests.

## v0.2.0 (2026-10-27)

Project Analyzer becomes the suite's reader and keeps everything in one project database per job, shared with Civil
3D MCP and TBC MCP. Not compatible with 0.1.0 output folders: run the job again.

### One database per job, no copies
- Everything learned goes into `<shared>\projects\<slug>.db` (`docs/suite-knowledge.md`, `schema/project-db.sql`):
  every file's text as Markdown in labelled parts (pages, sheets, layouts, slides), zstd-compressed in blocks shared
  by many small files, with a full-text index; details (props), references, connections, and the knowledge base.
- No output folder any more: no text files, previews, sheet CSVs or copies of files found inside archives and emails.
  Temporary copies are deleted as soon as each file is read.
- Commands take `--project NAME` (or `--db PATH`) instead of `--out`.
- Reports and views are written only on request: `analyze.py report --to DIR` / `kb.py report --to DIR`; their links
  open the job's own files.
- New: `kb.py read` (a file's text), `kb.py search` also searches every file's text, `analyze.py show` (a temporary
  picture of a drawing, PDF page or photo).

### Read-only job folder
- A guard (Python audit hook) refuses any write, delete, rename, date change, database or program start inside the job
  folder and the original folders, for the whole run; programs get only temporary copies; file ids are checked.
- Every run ends by checking the job folder is unchanged; `analyze.py verify-source` re-hashes every file.

### Better readers (Markdown first, ArtCraft as fallback)
- Word: pandoc, with tracked changes and comments; PDF: pdfplumber with tables, OCR by PdfCraft then Tesseract;
  Excel and PowerPoint: markitdown; old .doc / .ppt / .pps / .vsd / .pub through LibreOffice.
- Drawings: ezdxf (DWG via CADCraft's DXF): text per layout, dimension text, title-block fields, xrefs, images,
  layers, Civil 3D object counts.
- New readers for LandXML, Trimble JobXML and PNEZD point files.

### Suite
- The analyzer's knowledge tables are the suite's: facts carry the tool that wrote them; another tool's facts are
  never changed. Good practices for every job in `<shared>\practices.json` (`kb.py practices`).
- `shared.py` (link-shared / sync-shared) is gone: there's nothing to sync.
- Export is a snapshot of the database; merge works database to database.

## v0.1.0 (2026-10-25)

The first release. Passes its self-test (a built test folder of every file type, plus real Outlook files from
open-source test suites), but hasn't been run on a real project yet.

### Step 1: extraction (`analyze.py`)
- Opens every file in a folder or drive, read-only, working on local copies: Word/RTF/ODT (WordCraft), PDF with OCR
  (PdfCraft), Excel (GridCraft), drawings DWG/DXF with all their text (CADCraft), PowerPoint, Visio, emails
  (.msg/.eml/.mht), mailboxes (.pst/.ost/.mbox), archives (7-Zip, nested), photos (date, camera, GPS, OCR), text and
  unknown text files.
- Files inside files (attachments, archive members) are opened too, to a set depth. Copies are read once (SHA-256).
- Resumable runs, a database of every file (`analysis.db`), `REPORT.md` of what couldn't be read, `inventory.csv`.
- `survey` estimates the run time; `check` confirms the tools are installed.

### Copied project folders
- Asks at the start whether the folder is a copy and where the original was.
- Finds references between files (xrefs, data shortcuts, links, paths), works out the original location, resolves
  them relative to the analysed folder, and lists missing files (`REFERENCES.md`, `relink_map.csv`).

### Automatic connections (`analyze.py intel`, `find`)
- Phase 1: people with aliases, organizations, places, document numbers, stations, structures, amounts, a timeline,
  email threads, document versions with what changed.
- Phase 2: who emails whom, attachments and replies, story lines, checks (conflicting amounts, unanswered RFIs,
  versions after FINAL, photo date conflicts, quiet periods), interactive graph and timeline pages.

### Step 2: the knowledge base (`kb.py`)
- Structured like civil3d-mcp-unified's knowledge: summaries, facts that must cite their sources, corrections that
  supersede, contradictions, questions, standing rules; views OVERVIEW / TIMELINE / PEOPLE / ISSUES / INDEX.
- A reading queue (folder order, or most important first), search, and batch import.

### Shared project knowledge
- One knowledge base per job shared with Civil 3D MCP and TBC MCP (`link-shared`, `sync-shared`), following
  `docs/shared-project-knowledge.md`.

### Moving and merging knowledge
- `export` (knowledge or full package), `import-package` (set up on another computer), `merge` (add a colleague's
  knowledge without duplicates). Tutorial: `docs/TRANSFER-AND-MERGE.md`.

### Privacy
- No project data in the repository: analyses and packages are refused inside it, and `.gitignore` blocks project
  file types and outputs.
