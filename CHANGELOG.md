# Changelog

The version is in `analyzer/__init__.py` (`__version__`); `python analyze.py --version` and `python kb.py --version`
print it. Each release is tagged `vX.Y.Z` in Git; pushing the tag publishes a GitHub Release with this file's section
for that version as its notes.

## v0.4.1 (2026-12-24)

An audit of the whole program: what it found wrong and what was fixed; no new features. **The next read of each job is
a long one, once:** it looks through every file's kept text again (under an hour for 30,000 files) and works the
connections out again. A file already read keeps what was read from it then: to have the reader fixes below for old
files too, read their kinds again (`analyze.py update --reread sheet --reread email --reread mailbox --reread cad`).

**Reading a job**

- A reader process that crashes or can't start is replaced a few times, then the run stops with the reason, instead of
  marking file after file as failed. The biggest drawings are read in a process of their own that ends right after.
- Stop during `update` stops the Outlook reading after it too, and a file that was only half read is read again.
- A file that moved keeps the better of its two readings, and facts that cite it point to the new place. A short memo
  that was edited past 30 words, renamed and moved at once is recognised (it counted as one removed and one added).
- `status`, `REPORT.md` and its tables count only files still in the job folder; removed ones have a line of their own,
  and the old place of a moved file isn't a removed file.
- A backup or compact can't be sent into the job folder; a backup that can't be put in place says so.
- **Email:** every attachment is found, also one beside the HTML version (Apple Mail), in a signed email or in a message
  that is only a PDF; the text is read when the plain version is empty or in an unknown character set; one damaged
  message in a mailbox is skipped and counted instead of ending the mailbox; `.pst` times are in local time.
- **Excel:** numbers keep every digit (a northing of 2145678.25 could become 2.145678e+06) and words like "N/A" stay
  as written; long runs of empty rows are one. pandas reads the sheets directly, markitdown and GridCraft stand by.
- **Drawings:** the text of tables, the value a dimension shows on the sheet, and PDF, DWF and DGN underlays as
  references, the same whether the drawing is read whole or as a stream; R12 drawings read as a stream have their text.
- **PDF:** comments, filled form fields and attached files, which aren't read, are counted in the file's summary.
- Three more indexes in the job's database (made when it's next opened to write): a moved folder, a file read again and
  a resumed run no longer go through every file of the job for each one.
- A damaged file inside a zip, a table a SQLite file can't open, a photo dated year 0000 or a damaged slide show no
  longer takes the rest down with it. Big shapefiles are read without loading them whole.

**The window, `control.py` and the connector**

- "Stop now" ends the read for good: the process that restarts a read after a crash used to start it again.
- A stop asked of one read no longer ends the next one at once, and choosing another job clears the last one's bar.
- Quotes are taken off paths only: a fact ending in 36" keeps its inch mark.
- Two jobs with the same name: the connector and `control.py job` ask which database, instead of taking the first.
- `control.py start` refuses after an `open` or `fill` that was refused; field names work without their dashes.
- A plug-in whose set-up failed halfway says it isn't set up. The package installer's choice of Python isn't undone by a
  window that was open.

**Reports and documents**

- The report's table of statuses has the files kept only online.
- The documents and comments were checked against the program and corrected: what each reading program is for, the
  plug-ins' steps, the limits, and the suite map (which now has PDF Crosscheck).

**Connections, notes and merging**

- "$1.255 million" and "$1.2 billion" are read as such (they were $1.25 and $1.20).
- "RFI 10-3-2026" is an RFI of that date, not RFI 10-3. A sheet number above a street's name isn't a house number.
- No longer people: the text below an empty "Drawn by", "Payment Certificate" (AIA), "Black Corrugated" (PE pipe).
- A memo of under 30 words and its longer next version are one document. A long specification took minutes to search
  for changes of requirement; it takes a second.
- An automated address (noreply@...) that sends for several people no longer makes them one person,
  and neither does an inbox several people write from (permits@...).
- A reference isn't resolved to a file that is gone or has moved away. The user's own documents about a job don't count
  as its people or its document numbers.
- `kb.py latest C-3.1` finds a sheet number with a dot.
- Six digits in a file name are a date only when they read as one (031226, 260312): "Parcel 100200" and "Parcel 100300",
  or "330500 Pipe" and "334100 Pipe", are no longer versions of one drawing. Civil 3D MCP and TBC MCP have the same rule.
- The facts' timeline is written as `FACTS-TIMELINE.md`: it overwrote the job's own `TIMELINE.md`.
- Merging and importing: a fact corrected or taken back in one copy arrives corrected or taken back, an answered
  question arrives answered, and a statement that was replaced once can be made again. A job imported from a package
  without text (`--no-text`) keeps its connections, also when it's passed on.
- **Outlook:** a folder Outlook can't read is said, and the job's other folders are still read. An email moved between
  two of the job's folders is followed once all of them are read, so a copy in two subfolders isn't "moved" on every
  reading. Mail read before a reading was cut off counts as new for the next update.

## v0.4.0 (2026-12-18)

- **A reader process that's left holding gigabytes after a file gives them back.** Reader processes read file after
  file, and after a huge drawing one keeps what it used (Python doesn't hand back memory fragmented across millions of
  small objects): on a 96 GB PC two idle readers held 32 GB each after drawings of 360 and 460 MB, and the read waited
  "0.6 GB of 102.4 GB of memory left to Windows". Each reader now says what it still holds after its file; above
  `memory.reader_keep_limit()` (4% of the memory, at least 3 GB; `PROJECT_ANALYZER_READER_KEEP_GB` sets it by hand)
  fresh reader processes take the next files and the old ones end once the files they're reading are done, which
  hands the memory back to Windows. A file handed to the old readers a moment after is handed to the fresh ones.

- **The bar between a page and its results is easy to catch, and shares the height half and half.** Its handle was
  the 2-pixel line itself; now it's half a line of text tall (8 pixels at Windows' usual size), dark like the page so
  the look is the same, with the up-and-down cursor, and the thin line can be dragged too. A page and its results start
  half and half and keep their shares as the window is resized; dragging the bar sets a new share, kept in
  `window.json` (`split_share`) and used on every page.

- **"Oct.3 2026" is a date.** OCR often drops the space after an abbreviated month's period; the month-day-year
  pattern took only "Oct. 3" and "Oct 3", so such a date wasn't found. PdfCraft's OCR began reading the self-test's
  photo that way, and "the photo showing a later date is flagged" failed. signals.py now accepts a period with or
  without a space after it ("Sept.14 2026"); "v2.3 2026" still isn't a date.

- **Self-test: the FINAL report is dated inside the PDF too.** WordCraft stamps the moment it runs into a PDF, which the
  reader rightly prefers to the file's date, so "a version saved after FINAL is flagged" started failing on
  2026-11-21 (the FINAL looked newer than v3). selftest.set_pdf_dates pins both dates to the fixture's day.

- **Adding or retiring a practice waits for the MCPs.** practices.py now holds practices.json.lock while it reads,
  changes and writes the file, the same lock Civil 3D MCP and TBC MCP take. A practice one of them added at the same
  moment used to be lost. A lock whose program is gone is taken over.
- **The suite contract says how a folder is unlinked.** suite-knowledge.md: a `folders` row is a link, not knowledge, so
  a tool unlinking its own folder deletes its row (the one exception to "nothing is deleted"), as both MCPs do.

