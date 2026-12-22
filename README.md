# Project Analyzer

The suite's project manager: it **reads** every file in a job folder (or a whole drive), learns everything it can, and
keeps it all in one compressed database per job.
[Civil 3D MCP](https://github.com/michaelwachter20/civil3d-mcp-unified) and
[TBC MCP](https://github.com/michaelwachter20/tbc-mcp), the suite's workers, read that database to do their work in
CAD and TBC with full knowledge of the job, and add what they learn while working.

- **The job folder is only read, never changed.** Every file is copied to a private temporary folder and every tool
  works on the copy; a guard refuses any write, delete, rename or date change inside the job folder for the whole
  run; at the end every file is checked to be unchanged ("Job folder unchanged: yes").
- **No copies are kept.** Everything learned goes into one database, `<shared>\projects\<slug>.db`: every file's text
  (stored compressed, as Markdown, searchable), its details (title blocks, photo dates, document properties),
  references between files, people, timeline, problems to check, and the facts a person or an AI confirms. Reports
  are written only when asked for.
- **Your own documents for each job.** Put proposal guidelines, requirements for the building type, standards or code
  books in the job's **User Knowledge** folder; they're read with the job and searchable, but kept apart from the
  job's own files.
- **Works on its own.** It needs neither MCP: everything it learns can be read with `kb.py` and the reports. With
  Civil 3D MCP or TBC MCP installed too (any version, any order), they use the same database without any setup.

> **How it works inside:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). **The suite's contract** (what the three
> tools share and how): [docs/suite-knowledge.md](docs/suite-knowledge.md). Every module starts with a detailed
> docstring.
>
> **Status:** version 0.4.0 ([CHANGELOG.md](CHANGELOG.md)). Passes its self-test (a built test folder of every file
> type, plus real Outlook files from open-source test suites) and has read a real job of tens of thousands of files,
> with its mailbox and drawings. It is still young: try it on a copy first, and expect rough edges.

## First-time install, step by step

From a new computer to your first job read, with no commands to type. Allow about 20 minutes, plus the reading itself.

