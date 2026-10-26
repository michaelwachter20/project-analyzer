# Project Analyzer

Opens every file in a folder or drive, pulls out what it says, and saves it as plain text in one output folder,
with a database of every file and a report of anything that couldn't be read. This is step 1 of analyzing a project.
Step 2 is reading that text and building the project knowledge base: summaries, timeline, people, decisions and
open issues.

**The source is only read, never changed.** Each file is copied to the local disk and every tool works on the copy.

> **How it works inside:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (stages, database, output folders, algorithms,
> how to extend). Every module starts with a detailed docstring.
>
> **Status:** version 0.1.0 ([CHANGELOG.md](CHANGELOG.md)). Passes its self-test (a built test folder of every file
> type, plus real Outlook files from open-source test suites), but hasn't been run on a real project yet.

## What it reads

| Files | How | What you get |
|---|---|---|
| Word, RTF, ODT (`.docx .doc .rtf .odt`…) | WordCraft | Text, document properties (author, dates), comments and tracked changes |
| PDF | PdfCraft | Text page by page; **OCR** for scanned pages; flags fake redactions |
| Excel (`.xlsx .xlsm .xls`) | GridCraft | Every sheet as CSV (values), sheet notes (hidden, comments, charts), named ranges |
| Drawings (`.dwg .dxf .dwt`) | CADCraft | Picture of the drawing, layers, layouts, block names, and **all text** (notes, title blocks, labels) |
| PowerPoint (`.pptx`), Visio (`.vsdx`) | Read directly | Slide text and speaker notes; page text; author |
| Email (`.msg .eml .mht`) | extract-msg / Python | From, to, cc, date, subject, body; **attachments are opened too** |
| Mailboxes (`.pst .ost .mbox`) | libpff / Python | Every message in every folder, with attachments opened |
| Archives (`.zip .7z .rar .tar .gz`…) | Python / 7-Zip | Everything inside is opened, including archives inside archives |
| Photos and images | Pillow + PdfCraft OCR | Date taken, camera, GPS, a preview, and any writing in the picture |
| Text, CSV, HTML, XML, JSON, code, survey files… | Read directly | The text; files with unknown extensions are read if they look like text |

Copies of the same file (by SHA-256) are read once and marked `duplicate`. Video/audio, old `.ppt`, Revit, GIS
and similar files are listed and fingerprinted but their content isn't read (status `no_reader`).

## Setup

