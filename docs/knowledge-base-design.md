# Knowledge base design (step 2)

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

One knowledge folder per analysed project, next to the extraction output: `<out>\knowledge\`.

| Piece | File | What it holds | Copied from |
|---|---|---|---|
| Preferences | `preferences.json` | Your rules for this analysis ("the 2019 folder is superseded drafts", "the City is the owner") | preferences |
| **File summaries** | `summaries.jsonl` | One entry per file read: file id, path, 2–5 sentence summary, key points, people, dates | new: the reading log; also what makes reading resumable |
| **Facts** | `facts.jsonl` | One fact per line (`fact-N`): text, **topics** (people, places, subjects, document numbers), **date it refers to**, **sources** (file id + page/sheet/message), confidence | project notes + lessons (topics) |
| Corrections | in `facts.jsonl` | A newer fact with `supersedes: fact-N`; the old one stays but is marked superseded in the views | add, never delete |
| Views | `OVERVIEW.md`, `TIMELINE.md`, `PEOPLE.md`, `ISSUES.md`, `INDEX.md` | Generated from facts and summaries, never edited by hand; rebuilt any time | the README's generated tool docs |
| Analysis skills | `skills\*.skill.md` (repo: built-in; knowledge folder: learned) | How to read a kind of material: an email thread, a change-order log, a drawing set, a bid tab | skills, same format |
| Analysis lessons | `lessons.jsonl` (repo) | General gotchas when reading files: "OCR turns 'R. Lee' into 'R Iee'", "PST attachments may have no name" | lessons; kept general |
| Open questions | `questions.jsonl` | Things the files don't settle, for you to answer; answers become facts or preferences | new |

What goes beyond civil3d-mcp-unified, because a project analysis has to be trustworthy:

- **Every fact cites its source(s).** A fact with no source isn't recorded. The views link each statement back to the file, and the file's `content.txt`
  has the text, so any claim can be checked.
- **Contradictions are kept, not resolved silently.** Two sources that disagree become two facts plus an entry in `ISSUES.md`.
- **Reading is resumable**, just like extraction: `summaries.jsonl` records what's been read, so an 8-hour read can
  stop and continue.

## Shared project knowledge

The analyzer doesn't depend on civil3d-mcp-unified (drawings are read with CADCraft), but it shares each job's knowledge
with it and with TBC MCP through civil3d-mcp-unified's per-job files, without changing either repo
(`analyzer/shared.py`; the contract is [shared-project-knowledge.md](shared-project-knowledge.md)):

| Shared file | Analyzer → shared | Shared → analyzer |
|---|---|---|
| `projects\<slug>.json` `notes` | Key facts, as `note-N` with `source: "project-analyzer"`, ending `[source: <file>; fact-N]` so a later sync can find and update them | Every other tool's note becomes a fact with source `shared:<tool>:note-N`; a changed note supersedes its fact |
| `projects\<slug>.json` `folders` | The drive's drawing folders (outermost only; projects match by prefix) | — |
| `projects\<slug>\` (files folder) | The five views under `analysis\`, the automatic connections under `analysis\intel\` | — |

The link (shared folder, project name, and which notes have already been pulled) is kept in `knowledge\project.json`.
Rules: update only our own notes, in place; never rewrite or remove another tool's notes or folders; don't send facts
back to where they came from; a repeat sync with nothing new changes nothing.

## Tooling

A `kb.py` command (like `analyze.py`) that the reading session uses so every entry is written the same way: `add-summary`,
`add-fact` (requires a source; duplicate check; `supersedes`), `add-question`, `search` (topic match first, as
lessons do), `next` (the next unread files, in a sensible reading order), `build-views`, and `link-shared` /
`sync-shared`.