1. **Install Python.** Download it from [python.org/downloads](https://www.python.org/downloads/) (3.12 or newer) and
   run the installer. Leave its options as they are, and tick **Add python.exe to PATH** at the bottom of its first
   page. Use python.org rather than the Microsoft Store version, which keeps its packages in a private folder of its
   own.
2. **Get Project Analyzer.** On the [Releases page](https://github.com/michaelwachter20/project-analyzer/releases),
   download the latest `project-analyzer-vX.Y.Z.zip`. Right-click it, choose **Extract All...**, and extract it to a
   folder it can stay in, for example `C:\Tools\project-analyzer`. Not Downloads: a scheduled read runs it from
   wherever it is.
3. **Open the window.** In that folder (or the one of the same name inside it), double-click **`Project Analyzer.pyw`**. If Windows asks which program to open
   it with, choose Python. If .pyw files open in some other program, double-click **`Project Analyzer.bat`** instead:
   it starts the same window with Python. To keep it handy, right-click either one and choose *Send to > Desktop
   (create shortcut)*.
4. **Install what it reads with.** On a new computer the window opens on **What's installed**, a list with `[ok]` or
   `[missing]` beside each part:
   - **Python packages:** press **Install** and say yes. It takes a minute or two, and the window keeps working.
   - **Each program:** press **Install**. Windows' installer opens with the program's licence, then its own setup,
     where you choose the folder as with any program. A program that isn't in Windows' installer has **Get it**
     instead, which opens its download page: ODA File Converter (free, from opendesign.com) is the one that reads
     drawings with their Civil 3D objects.
   - **The ArtCraft apps** (CADCraft, PdfCraft, GridCraft, WordCraft) come from the **ArtCraft Launcher**, which keeps
     them up to date. Their button opens the launcher (or, before it's installed, getartcraft.com to get it); install
     each app there. **Open the ArtCraft Launcher**, below the list, is where you update them later.
   - A program you installed somewhere unusual: **It's elsewhere**, then choose its folder.
   - Press **Look again** until every line says `[ok]`. Install everything before reading a big job: files read while
     a program was missing aren't tried again by themselves.
5. **Read your first job.** Press **New job** at the top. Give it a name (for example *Elm Street Drainage*) and choose
   the job folder. Tick *These files aren't copies* if it's the live project folder rather than a copy, then press
   **Start reading**. The bottom of the window shows how far it has got:
   - A few hundred files take minutes; tens of thousands, hours. Leave the computer on. It's fine to close the window:
     the read goes on, and opening the window again picks it up.
   - **Stop** finishes the files in progress and loses nothing. Start it again later and it goes on from there.
   - Nothing in the job folder is changed, ever: it's only read.
6. **Look around.** The *Find things* pages search everything, list who worked on the job, find the latest version of
   a drawing, and more. Afterwards **Read new and changed files** reads only what changed, then, with the Outlook
   Classic Reader plug-in installed, the new emails in the job's linked Outlook folders (when Outlook Classic is open;
   the page says so only while the plug-in is there). *Set up > Read this job every day* does that by itself every
   day.
7. **Use it from Claude (optional).** In *Set up*, open **Use it from Claude** and press **Add it**. Close Claude
   completely if it's open (every window, Claude Code too), then open it again. Claude can now do everything the window
   does. Ask it, for example, "what changed on Elm Street Drainage this week?". See
   [Using it from Claude](#using-it-from-claude).
8. **Civil 3D MCP and TBC MCP (optional)** install on their own, from their own pages. They find the job's database by
   themselves as soon as a drawing or TBC project from its folder is open.

**If something goes wrong:**
- **Double-clicking does nothing:** try `Project Analyzer.bat`. If that doesn't open it either, open a Windows terminal in the
  folder and run `py "Project Analyzer.pyw"`. Any error shows there.
- **The window closed by itself:** what happened is in
  `%LOCALAPPDATA%\Project Analyzer\window logs\window-problems.txt`.
- **A job read only part of its files:** the Overview says how many are waiting. *Read the job folder* goes on from
  there.
- **Moving to another computer:** [docs/TRANSFER-AND-MERGE.md](docs/TRANSFER-AND-MERGE.md#walkthrough-moving-to-another-computer).

The rest of this page explains each part in full; [Setup](#setup) lists every program and what it reads.

## What it reads

Every file becomes Markdown (headings, lists, real tables), the form an AI reads best, split into labelled parts (a
page, a sheet, a layout, a slide, a message).

| Files | Read with | What you get |
|---|---|---|
| Word (`.docx .odt .rtf`; old `.doc` via LibreOffice) | pandoc (WordCraft as fallback) | Text with **tracked changes and comments marked**, tables, document properties |
| PDF | pdfplumber; OCR by PdfCraft, then Tesseract (PdfCraft as fallback) | Text and **tables** page by page, OCR for scanned pages, fake-redaction check |
| Excel (`.xlsx .xlsm .xls`) | pandas (markitdown, then GridCraft as fallback); openpyxl | Every sheet as a Markdown table, hidden sheets marked; **each tab's format** (see [Excel workbooks](#excel-workbooks-how-each-tab-is-set-up)) |
| PowerPoint (`.pptx`; old `.ppt .pps` via LibreOffice) | markitdown (zip reader as fallback) | Every slide with its speaker notes |
| Visio, Publisher (`.vsdx`; old `.vsd`, `.pub` via LibreOffice) | zip reader; LibreOffice to PDF | Page text |
| Drawings (`.dwg .dxf .dwt`) | ezdxf (DWG converted by ODA File Converter, else CADCraft; CADCraft + own reader as fallback) | All text per layout, dimension text, block attributes, **title-block fields** (sheet, title, date, revision), xrefs, images and underlays; **every Civil 3D object** (points, surfaces, alignments, profiles, sections, labels) **with its label text**; **how the drawing is set up** (layers, blocks, styles, layouts, label formats), compared over time (see [Drawings over time](#drawings-over-time)) |
| LandXML (`.xml .landxml`) | own reader | Units, coordinate system, alignments with stations, profiles, surfaces, structures with inverts, pipes with sizes, points |
| Trimble JobXML (`.jxl`) | own reader | Job, coordinate system, instruments, points, observations |
| Point files (PNEZD) | own reader | Count, extents, codes, and the points |
| Point clouds (`.las .laz .e57`) | own reader (header only) | Point count, extents, date, software or scanner, coordinate system; each E57 scan's name, scanner and position. A `.las` that is AutoCAD layer states is read as text |
| GNSS (RINEX `.25o .25n .rnx`…) | own reader (header only) | Receiver, antenna and height, approximate position (latitude, longitude), interval, first and last observation, satellites; the observations themselves aren't stored |
| Plot styles (`.ctb .stb`) | own reader | What each pen or named style plots as: color, screening, lineweight |
| GIS (`.shp .dbf`), SQLite (`.sqlite .gpkg`) | own reader | Shapefile geometry, features and extents; attribute tables; every SQLite table with its rows |
| Email (`.msg .eml .mht`), mailboxes (`.pst .ost .mbox`) | extract-msg, libpff, Python | Every message, with attachments opened |
| Archives (`.zip .7z .rar .tar .gz`…) | Python, 7-Zip | Everything inside is opened, archives inside archives too |
| Photos and images | Pillow + OCR | Date taken, camera, GPS, and any writing in the picture; a GeoTIFF's position on the ground; drone orthophotos of a billion pixels without OCR |
| Text, CSV, HTML, JSON, code, survey files… | Python | The text; unknown extensions are read if they look like text |

Copies of the same file (by SHA-256) are read once. Video/audio, Revit, MicroStation, scan projects and similar files are listed and
fingerprinted (status `no_reader`). Civil 3D's own objects (alignments, surfaces, pipe networks) are only fully
readable inside Civil 3D: the drawing notes they're there, and Civil 3D MCP reads them.

## The window

**Double-click `Project Analyzer.pyw`.** It opens Project Analyzer in a window, with no commands to type. Choose a job
at the top, or press **New job**; the list on the left has everything the program can do, under *This job*, *Read a job*,
*Find things*, *Notes on the job*, *Reports and sharing*, *Keep it safe* and *Set up* (and *Outlook* and *Plug-ins*
when they're there). `Project Analyzer.bat` opens
the same window, for a PC where .pyw files don't open with Python. To keep it handy, right-click the file and choose
*Send to > Desktop (create shortcut)*.

- **On a new computer** it opens on *What's installed*, which shows what is there and installs what is missing, asking
  before each one. A program's own installer opens in a window of its own, with its licence.
- **Long jobs run in the background.** The bottom of the window shows how far a read has got, with a **Stop** button.
  Stopping finishes the files in progress and loses nothing: start it again to go on. Only one long job runs at a time,
  and you can search while it runs. A page whose command is running is marked `>` in the list on the left, so you can
  see it from any other page.
- **Nothing that clashes starts.** While a long job runs (here, from Claude, or a scheduled read), anything that would
  change what it is using waits: taking an Outlook folder off the job, installing, turning off or removing a plug-in,
  renaming the job. Searches and notes go on beside it.
- **Outlook pages only with the Outlook reader.** The pages that read Outlook itself are listed once the Outlook
  Classic Reader plug-in is installed and set up (*Plug-ins*); *Add emails saved from Outlook* works without it.
- **X hides it by the clock**, as the Claude app does: the window goes to its icon in the notification area (beside the
  volume; Windows may first put it under the **^** arrow, and you can drag it out) and whatever runs goes on. Click the
  icon to open the window again; right-click it for **Open Project Analyzer** or **Close**. Opening Project Analyzer
  again while it's there brings that window back rather than a second one, and a question it has to ask brings it
  forward by itself.
- **Closing the window doesn't stop a read.** It asks first; open the window again to follow it. A read started some
  other way (a scheduled one, say) shows up there too, and can be stopped from there.
- **It works beside the AI and the MCPs.** When another program changes the job, the Overview catches up by itself, and
  other pages keep what they show with a note that it may be out of date. New jobs appear in the list, and a job that's
  removed is left. A long job doesn't start while another program is working on the same job; a search still does.
- **If the window ever dies**, the record is in `%LOCALAPPDATA%\Project Analyzer\window logs\window-problems.txt`: a
  crash, an error, or a window that stopped responding, with what it was doing.
- **It fits any screen.** It scales with Windows' display setting, and on a small screen or a narrow window it adapts:
  words wrap, the title shrinks, and the list of pages folds behind a **Menu** button.
- **You and an AI can work on it together.** Everything in the window can also be done from the command line while you
  watch, with `control.py` (below). What it does shows in the window, and it can see what you did.
- **A page above, its results below.** They share the height half and half; drag the bar between them to give one
  more room. Where you leave it is kept, on every page and as the window is resized.
- **In the results**, an underlined line names a file: click it to read its text, see it as a picture, or note that
  you read it. Press **Pick** beside a field to choose a file, a question, a rule or a fact from a list.
- **The window starts nothing by itself:** a read or an update begins only when you press its button, or when you set one
  up under *Set up*. It doesn't open a job's own files either, so nothing is left in the job folder; *See a drawing or
  photo* draws a temporary picture instead.

The window needs nothing but Python. Its font, JetBrains Mono, comes with the program and is used by this window only, so
nothing is installed in Windows. Everything below can also be done from the command line.

### Working on the window together

With the window open, a script or an AI uses the same window, through its own pages and buttons:

```bash
python control.py open search query=culvert
```

```bash
python control.py start
```

```bash
python control.py results --tail 40
```

`state` says what it's showing and any question it's asking, `answer yes` answers that question, `history` shows what the
person and the command line each did, `picture FILE` takes a picture of it, and `layout` lists anything cut off.
`python control.py --help` lists them all. It works on this computer only, for this Windows user, and it goes through
the same questions and checks as a person: nothing can start beside another program's run this way either.

## Using it from Claude

Project Analyzer comes with a connector (an MCP server, `connector.py`), so Claude can do everything the window can:
start and follow a read, search, find people and versions, record facts, make a copy to hand over, back up. Any other
AI app that speaks MCP can use it too. Add it from the window (*Set up > Use it from Claude*), or from the command line:

```bash
python analyze.py claude
```

It goes into the Claude app's chats and into Claude Code, for every folder. The Claude app rewrites its own settings
while it runs, so with Claude open the change waits until you've closed it, every window included. Open Claude again and
**project-analyzer** is among its connectors. `python analyze.py claude --remove` takes it away again. It touches only
its own entry, and keeps a copy of each settings file it changes (`...before-project-analyzer.bak`).

What Claude gets:

| Tool | What it does |
|---|---|
| `analyzer_jobs` | The jobs on this computer, each one's folder, and any read going on |
| `analyzer_this_job`, `analyzer_read_job`, `analyzer_outlook`, `analyzer_find`, `analyzer_notes`, `analyzer_share`, `analyzer_keep_safe`, `analyzer_set_up` | The window's pages, a tool for each group: `action` is the page, `values` its fields |
| `analyzer_task` | How a read or other long job is getting on, its output, and Stop; also a read started elsewhere |
| `analyzer_pick` | What a page's Pick button offers: the job's files, open questions, rules, facts |

It works by the window's rules, because it runs the window's own list of pages:

- **The same checks.** A field is checked before anything starts. A read doesn't start while another program is
  reading the job, and only one long job runs at a time.
- **The same questions.** A page that asks you first (put back a backup, free up space, add someone's knowledge) needs
  your yes: Claude asks you in the chat.
- **Long jobs in the background.** A read takes minutes to hours, so Claude gets a task to follow, and asks the task
  how far it has got.
- **The same everywhere.** A read Claude starts goes on if the chat ends, and the window shows it like any other.
- **No new pages to learn.** Anything added to the window is a tool at once.

To add it to another AI app by hand, its command is the full path of `python.exe` and its one argument the full path of
`connector.py`:

```json
{"mcpServers": {"project-analyzer": {"command": "C:\\...\\Python312\\python.exe",
                                     "args": ["C:\\Tools\\project-analyzer\\connector.py"]}}}
```

## Plug-ins

A plug-in is a program of its own that adds pages to Project Analyzer, here and in Claude. The window's **Plug-ins** page
lists the installed ones, with buttons for each; their own pages are in the list on the left, under
headings of their own.

Two plug-ins exist, each with its own download on its Releases page:

| Plug-in | What it adds | Get it |
|---|---|---|
| [Outlook Classic Reader](https://github.com/michaelwachter20/outlook-classic-reader) | A job's emails straight from its Outlook Classic folders, read-only; Claude can search and read the mail in the folders linked to your jobs too | [Releases](https://github.com/michaelwachter20/outlook-classic-reader/releases): unzip, then double-click **Install.bat** in the folder (it installs and sets it up here, asking first) |
| [PDF Crosscheck](https://github.com/michaelwachter20/pdf-crosscheck-plugin) | *Read PDFs thoroughly*: the PDFs you pick, read by every PDF reader and OCR engine on the computer, cross-checked word by word, as Markdown with a review of every disagreement. With an NVIDIA video card its AI model (PaddleOCR-VL) reads there | [Releases](https://github.com/michaelwachter20/pdf-crosscheck-plugin/releases): unzip, then the steps below, then **PDF Crosscheck > Install PDF engines** |

1. **Install a plug-in** on the Plug-ins page and choose the unzipped folder that has `plugin.json` in it (unzipping
   can put it one folder down). It's copied into
   `%LOCALAPPDATA%\Project Analyzer\plug-ins`, so updating Project Analyzer keeps it. A plug-in runs programs of its
   own on this computer: install only one you trust.
2. **Set it up.** A plug-in has its own Python, with its own packages, so Project Analyzer's stays as it is. Setting it
   up downloads them from pypi.org; the page names them and asks first.
3. Its pages appear in the list under a heading of their own. **Turn it off** to hide them for a while, **Remove** it to send its copy to the
   Recycle Bin, and **Use from Claude** to add its own connector to Claude, when it has one.

The same from the command line:

```bash
python analyze.py plugins list
```

```bash
python analyze.py plugins install "C:\Tools\outlook-classic-reader"
```

```bash
python analyze.py plugins setup outlook-classic-reader
```

`on`, `off`, `remove NAME` and `claude NAME [--remove]` do the rest. `--link` uses a developer's own checkout where it
is, instead of a copy. A plug-in that can't be loaded (a damaged manifest, one needing a newer Project Analyzer) is
listed with what's wrong, and adds nothing; it never stops the window or the connector starting.

**Making one:** a folder with a `plugin.json` naming the plug-in, its Python, its packages and its pages (each a module
and command run in its own Python, with fields like the window's own). Its pages go under *Plug-ins*, under one of the
window's sections a page names (`"group": "Outlook"`), or under a section of the plug-in's own (`"section": "PDF
Crosscheck"`), which then appears in the list on the left above *Plug-ins*; in the connector they're in the
`analyzer_plugins` tool. [analyzer/plugins.py](analyzer/plugins.py) describes every key.

## Setup

You need Windows and [Python 3.12 or newer](https://www.python.org/downloads/).

Go to this repository's [Releases page](https://github.com/michaelwachter20/project-analyzer/releases), download the
latest `project-analyzer-vX.Y.Z.zip` and unzip it somewhere permanent, for example `C:\Tools\project-analyzer` (not
Downloads: a daily `schedule` runs it from wherever it is). Prefer git? `git clone` the repository instead; everything
below is the same. To update, close the window, unzip the new release, and copy what is *inside* its
`project-analyzer-vX.Y.Z` folder over the old folder: job databases and your documents are kept outside it, so nothing
is lost.

Everything else can be installed by the analyzer itself, asking you before each one. The simplest way is the window
([above](#the-window)), which opens on what is missing; or from the command line:

```bash
python analyze.py install
```

`install` finds what's missing and asks y/N for each item:
- **Python packages** are installed with pip.
- **Programs** are installed with winget, which opens each program's own installer. You choose where it goes and
  accept its licence there, as with any install; nothing is accepted for you.
- **A program in an unusual folder**, or one you installed yourself, is found by typing its folder when asked. The
  analyzer remembers it in `%LOCALAPPDATA%\Project Analyzer\programs.json`. It also finds programs where Windows
  recorded their install.
- **The ArtCraft apps** (CADCraft, PdfCraft, GridCraft, WordCraft) are installed with the ArtCraft Launcher, which
  keeps them up to date: `install` says where it is, or where to get it. winget has older versions of some of them
  (CADCraft 0.7 against 0.17), so it isn't used for them. They are found in `Program Files\ArtCraft\<app>` (where
  the launcher puts them) or `Program Files\<app>`, in whatever version is there: no program is looked for by its
  version, and when several versions are installed the newest is used. **What's installed** looks again each time.
- **Anything you skip** gets a warning that the analyzer can't read those files and might not work correctly. Every
  `run` repeats that warning while something is still missing.

To only see what's there and what's missing, run:

```bash
python analyze.py check
```

**Programs** (the commands below open each installer, so you choose the folder; `analyzer/tools.py` has where
each one is looked for). The analyzer still runs without any of them: the files it can't read are listed and
fingerprinted, with status `failed`, `partial` or `no_reader`. A later run doesn't retry them by itself (only new
or changed files are read again), so **run `check` until everything is OK before a big job**.

| Program | Reads | Without it | Install |
|---|---|---|---|
| CADCraft | Drawings, when ODA File Converter isn't installed or can't read one | Without ODA File Converter too, `.dwg` drawings aren't read (`.dxf` still is) | The ArtCraft Launcher, [getartcraft.com](https://getartcraft.com), which keeps it up to date |
| pandoc | Word, ODT and RTF, with tracked changes and comments | WordCraft reads them instead | `winget install --id JohnMacFarlane.Pandoc -e -i` |
| LibreOffice | Old formats: `.doc .ppt .pps .vsd .pub` | Those aren't read | `winget install --id TheDocumentFoundation.LibreOffice -e -i` |
| 7-Zip | Archives other than `.zip` (`.7z .rar .tar .gz`…) | Those aren't opened | `winget install --id 7zip.7zip -e -i` |
| Tesseract OCR | Scanned PDF pages PdfCraft couldn't read | Those pages stay without text | `winget install --id UB-Mannheim.TesseractOCR -e -i` |
| PdfCraft | OCR of scanned PDFs and photos, the fake-redaction check, PDFs pdfplumber can't open | Scanned pages go to Tesseract; photos get no OCR | The ArtCraft Launcher, [getartcraft.com](https://getartcraft.com), which keeps it up to date |
| GridCraft | Spreadsheets the Python packages can't read | Those aren't read | The ArtCraft Launcher, [getartcraft.com](https://getartcraft.com), which keeps it up to date |
| ODA File Converter | Drawings with their Civil 3D objects and labels; pictures of sheets with their xrefs | Drawings are read with CADCraft, which leaves every Civil 3D object out | Free, from [opendesign.com](https://www.opendesign.com/guestfiles/oda_file_converter) (not in winget) |
| WordCraft | Word files pandoc can't read | Those aren't read | The ArtCraft Launcher, [getartcraft.com](https://getartcraft.com), which keeps it up to date |

**For the full job, install all of them.** LibreOffice and 7-Zip are the only readers for their files. A drawing needs
ODA File Converter or CADCraft (ODA reads the Civil 3D objects too), a Word file pandoc or WordCraft, a scan PdfCraft
or Tesseract; with both, what the first can't read gets a second try.

**Python packages** (`requirements.txt`, from pypi.org): zstandard (database compression), ezdxf (drawings),
pdfplumber and pypdfium2 (PDF text, tables and page pictures), markitdown (PowerPoint; brings pandas, which reads Excel
with openpyxl), extract-msg (`.msg` emails), libpff-python (`.pst`/`.ost` mailboxes), Pillow and pillow-heif (photos,
and iPhone's `.heic`). **What's installed** installs them
for a Python they're all published for: the newest Python can be too new for one of them (markitdown needs
onnxruntime, which takes a while to come out for a new Python), and then they go to an older one installed beside
it (3.12 or newer), which the window opens with from then on. To do the same by hand, in Project Analyzer's folder:

```bash
python -m analyzer.packages
```

## Use

Count what's there and estimate the time (reads only names and sizes):

```bash
python analyze.py survey E:\Job
```

Read everything into the job's database (`<shared>\projects\elm-street-drainage.db`; `<shared>` is
`PROJECT_KNOWLEDGE_DIR`, else `Documents\Project Knowledge`):

```bash
python analyze.py run E:\Job --project "Elm Street Drainage"
```

- **First it asks whether the files are copies** of a project folder from somewhere else, and where the original was
  (see [Copied folders](#copied-folders-references-that-point-elsewhere)). Answer up front with
  `--original "P:\Jobs\1234 Elm St"` or `--not-a-copy`.
- **Stop any time** with Ctrl+C (or a disconnect or restart). Run the same command again to resume; on a later run only
  new or changed files are read. A big Outlook file or archive stops at its next message or member, and the next run
  goes on from there, so a 9 GB mailbox isn't read again from its first message.
- **Crashes don't need you.** If a run crashes (out of memory, a converter crashing, an error nothing caught, or
  ended from outside, in Task Manager say), it starts again by itself after a minute, up to 5 times, and goes on where
  it stopped (`--no-restart` turns that off). Only a run that ended on purpose (done, stopped, a limit) isn't. Before starting a new file it checks the PC's memory and waits for the files in progress while memory is
  short, so it doesn't run Windows out of memory. Each reader is capped at 85% of the PC's memory, and at 40% of its
  memory and page file together (a Windows job limit): a file that needs more fails by itself ("out of memory… read it in Civil 3D") instead of taking the PC
  down, and drawings over 100 MB are read one at a time. A drawing too big to load in the PC's memory is read as a
  stream instead (text, title blocks, references, layers and Civil 3D objects by kind; not the Civil 3D labels or
  the drawing setup), in flat memory.
- **The database can't be left half-written.** Every finished file is committed. SQLite's write-ahead log keeps
  committed work whole through a crash or a power cut (at most the files in progress are read again). Every run
  first checks the database's integrity, and refuses to write to a damaged one (a failing disk). Checked backups are
  made every 3 hours: `analyze.py restore` puts one back, also when the database is too damaged to open.
- **Other programs can use the job meanwhile.** Civil 3D MCP and TBC MCP read the database and add notes while a run
  writes: the run commits every 2 seconds, so a note waits seconds at most.
- **Stop it from another window** (or when it runs in the background) with `python analyze.py stop --project NAME`;
  it stops as Ctrl+C does, within about a minute.
- **Leave a folder out** with `--skip "Office\Old projects"` (relative to the job folder; repeat for several),
  for example another job's files that ended up in this one. It's remembered for later runs.
- **Leave a kind of file for later** with `--later cad` (drawings, for example): they stay pending, and the same
  command without `--later` reads them.
- **Read failed files again** after fixing the cause (installing a missing program, say) with `--retry-failed`.
- **Read the files of one kind again** after its reader got better, unchanged ones too, with `--reread KIND`
  (`--reread sheet`, `--reread cad`; repeat for several), or only those holding a Civil 3D object type
  (`--reread "cad:section view"`). A stopped or restarted run goes on with the rest.
- **How the section views are annotated:** `python kb.py sections --project "Elm Street Drainage"` lists the
  annotations that repeat across the job's section views (leaders, dimensions, labels and notes: their text, offset,
  elevation, layer and style); `--station 12+50` shows one station's views in full.
- **A drawing no converter can read** (one that needs more memory to convert than the computer has) still gives its
  properties, who last saved it and when, and the files it needs, read straight from its pages; it is marked
  `partial`.
- **How much at once:** as many files at a time as the PC suits (`--workers`, *Files read at once*): half its cores,
  no more than one per 2 GB of memory, between 4 (an 8 GB laptop) and 12. At most 10 GB of them is copied into the
  temporary folder at once (`--max-copy-gb`); an archive counts three times its size, for what it unpacks. A file
  that doesn't fit waits for the others, and a file bigger than the cap is read on its own.
- Windows is kept awake; progress is logged every 30 seconds.
- **Backups.** Every 3 hours and at the end, the database is copied into `<shared>\projects\<slug>.backups\` and
  checked; the newest 3 are kept. `--backup-to D:\Backups` also keeps them there (another drive is best;
  remembered for later runs). `python analyze.py backup --project NAME` makes one now. To put one back:

  ```bash
  python analyze.py restore --project "Elm Street Drainage"
  ```

  It lists the backups, each checked, and asks which (`--backup N --yes` without asking, for a script; `--no-check` lists
  them at once, since each check takes minutes on a big job). The database it replaces is kept beside it. `python analyze.py compact --project NAME` gives back the space of replaced text (a backup first; it checks there is
  free space for the backup and the copy compacting makes, and says so when there isn't).
- **It stops by itself**, saying why in the log and in `status`, when:
  - less than 20 GB is free on the database's drive or the temporary folder's drive;
  - the temporary folder passes 100 GB, or the backups grow far past 3 copies;
  - the database gets far bigger than the text in it;
  - most of the last 300 files failed.

  Nothing is lost: fix the cause and run the same command again. `--no-limits` switches this off.

Progress, database size and how well the text compressed; all the reports, written on request into a folder of your
choice; proof that the job folder is unchanged (re-hashes every file); a picture of a drawing, PDF page or photo:

```bash
python analyze.py status --project "Elm Street Drainage"
```

```bash
python analyze.py report --project "Elm Street Drainage" --to C:\Reports\ElmSt
```

```bash
python analyze.py verify-source --project "Elm Street Drainage"
```

```bash
python analyze.py show --project "Elm Street Drainage" "Drawings\C-104.dwg"
```

`--db PATH` works instead of `--project` everywhere.

### User Knowledge: your own documents for the job

`Documents\Project Knowledge\projects\<job>\User Knowledge\` (next to the job's database) is for documents
**you** add about how this job must be done: proposal guidelines, requirements for the building type, a client's
standards, design manuals, code books. Subfolders are fine; any file type the analyzer reads works, PDFs and scans
included. The folder is created on the first run.

- Every `run` reads it after the job folder. To read only this folder (also for a job you haven't analysed, or after
  adding a document):

  ```bash
  python analyze.py knowledge --project "Elm Street Drainage"
  ```

- It's only read, like the job folder. A document you remove from it is removed from the database the next time.
- Its documents are searchable and readable like the job's files (`kb.py search`, `kb.py read`; their paths start
  with `<user knowledge>\`), but they aren't the job's files: they stay out of the job's people, timeline, checks,
  references and counts. REPORT.md counts them separately.
- Civil 3D MCP and TBC MCP list them in the job's overview and follow them when they apply.

### PDFs

A job's PDFs are always read by Project Analyzer's own reader, whatever plug-ins are installed: pdfplumber for the
text and tables, and on a scanned page PdfCraft's OCR, then Tesseract for a page still thin. The **PDF Crosscheck**
plug-in ([Plug-ins](#plug-ins)) stands apart from that: on its page *Read PDFs thoroughly* you pick the PDFs you want
read as well as they can be (one or several), and it writes a Markdown copy of each, with a review of every place its
readers disagreed, into a folder you choose. Nothing of that goes into a job.

### Emails from Outlook folders

The emails of a job usually live in Outlook rather than in the job folder. File each job's mail into an Outlook
folder of its own (for example `Inbox > Projects > 1234 Elm St`; moving it there from the inbox is yours to do), link
that folder to the job once, and Project Analyzer reads what's new in it, with every attachment, for every job at
once. It keeps no file.

**Reading Outlook itself** takes the **Outlook Classic Reader** plug-in ([Plug-ins](#plug-ins)): it reads the
Outlook Classic that is open on this computer and nothing else, strictly read-only (it can't send, move, delete or
mark anything), and only while Outlook is open.

```bash
python analyze.py outlook --project "Elm Street Drainage" --link "Inbox/Projects/1234 Elm St"
```

```bash
python analyze.py outlook --sync --all-jobs
```

- `--link FOLDER` links a folder to the job and reads everything in it at once, its subfolders too
  (`--link-only` reads it later; it says so when Outlook, open, has no folder by that name).
- `--sync` reads what's new in this job's linked folders; `--sync --all-jobs` in every job's, one job after another
  (a job being read just then waits for the next time).
- `update` reads the job's linked folders too, at its end: a daily update keeps the mail current. When Outlook isn't
  open it says so and ends well; the mail waits for the next time.
- What's new is decided by Message-ID, not by date: the job tells the reader which messages it already has, and gets
  the folder's others. So mail you file into the folder late is read however long ago it arrived, and a message
  Outlook wouldn't give is asked for again next time. Mail older than the reader's day limit (365 days unless you
  lowered it) is counted, not read: the drop-folder import below takes older mail.
- A folder in a shared mailbox is linked with its mailbox: `//robin@example.com/Inbox/Projects`.
- In the window, under **Outlook Classic Reader**: **Match an Outlook folder to this job**: press **Pick**, click
  the folder (Outlook Classic must be open), press **Link and read it**, and everything in it is added to the job.
  Then **Read this
  job's Outlook folders** or **Read every job's Outlook folders** whenever you like, and each update does it too.

**Subfolders are the job's parts.** If you sort a job's mail into subfolders (`1234 Elm St > Main job`, `> Crew
data`, `> Survey requests`), linking `1234 Elm St` takes them all in, and each subfolder is a *part* of the job:

- A subfolder you make later (`Survey requests > 2027`) is read at the next reading, without linking anything again.
- Move a message from one subfolder to another in Outlook and the job follows: at the next reading it counts in its
  new part (nothing is read twice).
- **See the job's Outlook folders** (`--list`) sums each part up: how many emails, from when to when, who writes most,
  and the documents it's about (RFI 21, CO 7, the sheets...), from the connections the analyzer works out. A reading
  that brings new mail ends with the same summary, and REPORT.md lists the parts.
- Search finds a part's emails by its name too: each email names the folder it was read from.
- To link a folder without its subfolders, tick **Only this folder** (`--only-this-folder`).

**One Outlook folder, one job.** A folder another job has, or one inside it or holding it, is refused, with that
job's name, so two jobs never share a folder's emails. A job can have several folders; linking a folder that holds
some it already has takes them in.

```bash
python analyze.py outlook --all-jobs --list
python analyze.py outlook --project "Elm Street Drainage" --unlink "Inbox/Projects/1234 Elm St"
```

`--unlink` only stops the link; the emails already read stay.

**What Claude may read.** The reader plug-in also has a connector of its own for Claude (*Plug-ins > Use a plug-in
from Claude*): Claude can then search and read mail in Outlook directly. It reads only the folders you've linked to
jobs, and their subfolders unless a folder was linked without them: Project Analyzer keeps that list in the shared
folder (`outlook-reader-folders.json`) at every link, unlink, reading and update, and the reader reads it at every
call, so a folder you link is readable at once and one you unlink no longer. Nothing else in Outlook is (your own
mail, other folders, the calendar). When Claude links a folder through Project Analyzer's connector, it has to ask
you first.

**The first time: a whole folder at once.** A job's history of mail can be read once from a **drop folder**, a
temporary folder (never inside the job folder) holding the messages saved out of Outlook, one file each: select them
in Outlook and drag them in (`.msg`), or save them from any mail program (`.eml`). This needs no plug-in.

```bash
python analyze.py outlook --project "Elm Street Drainage" --folder "Inbox/Projects/1234 Elm St" "C:\Users\me\AppData\Local\Temp\elm-mail"
```

The import links the folder to the job; after that, `--folder` can be left out while the job has only one. For many
thousands of messages, export that one folder from Outlook as a `.pst` instead (*File > Open & Export > Import/Export
> Export to a file > Outlook Data File (.pst)*, ticking only that folder) and put it in the job folder or read it with
`run`. Every way in recognises the same message, so nothing is counted twice.

What happens:

- Each message becomes an email of the job, under `<outlook>\Inbox\Projects\1234 Elm St` in the database: searchable,
  and part of the people, threads, story lines and checks like the job folder's emails. A reply joins its thread
  even when the question is a `.msg` in the job folder.
- **Attachments** are read by their own reader (a PDF as a PDF, a zip unpacked, a drawing as a drawing) from a
  temporary copy that is deleted afterwards. The database keeps what was read and which email it came from. A PDF
  that is also in the job folder is recognised as the same file and not read twice. One Outlook couldn't give (too
  big, say) is named in the email, with why.
- **Signature pictures** (logos, social-media icons: Outlook's small `Outlook-….png` pictures and Word's `~WRD….jpg`)
  aren't read, and neither is the same picture under another name (classic Outlook calls the same logo
  `image006.png`): each one's fingerprint is remembered. The email still names them. Pasted screenshots and photos
  (`image001.png`) are read. This applies to every email the analyzer reads, `.pst` and `.msg` included.
- A message **already in the job** (same Message-ID, from an earlier reading or a `.pst` or `.msg` in the job folder)
  isn't added again.
- A drop folder's files are **deleted** once each message is stored. One that can't be read stays there and is listed.
- Nothing in Outlook is touched: the reader only reads, and so does the command.
- Afterwards the automatic connections are rebuilt (about 2 minutes on a big job). `--no-intel` leaves that to the
  next `run` or `update`.

### Protecting the job folder

The analyzer never writes to the job folder (it refuses to, and checks afterwards), and external programs only ever get
a temporary copy.

**It never writes to a network drive at all**, in any command: a `\\server\share` path, a mapped drive such as `L:`,
or a local folder that is really a link to one. That is refused from the moment the analyzer starts, in its reader
processes too, whether or not the share holds the job: creating, changing, deleting, renaming, moving or re-dating a
file or folder there, opening a database there (one is only ever read there opened immutable, which writes nothing),
and starting a program with a path there. So the job database, its backups (`--backup-to`), the temporary folder,
reports and packages must be on this computer; put a report or package there, then copy it to the share yourself.
Reading a job folder on a share is fine.

The one thing it can't police is a program following a drawing's xref or a workbook's link to its original location
on its own. As far as is known they only read those files, and LibreOffice is set never to update links or run macros.
For complete peace of mind:

- **An external drive:** make it read-only before a run; Windows then refuses every write from every program. This
  is a system setting you make yourself (as administrator, in `diskpart`: `list volume`, `select volume <n>`,
  `attributes volume set readonly`; undo with `attributes volume clear readonly`).
- **A network share** (the live project folder on the server): it can't be made read-only from this computer. Ask IT
  for an account with read-only rights on it and run the analyzer as that user, or read a copy. Without ArtCraft
  apps and LibreOffice installed, no outside program opens a job's files at all (drawings and old Office files are
  then only listed, not read).
- **Prove it:** `analyze.py verify-source` compares every file with what was recorded when it was read. On a share
  other people use, files they changed during the run show up too; that's them, not the analyzer.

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
| `online` | Kept only online in OneDrive (not on this computer): listed, not opened, so nothing is downloaded |

### Job folders in OneDrive

A job folder synced by OneDrive (`C:\Users\you\OneDrive - Company\Projects\1234 Elm St`) is read like any other.
OneDrive can keep files **only online** to save space: they look like normal files, but opening one downloads it.
So the analyzer doesn't open them:

- A new one is listed with status `online`; one read before keeps everything known about it, even if it changed
  online. Neither counts as removed.
- The run ends with how many there are and how big. `survey` counts them first, and `verify-source` doesn't read them.
- To read them, either run the same command with `--download-online-files` (they are downloaded, which can take
  long and fill the disk on a big job), or right-click the folder in File Explorer and choose **Always keep on this
  device** first.

Files OneDrive or SharePoint only has in the cloud (not synced to this computer at all) aren't read; only emails come
in from there, through Outlook ([above](#plug-ins)).

## Keeping a job up to date

A job keeps changing: new drawings, revised reports, the day's emails. You don't need to read it all again.

```bash
python analyze.py update --project "Elm Street Drainage"
```

`update` goes back to the job folder read last time. It lists every file, which only looks at names, sizes and dates
(a few minutes for 60,000 files), and reads only the files that are new or changed. Every run after the first one
works this way, so `run` on the same folder does the same. It records what changed (`kb.py whats-new` lists it, and
the timeline gets `file change` events, which Civil 3D MCP and TBC MCP see):

- **Added:** new files, with what they are once read.
- **Changed:** what changed between the two versions, compared as data:
  - the title block (revision, date);
  - lines added and removed in the text, and which pages, sheets or layouts;
  - the format: a drawing's layers, blocks, styles, Civil 3D objects and label formats; a Word document's styles and
    page setup; a workbook's tabs, formulas and print setup.

  The old version is kept only until the new one has been compared, then deleted, so old versions never pile up.
- **The mailbox exported again:** only the new emails are read (each email is recognised by its Message-ID), and
  the change says how many came in.
- **Removed:** files no longer in the folder. What they said is kept (they were part of the job), marked `gone`.
- **Moved or renamed:** a removed file whose content turns up somewhere else. A file edited and then moved (the
  same name and type, the only one of that name among what disappeared and what appeared) is recorded as moved
  and compared with what was stored about its old version, like a file changed in place. So is one edited, renamed
  and moved at once, when its text is mostly the same as a removed file's of the same type.

When fewer than half of the known files are found (the drive isn't connected, say), nothing is marked removed.

**How long it takes.** After a change, the connections (people, timeline, story lines, checks, versions) are worked out
again, but only new or changed files are read: what each file's scan found is kept in the database, and files that
name someone new are found through the search index. On a job of 31,000 files, 25 changed files took under 2 minutes,
down from 47, on top of listing the folder and reading those files. The first build after upgrading to 0.3.2 reads
every file once to fill this in (about 24 minutes on that job). When nothing changed, the connections aren't rebuilt
at all. A new version of the analyzer whose detectors changed reads every file once again; changes to anything else
take the same 2 minutes.

**The job folder can move.** Files are matched by their path inside the job folder, so the database follows the job
to another drive, to the server, or to the live project folder a few folders deep:

```bash
python analyze.py run "P:\Jobs\2026\Active\Elm Street Drainage" --project "Elm Street Drainage" --not-a-copy --moved
```

Only what changed is read. The old location is remembered, and `--not-a-copy` tells it this is the live folder, not a
copy. `--moved` is needed while the old folder is still there: without it the run stops and asks, since reading
another folder as the job folder takes every file of the old one as removed. (When the old folder is gone, no
`--moved` is needed.)

**A job can have more than one folder** (the project folder on the server, the survey crew's folder on another
drive, your own folder in OneDrive). Add each one to the job with `--also`; it is remembered:

```bash
python analyze.py run "P:\Jobs\1234 Elm St" --project "Elm Street Drainage" --also "S:\Survey\1234" --also "C:\Users\me\OneDrive - Company\Elm St"
```

- Every run and update reads all of them. A folder's files are stored under its own name: `S:\Survey\1234\CP.job`
  is `<job folder: 1234>\CP.job` in the database. Search, people, checks, versions and references span every folder;
  a path written in a file in one folder that points into another is found.
- Civil 3D MCP and TBC MCP find the job from a drawing or TBC project in any of the folders, and give each file's
  real place.
- A folder moved: `--also` with its new place (the same folder name) moves it, without reading it all again, once
  the old place is gone (or with `--moved`). While the old one is still there, the new one is a second folder
  ("Survey 2").
- `--remove-folder NAME` stops reading one: its files are marked removed, what is known about them stays.
- A folder inside another one of the job (or holding one) is refused, since its files would be read twice. A folder
  that isn't there on a run (a drive not connected) is left out, and its files aren't taken as removed.
- `analyze.py status` lists the job's folders; REPORT.md too.
- **New dates only:** a file whose modified date changed but not its size, as some copy tools leave them, is
  checked by its fingerprint (SHA-256). It isn't read again when the content is the same.
- **A reorganized filing system:** files moved or renamed keep their knowledge. It moves to the new path, and the old
  path points there (`moved_to`). A moved file is fingerprinted on the drive and never copied to be read again.

**The latest version of a file:** every file on the drive belongs to a series: the same name once dates, "rev N",
"current", "copy" and the like are taken out. The latest is the one modified last. `kb.py latest C-101` shows it
with the older versions, and the MCPs use it for "open C-101". The drawings you already have open always come
first. When one name is used in several folders for different drawings, such as each phase's package, words about
the folder pick one: `kb.py latest C-109 --near "phase 2 area b"`.

**AutoCAD's own leftovers** are skipped when the drawing is beside them: backups (`.bak`), autosaves (`.sv$`) and
Recover leftovers (`_recover.dwg`). Without the drawing beside it, one of these is the only copy, and is read as
the drawing.

```bash
python kb.py whats-new --project "Elm Street Drainage" --since 2026-11-01 --full
```

**Every day by itself:** `schedule` creates a Windows Task Scheduler task that runs `update` every day while you're
signed in, without opening a window (the log is in the database: `analyze.py status`):

```bash
python analyze.py schedule --project "Elm Street Drainage" --at 02:00
```

Or each time you sign in to Windows instead, a few minutes after (`--delay`, default 5), at below-normal priority so
the PC stays quick while it reads (never two at once):

```bash
python analyze.py schedule --project "Elm Street Drainage" --at-logon
```

`--remove` takes it away again. When the update starts while another command works on the job (`compact`, `intel`,
`outlook`, a merge...), it waits up to 30 minutes for it instead of skipping the day. The task remembers the Python
and the folder it was made with: after a Python upgrade into a new folder, or moving Project Analyzer, `analyze.py
check` names each task that would fail (a NOTE line); run the same `schedule` command again to make it anew.

## Copied folders: references that point elsewhere

The job folder is usually a **copy** of a project that lived somewhere else. Drawings' xrefs and images, Office links,
paths in emails and paths inside binary files still point at the original location. Every one is collected and
resolved **relative to the top folder being analysed**: through the original location you gave, through original
locations worked out from the files, relative to the file that contains them, then by path ending or file name.

What can't be found is **reported with where it should be**: at the end of the run, in `REFERENCES.md` and
`relink_map.csv` (report), and as checks. Civil 3D MCP and TBC MCP translate paths the same way, from the same tables.
To re-check with a different answer about the original folder:

```bash
python analyze.py references --project "Elm Street Drainage" --original "P:\Jobs\1234 Elm St"
```

## Word documents: their format too

Besides the text, every `.docx` (and old `.doc`, converted first) gets its format read: page setup, fonts, the
styles in use, direct formatting, list numbering, tables, headers and footers with their fields, tracked changes
and the template (part "Document format", props `document`). Versions of a document are compared the same way as
drawings (timeline kind `document change`, `DOCUMENTS.md`).

## Excel workbooks: how each tab is set up

Every `.xlsx` (and old `.xls`, converted first) also gets each tab's format read (part "Workbook format", props
`workbook`):
- **The tab:** visibility, tab color, used range, frozen panes, zoom, column widths and custom row heights,
  hidden columns, merged cells.
- **The cells:** the fonts, fills, borders, number formats and alignment in use, with how many cells use each.
- **The calculations:** how many formulas, the functions used, and the commonest formula shapes with the cell
  references taken out (`=IFERROR(INDEX(R,MATCH(R,R,0)),"No Match")`), so copies down a column count once.
- **Rules:** conditional formatting, data validation, tables and their styles, charts, pictures, filters.
- **Printing:** orientation, paper, scale or fit to page, print area and titles, margins, header and footer.
- **The workbook:** tab order, defined names, default font, who saved it.

Versions of a workbook are compared like Word documents: tabs added or removed, new number formats, fonts, fills
and functions, more formulas, column widths, frozen panes, print setup. They go on the timeline as
`document change` and in `DOCUMENTS.md`. A workbook over 15 MB gets its cell formats and formulas only.

## Drawings over time

Each drawing is read without Civil 3D or AutoCAD, and without using an Autodesk license. ODA File Converter (free)
converts a copy of it. Civil 3D saves a picture of every object it draws, so programs without Civil 3D can show
it. The converter keeps those pictures, and the analyzer reads them:

- **Civil 3D objects:** every COGO point, surface, alignment, profile, section, section view and label, with its
  layer and the text of its labels: point number, elevation and description; station, offset and elevation;
  contour labels. They're in the part "Civil 3D objects" and "Civil 3D labels", and searchable.
- **How the drawing is set up:**
  - layers, with color, linetype, lineweight and whether they plot;
  - which blocks are used, how often, and their attribute tags;
  - text and dimension styles;
  - layouts with their paper and viewport scales;
  - xrefs;
  - the format of each kind of label, for example `TOP OF WALL | EL. #.##'`.

  This is in the part "Drawing setup", and stored as data in props `drawing`.
- **History:** versions of the same drawing are matched by file name and title-block title, and put in date order
  (title-block date, else the file's modified date). For each version, the history lists what changed: new or
  removed layers, a layer's color, blocks swapped, a style's text height, a label format, the title-block
  revision. These go on the timeline as kind `drawing change`, and `DRAWINGS.md` lists every series.
- **The practice by month:** `DRAWINGS.md` also lists, month by month, which layers, blocks, label formats and kinds
  of Civil 3D object were used for the first and the last time. That's how the way of drawing changed over the job.
- **Pictures:** `analyze.py show --project NAME "<drawing>"` draws every layout as plotted, with its xrefs (found next
  to it in the job folder) and its Civil 3D objects, for a person or an AI to look at.

Not read: the engineering model inside Civil 3D objects (a surface's triangles as data, an alignment's design
geometry, style settings). Only Civil 3D itself reads those, through Civil 3D MCP.

## Automatic connections

At the end of `run` (or with `analyze.py intel`), a pass over all the text finds, before anyone reads it: **people**
(spellings merged: `J. Smith` = `John Smith` = `jsmith@example.com`), **organizations**, **places**, **document
numbers** (RFI, CO, submittal...), **stations, structures, sheets**, **amounts**, a **timeline**, **email threads**,
**versions** of the same document with what changed; then **connections** (who emails whom, what appears together),
**story lines** (each RFI or change order from first mention to last) and **checks** (conflicting amounts, unanswered
RFIs, missing documents, a photo showing a later date, a version after FINAL, quiet periods).

**On every core.** The two steps that go file by file (reading names, dates and numbers; finding each name in every
file) run on every core of the PC but two (no more than one per 2 GB of memory), when there are at least 200 files to
scan; what each file's scan found is kept, so after the first build only new and changed files are scanned again.
The window's bar follows the seven steps, with the percentage and minutes left in those two.

```bash
python analyze.py find --project "Elm Street Drainage" "J. Smith"
```

**Requirement changes.** Sentences that change or set how the work must be done are flagged, for example "going
forward", "no longer", "revised spec", "Rev B supersedes Rev A", and, in emails, "please use" or "per the client".
- **Emails:** only the sender's own words count, not the quoted earlier messages, so each change is dated by the
  email that made it.
- **On the timeline:** each change is kind `change`, with who said it and what it's about (stations, structures,
  sheets), so Civil 3D MCP and TBC MCP see them too.
- **Read first:** files with changes go to the front of the reading queue.
- **Newest first:** `kb.py changes` and `CHANGES.md` list them newest first, so the current way of doing each thing
  is on top.

They're found by their wording, not understood. Read each one and record the current standard as a fact; when it
replaces an earlier one, use `--supersedes`. The tools then use only the newest.

```bash
python kb.py changes --project "Elm Street Drainage" contours
```

`report` writes them as `CHECKS.md`, `STORIES.md`, `ENTITIES.md`, `TIMELINE.md`, `CHANGES.md`, `THREADS.md`, `VERSIONS.md`,
`AMOUNTS.md`, CSV files, and two interactive pages that open offline: `graph.html` (map of people, organizations,
places and references) and `timeline.html`. Their links open the job's own files.

## Step 2: the knowledge base (`kb.py`)

Reading the files' text and keeping what's learned, in the same database. The design copies how civil3d-mcp-unified
structures knowledge ([docs/knowledge-base-design.md](docs/knowledge-base-design.md)): small entries with ids,
add-never-delete. **Every fact must cite its source.**

```bash
python kb.py init --project "Elm Street Drainage"
```

```bash
python kb.py next --project "Elm Street Drainage" --budget 80000
```

```bash
python kb.py read --project "Elm Street Drainage" <file id>
```

| Command | What it does |
|---|---|
| `next` | The next unread files: folder by folder, or with `--order important` the files behind checks and story lines first |
| `read` | A file's text, as Markdown, part by part (`--part p.3` for one) |
| `add-summary` | Records that a file was read, with a summary, key points, people and dates |
| `add-fact` | One fact with `--source <id or path>[@p.3]` (or `user`), `--topic`, `--date`, `--confidence`, `--key`, `--supersedes`, `--conflicts-with` |
| `add-question` / `answer` | Things the files don't settle |
| `preference add/list/remove` | Standing rules for this job |
| `practices list/add/remove` | The suite's good practices, for every job (`<shared>\practices.json`) |
| `import batch.jsonl` | Many entries at once |
| `search` | Facts and summaries, then the best passages in every file's text |
| `people` | Who worked on the job and when: emails sent, documents last saved, days named (`--name`, `--csv`) |
| `latest` | The latest version of a file by name, with the older ones |
| `changes` | Requirement changes found in emails and documents, newest first |
| `whats-new` | Files added, changed, removed or moved since earlier runs |
| `sections` | How the job's section views are annotated |
| `status` | Reading progress, facts per tool, merges |
| `report --to DIR` | Every report plus `OVERVIEW.md`, `FACTS-TIMELINE.md`, `PEOPLE.md`, `ISSUES.md`, `INDEX.md` |

Civil 3D MCP and TBC MCP add their own notes to the same `facts` table while they work (each tool changes only its own
rows), so everything known about the job is in one place; the views mark which tool a fact came from.

### Moving knowledge between computers and people

```bash
python kb.py export --project "Elm Street Drainage" --to E:\Handover\ElmSt.db --by "J. Smith"
```

```bash
python kb.py merge --project "Elm Street Drainage" E:\Handover\ElmSt.db
```

`export` writes a snapshot of the job's database (`--no-text` for a small one without the files' text);
`import-package` sets it up on another computer; `merge` adds a colleague's knowledge (a manager's, say) to yours
without duplicating anything. Step by step: [docs/TRANSFER-AND-MERGE.md](docs/TRANSFER-AND-MERGE.md).

## Testing

The tests are in a clone of the repository, not in the release zip.

```bash
python selftest.py
```

Builds `_work\selftest\source` with one of every supported type plus the awkward cases (paths over 260 characters,
Unicode names, duplicates, nested archives, a password-protected archive, a fake `.docx`, a drawing with a title
block, LandXML, JobXML, old `.doc` / `.ppt`, tracked changes, connected files with planted problems), reads it into a
test database outside the repository, and checks every result: each reader, the automatic connections, references,
the knowledge base, practices, export / import / merge, and that **the job folder is byte-for-byte unchanged, every
write into it was refused, the temporary folder is empty and nothing but the database was kept**.

If `_work\samples\outlook` exists, it also checks real Outlook files there (not committed; public test files):

- `.msg` from [Apache POI](https://github.com/apache/poi/tree/trunk/test-data/hsmf): `attachment_test_msg.msg`,
  `attachment_msg_pdf.msg`, `58214_with_attachment.msg`, `msgClassAppointment.msg`, `example_received_unicode.msg`,
  `clusterfuzz-testcase-minimized-POIHSMFFuzzer-4735011465854976.msg` (deliberately damaged)
- `.pst` / `.ost` from [java-libpst](https://github.com/rjohnsondev/java-libpst/tree/develop/src/test/resources):
  `dist-list.pst`, `passworded.pst`, `example-2013.ost`

**Resilience on real files:**

```bash
python stress.py "D:\Jobs\1234\Field\2026-03" "D:\Jobs\1234\Office\Drawings" "D:\Jobs\1234\Delivery\2026-03-15"
```

It copies two or three folders of a real job (read only) into a temporary folder a few folders deep and, with its own
test databases: runs the analyzer while other programs read and add notes; kills runs at random moments until one
finishes and compares the result with a clean run; kills a supervised run's worker; makes a day's edits, renames,
moves and deletions and checks what `update` records; moves the whole job folder; damages the database and restores
it. About 10 minutes for 350 files; `--seed N` changes the kill moments.

**The three suite tools together** (with TBC MCP and Civil 3D MCP checked out next to this repository, Civil 3D MCP
built):

```bash
python suitetest.py
```

It calls both MCPs' project-notes code directly (no TBC, Civil 3D or AutoCAD is started), in a temporary shared
folder: both add notes and read while the analyzer writes non-stop, with none lost and every note seen by the other
two tools; a damaged database and one a newer tool wrote are read or refused politely by all three and changed by
none; each MCP alone links a job and answers every read action, and the analyzer then reads that folder into the
MCP's job, not a second one. About 3 minutes.

## Publishing a release

For the maintainer. Pushing a version tag builds the download and publishes it on the Releases page by itself
([.github/workflows/release.yml](.github/workflows/release.yml)); the zip holds the paths in
[release_files.txt](release_files.txt), no tests.

1. Set `__version__` in `analyzer/__init__.py` (for example `0.4.1`) and give CHANGELOG.md a `## v0.4.1 (date)`
   section: it becomes the release's notes.
2. Run `python selftest.py` (ALL PASSED) and commit.
3. In GitHub Desktop, *History*, right-click that commit, *Create Tag...*, name it `v0.4.1`; then *Push origin*.
4. The repository's *Actions* tab shows the build; a minute later the release is on the Releases page, with
   `project-analyzer-v0.4.1.zip`. A tag that doesn't match `__version__`, or a CHANGELOG without its section, stops
   the build before anything is published.

The two plug-ins release the same way, from their own repositories (their READMEs say which three files hold the
version).

## Known limits

- **Very large drawings** (a DXF over about 1 GB on a 7 GB PC) are read as a stream: their text, title blocks, layers,
  references and Civil 3D objects by kind, but not their Civil 3D labels or drawing setup. A drawing
  that can't be converted in the PC's memory is listed as `partial` with what its small sections say (who saved it, the
  files it needs, the kinds of objects in it); Civil 3D MCP can read the rest in Civil 3D.
- **PST passwords don't protect content.** Outlook's PST password only locks the Outlook window; the mail itself isn't
  encrypted, so password-protected PSTs are read like any other.
- **Civil 3D objects in drawings** (surfaces, alignments, corridors, pipe networks) are only listed by type and count;
  their labels and text are read. Civil 3D MCP reads the objects themselves.
- **OCR** is good on clean scans and weaker on handwriting, photos at an angle and low-resolution faxes.
- **Password-protected files** are listed, not opened.
- **A mailbox read before version 0.3.0** has its messages numbered by position. The first update after it is
  exported again reads it all once; after that, only new mail.
- **The database must be on a local disk** (SQLite isn't safe on network folders); share a job with `kb.py export`.

## License

Released under the [MIT License](LICENSE). © 2026 Michael Wachter.

Autodesk, AutoCAD and Civil 3D are trademarks of Autodesk, Inc.; Trimble and Trimble Business Center are trademarks of
Trimble Inc. This is an independent project, not affiliated with or endorsed by either. It starts neither program and
uses no Autodesk license.
