# Project Analyzer

Opens every file in a folder or drive, pulls out what it says, and saves it as plain text in one output folder,
with a database of every file and a report of anything that couldn't be read. This is step 1 of analyzing a project.
Step 2 is reading that text and building the project knowledge base: summaries, timeline, people, decisions and
open issues.

**The source is only read, never changed.** Each file is copied to the local disk and every tool works on the copy.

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

Windows, Python 3.12+, the ArtCraft apps (WordCraft, PdfCraft, GridCraft, CADCraft) and 7-Zip.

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
python analyze.py run E:\Project --out C:\Users\you\Documents\ProjectAnalysis\Project
```

- **Stop any time** with Ctrl+C, or if the drive disconnects or the PC restarts. Run the same command again: finished files are
  skipped, and a file that was in progress is redone with everything inside it.
- **Changed files are redone** on the next run (detected by size and modified time).
- While it runs, Windows is asked not to go to sleep. Progress is logged every 30 seconds to the console and `log.txt`.
- `--workers 4` sets how many files are processed at once.

Check progress from another window, or rebuild the report:

```bash
python analyze.py status --out C:\Users\you\Documents\ProjectAnalysis\Project
```

```bash
python analyze.py report --out C:\Users\you\Documents\ProjectAnalysis\Project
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

## Testing

```bash
python selftest.py
```

Builds `_work\selftest\source` with one of every supported type plus the awkward cases (paths over 260
characters, Unicode names, duplicates, a zip inside a zip inside an archive, an email with an attachment, a
password-protected archive, a fake `.docx`), runs the analyzer, and checks each result.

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
- **Civil 3D objects** (surfaces, alignments, corridors, pipe networks) are custom objects. Without Civil 3D,
  only their drawn outline is stored in the file; the report flags drawings with unread custom objects.
- **OCR** is good on clean scans and weaker on handwriting, photos at an angle, and low-resolution faxes.
- **Drawing pictures** show model space only; text on layouts (title blocks) is still read.
- **Password-protected files** are listed, not opened.
