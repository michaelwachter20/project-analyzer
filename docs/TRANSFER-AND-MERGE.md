# Moving and combining project knowledge

How to take what the analyzer knows about a project to another computer, give it to someone else, and combine two
people's knowledge of the same job. The commands are in `kb.py`; the code is `analyzer/transfer.py`.

| You want to | Do this |
|---|---|
| Move your own analysis to a new computer | [1. Copy the folder](#1-move-your-analysis-to-a-new-computer), or a full package |
| Give a job to someone who has no analysis of it | [2. Full package + `import-package`](#2-give-a-job-to-someone-who-has-nothing-yet) |
| Hand your knowledge to someone who analysed their own copy (manager → employee) | [3. Knowledge package + `merge`](#3-manager--employee-add-your-knowledge-to-theirs) |
| Keep two people's knowledge in step | [4. Merge both ways, as often as you like](#4-two-people-working-on-the-same-job) |
| Share Civil 3D / TBC notes across a team | [5. A shared folder on the network](#5-civil-3d-and-tbc-notes-across-a-team) |

## What makes up "the knowledge"

An analysis output folder (the `--out` of `analyze.py run`) holds everything about the job:

| Part | Where | Made by | Moves with |
|---|---|---|---|
| Extracted text, previews, files found inside other files | `files\` | `analyze.py run` (hours) | full package, or copying the folder |
| The file list, fingerprints, references, connections | `analysis.db`, `intel\` | `analyze.py run` | full package (a knowledge package carries the file list and the reports) |
| What was learned by reading: summaries, facts with sources, questions and answers, standing rules | `knowledge\` | `kb.py` (the valuable part) | both kinds of package |
| Notes from Civil 3D MCP and TBC MCP, the job's reference files | `<shared folder>\projects\<job>.json` and `<job>\` | the suite's tools | both kinds of package, when the analysis is linked (`kb.py link-shared`) |

The analysis never stores where *you* are: file paths inside it are relative to the analysed folder, so it works from
any drive letter.

## Two kinds of package

```bash
python kb.py export --out D:\Analysis\ElmSt --to E:\Handover\ElmSt-knowledge.zip --by "J. Smith"
```

```bash
python kb.py export --out D:\Analysis\ElmSt --to E:\Handover\ElmSt-full.zip --full --by "J. Smith"
```

- **Knowledge package** (default): the knowledge base, the list of every analysed file with its fingerprint (SHA-256),
  the readable reports, and the job's shared notes and reference files. Small (kilobytes to a few megabytes). Use it
  with `merge`.
- **Full package** (`--full`): all of the above plus the database and every extracted file. As big as the output
  folder (often gigabytes). Use it with `import-package`.

`--by` is who it's from (default: your Windows user name); it's recorded with everything the other person merges.
`--note "..."` stores a note in the package. A package can't be written inside the analysis folder, or inside the
analyzer's own folder (so it can never end up in its Git repository).

## 1. Move your analysis to a new computer

The simplest way: **copy the whole output folder** (for example `D:\Analysis\ElmSt`) to the new computer, with
Explorer, a USB drive or a network share. Nothing in it depends on the old computer. Then, on the new computer:

```bash
python kb.py status --out D:\Analysis\ElmSt
```

If the analysis was linked to the suite's shared project (Civil 3D / TBC notes), link it again on the new computer and
sync, because the link pointed at the old computer's shared folder:

```bash
python kb.py link-shared --out D:\Analysis\ElmSt --project "Elm Street Drainage"
```

```bash
python kb.py sync-shared --out D:\Analysis\ElmSt
```

The job's notes travel only if the old computer's shared folder is copied too. If it isn't, use a full package instead
of copying the folder by hand: `import-package` brings the notes along (next section).

Copy the folder only to *move* your analysis (stop using the old copy). To give a copy to someone else, use a full
package: an imported analysis gets its own identity, which keeps later merges between the two of you exact (a
hand-copied folder keeps yours, so entries you both add afterwards could be mistaken for each other).

## 2. Give a job to someone who has nothing yet

On your computer, make a full package (above). On theirs, set it up in a **new, empty folder**:

```bash
python kb.py import-package E:\Handover\ElmSt-full.zip --out D:\Analysis\ElmSt --source F:\Jobs\ElmSt
```

- `--out`: the new analysis folder (must not exist yet, or be empty).
- `--source`: where the project's files are on *their* computer (a copy of the drive, for example). Optional: everything
  already extracted is in the package, so they can read, search and add facts without the files. It's needed only to
  analyse new or changed files later (`analyze.py run F:\Jobs\ElmSt --out D:\Analysis\ElmSt`).
- The job's shared notes are added to their shared folder (`CIVIL3D_KNOWLEDGE_DIR`, else
  `Documents\Civil3DMcp-KnowledgeBase`; `--kb-dir` picks another, `--no-shared` skips them), and the analysis is linked
  to it, so their Civil 3D MCP and TBC MCP see the notes too.

Then they carry on as usual: `kb.py status`, `kb.py next`, the views in `knowledge\`.

## 3. Manager → employee: add your knowledge to theirs

The employee has their own analysis of the job (they ran `analyze.py run` on their copy of the project, or imported a
full package earlier) and maybe started their own knowledge base. The manager has read more of the job. The manager
sends a knowledge package; the employee merges it:

```bash
python kb.py export --out D:\Analysis\ElmSt --to \\server\handover\ElmSt-from-JSmith.zip --by "J. Smith"
```

```bash
python kb.py merge --out C:\Work\ElmSt \\server\handover\ElmSt-from-JSmith.zip
```

What `merge` does with the manager's knowledge:

| Theirs | What happens |
|---|---|
| A fact the employee doesn't have | Added, with a new id (`fact-N` continues the employee's numbering) and `origin` = who it came from and its id there. |
| A fact the employee already has (same statement) | Not duplicated: the manager's sources, topics and "key" mark are added to it, and `confirmed_by` names the manager. |
| A correction (`supersedes`) or a contradiction (`conflicts_with`) | Re-pointed at the right facts on the employee's side. |
| A file summary | Added when the employee hasn't read that file, so `kb.py next` skips it. The employee's own summary always wins. |
| A question | Added if new. An open question of the employee's that the manager answered gets the answer (`answered_by`). |
| A standing rule (preference) | Added if new, with where it came from. |
| A Civil 3D / TBC / analyzer note in the shared project | Added to the employee's shared project if new (same text = already there), keeping which tool wrote it, plus `imported_from`. A note id the employee already uses for something else gets a new id, and the facts that cite it are re-pointed. Needs the employee's analysis to be linked (`kb.py link-shared`); otherwise the notes are skipped and `merge` says so. |
| A reference file in the job's shared folder | Copied if the employee doesn't have it. |

Nothing of the employee's is removed or overwritten. The views are rebuilt at the end, and the merge is recorded in
`knowledge\project.json` (`kb.py status` lists it). The employee's knowledge base doesn't need to exist yet: `merge`
starts it with the manager's project name.

**How files are matched.** Facts and summaries point at files. When both analysed copies have the same folder layout,
the files have the same ids and match directly. Otherwise the file is found by its path, then by its content
fingerprint, so a renamed or moved copy still matches. A source that matches no file in the employee's analysis is
kept and shown as "*path* (not in this analysis)" in the views: the fact isn't lost, it just can't be opened there.

The employee can also merge straight from the manager's analysis folder (read only, for example on a network share),
without a package:

```bash
python kb.py merge --out C:\Work\ElmSt \\server\analyses\ElmSt --by "J. Smith"
```

## 4. Two people working on the same job

Merging is safe to repeat: everything already merged is recognised (by its origin, or by its text) and skipped, so
merging the same package twice, or a newer package from the same person, adds only what's new. Two people can keep
each other up to date by exporting and merging in both directions, as often as they like. Entries one person merged
from a third person keep the third person's name as their origin.

This works the same after section 2: someone who imported your full package can merge your later knowledge packages
into it, and you can merge theirs.

## 5. Civil 3D and TBC notes across a team

Packages carry the job's shared notes, which is enough for a handover. For a team that works on the same jobs every
day, point every computer's tools at one shared folder on the network instead, by setting the environment variable
`CIVIL3D_KNOWLEDGE_DIR` to it (for example `\\server\Civil3DMcp-KnowledgeBase`) on each computer. Then Civil 3D MCP,
TBC MCP and the analyzer (`kb.py link-shared` / `sync-shared`) all read and write the same notes, with no exporting.
See [shared-project-knowledge.md](shared-project-knowledge.md).

## Keep packages private

A package holds the project's data: names, amounts, emails, everything the files say. Treat it like the project's
files. Store it with the job, send it only to people who work on the job, and delete copies that are no longer
needed. The analyzer refuses to write packages or analyses inside its own folder, so they can't reach its Git
repository.

## When something goes wrong

| Message | Meaning |
|---|---|
| `This is a knowledge package: merge it ...` | `import-package` needs a `--full` package. Merge a knowledge package into an existing analysis instead. |
| `... isn't empty; import into a new folder.` | `import-package` never mixes two analyses. Pick a new folder, or merge. |
| `That is this same analysis folder; nothing to merge.` | `--out` and the folder to merge from are the same folder. |
| `shared notes skipped (this analysis isn't linked ...)` | Run `kb.py link-shared --out ... --project "Job name"`, then merge again; only the notes are added the second time. |
| Many "fact sources not in this analysis" | The two analyses cover different files (a different copy of the job, or only part of it). The facts are kept; run `analyze.py run` on the missing files to be able to open them. |
| `This package was made by a newer Project Analyzer` | Update the analyzer on this computer (pull the repository), then try again. |