- **A plug-in can say what it's doing, in the bar at the bottom.** A long plug-in page printing `status: 42% reading:
  5 of 19 engines done` puts the bar at 42 % with the words beside it; `status: copying the PDF` says it with the bar
  moving (plugins.py, "Saying how far"). The results list and the summary at the end don't show those lines. PDF
  Crosscheck uses it for every step of a reading, where the bar only moved beside "Read PDFs thoroughly..." before.
- **A plug-in's own crash is told as the plug-in's.** A part missing from a plug-in's own Python said "A part
  Project Analyzer needs isn't installed. Open What's installed", which can't add it; any other said "Something went
  wrong inside Project Analyzer". Both now name the plug-in, and the first suggests setting it up again on Plug-ins.

- **Programs installed in a folder of your choosing are found.** The ArtCraft Launcher lets you pick the folder
  (F:\cadcraft\CADCraft, F:\pdfcraft\PdfCraft); its installer then records no folder in Apps & features, only under
  Windows' App Paths, by the app's window program (cadcraft.exe, pdfcraft.exe). So CADCraft read as missing, and
  PdfCraft was found only once its folder was given by hand. Each program is now looked for there too, after a
  folder given by hand and before the usual folders (LibreOffice and 7-Zip as well). The ArtCraft Launcher itself is
  found there (F:\artcraft): before, "Open the launcher" opened its update helper in %LOCALAPPDATA%.

- **The Python packages install on a computer whose newest Python is too new for one of them.** On Python 3.15,
  markitdown needs onnxruntime, which has no packages for 3.15 yet, so `pip install -r requirements.txt` refused the
  whole list: What's installed and `analyze.py install` installed nothing, and the window opened with every package
  missing. The new `analyzer/packages.py` (`python -m analyzer.packages`, standard library only) asks pip first
  whether the whole list can be installed (`--dry-run`): for the Python running, then for each other Python of 3.12
  or newer the Python launcher knows, newest first. The first that can have them all gets them; when that's another
  Python, it's noted as the window's (`"python"` in window.json), so the next double-click opens the window with it,
  and the window says to open it again. With none, they're installed one at a time, so the others still are, and
  the person is told which are missing and that Python 3.12 has them. A window open meanwhile no longer forgets that
  Python when it saves its settings.
- **What's installed and Plug-ins fit the window.** Their table's middle column ("What it reads", "What it does")
  was wrapped to the page's width less a guess of 66 characters for the other columns; the buttons, the bold titles
  and Windows' display scaling take more (at 133 %, 90 to 130 pixels more), so the table ran past the right edge and
  its words were cut off. The other columns are now measured once drawn and the middle one wrapped to what they leave;
  where that's too narrow, the table is stacked, as in a narrow window.
- **The Outlook pages say they work through the Outlook Classic Reader.** Their heading in the window reads
  OUTLOOK CLASSIC READER (the group's key stays "Outlook", so plug-in manifests keep working), and the pages that read
  linked folders, the Pick list, *Read new and changed files* and Claude's Pick tool name the Outlook Classic Reader
  plug-in and Outlook Classic.
- **A job's PDFs are always read by Project Analyzer's own reader** (pdfplumber; PdfCraft's OCR, then Tesseract, on a
  scanned page), whatever plug-ins are installed. The PDF Crosscheck plug-in stands apart: on its page *Read PDFs
  thoroughly* the person picks the PDFs to turn into Markdown, and nothing of it goes into a job. A plug-in's
  `pdf_reader` is no longer a capability (an older manifest with it still loads; it's ignored).
- **A field of several files** (kind `files`, for a plug-in's page): one path per line, **Browse** picks several at
  once, each must exist, and they're passed as the command's own values in order (or a repeated option). PDF
  Crosscheck's *Read PDFs thoroughly* takes its PDFs this way.
- The self-test keeps Project Analyzer's settings in a folder of its own and checks the person's own `window.json`,
  plug-ins list and link files are left alone (a test window had remembered the test's job as the last job).
- **`Project Analyzer.bat`** opens the window too, for a PC where double-clicking a .pyw doesn't start Python. It
  starts `Project Analyzer.pyw` with the Python launcher's `pyw.exe` (else `pythonw.exe`, else the file association),
  so no console window stays open. It ships in the release zip and is always checked out with CRLF line endings.
- **A plug-in can have a section of its own** in the window's list (`"section"` in its `plugin.json`): its pages go
  there, above *Plug-ins*, unless a page names one of the window's sections. In the connector they stay in the
  `analyzer_plugins` tool, so the list of tools doesn't change with what's installed. A section named like one of the
  window's own is refused. The PDF Crosscheck plug-in is the first to use one.
- **Tick boxes for a list of choices** (a field of kind `ticks`): one box for each choice; the ticked ones go to the
  command separated by commas, and while the boxes are as they were at first nothing is passed (the command makes
  its own choice). A plug-in can have the list made by its own command when the page opens (`"choices_from":
  "engines --names"`), with which are ticked at first and a note under them, and a button that ticks what another of
  its commands suggests (`"suggest_from"`, `"suggest_button"`). PDF Crosscheck's *Engines to use* offers only the
  engines installed on this computer, marks the AI models that need a lot of it, and has *Check this computer*.

## v0.3.5 (2026-11-12)

- **Four bugs found by a full read of the code:**
  - Copied job folders: the original locations the analyzer works out (meta `reference_roots`) were stored as pairs,
    not as the objects the suite contract describes, so Civil 3D MCP's and TBC MCP's `locate` never used them. They
    are now stored as `{"original", "in_copy"}`; the next resolve (any run, `analyze.py references` or `intel`)
    rewrites them, and both MCPs also read the older form.
  - An old `.xls` workbook never got its workbook format: the reader asked for a program by the wrong name, and the
    error was swallowed.
  - `timeline.html` held the requirement, drawing, document and file change events but never showed them: they had
    no checkbox. Every kind of event the page holds now has one.
  - `analyze.py show` failed for a file in one of the job's other folders (`--also`) or in User Knowledge, and with
    a traceback for an email read from Outlook. It now finds the first two and says plainly that the third isn't on
    a drive.

- The self-test finds git on PATH or in GitHub Desktop, and without git reports a clear FAIL for the job-data check
  instead of stopping with a traceback.
- `control.py close` help says it closes the window for good (the X only hides it to the tray).
- `docs/suite-knowledge.md` notes that Outlook Classic Reader never opens a job database and isn't party to the contract.

## v0.3.4 (2026-11-06)

For reading a live project folder on a company server, where nothing may ever be changed.

- **Never a write to a network drive.** From the moment any command starts, and in every reader process, a write to a
  `\\server\share` path, a mapped network drive (any letter Windows reports as one) or a local link to one is
  refused, whatever the command and whether or not the share holds the job: files and folders created, changed,
  deleted, renamed, moved or re-dated, databases opened, and programs given a path or a working folder there. Before
  this only the job folder itself was guarded, by the way its path was written: the same folder written as its
  `\\server` path wasn't.
- **Databases opened by URI are checked too.** A `file:` URI used to slip past the guard. Opening one in the job
  folder or on a network drive is refused unless it is immutable (which writes nothing; a read-only open can still
  create a WAL database's `-shm` beside it). `kb.py merge` from a share opens it immutable.
- **Clear messages before anything starts.** `run` refuses a database, temporary folder or `--backup-to` on a network
  drive; `report --to` and `kb.py export --to` refuse a network folder: write on this computer, then copy it there.
- **LibreOffice never follows links.** Its private profile is set never to update links when loading and never to run
  macros, so converting an old Office file never makes it open a linked file at its original place.
- **The ArtCraft apps are found where the launcher puts them now**, `Program Files\ArtCraft\<app>` (and its own
  folder `Programs\ArtCraft\Launcher`), as well as the earlier places. No program is looked for by its version: every
  program is found in any version folder (`ODAFileConverter 27.10.0`, a version folder inside the app's), in Program
  Files, Program Files (x86) or the user's own programs folder, and the newest copy is used. New self-test group
  "Finding the programs, any version".
- **The PC's size, not a laptop's.** Working out the connections scans files on every core but two (no more than one
  per 2 GB of memory): on a 24-core PC the two file-by-file steps run on 22 processes instead of one. The results come
  back in the same order and are added up as before, so what is built is the same (checked row for row against a
  one-process build of a real 31,000-file job). *Files read at once* follows the PC too: half its cores, one per 2 GB
  of memory, between 4 and 12, instead of always 4.
- **The Overview after files were removed.** Files no longer in the job folder are counted on their own line ("no
  longer in the job folder, what was read is kept") instead of under the status they kept: a removed folder of files
  never read no longer shows as thousands "waiting to be read". The job folder line says what its check means ("during
  the last run, N files changed, not by Project Analyzer"), and a failed file is named with its whole reason.
- **Backups leave nothing beside them.** A backup is written as a single file, so checking it no longer left an
  empty `-shm` and `-wal` behind each one; leftovers from earlier backups are tidied.
- **X hides the window by the clock.** The window has an icon in the notification area (tray.py, the Windows API
  through ctypes: nothing to install). X hides the window there and whatever runs goes on; a click on the icon brings
  it back, and its right-click menu has **Open Project Analyzer** and **Close**. Opening Project Analyzer again while
  one is open brings that one forward instead of a second window, and a question shows a hidden window first.
- **The end of a read says what it's doing.** The check that the job folder is unchanged (minutes on a network
  drive, one round trip per file) says when it starts and how far it is ("checking the job folder is unchanged:
  12,000 of 45,000 files"), with the bar following it, and the backup after it says it is backing up, with the bar
  moving: the bar no longer stands full and silent for minutes after "Run finished".
- **The connections show how far they are.** Working out the connections (the end of every read, or *Work out the
  connections again*) is seven steps; the window's bar now follows them: which step, and in the two that go file by
  file (reading names, dates and numbers; finding names in every file) the percentage and the minutes left in that
  step, with the minutes so far throughout. Only log lines changed: what is built is the same.
- **The window:** a page whose command runs is marked `>` in the list on the left; quick commands that would change
  what a long job is using (taking an Outlook folder off, a plug-in installed, turned off or removed, the job renamed)
  wait until it ends, also for a read Claude or a schedule started; and the Outlook pages that need the Outlook
  Classic Reader plug-in are listed only once it is installed and set up.
- The self-test has a new group, "Never writing to a network drive", which tries every kind of write on a share that
  doesn't exist and a drive letter that isn't there, so a failing guard could write nothing anywhere.

## v0.3.3 (2026-11-01)

From a review of the code and a made-up job with one of every awkward file (`testjob.py`). Detectors changed, so the
first run after upgrading reads every file once.

### From the first live day with Civil 3D

- Fewer false finds: a version (`2024.1.3`) or a part number (`P/N 11-12-13`) isn't a date; a dotted date needs its zeros.
  `($1,200)` is negative. On a sewer drawing `CO 4` is a cleanout, not a change order. A material isn't a person.
- AutoCAD's `.dwl` lock files are ignored: they exist only while someone has the drawing open.
- `New Culvert` and `Old Culvert` are two series; `Culvert old` is still a version of `Culvert`.
- A move is found when a run stopped between the removal and the addition, and two different documents that share a
  name aren't taken for a move.

### From a second review
Detectors and scanning changed again, so the first update after upgrading scans every file again from the database
(not from the drive: about 30 minutes on a 31,000-file job) and rebuilds the connections.
- **Fewer false finds.** An amount in brackets in a sentence is positive ("will cover the upgrade ($12,500.00)" made a
  false "conflicting amounts" check); in a table cell or after "credit" or "deduct" it is still negative. On a sewer
  job `CO #4`, or a `CO 4` near money or "approved", is a change order, not a cleanout. `MH-3's rim`, `"MH-3"` and
  `MH 4 in the street` are structures (`MH 48 in. dia` still isn't). `VISTA12+50` isn't a station.
- **A new name no longer searches every email.** Only those where it may run from the subject into the body are
  searched again, besides the files the search index points to.
- **A stopped run isn't a finished one.** Ctrl+C, `stop`, a limit or a lost drive left `last_run_finished` as if the
  run had finished, so a move split over two runs wasn't found. `status` says when the last run was stopped.
- **A drive lost while the job folder is looked through** marks nothing removed: the run stops and says why, and the
  job folder isn't reported as thousands of changed files. A folder that can't be listed doesn't make its files removed.
- **A sign-in update waits for the job's drive.** Started with no console, `run` and `update` wait up to 3 minutes for
  a mapped drive Windows hasn't connected yet, instead of failing "Not found" and skipping the day. One the window or
  Claude starts says so at once: someone is watching it.
- **The report says when the last read was stopped,** instead of giving an earlier read's finish as its end.
- **Removed copies stay put.** Changing a file set its removed copies (and the old place of a moved file) back to
  reading, and they failed for good.
- **Empty files aren't read.** Each one was copied and handed to its reader (ODA, for an empty drawing), and their
  failures could stop a run. They are `no_reader` ("empty file") now, and two empty files aren't a move.
- **Half an emoji** in a file's details, summary, author or part label no longer stops a run (the text was already safe).
- **`outlook`, `knowledge` and `references` hold the job's run lock** too, like `run`, `compact`, `intel`, `restore`
  and `merge`, so none of them writes the job during a run.
- **A killed run's lock is free once Windows reuses its process id** (after a reboot): the lock now holds the process's
  start time with its id (`PID CREATIONTIME`). A lock being written as it is read is waited for, not removed.
- **`compact`** no longer refuses after a killed run (it holds the run lock, so no run is going), and checks first that
  there is free space for the backup and the copy compacting makes, saying so in plain words when there isn't.
- **`restore`** waits a few seconds when the window has the database open for a moment, instead of failing "in use".
- **Databases on a network path** (`\\server\share`, or a mapped drive) open read-only: the address SQLite was given
  for them was refused.
- **`install` sees what pip just installed** on a new computer: the check after it said MISSING until the next start.
- **`check` and `install` don't warn inside Python from the Microsoft Store,** which is a packaged app itself: only a
  redirection into another app's package (the Claude app's) is a private view. It is asked once per process.
