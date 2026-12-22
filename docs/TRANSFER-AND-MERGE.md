# Moving and combining project knowledge

How to take what the suite knows about a job to another computer, give it to someone else, and combine two people's
knowledge of the same job. Everything known about a job is **one file**, its project database
(`<shared>\projects\<slug>.db`), so this comes down to copying that file safely and merging two of them. The commands
are in `kb.py`; the code is `analyzer/transfer.py`.

| You want to | Do this |
|---|---|
| Move everything (every job, practices, the MCPs' know-how) to your work computer | [Walkthrough: moving to another computer](#walkthrough-moving-to-another-computer) |
| Move the job to your new computer | [1. Export, then import-package](#1-move-a-job-to-a-new-computer) |
| Give a job to someone who has nothing yet | [2. The same](#2-give-a-job-to-someone-who-has-nothing-yet) |
| Hand your knowledge to someone who has their own database of the job (manager → employee) | [3. Export, then merge](#3-manager--employee-add-your-knowledge-to-theirs) |
| Keep two people's knowledge in step | [4. Merge both ways, as often as you like](#4-two-people-working-on-the-same-job) |

## What's in the database

| Part | Made by |
|---|---|
| Every file's text (Markdown, compressed, searchable), its details and references | `analyze.py run` (hours) |
| People, timeline, threads, versions, stories, checks | `analyze.py run` / `intel` |
| Facts with sources, summaries, questions and answers, standing rules | a person or an AI with `kb.py` (the valuable part), plus notes from Civil 3D MCP and TBC MCP |

No copies of the job's files are in it. Paths inside it are relative to the job folder, so it works from any drive
letter. Good practices (`<shared>\practices.json`) are for every job, so they don't travel with a job; copy that file
by hand if you want the same practices on another computer.

## Packages

```bash
python kb.py export --project "Elm Street Drainage" --to E:\Handover\ElmSt.db --by "J. Smith"
```

A package is a consistent snapshot of the database (safe even while a run or an MCP is writing to it), compacted.
`--no-text` leaves the files' text out: much smaller, and enough for a merge (facts, summaries, the file list and
fingerprints stay), but the receiver can't read or search the files' text from it. `--by` is who it's from (default:
your Windows user name); `--note "..."` stores a note in it. A package can't be written inside the job folder or the
analyzer's own folder.

## Walkthrough: moving to another computer

Everything the suite knows lives in one folder, `<shared>` = `%USERPROFILE%\Documents\Project Knowledge` (or
`PROJECT_KNOWLEDGE_DIR`):

| In `<shared>` | What it is | Travels by |
|---|---|---|
| `projects\<job>.db` | everything known about one job | `kb.py export`, then `import-package` (below) |
| `projects\<job>\User Knowledge\` | your own documents for that job | copying the folder |
| `practices.json` | practices for every job | copying the file |
| `tbc\`, `civil3d\` | each MCP's lessons, preferences, skills, scripts | copying the folders |
| `projects\<job>.backups\` | the last 3 backups, made during and after each run | not needed: new ones are made there |

The job folder can be somewhere else on the new computer, on another drive or several folders deeper
(`P:\Projects\2026\Active\1234 Elm St` instead of `D:\1234 Elm St`): the database keeps every path relative to the
job folder. The self-test's "Moving to another computer" group runs exactly these steps.

**On this computer**

1. Close Civil 3D, TBC and any analyzer run.
2. Export each job:

   ```bash
   python kb.py export --project "Elm Street Drainage" --to E:\Handover\ElmSt.db
   ```

   The package holds the job's data: keep it private, and delete it once the move is done.
3. Copy `practices.json`, the `tbc` and `civil3d` folders, and each job's `projects\<job>\` folder (its User
   Knowledge) from `<shared>` to the drive you carry.

**On the work computer**

4. Install Python and Project Analyzer, then `python analyze.py check` and `python analyze.py install` for the
   readers. Install TBC MCP and Civil 3D MCP as usual.
5. Import each job, pointing at where its folder is there:

   ```bash
   python kb.py import-package E:\Handover\ElmSt.db --source "P:\Projects\2026\Active\1234 Elm St"
   ```

   Then put what step 3 copied into `<shared>` there (create `Documents\Project Knowledge` if it isn't there yet).
6. Read the job there once. Only what's different is read:

   ```bash
   python analyze.py run "P:\Projects\2026\Active\1234 Elm St" --project "Elm Street Drainage" --not-a-copy
   ```

   `--not-a-copy` when this is the live project folder, not a copy of it. A file arranged differently there is
   matched by its content. A job with other folders (`--also`): give each its place there once, with the same folder
   name (`--also "S:\Survey\1234"`).
7. Open a drawing or TBC project from the job folder: both MCPs find the job by its folder. Outlook folders linked to
   a job come along in its database (`analyze.py outlook --project NAME --list`).

**Or: copy the whole shared folder.** With everything closed, copying `<shared>` as it is works too. Then the first
run on the new place needs `--moved` while the old place still exists on that computer:
`python analyze.py run "<new place>" --project "Elm Street Drainage" --moved --not-a-copy`.

**If Documents is on OneDrive at work**, the suite still uses `%USERPROFILE%\Documents\Project Knowledge` (not the
OneDrive Documents folder), so all three programs agree on one place. To keep it somewhere else, set
`PROJECT_KNOWLEDGE_DIR` to that folder for your Windows user; every tool of the suite reads it.

## 1. Move a job to a new computer

On the old computer, export (above). On the new one:

```bash
python kb.py import-package E:\Handover\ElmSt.db --source F:\Jobs\ElmSt
```

- It becomes `<shared>\projects\elm-street-drainage.db` on the new computer (the job's name comes from the package;
  `--project` gives another). If one already exists there, the import is refused: merge instead.
- `--source`: where the job's files are on this computer. Optional: everything already read is in the database, so you
  can read, search and add facts without the files. It's needed to read new or changed files later
  (`analyze.py run F:\Jobs\ElmSt --project "Elm Street Drainage"`) and for links in the reports.
- A job with more than one folder (`--also`): the others still have the old computer's paths. Give each its place
  on the new computer once, with the same folder name: `analyze.py run F:\Jobs\ElmSt --project "Elm Street Drainage"
  --also G:\Survey\1234`. Their files are matched, not read again.
- The job folder deeper in a different tree (`P:\Projects\2026\Active\1234 Elm St` instead of `D:\1234 Elm St`) is
  fine: paths are kept relative to the job folder. If you import without `--source` and run on the new place later,
  add `--moved` when the old place still exists on that computer.
- Civil 3D MCP and TBC MCP on the new computer find the job as soon as a drawing or TBC project from its folders is
  open (or once you link the folder from either of them).

## 2. Give a job to someone who has nothing yet

Exactly the same: they run `import-package` on their computer. The imported database gets its own identity, which
keeps later merges between the two of you exact.

## 3. Manager → employee: add your knowledge to theirs

The employee has their own database of the job (they ran the analyzer on their copy, or imported a package earlier)
and maybe their own facts. The manager exports on their own computer (Project Analyzer never writes to a network
drive, so the package is made locally and copied to the hand-over place by hand); the employee merges, straight from
the share if they like (reading it there writes nothing):

```bash
python kb.py export --project "Elm Street Drainage" --to E:\Handover\ElmSt-from-JSmith.db --by "J. Smith"
```

```bash
python kb.py merge --project "Elm Street Drainage" \\server\handover\ElmSt-from-JSmith.db
```

What `merge` does with the manager's knowledge:

| Theirs | What happens |
|---|---|
| A fact the employee doesn't have | Added with a new id, keeping the tool that wrote it (Project Analyzer, Civil 3D, TBC) and an `origin`: who it came from and its id there |
| A fact the employee already has (same statement, same tool) | Not duplicated: the manager's sources, topics and "key" mark are added, and `confirmed_by` names the manager |
| A correction (`supersedes`) or contradiction (`conflicts_with`) | Re-pointed at the right facts on the employee's side |
| A file summary | Added when the employee hasn't read that file, so `kb.py next` skips it; the employee's own summary always wins |
| A question | Added if new; an open question of the employee's that the manager answered gets the answer |
| A standing rule | Added if new |

Nothing of the employee's is removed or overwritten, and the merge is recorded (`kb.py status` lists it).

**How files are matched.** Facts and summaries point at files. When both copies of the job have the same folder
layout, the files have the same ids. Otherwise a file is found by its path, then by its content fingerprint, so a
moved or renamed copy still matches. A source with no file in the employee's database is kept and shown as
"*path* (not in this analysis)".

The employee can also merge straight from another database file, for example the manager's own database on a network
share (it is opened read-only, and on a network drive immutable, so nothing at all is written beside it there;
copy it to this computer first if the manager may be writing to it at that moment):

```bash
python kb.py merge --project "Elm Street Drainage" \\server\jsmith\elm-street-drainage.db --by "J. Smith"
```

## 4. Two people working on the same job

Merging is safe to repeat: everything already merged is recognised and skipped, so merging the same package twice, or
a newer one from the same person, adds only what's new. Two people can keep each other up to date by exporting and
merging in both directions. Entries one person merged from a third keep the third person's name as their origin.

## Keep packages private

A package holds the job's data: names, amounts, emails, everything the files say. Treat it like the job's files:
store it with the job, send it only to people who work on it, delete copies that are no longer needed.

## When something goes wrong

| Message | Meaning |
|---|---|
| `This computer already has a database for '...': merge the package into it` | `import-package` never overwrites. Merge, or import under another `--project` name. |
| `That is this same database; nothing to merge.` | `--project` and the file to merge are the same database. |
| `... isn't a project database` | The file isn't a package (or is damaged). |
| Many "fact sources not in this database" | The two databases cover different files (another copy of the job, or part of it). The facts are kept; run `analyze.py run` on the missing files to be able to open them. |
| `This package was made by a newer suite tool` | Update Project Analyzer on this computer, then try again. |
