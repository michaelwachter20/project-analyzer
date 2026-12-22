# Knowledge base design (step 2)

> The design as it was made, kept for its reasons. How it works now is in [ARCHITECTURE.md](ARCHITECTURE.md), `kb.py --help`
> and `analyzer/knowledge.py`.

Step 1 (`analyze.py run`) turns every file into text. Step 2 is reading that text and keeping what's learned so
that any later session, or a colleague, can answer questions about the project without rereading everything. This
design copies the knowledge storage of [civil3d-mcp-unified](https://github.com/michaelwachter20/civil3d-mcp-unified) (`src/tools/knowledgeBase.ts`,
`projectNotes.ts`, `skillsLibrary.ts`, `serverInstructions.ts`) and adapts it to project analysis.

## What civil3d-mcp-unified does

| Piece | File | What it holds | Rules |
|---|---|---|---|
| Preferences | `preferences.json` | The user's standing rules, one line each (`pref-N`) | Sent with every new chat's instructions |
| Lessons | `memory\lessons.jsonl` | One non-obvious fact per line, tagged with **topics** and the **Civil 3D release** (`lesson-N`) | Append-only; found by topic match; a lesson from another release gets a "check it still applies" note and can't be removed |
| Skills | `skills\**\*.skill.md` | Step-by-step procedures: frontmatter (name, category, description, parameters, versions) + When to use / Rules / Script / Pitfalls | Built-in + user's own (user's wins); replacing one archives the old version in `_archive`; retiring archives it |
| Project notes | `projects\<project>.json` | Facts about one job (`note-N`), matched to the job by its folders | Kept apart from general knowledge |
| Project files | `projects\<project>\` | Reference files the user drops in | Listed and read on demand |

Principles behind it:

1. **Plain files in one folder.** They're readable and editable in Notepad, can be pointed elsewhere with an environment variable, and can be shared by pointing a team at one folder.
2. **Separate by scope.** General knowledge (lessons, skills) never contains job specifics; job facts go in project notes.
3. **Add, never delete.** Corrections are added rather than overwriting; old versions are archived; anything removed is retired to an archive.
4. **Small atomic entries** with stable ids, `added`/`updated` timestamps, and duplicate checks on add.
5. **Atomic writes**: write a temp file and rename it, so a crash never leaves half a file.
6. **Retrieval by topic.** Each entry has topics, and matching entries surface automatically when the work touches them.
7. **Progressive disclosure.** Each session starts with the preferences and a list of skills (name + one line); details are read on demand.
8. **Ask before saving.** Privacy: no licensee names or user-profile paths in anything shared.

## Adapted for project analysis

The knowledge lives in the job's project database (`<shared>\projects\<slug>.db`), next to the text of every file
the analyzer read, and shared with Civil 3D MCP and TBC MCP ([suite-knowledge.md](suite-knowledge.md)).

| Piece | Table | What it holds | Copied from |
|---|---|---|---|
| Rules | `rules` | Your standing rules for this job ("the 2019 folder is superseded drafts", "the City is the owner"), `rule-N` | preferences |
| **File summaries** | `summaries` | One row per file read: summary, key points, people, dates | new: the reading log; also what makes reading resumable |
| **Facts** | `facts` | One fact per row (`fact-N`): text, **topics** (people, places, subjects, document numbers), **date it refers to**, **sources** (file id + page/sheet/message), confidence, key, and which **tool** wrote it | project notes + lessons (topics) |
| Corrections | in `facts` | A newer fact with `supersedes: fact-N`; the old one stays but is marked superseded in the views | add, never delete |
| Open questions | `questions` | Things the files don't settle, for you to answer | new |
| Views | `OVERVIEW.md`, `FACTS-TIMELINE.md`, `PEOPLE.md`, `ISSUES.md`, `INDEX.md` | Written on request (`kb.py report`), never kept or edited | the README's generated tool docs |
| Good practices | `<shared>\practices.json` | Engineering and company practice for every job, shared by all three tools | new (suite) |

What goes beyond civil3d-mcp-unified, because a project analysis has to be trustworthy:

- **Every fact cites its source(s).** A fact with no source isn't recorded. The views link each statement back to the
  file in the job folder, and `kb.py read` shows the file's stored text, so any claim can be checked.
- **Contradictions are kept, not resolved silently.** Two sources that disagree become two facts plus an entry in
  `ISSUES.md`.
- **Reading is resumable**, just like the run: `summaries` records what's been read, so an 8-hour read can stop and
  continue.

## One database for the suite

Civil 3D MCP and TBC MCP read the same database (overview, search, a file, an entity, the timeline, path
translation) and add their own notes to `facts`, owned by their tool; nobody changes another tool's rows. What each
program learns about *driving itself* stays in that program's own knowledge, and practice that holds on every job goes
in `practices.json`. The contract is [suite-knowledge.md](suite-knowledge.md).

## Tooling

`kb.py` (like `analyze.py`) is what the reading session uses so every entry is written the same way: `next` (the next
unread files, in a sensible order), `read` (a file's text), `add-summary`, `add-fact` (requires a source; duplicate
check; `supersedes`), `add-question`, `search` (topic matches first, then the files' text), `report` (the views), and
`practices`.
