# Changelog

The version is in `analyzer/__init__.py` (`__version__`); `python analyze.py --version` and `python kb.py --version`
print it. Each release is tagged `vX.Y.Z` in Git.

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
