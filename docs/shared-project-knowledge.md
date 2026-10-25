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
        intel\           its automatic connections: ENTITIES.md, TIMELINE.md, THREADS.md, VERSIONS.md, AMOUNTS.md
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
   (`utf-8-sig`); write UTF-8 without BOM. Skip (never rewrite) a file that doesn't parse.
4. **Re-read before writing.** Another tool may have written since you last read; merge into the latest file.
5. **Cite sources when you can**, at the end of the note: `[source: <file or place>]`. Project Analyzer ends its notes
   `[source: <file>; fact-N]` so it can update them when the fact is corrected.
6. **Privacy**: no licensee or company names from software licenses, no user-profile paths, no passwords. Project
   people and organizations are fine (they're the job's facts).
7. **Ask the user** before a tool adds notes on its own initiative (Project Analyzer adds them only when the user runs
   `kb.py sync-shared`).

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