- **The Python packages are bounded** below their next major version (markitdown below its next minor), so a new
  computer doesn't get a release that changes what the readers rely on.
- **Every copy keeps its own text.** A removed copy, the old place of a moved one, and an email attachment or archive
  member that was a copy showed its original's new text once the original was edited. They keep the text they had
  now, stored once (the copy's parts point into the same blocks) and found by a search; the removed copy and the
  attachment count in the connections as files of their own. The same holds when an email or archive is read again
  from the same content and no longer gives a file it gave before: that file's copies elsewhere keep its text.
  A copy of an edited mailbox is read again too, and a User Knowledge copy of a removed document is read in that run.
- **Details stored before a file's text stay.** Storing the text deleted them; a file read again still loses its old ones.
- **A daily or sign-in update waits for the job.** Started with no console while `compact`, `intel`, `outlook`, a
  merge or another such command held the job, it skipped the day; now it waits up to 30 minutes, saying so once.
- **`check` names scheduled updates that would fail:** each `schedule` task whose Python or analyze.py is gone (a
  Python upgrade into a new folder, Project Analyzer moved), with the command that makes it again.
- **A `--db` inside the job folder is refused** by every command before anything is written next to it (the run lock,
  SQLite's own files): `compact`, `intel`, `outlook`, `knowledge` and `references` wrote their lock there first, and
  `kb.py` its database's -wal file.
- **User Knowledge with only new dates** no longer makes the next run build the connections again for nothing.
- A file removed in a quick run (one that finished in the same millisecond) could be paired by the next run with a
  copy of it moved meanwhile, as if it had moved itself.

The window, from the same review:
- **What you said yes to is what starts.** The window goes on while a question is open, so a read finishing, or the
  command line, could change the chosen job meanwhile: a backup could be put back on the other job. Now nothing
  starts if the job changed, and the checks are made again after the yes.
- **A read that finishes doesn't take you away** from another job you've moved to meanwhile, or clear its pages.
- **One long job at a time holds across programs.** Two windows, or the window and Claude, could each start one; a
  long job now leaves a note every window and chat sees.
- **Nothing stops starting because of an old output file.** A quiet long job holds its own output file open, and
  tidying old ones then stopped every command, Stop included, from starting.
- **A run whose process id was reused** after a restart no longer shows as "Being read" for good and blocks every read.
- **A read another program started can be ended** with "Stop now", three minutes after asking it to stop, as the
  window's own.
- **A command that ended well isn't a problem** because of a traceback above (a read that crashed, started again by
  itself and finished). One stopped by hand says so.
- **Installing can't be stopped halfway, or start during a read,** which could leave a package half-replaced.
- **Inside another app** (the Claude app), "What's installed" warns that what it installs reaches only that app.
- A damaged job says so in the list. Settings are written whole, and two windows keep each other's databases.
  Questions over a maximized window stay in front of it. A question over another one gives it back the screen.
- **The ArtCraft apps come from the ArtCraft Launcher,** which keeps them up to date, not winget, whose ArtCraft
  packages are far behind (CADCraft 0.7 there, 0.17 from the launcher). "What's installed" opens the launcher, or
  getartcraft.com before it's installed, and has a button to open it for updates; `check` and `install` say so.
- **A network drive that went away can't freeze the window.** Checking a page's folder, finding which job has it and
  opening a reports folder look at the disk, which can then take a minute: they're done away from the window now.
  Output with no line ends comes through whole. The history credits an answer to whoever gave it.
- **The double-click keeps its Python:** after a newer Python is installed beside it, the window still opens with the
  one its packages are installed for.
- **`control.py`:** a path like `D:\new survey` stays a path (a name given again adds a line now), a request the
  window was too busy for isn't done later behind its sender's back, and what isn't a request is turned away without
  harm (at most 8 connections at once). Text sent to a file keeps its accents.

The connector, from the same review:
- **The job's own text comes back as it was read.** Rewording the commands' words into the connector's also changed
  a document's "--" and its command names; only the commands' own options are reworded now, and never on the pages
  that show the job's text.
- **Calls are answered side by side** (the Claude app shares one connector between its chats), a call the app cancels
  stops waiting at once, and the same slow search asked again follows the first instead of starting another.
- **A long line is paged through to its end;** none of it is lost past one answer. Pictures too big for an answer are
  made smaller. Progress only ever goes up.
- **A database among a job's files is never taken for a job,** and neither is one that isn't a job's.
- **The settings an AI app leaves out** (PROJECT_KNOWLEDGE_DIR set for the Windows user, say) are read from Windows'
  own, so Claude sees the same jobs as the window.
- **Adding it to Claude:** the waiter knows Claude stays in the tray after its windows close, and Claude Code run
  through npm; takes over from one a restart left behind; says when it couldn't start; writes what went wrong to its
  log; and isn't undone by a change made directly. A settings file that isn't laid out as Claude's is left alone, and
  the backup keeps the file as it was before the first change. `check` says where Claude has it, and when Python or the
  folder moved since. Taking it away asks first.
- Task ids are this connector's own, so a chat resumed after a restart can't stop another command by an old id.
  Refusals name the fields as they're passed. The read pages' shared options are described once.

### Detection
- **Names with accents, apostrophes, hyphens and inner capitals are people:** Inés Muñoz, Sean O'Brien, Mary-Jane
  Smith-Lee, Anne McDonald. They were skipped, even from email headers.
- **Typed dashes count as hyphens** (`MH–3`, `Sheet C–104`, `RFI – 12`), and a station needs no space after its label
  (`STA12+50`).
- **Revisions by letter or after an underscore are one series:** `C-104 Rev B`, `Rev C` and `C-104_rev2` were three.
  With one modified date, as a copy tool leaves them, the title block's date picks the latest, then the revision.
- A sheet of 100,000 dates takes under a second: each match looked through every earlier one, which took minutes.
- **Fewer false finds:** a measurement isn't a structure (`HW 102.5`, `MH 4 ft dia`); `$85 m of pipe` isn't 85 million; a
  job's own numbering stays whole (`RFI 1234-012` joined every RFI into `RFI 1234`); a firm or agency in a title block
  isn't a person (`ENGINEER = ACME ENGINEERING`).

### Keeping files and results right
- **A copy keeps its own text.** Editing a file used to leave its exact copies pointing at the new text; they are read
  themselves now.
- **Half an emoji no longer stops a run.** One such character in a drawing's text failed every write that followed.
- **`--no-intel` no longer hides changes.** The next run that read nothing said the connections were up to date.
  Files with a new date and the same contents now refresh which version is the latest.
- **A new name is found everywhere.** The search index can't see a name glued to a PDF's private-use bullet, or across
  an email's subject and body, so those files always get a name search.
- **A mapped drive stays the drive.** The job folder was stored as its `\\server` path, which Civil 3D MCP and TBC MCP
  couldn't match to a drawing on `L:\`.
- An online-only `.bak` is no longer opened to look at it, which downloaded it. A file whose name can't be stored as
  text is skipped with a warning, instead of stopping the run.

### A desktop window (`Project Analyzer.pyw`)
- **Double-click and go, no command line.** All 40 commands of `analyze.py` and `kb.py` and every option are reachable
  in plain words: pick a job, read it, watch the progress, search it, see the results. The self-test fails if a command
  or option is ever left out.
- **It never freezes.** Each command runs as its own background process. Closing the window leaves a read going, and
  opening it again picks the read up, also one started some other way.
- **Clear errors.** The commands' messages use the names on screen, and an error nothing caught is told in plain words,
  its details one click away.
- **It starts nothing by itself:** a read or an update begins only when a person presses its button.
- **A new computer works.** It opens on *What's installed* and offers what's missing, which `analyze.py` can't do until
  its Python packages are there. An older Python as the launcher's default no longer stops it: the file finds Python
  3.12 or newer and starts itself with that one.
- **It works beside the AI and the MCPs.** Changes from other programs show by themselves: the Overview catches up, other
  pages say they may be out of date, new jobs appear and removed ones are left.
- **Nothing replaces a job under a run.** `compact`, `intel`, `restore`, `outlook`, `knowledge`, `references` and
  `merge` now hold the job's run lock, so they
  refuse to start during a run, and a run refuses to start during them, from the command line too. The window also
  says so before starting a long job.
- **A record of what went wrong.** A crash, an error or a window that stopped responding is written to
  `window-problems.txt`, since a `.pyw` has no console to say it on.
- **A closed window can't take the program down.** Python's garbage collector, running on another thread, could free a
  closed window and end the process with no error at all (`Tcl_AsyncDelete`, in `tcl86t.dll`).
- **A person and an AI can work on one window.** `control.py` opens pages, fills fields, presses buttons, reads results and
  answers questions in the open window, through the same checks as a person. Each can see what the other did.
- **It fits any screen.** Checked on every page from 100% to 300% on screens from 1024x768 up. It opens within the screen,
  and adapts as it gets smaller: words wrap, the title shrinks, and the list of pages folds behind a Menu button.
- **Packages installed in the window work at once.** On a new computer they stayed out of reach until the next start.
- **`check` and `install` warn inside a packaged app** such as the Claude desktop app, where packages installed reach only
  that app: a double-click and a scheduled task can't see them.
- **A logo of its own** in the taskbar and title bar, instead of Python's.
- `analyze.py show` says so when a drawing has nothing to draw, instead of ending without a word.
- **`analyze.py check` and `install` work on a new computer.** They stopped with an import error until the Python
  packages they install were there. The other commands say what to do.
- **`restore --no-check` lists the backups at once.** Checking six copies of a big job took half an hour.
- **Long documents keep their start.** The results box kept only the last 5,000 lines, so the beginning of a long file
  vanished without a word. A document now keeps its first 100,000 lines and a long job's output its newest, and the
  window says when something was cut, with the whole text one click away.
- **A mailbox no longer says "almost done".** With nothing finished there is no estimate: it says how much it found so far.
- **A drive unplugged during a read no longer loses files.** Every file not read yet was marked failed, and a later read
  skipped them for good. They now stay waiting, the run stops and says why, and reading again finishes the job.
- **Emails can be added with the job's drive unplugged,** and to a job with no folder. The import failed on its own
  temporary folder.
- **Empty files aren't copies of each other.** Which one was read first decided whether an empty drawing was `failed` or
  `duplicate`, so the same job could give different answers.
- **The look** is [The Monospace Web](https://owickstrom.github.io/the-monospace-web/) by Oskar Wickström (MIT), in dark
  mode. No new dependency: tkinter comes with Python. Its font, JetBrains Mono (SIL Open Font License), ships in
  `analyzer\\fonts` and is loaded for the window alone, so it works on every computer with nothing installed.

### Plug-ins (`analyzer/plugins.py`)
- **Project Analyzer takes plug-ins:** programs of their own that add pages, here and in Claude. The window has a
  **Plug-ins** page to install, set up, turn off and on, remove and add one to Claude; each plug-in's pages follow it.
  `analyze.py plugins` does the same from the command line, and the connector has an `analyzer_plugins` tool.
- **Each runs in a Python of its own,** with its own packages, so the analyzer's stay as they are. Setting one up
  downloads its packages from pypi.org, after a yes.
- **A plug-in can't break the analyzer:** one that can't be loaded is listed with what's wrong and adds nothing.
- Plug-ins live in `%LOCALAPPDATA%\Project Analyzer\plug-ins`, outside the program, so an update keeps them.
- Adding a connector to Claude works for a plug-in's own connector too; the waiter keeps a change for each.

### Outlook folders matched to jobs (`analyze.py outlook`, `outlook.py`)
- **Each job's Outlook folder read from Outlook itself.** You file each job's mail into its own Outlook folder and
  link the folder once (`outlook --link FOLDER`); `outlook --sync` reads what's new in the job's folders,
  `outlook --sync --all-jobs` in every job's, and `update` does it at its end. What's new is by Message-ID, not by
  date: the job gives the reader the Message-IDs it has and gets the folder's other messages, so mail filed into a
  folder late is read, and one that couldn't be read or stored comes again. Mail older than the reader's day limit is
  counted and said.
- **Read through the Outlook Classic Reader plug-in** (a `mail_source`), strictly read-only and only while Outlook is
  open. Messages arrive as JSON lines over a pipe; attachments are read from the analyzer's own temporary copies and
  deleted, and one Outlook couldn't give is named in the email. Outlook closed is said plainly: `--sync` exits 1,
  an update still ends well and the mail waits; a reading that fails otherwise fails the update, so a scheduled one
  shows it. A reading cut short is done again next time, without duplicates; a message already in the job is dropped
  before its attachments are decoded. A folder in a shared mailbox is linked with its mailbox ("//mailbox/path").
- **The Microsoft 365 connector's `.json` messages are no longer read.** The drop folder stays as the bulk first
  import, for `.msg` and `.eml`.
- In the window, under Read a job: match a folder to the job, read this job's folders, read every job's, and see
  which folder goes with which job. Matching a folder (and the bulk import's folder) has a **Pick** button listing
  Outlook's own folders through the reader plug-in, as a tree like Outlook's folder pane (each subfolder under its
  folder; narrowing by words keeps the folders a match is in), so no path has to be typed; the connector's pick tool
  offers the same (`lookup=outlook_folders`).
- **One click:** pick a folder, press **Link and read it**, and everything in it is read into the job at once
  (`--link` reads now; `--link-only` later).
- **Subfolders are the job's parts.** A linked folder covers its subfolders, now and later ("Main job", "Crew data",
  "Survey requests"): each reading asks Outlook for the folder tree and reads each subfolder into its own row, as a
  part of the job (props outlook.part, outlook.linked). A message re-filed between subfolders moves part at the next
  reading (the reader says where known messages are now). `--list` and REPORT.md sum each part up: emails, dates,
  who writes most, the documents it's about. A folder inside or holding another job's folder is refused;
  `--only-this-folder` links one without its subfolders.
- **Outlook has a group of its own** in the window's list (and a tool of its own, `analyzer_outlook`): linking,
  reading, the parts, unlinking, every job's folders, the bulk import, and the reader plug-in's two pages (a plug-in's
  page may name a group of the window's, `"group"` in its manifest).
- **Claude reads only the mail you linked to a job.** Project Analyzer keeps a list of every job's linked folders
  (`<shared>\outlook-reader-folders.json`, written at each link, unlink, reading and update), and the reader's
  connector for Claude is limited to it (`job_folders_env` in a plug-in's `mcp_server`; the reader's
  `OUTLOOK_READER_FOLDERS_FILE`). A folder linked without its subfolders keeps them out. Linking a folder asks you
  first when Claude does it (a page's `ai_confirm`); in the window, where you pick it yourself, it doesn't.

### A connector for Claude (`connector.py`)
- **Claude can do everything the window can:** start and follow a read, search, find people and versions, record facts,
  hand a job over, back up. It's an MCP server, so other AI apps can use it too.
- **One step to add it:** *Set up > Use it from Claude*, or `analyze.py claude`. It goes into the Claude app's chats and
  Claude Code. With Claude open, the change waits until Claude has closed, since Claude rewrites its settings while it
  runs. `--remove` takes it away. Only its own entry is touched, after a backup.
- **The window's own pages and rules:** each group of pages is a tool, with the same checks, the same questions before
  anything that can't be taken back, and one long job at a time. A page added to the window is a tool at once.
- **Long jobs are tasks** to follow and stop, with live progress while Claude waits. A read keeps going when the chat
  ends.
- **Pictures come with the answer:** a drawing or photo drawn by *See a drawing or photo* reaches Claude as an image.
- Built the way Civil 3D MCP is: tools named after the program (`analyzer_*`), with titles and hints, and the suite's good
  practices sent when Claude connects.
- **A first-time install walkthrough** in the README, from a new computer to the first job read.
- **Inside the Claude app is told right again.** Once Python's per-user folder had been installed for real, the check
  looked there, found it outside the app and said "not inside", so `check` and `install` stopped warning, and the
  Claude waiter started inside the app, where it would end with it. It now asks where a new file really goes.

### Tests
- `testjob.py`: builds a made-up job, reads it and checks 19 things; `update` makes a day's changes. For the live plan
  in Civil 3D MCP's `docs/LIVE-TEST-PLAN.md`.
- The self-test covers all of the above. `stress.py` needed updating: reading one folder twice under two names now
  joins the first job, by design.

## v0.3.2 (2026-10-31)

### Updates no longer take 47 minutes (`analyzer/scan.py`)
- **A build reads only what changed.** Nearly all of a build was reading every file's text twice, and the results of
  that don't depend on the job's other files. They are now kept per file in the table `intel_scan`. A file is read
  again when it is new or was read again, and searched for names when a new name may be in it (the full-text index finds
  those files without reading any) or a name it held has gone. On a job of 31,000 files, an update with 25 changed files
  built the connections in 111 seconds instead of 47 minutes, with every table the same as a full build's.
- **A full build takes half as long** (24 minutes instead of 47). Finding each match's page searched the whole section
  again every time, which took more time than all the detectors together.
- **Comments and docstrings no longer cost anything.** The code fingerprint now ignores them, and only `scan.py` and
  `signals.py` make files be read again. Any other rule change rebuilds from what was kept.
- `intel_scan` is a cache: the analyzer's alone, not in the suite's schema, safe to delete. It took 29 MB on that job,
  and an export without text leaves it out, since it holds emails' bodies.
- The first build after upgrading reads every file once, to fill it in.
- Self-test: the result matches a full build, table by table, after no change, a new file with a new person also named
  in an old file, a changed file, a removed file, a build cut short and other scanning code.

### The same job gives the same answers every time
- The connections said they came out the same on every run, and they didn't: Python orders a set of text differently in
  each process. On a real job the order of 13 entities' aliases, 11 checks' file lists and 67 stories' people changed
  between runs, and 5 entities' "related" lists changed, because ties for the top 8 were broken differently. Every such
  list now has one order, ties included.
- Which of two identical files counts as the original still goes to whichever is read first when reading in parallel.
  It stays with that file afterwards.
- Self-test: `references`, `intel` and `report` run in two processes with different seeds and everything they make is
  compared, tables and report files; 1 worker against 4; and 10 random days of adding, editing and removing files, each
  compared with a full build.

### Notes
- The code's notes on CADCraft are corrected: 0.14 keeps Civil 3D objects with their layers, but with empty pictures,
  so ODA File Converter stays the reader for their linework and labels.

## v0.3.1 (2026-10-30)

The first release with a download; everything before it is in the sections below.

- **A release zip.** Pushing a version tag now publishes a GitHub Release with `project-analyzer-<tag>.zip`, which
  holds the program and its documents, not the tests (`release_files.txt`, `.github/workflows/release.yml`). The
  workflow refuses a tag that isn't `v` + `__version__` or has no section here. The self-test checks that a folder
  of only those files runs.
- **README:** how to download and update, `kb.py people`, `latest`, `changes`, `whats-new` and `sections` in the command
  table, `analyze.py compact`, the license, the status of the program, and a garbled example path in the Outlook section.

## v0.3.0 (2026-10-27)

### Who worked on the job and when (`kb.py people`)
- One line per person, from what the connections already found, in under a second: the days they **worked** (emails
  they sent, documents they last saved, by each file's own date) and the days they are **named** (the files that
  name them), with counts. `--name` picks people, `--csv` writes them all. `analyzer/people.py`.
- A document counts for whoever last saved it, not for its creator (for a document made from a template, whoever
  made the template) or a PDF's author field (usually carried over from the document it was printed from). A first
  name alone with no address ("Mike" in a sign-off) isn't listed, since it is many people at once.
- Worked days count only from the job's start (where its dated files begin without a gap of more than a year) to
  today: an old standard brought in for reference (last saved in 2006) or an impossible date ("3924") doesn't make
  its author look as if they worked on the job then.

### Drawings no converter can read: read a page at a time (`analyzer/dwgsections.py`)
- A few drawings (a huge surface or scan) make ODA File Converter use far more memory than the computer has, and the
  fallback refuses files over 512 MB; they ended `failed` with nothing kept. Now their own small sections are read
  a page at a time, without converting anything (a 660 MB drawing in under 10 seconds, about 40 MB of memory): the
  format, who last saved it and when, its title and custom properties, the files it needs (xrefs, images, fonts:
  references like any drawing's) and how many kinds of objects it declares (Civil 3D's among them). The file ends
  `partial`, saying the drawing itself couldn't be read. AutoCAD 2004 format and later (AC1018, AC1024, AC1027,
  AC1032); not AC1021 (AutoCAD 2007).
- A ".dwg" that starts exactly like AutoCAD's `_recover.dwg` files is said to be a crash-recovery file saved under
  the drawing's name, which AutoCAD's Recover may open, instead of just "damaged".

### How section views are annotated (`analyzer/sections.py`, `kb.py sections`)
- Each Civil 3D section view in a drawing is read with its station and an offset/elevation scale fitted from its own
  grid labels (snapped to its grid lines, so any scale or exaggeration works). Every leader, dimension, Civil 3D label
  and note in it is placed at its offset and elevation, with its layer and style; the annotations that repeat are
  summed up (how many views carry them, how many per view, at which offsets, dimension values). Stored as props
  "sections" and a "Section views" text part (searchable by both MCPs).
- `kb.py sections` adds them up across the job's drawings; `--station 12+50` shows the views at one station with
  every annotation; `--name` keeps some drawings.
- `--reread "cad:section view"` reads again only the drawings holding section views (a `KIND:object type` filter
  for any Civil 3D object, by name or class).

### Updating at each sign-in (`analyze.py schedule --at-logon`), one run per job
- `schedule --at-logon` runs `update` each time you sign in to Windows, `--delay` minutes after (default 5), at
  below-normal priority (the process and its disk reads yield to what you do), never two at once and with no time
  limit. The daily `--at HH:MM` task stays.
- A run holds a lock on its job (`<slug>.db.run`, its process id and start time) so a second one (a sign-in update
  while a big run goes on, the same command started twice) says so and doesn't start; a lock left by a crash is taken
  over.

### Reading files again after a reader got better (`analyze.py run --reread KIND`)
- `--reread sheet` (or `cad`, `pdf`...) reads every file of that kind again, unchanged ones too; repeat it for
  several. An archive or mailbox read again has its contents read again. Remembered until a run finishes, so a run
  that is stopped or restarts after a crash goes on with the files it hasn't read again yet. A re-read file isn't
  listed as changed in what's new.

### Guides for AI assistants
- `CLAUDE.md` (and `AGENTS.md`, which points to it): where to read first, where things are, how to check a change,
  and the rules (the job folder is only read, no job data in the repository, the suite contract, rebuild cost).

### False findings swept out (from a review of the first big job's database)
- **Requirement changes, 1,516 down to under 400:** a sentence found in 5 or more files that aren't emails is
  standard text (a sheet's legend note, a spec clause, a layer name), not a change; in a drawing, a label (a point or
  station label with STA:/N:/E: fields or `|` cells, or fewer than 5 words, like an alignment's name on its station
  labels) isn't a statement; "in lieu of" and "instead of" count in emails only (a specification's normal wording);
  "no longer than" isn't a change.
- **People:** a US government display name ("Parker, Dana J CIV USARMY CESWF (USA)") is read as Dana J Parker;
  "USACE Jordan Reyes" as Jordan Reyes; names in capitals as normal names; a company ("… Inc", "… LLC")
  and "Suite" aren't people; a person known only by an address that reads first.last gets that name; a group inbox
  (everyone@, noreply@) isn't a person, nor is a service sending from noreply@ under a name of its own; a
  computer's account ("Field Office User") and a program's one-word lower-case name aren't people either.
- **Document numbers:** a quantity after the word ("addendum: 412,300 points"), a year ("CO 2026") or zero isn't one;
  nor an elevation after "this submittal" on a drawing, a specification's paragraph number ("Submittal 3.3.6"), a
  measurement ("1.74098") or a date in an empty number box ("TRANSMITTAL NO. 1/12/2026"). A spaced section number
  with an en dash keeps its item ("Transmittal No. 02 41 00 – 58" is Transmittal 024100-58, not 024100), and one
  written without spaces is read ("Transmittal No. 024100-58"). A first issue's ".0" is dropped everywhere
  ("024100-12.0" and "024100-12" are one document in the stories and lists too); a resubmittal's ".1" stays, and
  long submittal numbers ("Submittal 024100-156.1") are no longer cut short.
- **Version groups:** a file with no number in its name no longer joins numbered sheets into one huge group (one
  group had 91 different drawings); pairs are joined most alike first, and a group never holds two different name
  numbers or two issues of a recurring document. Two names with no word in common ("Border Sheet", "Asbuilt
  424-450") aren't versions even when their text is alike (a shared title block), nor are different months' issues
  ("June Quantities", "July Quantities"), nor logs.
- **Missing files:** an xref inside the sender's ProjectWise (`PW_WORKDIR:`, `..\d0123456\`) is one level lower and
  shows no "expected at" path in this job's folder; one ProjectWise marks deleted (`dms_deleted.`) is info.
- **Spreadsheets:** empty cells read as blank, not "NaN" (and a header with no name not as "Unnamed: 3"), in new
  reads and in text stored before, so a table row isn't taken as a sentence of NaNs.
- **"Newer than the final":** only for the same document (its name without version words), not a sub-report of the
  same set ("Test Pad 1 Grading" after "Test Pad 1 Report FINAL"): 17 checks down to 6.
- **The Corps' A/E/C sheet block** (`AEC_SHEET_INFO`): its drawer, checker, designer and reviewer are people named
  in the drawing, and drawings read from now on keep its sheet ID, titles and plot stamp as title-block details.

### Moving to another computer, tested end to end
- `docs/TRANSFER-AND-MERGE.md` has a full walkthrough (export, copying practices, the MCPs' know-how and User
  Knowledge, import-package into a deeper folder, the first read with --not-a-copy, or a copied shared folder with
  --moved), and the self-test group "Moving to another computer" runs exactly those steps as separate commands.

### Fewer false "missing" checks; a smaller timeline page
- **Missing document:** a transmittal, RFI or submittal an email's subject names counts as present (they are often
  sent as an email of their own; a change order or pay application is a document, so an email titled with one
  doesn't count), and "Transmittal 334100-156.0" is the same document as "Transmittal 334100-156", one check
  instead of two. A file named by a spec-section number alone ("334100-105.0_Signed 1180.pdf") is that
  transmittal's or submittal's document. On the first big job: 299 missing-document checks down to 70. On the first big job, 67 checks were such twins, and about half of the rest
  were named in an email subject.
- **Missing file:** a file only ever referred to on someone's own computer (their Desktop, Downloads or another user
  folder, a temporary folder) was never in the job folder: one level lower (high to medium, medium to info).
- **timeline.html** stores each file's path once instead of with every event; the page builds its link from the job
  folder's address (`base`) and rebuilds titles that are only a label and the file's name ("Photo taken: …"); event
  titles (the passage around a date) are cut to 300 characters. The first big job's page went from 36 MB to 14.6 MB.

### A document made from someone else's is dated by its own last save
- An Office document keeps the "created" date of the file it was made from (a blank form, last month's report saved
  under a new name). When it was last saved more than 30 days later by someone other than its creator, its date is
  now that last save (`extract.office_date`); the created date stays in its details. Before, filled-in copies of a
  2024 form were all dated 2024, which put them, and the people named in them, at the wrong time in the timeline.
- Documents read by earlier versions are re-dated at the next run from their stored properties, without reading
  them again (`Store.redate_documents`, meta `dates_changed`), and the connections are rebuilt.

### More than one folder per job (`run --also`)
- **A job can have several folders** on any drives: `run JOBFOLDER --also FOLDER` (repeat; remembered in
  `meta.job_folders`). Every run and update walks all of them; an extra folder's files are stored as `<job folder:
  NAME>\...`. References from one folder into another are found; links, `kb.py latest`, `status`, REPORT.md,
  verify-source and the job-folder change check use each file's own folder; a drawing in any of them names the job.
  `--also` with a folder of the same name elsewhere moves it when the old one is gone (or with `--moved`), else adds
  it as "NAME 2"; `--remove-folder NAME` stops reading one (its files marked removed, knowledge kept). Overlapping
  folders are refused; a folder that isn't there on a run is left out: its files aren't taken as removed, its
  pending files wait, and the end-of-run check doesn't report them.
- **No more silent "moved" job folder:** a run on a different folder than the job folder while the old one is still
  there stops and asks: `--moved` if the job moved, `--also` to add it. Before, every file of the old folder was taken
  as removed.

### Job folders in OneDrive: files kept only online aren't downloaded
- A file OneDrive keeps only online (Windows' recall-on-access and offline attributes) isn't opened, since that
  downloads it. A new one gets status `online`; one read before keeps its knowledge even if it changed online; neither
  is taken as removed. The run says how many and how big; `survey` counts them; `verify-source` doesn't read them.
  `--download-online-files` (run, update) reads them.

### Emails from an Outlook folder (`analyze.py outlook`, `outlook.py`)
- **One Outlook folder's emails, with their attachments, read into the job**: the messages are saved into a temporary
  drop folder (by Claude through the Microsoft 365 connector as `.json` plus attachment files, or dragged out of
  Outlook as `.msg`, or as `.eml`), then `analyze.py outlook --project NAME --folder "Inbox/Projects/1234 Elm St"
  DROP` reads them as emails of the job under `<outlook>\Inbox\Projects\1234 Elm St`, like a `.pst`'s. Attachments
  go through their own readers from temporary files and aren't kept; each message's files are deleted from the drop
  folder once it is stored; a message already in the job (same Message-ID, from any route) isn't added again; a
  reply joins its thread. The connections are rebuilt afterwards (`--no-intel`: on the next run, which knows they
  are out of date). Outlook and the job folder are only read.
- **Signature pictures aren't read** from any email (`.pst`, `.msg`, `.eml`, Outlook): Outlook's small
  `Outlook-….png` logos and social icons and Word's `~WRD….jpg`, up to 30 KB, and any small picture of an email
  with the same content as one (the same logo arrives as `image006.png` from classic Outlook; meta
  `signature_pictures` keeps their fingerprints). The email still names them, and its summary says how many were
  left out. Pasted screenshots (`image001.png`) are always read: on a real job, small ones carried tables and parts
  of drawings. Ones read by earlier versions are forgotten at the next run (on the first big job: 952 of the 2,811
  pictures in emails, 11 different logos, none with any text).
- **One Outlook folder, one job:** the first import links the folder to the job (`meta.outlook_folders`); later
  imports can leave `--folder` out while the job has one; a folder another job has is refused, naming it; `--list`,
  `--unlink`.
- **Nothing from other folders:** a connector's `.json` message must say its `folder`, and one from any other folder
  (or not saying) is refused and left in the drop folder. A folder given by its name alone matches the last part.
- Every email's Message-ID is kept as a detail (`email.message_id`); emails read before get it at the first Outlook
  import.
- Files that aren't on the drive (`<outlook>\`) stay out of everything that compares the database with the job
  folder: an update's removed files, the latest versions, references, `verify-source`, the "files on the source"
  counts (REPORT.md counts the Outlook emails on a line of their own).

### The job database is for reference only (contract)
- **New contract rule** (`docs/suite-knowledge.md`, "Reference only"): the database is a snapshot of the job folder
  for finding and understanding things, never a source of coordinates, elevations, quantities or text for an edit
  or import. Those come from the current file the user names; with none named, the AI asks which file is current.
  TBC MCP and Civil 3D MCP put it in their instructions and on every database answer, and refuse imports from the
  shared knowledge folder.

### Fewer false checks (from the first big run: 7,348 checks, most of them noise)
- **Spec-section numbers written with spaces are read whole:** "Transmittal No. 02 41 00-12.0" is transmittal
  024100-12.0, not "Transmittal 31". The misread one was in 270 files and joined 40 unrelated transmittals, RFIs,
  submittals and pay apps into one story line. "Submittal 03 30 00" is now Submittal 033000 (was Submittal 3).
- **Version groups no longer chain unrelated files together.** Files whose names carry different numbers
  (transmittals T-104 and T-097 on the same signed form, Sections 450 and Sections 460) aren't versions
  of each other, however alike their text. Neither are a recurring document's different days (five or more dates
  under one name: daily reports). Before, groups of up to 433 files formed, and every "signed" form made "after
  final" checks against all the others (3,166 of them).
- **"Unclear reference" is one check per referenced file,** not one per file that refers to it. A reference that
  matches several files is settled when they are identical copies, or when only one of them isn't in a backup or
  old folder (`references.Resolver._one_of`).
- **"Quiet period" only counts once the job is under way** (5 dated days within 30), plus the one gap leading into
  it when at most a year (a kickoff). Old reference files (2004 standards, an earlier job's drawings) no longer make
  years-long "silences".
- **"Conflicting amounts" reads tables:** an amount counts for a reference only when that reference has no other
  amount closer to it. In a pay application's contract table, the original contract amount above the first CO and
  the total below the last one are no longer theirs.
- **"Missing file" is one check per file name.** The same xref missing from a drawing and from its copy in a zip, or
  from a superseded copy, was a check for each. A linked aerial or raster tile (.sid, .ecw, .jp2, .tif, or under an
  aerial/raster/imagery folder) is medium: the drawing's own linework is complete without it.
- **Pictures embedded in emails (`cid:...`) aren't missing files.**
- **The contract's indexes** (end of `schema/project-db.sql`): the timeline by date and by file, entities by name,
  story steps by story, superseded facts, reference targets, and case-insensitive paths and series keys. Every tool
  may add them; the analyzer adds them again whenever it rebuilds those tables (`projectdb.ensure_indexes`).
- **A database a newer suite tool wrote is read, never refused:** `status`, `find`, `report` and `kb.py` reads work on
  it; `run`, `update` and every write say to update Project Analyzer (before, every command failed, and a supervised
  `update` was restarted as if it had crashed).
- **One job, one database:** `run FOLDER --project NAME` for a job that doesn't exist yet uses the job that already has
  that folder (linked by an MCP, or analysed under another name) instead of making a second database.
- `schema/sync_copies.py` copies the contract files into the MCP checkouts next to this one.
- **Other programs get in while the analyzer writes non-stop:** after each commit (every 2 s, and after each batch of
  a rebuild) it starts no new write for a quarter of a second (`store.GIVE_WAY`). Before, a note waiting on SQLite's
  busy handler almost never found the database free under continuous writing; now both MCPs added over 100 notes each
  in 30 s of it (`suitetest.py`).
- **A damaged database is answered, not a traceback:** every `analyze.py` and `kb.py` command says the database is
  damaged and to put a backup back with `analyze.py restore` (exit code 3). Opening a database that isn't in WAL mode
  yet checks it before switching, so a damaged one is never changed.
- **`suitetest.py`:** the three tools alone and together (README, Testing).
- **A file is found by its name when the folder written for it was never copied** (a drawing sent out of
  ProjectWise points to its working folder). When that folder is in the copy, a same-named file elsewhere still
  isn't trusted.

### Interruptions and memory
- **A crashed run goes on by itself:** `run` and `update` run as a child process. They are started again after a
  crash (exit codes other than 0–3) a minute later, up to 5 times, and resume where they stopped. `--no-restart`
  turns this off.
- **The memory is watched:** a new file isn't started while Windows has less than 3 GB (or 12%) of memory left to
  commit (`analyzer/memory.py`). The run waits for the files in progress instead.
- **Each reader process is capped** at 85% of the physical memory (no more than 40% of what Windows can commit),
  with a Windows job limit that also covers the converter it starts. A file that needs more fails in that reader
  ("out of memory… read it in Civil 3D"), and the fallback reader isn't tried. Drawings over 100 MB (was 200 MB)
  are read one at a time.
- **Big drawings no longer hold up everything else:** they are read one at a time, while the other files keep going;
  one whose turn hasn't come waits for later instead of tying up a worker.
- **Reading a failed file again (`--retry-failed`) isn't recorded as a change** of that file (only a new size or
  date is).
- **A file a crashed or killed run was reading is read last next time,** and one cut off in 3 runs is left out as
  failed (`--retry-failed` reads it again). Found by the stress test: four scanned PDFs of 2-4 minutes each were taken
  up first after every restart, and 130 one-second files behind them never got their turn.
- **A run ended from outside is started again too.** A supervised run now leaves a note when it ends on purpose,
  and any other exit counts as a crash. Before, the exit code decided: ending the run in Task Manager (exit 1) or a
  fatal error inside a library (abort, exit 3) looked like a deliberate exit and wasn't restarted.
- **The job-folder check leaves out files an update found removed or moved** ("Job folder unchanged" at the end of
  a run, and `verify-source`). Their knowledge is kept, but they aren't on the drive; before, they were listed as
  changed or "unreadable" after every update.
- **Questions are asked only when someone can answer.** On Windows, input from NUL (a run started with `< NUL`, a
  scheduled task) says it's a terminal, so `restore --backup N` waited for a "y" that never came. `restore --yes`
  skips the question.
- **`restore` works on a damaged database,** which is when it's needed. It used to fail opening it first, and the
  failed open left the file open, so Windows wouldn't let it be moved aside.
- **A killed run's temporary folder is cleared at the next start** once its process is gone (was: after 12 hours),
  with long paths too.
- **A file edited, renamed and moved at once is recorded as moved,** matched by its text (60% or more alike, the
  best match of its kind); before, it was recorded as removed plus added, and its history was lost.
- **Other programs can write while a run reads.** A run commits what it has written every 2 seconds
  (`Store.keep_committing`), not only when a file finishes. The rebuilds at the end of a run (connections, checks,
  references) write in committed batches (`Store.insert_many`), not one transaction of a million rows. Found by the
  overnight stress test: a note written as Civil 3D MCP or TBC MCP writes one (30-second wait) failed with "database
  is locked". During one big drawing the run had held the write lock for minutes.
- **Page-by-page OCR has a time limit** of 10 minutes per PDF (`readers.OCR_BUDGET_SECONDS`): three 2004 scanned
  survey sheets took 40 minutes each in the first big run for a few words of map text. The pages left are counted
  in the summary and in the detail `pdf_ocr.pages_not_read`.
- **Huge drawings are read as a stream** (analyzer/dxfstream.py): a drawing whose DXF would take more memory to
  load than a reader may use, or that runs out of memory loading, is read tag by tag from a memory-mapped DXF, in
  flat memory. That reads the text of every layout, block attributes and title blocks, text in blocks, xrefs,
  images and underlays, layers, and the Civil 3D objects by kind and layer. Not the Civil 3D labels or the drawing
  setup, which need the drawing loaded: the file's summary says "read as a stream". Before, such drawings failed
  ("too big to read on this PC"). A DXF is loaded whole only when 4 times its size (measured; 2.5 was too few) fits
  in 60% of the PC's physical memory: past that, Windows paged the reader to disk and it barely moved. A reader process that dies is replaced, and its file is tried once more there,
  never in the run's own process.
- **When the fallback reader fails too, the error says why the first one failed** (e.g. ODA running out of memory
  on a huge drawing), not only the fallback's own limit.
- **Every run checks the database's integrity first** (`PRAGMA quick_check`), and refuses to write to a damaged one.
- Found in the first big run: a 643 MB drawing's 3.4 GB DXF took over 15 GB of memory on a 7 GB PC; a second big
  reader at the same time ran Windows out of memory, and the run died with "disk I/O error". The database came
  through intact.

### Keeping a job up to date: `analyze.py update`, `schedule`, `kb.py whats-new`
- **An update that finds nothing new doesn't rebuild the connections** (story lines, checks, versions), which took
  50 minutes on the first big job. They are rebuilt as before when any file changed, when the last build was
  interrupted, or when the analyzer's rules changed (meta `intel_code`, a fingerprint of the modules that make them).
- **A newer reader reads old files again by itself:** an unchanged file whose type the analyzer now reads
  differently (a point cloud once "no reader", a RINEX file once read as plain text) is read again on the next run
  (`store.reader_upgraded`).
- Every run on a job read before is an update. Only new and changed files are read, and what changed is recorded
  in the new table `file_changes` (analyzer/updates.py):
  - added files;
  - changed files: title block, lines added and removed (which pages or sheets), and format changes for drawings,
    Word and Excel;
  - removed files: their knowledge is kept, marked with the detail `gone`;
  - moved or renamed files, also when edited before being moved (matched by name, compared with the old version's
    stored knowledge).

  A changed file's old version is kept in `file_versions` only until it has been compared.
- A mailbox exported again reads only its new emails: each message's id comes from its folder and Message-ID
  (`mail.message_key`). The change says how many new messages there are.
- If fewer than half the known files are found (a drive not connected), nothing is marked removed.
- **The job folder can move** (another drive, the live project folder a few folders deep): files are matched by their
  path inside it. A file with a new date but the same size is checked by its SHA-256 and isn't read again when
  unchanged. A file of a size already read is fingerprinted on the drive first, and isn't copied when it's a known
  copy. The previous locations are kept in meta `previous_roots`.
- **Moved or renamed files keep their knowledge.** Text, details, references, the files inside them, and the
  analyzer's own facts, summaries and questions go to the new path. The old row is marked `gone` with props
  `moved_to` = the new id, which other tools follow for their own notes.
- **AutoCAD backups (`.bak`), autosaves (`.sv$`) and Recover leftovers (`_recover.dwg`)** are skipped when their
  drawing is beside them. Without one, a DWG-signed leftover is read as the drawing.
- `analyze.py update --project NAME` runs on the folder read last time. `analyze.py schedule --project NAME --at
  02:00` sets up a daily Windows Task Scheduler task for it (pythonw, no window); `--remove` deletes the task.
- `analyze.py compact` gives back the space of replaced text (a checked backup first, then VACUUM).
- `kb.py whats-new [--since DATE] [--change KIND] [--full]` lists the changes. The timeline gets events of kind
  `file change`.

### The latest version of every file (`series.py`, table `intel_series`, `kb.py latest`)
- Files with the same name once dates, "rev N", "current", "copy" and the like are taken out, and of the same kind,
  form a series. The latest is the one modified last. Title-block date and revision are kept for each member, and
  a note is added when a higher revision in the names is older.
- `--near "phase 2 area b"` keeps only the files whose folders hold those words, for one name used for different
  drawings in several folders.
- Rule for the MCPs: drawings already open come first, then the latest version, then ask.

### Survey, scanning, GIS and plotting files described (`survey_formats.py`, nothing to install)
- **Point clouds:** LAS/LAZ from their header and coordinate-system records; E57 from the XML section every E57
  file carries (each scan's name, scanner, position, points). The points aren't read. A `.las` that isn't LiDAR
  (AutoCAD layer states) is read as text.
- **RINEX GNSS files** (`.25o`, `.25n`, `.rnx`, `.obs`): the header and a session summary only. The receiver,
  antenna, approximate position as latitude and longitude, interval and time span are kept; the observations
  (tens of MB of numbers) aren't stored.
- **AutoCAD plot style tables** (`.ctb`, `.stb`): what each pen or style plots as, grouped.
- **Shapefiles and dBASE tables**, and **SQLite databases** (survey software, GeoPackage): tables and rows.
- **Huge LandXML files** (over 200 MB: contours or surfaces exported from TBC) are summarized as a stream that keeps
  no text: units, coordinate system, the names and counts of surfaces, alignments, profiles and features. A 1.5 GB
  contour file ran out of memory; now it takes 3 minutes and 11 MB.
- **Big tables of numbers** (XYZ point exports from scans and drone surveys, over 5 MB) are summarized instead of
  stored: rows, each column's range (the extents), and the first 200 lines. A 128 MB XYZ file was 50 MB of text;
  now it's a few KB.

### Fixes found during the first big run
- A `.dwg` that isn't a drawing (a crashed save, a leftover of Recover) now fails with "not a DWG file". It no longer
  shows the fallback reader's error.
- A file named just `.pdf` (saved without typing a name) is read as a PDF.
- A drone orthophoto too big for Pillow's guard (a billion pixels) failed. Its size, date and position are now
  read without decoding the picture, and OCR is skipped for images over 50 megapixels.
- iPhone photos (`.heic`) are read with pillow-heif: date taken, camera, GPS, and OCR (on a PNG made of them).
- GeoTIFFs (drone orthophotos) record where they sit on the ground: pixel size, easting and northing range,
  and the coordinate system's name when the file gives one (props `georeference`).
- Trimble JobXML and LandXML are recognised by their content, whatever the file is called. TBC keeps imported field
  jobs with no extension in a project's InternalData folder.

### Excel workbooks: each tab's format
- `sheet_format.py` (openpyxl) reads how each tab is set up, into props `workbook` and the text part "Workbook
  format": tab color, frozen panes, column widths, merged cells; fonts, fills, borders, number formats and
  alignment with their counts; formulas, the functions used and the commonest formula shapes; conditional
  formatting, data validation, tables, charts; and the print setup. An old `.xls` is converted by LibreOffice first.
- Versions of a workbook are compared like Word documents (timeline kind `document change`, `DOCUMENTS.md`).

### PDFs with drawing sheets read 20x faster
- A page with heavy linework (more than 1,500 drawing objects) had pdfplumber taking 10 to 15 seconds. Such pages
  are now read by pdfium (`pypdfium2`, installed with pdfplumber) in milliseconds, with the same text; other pages
  still go through pdfplumber, which also finds tables. A 46-page drawing set: about 5 minutes, now 16 seconds.

### Word documents: their format, not just their text
- `word_format.py` reads a `.docx`'s format from its XML (an old `.doc` after LibreOffice converts it). It goes
  in props `document` and the text part "Document format":
  - page setup per section (paper, orientation, margins, columns, a different first page);
  - default and theme fonts;
  - the styles in use, with their font, size, bold and color, and how often each is used;
  - direct formatting (fonts, sizes, colors, highlights, bold, italic, underline) and paragraph alignment;
  - list numbering formats, tables and their styles, pictures;
  - header and footer text with their fields, and fields in the text (TOC, REF, SEQ);
  - tracked changes and comments, and the template.
- Versions of a Word document are compared like drawings: timeline kind `document change`, and `DOCUMENTS.md`.

### Drawings, read completely and compared over time
- **Civil 3D objects without Civil 3D.** With ODA File Converter installed (free; started with its window hidden,
  on a temporary copy), a DWG keeps its Civil 3D objects. Their saved pictures are decoded into each object's type,
  layer and label text: points with number, elevation and description, surfaces, alignments, profiles, sections,
  section views, station-offset and contour labels. These become the text parts "Civil 3D objects" and "Civil 3D
  labels". A 207 MB drawing reads in about a minute with about 1.2 GB of memory. CADCraft stays as the fallback.
- **Drawing setup.** Each drawing's setup is stored, in props `drawing` and the text part "Drawing setup":
  - layers with color, linetype, lineweight and whether they plot (an xref's own layers are left out);
  - blocks used, with how often and their attribute tags;
  - text and dimension styles, and units;
  - layouts with paper and viewport scales;
  - xrefs and images;
  - the Civil 3D objects and the format of each kind of label.
- **Drawings over time** (`drawing_history.py`): series of the same drawing (by file name and title-block title),
  dated by the title block, else the file date, with what changed between versions. These go on the timeline as
  `drawing change` and into `DRAWINGS.md`, which also lists by month which layers, blocks, label formats and
  Civil 3D objects were first and last used.
- **Pictures** (`render.py`, `analyze.py show [--layout NAME]`): every layout as plotted, with its xrefs (found in the
  job folder, copied and converted) and Civil 3D objects, on white, without no-plot layers.
  - It's drawn with Pillow, so no new package is needed.
  - Text is filled even-odd, so letters keep their holes.
  - AutoCAD's SHX fonts are read from an installed AutoCAD's Fonts folder, and AutoCAD isn't started.
- **Every core is used for reading.** The readers of files that hold no other files (drawings, PDFs, Office
  documents, pictures, text, LandXML, JobXML) run in a pool of `--workers` processes. Before, Python ran only one
  thread at a time, so 4 workers read about as fast as 1. Each reader process has the same write protection as the
  main one. Archives and mailboxes stay in threads. If processes can't start, it goes on in threads.
- A drawing over 200 MB is read on its own (its DXF can need several GB of memory), and a drawing counts four times
  its size against the copy cap.
- `check` and `install` know ODA File Converter (a link, since winget doesn't have it).

### Safe for long runs
- **A big mailbox or archive resumes inside itself.** After Ctrl+C, a crash or a limit, the next run keeps what was
  already read inside a `.pst`/`.ost`/`.mbox` or archive and goes on from there. Before, it read the whole file
  again. Checked on a real Outlook file: stopped and resumed gives the same result as one run, with nothing read
  twice.
- **Ctrl+C is quick inside a big file.** A mailbox stops at its next message instead of running to its end.
- **`analyze.py stop`** asks a run in another window or in the background to stop as Ctrl+C does (a
  `<slug>.db.stop` file the run notices within 30 s and removes).
- **`run --skip FOLDER`** leaves a folder of the job folder out entirely (another job's files, say); remembered in
  meta `skip_folders` for later runs.
- **`run --later KIND`** leaves the files of a kind (e.g. `cad`) pending; the next run without it reads them.
- **`run --retry-failed`** reads failed and partial files again, after installing a missing program for example.
  Inside a mailbox or archive, only the failed parts are read again.
- **Backups.** Every 3 hours during a run and at its end, the database is copied with SQLite's backup API into
  `<shared>\projects\<slug>.backups\`, checked, and the newest 3 are kept.
  - `--backup-to DIR` also keeps them on another drive, and is remembered for later runs.
  - A copy that fails its check is never kept, and the run stops: the database is damaged.
  - `analyze.py backup` makes one now; `analyze.py restore` lists the backups and puts one back, keeping the
    replaced database beside it.
  - `status` shows the backups.
- **Limits that stop a run by themselves**, with the reason in the log, in `status` and in meta `last_stop_reason`:
  - under 20 GB free on the database's or the temporary folder's drive;
  - a temporary folder over 100 GB;
  - backups far past 3 copies;
  - a database far bigger than its text;
  - most of the last 300 files failing.

  `--no-limits` switches them off. A run stopped by a limit exits with code 1, as does a failed backup.
- `status` also lists the failed files by kind, with one reason each.
- **A cap on what's copied at once:** at most 10 GB of job files sit in the temporary folder at the same time
  (`run --max-copy-gb`); an archive counts three times its size. A file that doesn't fit waits for room, and
  one bigger than the cap is read alone.
- **Big survey files.**
  - A LandXML surface of many GB is read in constant memory. Before, every point and face stayed in memory, about
    twice the file's size.
  - Its points table keeps the first 20,000 points, and every point is still counted.
  - A file whose name says text but whose content is binary (LiDAR `.las`), or an unrecognised binary file (`.bak`
    drawing backups, scan projects), is checked on the drive and fingerprinted there instead of being copied to the
    temporary folder first.
  - Point clouds (`.e57`, `.laz`), Trimble RealWorks scans (`.rwcx`, `.rwp`, `.rwi`), TBC projects (`.vce`,
    `.vce~`) and Trimble GNSS raw data (`.t01`, `.t02`, `.t04`) are recognised as formats nothing here reads.

### Requirement changes
- New detector (`signals.find_changes`) for sentences that change or set how the work must be done: "going forward",
  "no longer", "instead of", "supersedes", "disregard the previous", "revised spec", "new naming" and similar. In
  emails, instructions also count: "please use", "you must", "per the client".
- In emails only the sender's own words are scanned, so a change quoted in later replies is dated by the message
  that made it.
- Each change goes on the timeline as kind `change`, with who said it and what it's about (stations, structures,
  sheets, document numbers). The MCPs' timelines show them without any change on their side.
- Files with changes go first in `kb.py next --order important`.
- New `kb.py changes [WORDS] [--since DATE]` and a `CHANGES.md` report, both newest first.

### Installing what it needs
- New `analyze.py install`: for each missing Python package group and program it asks y/N. pip installs the
  packages; winget opens each program's own installer, so you choose the folder and accept its licence yourself
  (no `--accept-*` flags). WordCraft isn't in winget, so its link is printed. Without a terminal nothing is
  installed and the commands are printed.
- Programs are found wherever they are installed. The analyzer looks first in a folder you typed when `install`
  asked (remembered in `%LOCALAPPDATA%\Project Analyzer\programs.json`), then in the usual folder, then in the
  folder Windows recorded (Apps & features). It still never looks on PATH.
- A warning when something is missing, after `install` and at the start of every `run`: which files won't be read,
  that the analyzer might not work correctly, and that a later run doesn't retry them.
- `check` also checks Python 3.12+. For a missing program it says what that program reads, what happens without
  it, and how to install it.
- README Setup lists every program and Python package: what each reads, what happens without it, and its winget
  command.

### User Knowledge, per job
- Each job has a User Knowledge folder, `<shared>\projects\<slug>\User Knowledge\`, for the user's own documents
  about how the job must be done (proposal guidelines, requirements for a building type, standards, code books).
- `analyze.py run` reads it after the job folder; new `analyze.py knowledge` reads only it (also without a job
  folder). It's protected like the job folder; documents removed from it drop out of the database.
- Its documents are stored and searchable like job files, under paths starting with `<user knowledge>\`, and kept
  out of the job's people, timeline, checks, references, change checks and counts. `status` and REPORT.md show them
  separately; report links open them in the User Knowledge folder.

### Each tool works on its own
- The contract (`docs/suite-knowledge.md`) now says so: no tool needs another installed or at a matching version;
  schema 1 only grows (readers ignore what they don't know); whoever comes first creates the database and folders.
- `schema/fixture.db` has one user-knowledge document, for the MCPs' tests.

## v0.2.0 (2026-10-27)

Project Analyzer becomes the suite's reader and keeps everything in one project database per job, shared with Civil
3D MCP and TBC MCP. Not compatible with 0.1.0 output folders: run the job again.

### One database per job, no copies
- Everything learned goes into `<shared>\projects\<slug>.db` (`docs/suite-knowledge.md`, `schema/project-db.sql`):
  every file's text as Markdown in labelled parts (pages, sheets, layouts, slides), zstd-compressed in blocks shared
  by many small files, with a full-text index; details (props), references, connections, and the knowledge base.
- No output folder any more: no text files, previews, sheet CSVs or copies of files found inside archives and emails.
  Temporary copies are deleted as soon as each file is read.
- Commands take `--project NAME` (or `--db PATH`) instead of `--out`.
- Reports and views are written only on request: `analyze.py report --to DIR` / `kb.py report --to DIR`; their links
  open the job's own files.
- New: `kb.py read` (a file's text), `kb.py search` also searches every file's text, `analyze.py show` (a temporary
  picture of a drawing, PDF page or photo).

### Read-only job folder
- A guard (Python audit hook) refuses any write, delete, rename, date change, database or program start inside the job
  folder and the original folders, for the whole run; programs get only temporary copies; file ids are checked.
- Every run ends by checking the job folder is unchanged; `analyze.py verify-source` re-hashes every file.

### Better readers (Markdown first, ArtCraft as fallback)
- Word: pandoc, with tracked changes and comments; PDF: pdfplumber with tables, OCR by PdfCraft then Tesseract;
  Excel and PowerPoint: markitdown; old .doc / .ppt / .pps / .vsd / .pub through LibreOffice.
- Drawings: ezdxf (DWG via CADCraft's DXF): text per layout, dimension text, title-block fields, xrefs, images,
  layers, Civil 3D object counts.
- New readers for LandXML, Trimble JobXML and PNEZD point files.

### Suite
- The analyzer's knowledge tables are the suite's: facts carry the tool that wrote them; another tool's facts are
  never changed. Good practices for every job in `<shared>\practices.json` (`kb.py practices`).
- `shared.py` (link-shared / sync-shared) is gone: there's nothing to sync.
- Export is a snapshot of the database; merge works database to database.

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
