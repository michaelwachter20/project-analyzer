# Shared project knowledge (suite contract)

Project Analyzer, [civil3d-mcp-unified](https://github.com/michaelwachter20/civil3d-mcp-unified) and TBC MCP keep
what they learn about **one job** in the same plain files, so each tool starts out knowing what the others learned.
This page is the contract all three follow. The format is the one civil3d-mcp-unified already uses
(`src/tools/projectNotes.ts`), so no tool needs another tool's code.

## Where

`<shared dir>` = the `CIVIL3D_KNOWLEDGE_DIR` environment variable, else `Documents\Civil3DMcp-KnowledgeBase`.

If only the pre-2.2.0 folder `Documents\Civil3DMcp` exists, move it to the new name once before creating anything
(as civil3d-mcp-unified does), so a new empty folder never strands someone's existing knowledge.

```
<shared dir>\
  projects\
    <slug>.json          the job's notes and linked folders (below)
    <slug>\              the job's files folder
      analysis\          Project Analyzer's reports: OVERVIEW.md, TIMELINE.md, PEOPLE.md, ISSUES.md, INDEX.md
        intel\           its automatic findings: CHECKS.md (problems to follow up), STORIES.md (each RFI / change
                         order from first mention to last), ENTITIES.md, TIMELINE.md, THREADS.md, VERSIONS.md,
                         AMOUNTS.md, REFERENCES.md and relink_map.csv (see Copied project folders), and
                         graph.html / timeline.html (interactive pages for people to open)
      (anything else)    reference files the user drops in (PDFs, spreadsheets, images, subfolders)
```

Other files in `<shared dir>` (civil3d-mcp-unified's `preferences.json`, `memory\`, `skills\`, `scripts\`) belong to
that tool. **General know-how stays in each tool's own knowledge base**; only facts about a job are shared.

## `<slug>.json`

```json
{
  "name": "Elm Street Drainage",
  "folders": ["E:\\Jobs\\Elm Street\\CAD", "E:\\Jobs\\Elm Street\\TBC"],
  "notes": [
    {"id": "note-1", "note": "Point group Hide holds the shots beyond the right-of-way.", "added": "2026-10-20T10:00:00.000Z"},
    {"id": "note-2", "note": "The TBC project uses the NAD83 Illinois East zone.", "added": "2026-10-21T08:00:00.000Z", "source": "tbc"},
    {"id": "note-3", "note": "The culvert is upsized to 36-inch RCP. (2026-10-03) [source: Documents\\minutes.docx; fact-1]",
     "added": "2026-10-25T21:42:47.123Z", "source": "project-analyzer"}
  ]
}
```

| Field | Rule |
|---|---|
| slug | `name` lowercased, every run of non-alphanumerics replaced by `-`, trimmed of `-`, at most 64 characters |
| `folders` | Absolute folders of the job (drawings, TBC projects, documents). A file belongs to the project with the **deepest** linked folder that contains it (case-insensitive prefix match). Add folders; never remove another tool's |
| `notes[].id` | `note-N`, N = highest existing number + 1. Never reused |
| `notes[].note` | One line, one fact about this job. Duplicate check (case-insensitive) before adding |
| `notes[].added` / `updated` | UTC, JavaScript `toISOString()` form: `2026-10-25T21:42:47.123Z` |
| `notes[].source` | Which tool wrote it: `project-analyzer`, `tbc`. **Missing = civil3d-mcp-unified** (it predates the field). Tools must keep fields they don't know |
| other top-level fields | Keep them; a tool may add its own (prefix with the tool name) |

## Rules

1. **Each tool owns its notes.** A tool updates or removes only notes whose `source` is its own. To correct another
   tool's note, add a new note that says so; never rewrite or delete it.
2. **Add, never delete** the rest: folders, files and other tools' notes stay.
3. **Atomic writes**: write a temp file in the same folder and rename it over the original. Read with BOM tolerance
   (`utf-8-sig`); write UTF-8 without BOM, LF line endings, 2-space indent. Skip (never rewrite) a file that doesn't
   parse.
4. **Re-read before writing.** Another tool may have written since you last read; merge into the latest file.
5. **Cite sources when you can**, at the end of the note: `[source: <file or place>]`. Project Analyzer ends its notes
   `[source: <file>; fact-N]` so it can update them when the fact is corrected.
6. **Privacy**: no licensee or company names from software licenses, no user-profile paths, no passwords. Project
   people and organizations are fine (they're the job's facts).
7. **Ask the user** before a tool adds notes on its own initiative (Project Analyzer adds them only when the user runs
   `kb.py sync-shared`).
8. **No job data in any tool's repository.** Repositories hold code and *general* know-how only. Job facts go in the
   shared project files above (outside every repo); job files and analysis output stay in the user's own folders. Each
   tool enforces this itself: it refuses to save general knowledge (lessons, skills, scripts, preferences, notes on
   commands) that names a job, its folders or files, or a path on a project drive or in a user profile, and points
   the AI at the project notes instead; its `.gitignore` blocks job file types (drawings, PDFs, Office files, email,
   archives, images, survey and TBC data) dropped into the repo by mistake.

## Copied project folders

Job folders are usually **copies** of a project from somewhere else (another drive, a server), unless the user says
otherwise. Files in them still point at the original location: drawings' xrefs, images and data shortcuts, TBC
projects' imported files, spreadsheet links, paths written in emails. A tool must not assume such a path is gone, and
must not assume it's the right file either: translate it to the copy first.

Project Analyzer works this out for the whole job and shares it:

| Where | What |
|---|---|
| `<slug>.json` → `project-analyzer_root` | The analysed copy's top folder (absolute) |
| `<slug>.json` → `project-analyzer_copy` | Whether it's a copy, and of what, as the user answered (or "assumed") |
| `<slug>.json` → `project-analyzer_original_locations` | `[{"original": "p:\\jobs\\1234 elm st", "in_copy": "Project"}]`: a path starting with `original` is, in the copy, `<root>\<in_copy>\<rest of the path>` |
| `analysis\intel\relink_map.csv` | Every path written in the job's files → its place in the copy, relative to `<root>`, with a status (found, found by name, ambiguous, missing) and, when missing, where it should be |
| `analysis\intel\REFERENCES.md` | The same for people: what's missing, where it belongs, and which files need it |

To translate a path: look it up in `relink_map.csv` (case-insensitive); if it isn't there, apply
`project-analyzer_original_locations`; if neither helps, say so to the user rather than guess. A tool that finds or
fixes a reference itself should record it as a note in the reference formats below
(`TOPO xref of CAD\Site.dwg is CAD\Topo.dwg in the copy [source: ...]`).

## Reference formats

Write references in notes the same way in every tool, so the analyzer's automatic connections (`analyze.py intel`)
can tie a note to every document that mentions the same thing:

| Thing | Write it as | Not |
|---|---|---|
| Dates | `2026-10-03` (ISO) | 10/3/26, Oct 3rd |
| Stations | `12+50` (add decimals only when they matter: `12+50.25`) | Sta. 1250, 12.50 |
| Structures | `MH-3`, `CB-12`, `FES-1` (prefix, hyphen, number) | manhole 3, MH #3 |
| Sheets | `C-104` (letters, hyphen, number) | sheet C104, Sht 104 |
| Document numbers | `RFI 12`, `CO 4`, `PCO 7`, `Submittal 3`, `ASI 2`, `Addendum 1`, `Pay App 5` | RFI-012, Change Order #4 |
| Amounts | `$12,500.00` | 12.5k |
| People | Full name, then initials if that's how the files write it: `John Smith (J. Smith)` | |

## What each tool does

| Tool | Writes | Reads |
|---|---|---|
| civil3d-mcp-unified | Notes (no `source`), folders, via `civil3d_project_notes` | Notes and the files list, returned with the first code result when the active drawing is in a linked folder |
| TBC MCP | Notes with `source: "tbc"`, folders, via `tbc_project_notes` | The same, for the open TBC project (`.vce`); points the AI at `analysis\OVERVIEW.md` when it exists |
| Project Analyzer | Key facts as notes (`source: "project-analyzer"`), drawing folders found on the drive, `analysis\` and `analysis\intel\` reports, via `kb.py sync-shared` | Every other tool's notes, as facts sourced to `shared:<tool>:note-N` (a changed note supersedes its fact) |

## Later (not in the format yet)

Structured cross-references (which documents mention structure MH-3, sheet C-104 or station 12+50) are in
`analysis\intel\ENTITIES.md` as text today. A machine-readable form, for example `analysis\intel\entities.json`, would
let Civil 3D or TBC look up a selected object's history directly.