- Windows, Python 3.12+
- The ArtCraft apps WordCraft, PdfCraft, GridCraft and CADCraft (installed with the ArtCraft Launcher; the analyzer
  uses their `*-cli.exe` command-line tools from `C:\Program Files\<App>\`)
- 7-Zip (`C:\Program Files\7-Zip\7z.exe`)

```bash
python -m pip install --user -r requirements.txt
```

```bash
python analyze.py check
```

## Use

Count what's there and estimate the time (reads only names and sizes):

```bash
python analyze.py survey E:\Project
```

Extract everything. The output folder must be outside the source; a folder on the internal drive is best:

```bash
python analyze.py run E:\Project --out C:\ProjectAnalysis\Project
```

- **First it asks whether the files are copies** of a project folder from somewhere else, and where the original was
  (see [Copied folders](#copied-folders-references-that-point-elsewhere)). Answer up front with
  `--original "P:\Jobs\1234 Elm St"` (repeat for several) or `--not-a-copy`. With no answer, the files are treated as
  copies and the original location is worked out from the files. The answer is remembered for resumed runs.
- **Stop any time** with Ctrl+C, or if the drive disconnects or the PC restarts. Run the same command again: finished files are
  skipped, and a file that was in progress is redone with everything inside it.
- **Changed files are redone** on the next run (detected by size and modified time).
- While it runs, Windows is asked not to go to sleep. Progress is logged every 30 seconds to the console and `log.txt`.
- `--workers 4` sets how many files are processed at once.

Check progress from another window, or rebuild the report:

```bash
python analyze.py status --out C:\ProjectAnalysis\Project
```

```bash
python analyze.py report --out C:\ProjectAnalysis\Project
```

## Output

```
<out>\
  REPORT.md          totals by type and status, email senders, authors, folders, what couldn't be read and why
  inventory.csv      one row per file (including files inside archives and emails), with its output folder
  analysis.db        SQLite: the same, used to resume
  log.txt
  files\<xx>\<id>\
    content.txt      the extracted text, with a header: path, type, size, dates, author/sender, summary
    facts.json       raw details from the tool (properties, layers, sheet info...)
    preview.png/jpg  drawings and images
    sheets\*.csv     spreadsheets, one CSV per sheet
    original_*       files that came out of archives and emails, so they can be opened later
```

Paths inside other files are written `outer.zip::folder/inner.pdf`, and `mail.pst::Inbox/000042 Subject`.

### Statuses

| Status | Meaning |
|---|---|
| `done` | Read completely |
| `partial` | Read, with a warning (for example OCR failed on some pages) |
| `failed` | Could not be read (damaged or not what its extension says); the reason is recorded |
| `password` | Password protected |
| `no_reader` | No installed tool reads this type; listed and fingerprinted only |
| `duplicate` | Same content as a file already read |
| `ignored` | `Thumbs.db`, `desktop.ini`, Office `~$` lock files |

## Copied folders: references that point elsewhere

The folder being analysed is usually a **copy** of a project that lived somewhere else (another drive, a server). The
files don't know that: drawings' xrefs, images and underlays, Word/Excel/PowerPoint/Visio links, paths written in
emails and documents, and paths stored inside binary files (sheet sets, shortcuts) still point at the original
location. Every one is collected while the files are extracted, then resolved **relative to the top folder being
analysed**:

1. through the original location you gave (placed where the files show it landed, e.g. one folder down);
2. through original locations worked out from the files: when `P:\Jobs\1234\CAD\Base.dwg` turns up in the copy as
   `Project\CAD\Base.dwg` (twice or more), `P:\Jobs\1234` is the `Project` folder;
3. relative links relative to the file that contains them;
4. by the end of the path, then by file name alone (marked *found by name*, or *unclear* when several files match).

What can't be found is **reported, with where it should be**: on screen at the end of the run, in
`intel\REFERENCES.md`, in REPORT.md, and as checks in `intel\CHECKS.md`. A missing xref, image or linked workbook
*needs attention* (the drawing or workbook is incomplete without it); a path that's only mentioned is *worth checking*.
`intel\relink_map.csv` maps every original path to its place in the folder (for repathing in CAD or Excel), and found
references connect the files in the graph. Fonts, plot styles and other program files are ignored.

**The files themselves aren't changed** (the source is read-only). To re-check with a different answer about the
original folder, without re-reading the files:

```bash
python analyze.py references --out C:\ProjectAnalysis\Project --original "P:\Jobs\1234 Elm St"
```

## Automatic connections (`analyze.py intel`)

After extraction (and automatically at the end of `run`), a program pass over all the extracted text finds
connections before anyone reads it. It favours precision: a missed mention is better than a wrong connection.

```bash
python analyze.py intel --out C:\ProjectAnalysis\Project
```

```bash
python analyze.py find --out C:\ProjectAnalysis\Project "J. Smith"
```

| What | How it's found |
|---|---|
| **People** | Email From/To/Cc, document authors, title-block fields (DRAWN BY…), names with credentials (John Smith, P.E.), Mr./Ms., sign-offs. Spellings are merged: `J. Smith` = `John Smith` = `jsmith@example.com` (by shared address, matching initial and surname, or address patterns like `jsmith@`) |
| **Organizations** | Names ending in Inc./LLC/Engineering/Paving/…, City/County of…, email domains (linked to the name: `acmepaving.com` = Acme Paving) |
| **Places** | Street addresses, street names, parcel numbers, photo GPS |
| **Document numbers** | RFI, change order (`Change Order #4` = `CO 4`), PCO, submittal, ASI, addendum, bulletin, field order, pay app, transmittal, invoice, PO, permit |
| **Drawing references** | Stations (`12+50`), structures (`MH-3`, `CB-12`), sheets (`C-104`) |
| **Amounts** | Dollar amounts, normalized (`$1.2M` = 1,200,000) |
| **Timeline** | Emails sent and photos taken (high confidence), document property dates (medium), dates written in the text and file dates (low), each with the file and the words around it |
| **Email threads** | Replies tied by Message-ID / In-Reply-To, plus matching subjects (RE:/FW: removed) with shared people or close dates |
| **Versions** | Drafts, revisions and other formats of the same document, by file name and matching text; ordered draft → v1, v2 → final, with the sentences added and removed |

On top of those, the same step works out how everything connects:

| What | How |
|---|---|
| **Connections** | Who emails whom (and how often); which people, organizations, places and references keep appearing in the same files; which documents are attachments, replies or versions of others |
| **Story lines** | Each RFI, change order, submittal and other reference followed from first mention to last. References that travel together (in the same files or email thread) become one story, e.g. `CO 4 → RFI 12`: the question, the reply, the forward with a price, the counter-price, the report revisions, with the people involved and every amount mentioned |
| **Checks** | Leads to follow up, not conclusions: two different amounts for the same reference (*needs attention*); an RFI with no reply from anyone else; a reference mentioned in files but with no document of its own; a photo showing a date after it was taken; a version dated after the one marked FINAL (*worth checking*); long quiet periods with no dated emails, photos or documents (*for information*) |

Output in `<out>\intel\`:

- **`graph.html`**: an interactive map of people, organizations, places and references. Search, filter by type, click a
  dot to see its other spellings, its connections and its files (each linked to its extracted text). Dashed lines are
  emails, solid lines are "appear together".
- **`timeline.html`**: the whole timeline with the checks on top, a bar per month (quiet periods show as gaps), and
  filters by confidence, kind, text, or one story / person / reference.
- `CHECKS.md`, `STORIES.md`, `ENTITIES.md` (each person, organization, place and reference: spellings, files, date
  range, what it most often appears with), `TIMELINE.md`, `THREADS.md`, `VERSIONS.md`, `AMOUNTS.md`
- CSV files of everything: `entities.csv`, `entity_files.csv`, `events.csv`, `threads.csv`, `versions.csv`,
  `mentions.csv`, `edges.csv`, `stories.csv`, `checks.csv`

Both pages are single files with their data built in, so they open by double-clicking, with no internet. The same data
is in `analysis.db` (`intel_*` tables). These are automatic findings; facts checked by a person go in the knowledge base.

## Step 2: the knowledge base (`kb.py`)

Reading the extracted text and keeping what's learned, in `<out>\knowledge\`. The design copies
way civil3d-mcp-unified structures its knowledge (see [docs/knowledge-base-design.md](docs/knowledge-base-design.md)):
plain files, small entries with ids, add-never-delete. The two can also share project knowledge (see below). **Every fact must cite the file it came from.**

```bash
python kb.py init --out C:\ProjectAnalysis\Project --project "Elm Street Drainage"
```

```bash
python kb.py next --out C:\ProjectAnalysis\Project --budget 80000
```

| Command | What it does |
|---|---|
| `next` | The next unread files with their `content.txt` paths: folder by folder (emails in a mailbox in date order), or with `--order important`, the files behind checks and story lines first |
| `add-summary` | Records that a file was read, with a summary, key points, people and dates; reading resumes from here |
| `add-fact` | One fact with `--source <id or path>[@p.3]` (required), `--topic` (`person:`, `org:`, `place:`, `doc:` or a subject), `--date`, `--confidence`, `--key`, `--supersedes fact-N`, `--conflicts-with fact-N` |
| `add-question` / `answer` | Things the files don't settle; your answers are kept |
| `preference add/list/remove` | Your standing rules for this analysis |
| `import batch.jsonl` | Many summaries/facts/questions at once (`{"type": "fact", ...}` per line); bad lines are reported and skipped |
| `search` | Facts and summaries; topic matches rank first, superseded facts last |
| `status` | Reading progress and counts |
| `build-views` | Regenerates `OVERVIEW.md`, `TIMELINE.md`, `PEOPLE.md`, `ISSUES.md`, `INDEX.md`; every line links to its source file |
| `link-shared` / `sync-shared` | Share the job's knowledge with Civil 3D MCP and TBC MCP, both ways (below) |

The same fact found in another file gets that file added as a source, not a duplicate entry. A correction is a new
fact that `--supersedes` the old one; the old one stays, struck out in the views.

### Shared project knowledge (Civil 3D MCP, TBC MCP)

Project Analyzer, [civil3d-mcp-unified](https://github.com/michaelwachter20/civil3d-mcp-unified) and TBC MCP share one
knowledge base per job: the same plain files in `CIVIL3D_KNOWLEDGE_DIR` (default `Documents\Civil3DMcp-KnowledgeBase`).
The contract all three follow is in [docs/shared-project-knowledge.md](docs/shared-project-knowledge.md). Drawings are
still read only by CADCraft.

```bash
python kb.py link-shared --out C:\ProjectAnalysis\Project --project "Elm Street Drainage"
```

```bash
python kb.py sync-shared --out C:\ProjectAnalysis\Project
```

| Direction | What moves |
|---|---|
| Analyzer → shared | Key facts become the job's notes (`projects\<project>.json`, `source: "project-analyzer"`), each ending with its source file and fact id. The drive's drawing folders are linked, so the notes come back whenever one of those drawings (or a TBC project in them) is open. The five reports go to the job's files folder under `analysis\`, and the automatic connections under `analysis\intel\`. |
| Shared → analyzer | Notes the Civil 3D and TBC assistants recorded while working become facts, sourced to `Civil 3D project note note-N` or `TBC project note note-N` and tagged `from Civil 3D` / `from TBC`. |

Each tool owns its notes: the analyzer updates only its own (a corrected key fact updates its note in place) and never
rewrites or removes another tool's notes or folders. A note changed by another tool supersedes the fact it came from.
Facts that came from the shared project aren't sent back. Run `sync-shared` whenever any tool has learned something;
running it again with no changes does nothing. (`link-civil3d` / `sync-civil3d` still work as older names.)

### Moving knowledge between computers and people

```bash
python kb.py export --out C:\ProjectAnalysis\Project --to E:\Handover\ElmSt.zip --by "J. Smith"
```

```bash
python kb.py merge --out C:\Work\ElmSt E:\Handover\ElmSt.zip
```

`export` packs the knowledge (or, with `--full`, the whole analysis) into one file; `import-package` sets up a full
package on another computer; `merge` adds a colleague's knowledge (a manager's, say) to yours without duplicating
anything. The step-by-step tutorial: [docs/TRANSFER-AND-MERGE.md](docs/TRANSFER-AND-MERGE.md).

## Testing

```bash
python selftest.py
```

Builds `_work\selftest\source` with one of every supported type plus the awkward cases (paths over 260
characters, Unicode names, duplicates, a zip inside a zip inside an archive, an email with an attachment, a
password-protected archive, a fake `.docx`, plus a set of connected files: an email thread with a reply and a forward,
four versions of a report, a drawing with sheet and structure labels, one person written three ways, and planted
problems: an unanswered RFI, two prices for one change order, a revision saved after FINAL, a long quiet period), runs
the analyzer, and checks each result, including the automatic connections, stories and checks (and that the answered
RFI and the documented references are *not* flagged). Then it runs the knowledge
base on that output: summaries, facts, rejected bad entries, corrections, contradictions, questions and views, and
the shared project knowledge in both directions (with notes from Civil 3D and TBC), in a test folder
(`_work\selftest\shared-kb`, never the real one).

If `_work\samples\outlook` exists, it also checks real Outlook files there. Those aren't committed; they are public test
files from two open-source projects:

- `.msg` from [Apache POI](https://github.com/apache/poi/tree/trunk/test-data/hsmf): `attachment_test_msg.msg`,
  `attachment_msg_pdf.msg`, `58214_with_attachment.msg`, `msgClassAppointment.msg`, `example_received_unicode.msg`,
  `clusterfuzz-testcase-minimized-POIHSMFFuzzer-4735011465854976.msg` (deliberately damaged)
- `.pst` / `.ost` from [java-libpst](https://github.com/rjohnsondev/java-libpst/tree/develop/src/test/resources):
  `dist-list.pst`, `passworded.pst`, `example-2013.ost`

## Known limits

- **PST passwords don't protect content.** Outlook's PST password only locks the Outlook window; the mail itself
  isn't encrypted, so password-protected PSTs are read like any other.
- **PST attachments sometimes have no name** (the PST reader doesn't always expose it). They're saved as
  `attachment_N` with an extension guessed from their content.
- **Civil 3D objects in drawings** (surfaces, alignments, corridors, pipe networks) are custom objects that CADCraft
  reads only as their drawn outline, not their engineering data; their labels and text are still read. The report
  flags drawings with unread custom objects.
- **OCR** is good on clean scans and weaker on handwriting, photos at an angle, and low-resolution faxes.
- **Drawing pictures** show model space only; text on layouts (title blocks) is still read.
- **Password-protected files** are listed, not opened.
