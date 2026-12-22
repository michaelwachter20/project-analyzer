"""Project Analyzer: read every file of a job folder (only read it) and keep what it says in the job's database.

This package holds the engine behind ``analyze.py`` (reading and automatic connections) and ``kb.py`` (the checked
knowledge base), and the window, connector and plug-ins around them. The modules, in pipeline order:

  Reading a job (`analyze.py run` / `update` / `knowledge`)
    kinds.py       which handler kind each file extension maps to ("pdf", "word", "landxml", "ignored", ...)
    job.py         Job (one file a handler works on) and Child (a file found inside another file), plus the
                   exceptions a handler raises to say "password protected" (PasswordProtected) or "can't read" (Skip)
    tools.py       runs the external programs (ArtCraft CLIs, 7-Zip, LibreOffice, pandoc, Tesseract, ODA); raises
                   ToolError; checks every program's arguments with readonly.check_tool_args
    memory.py      how much memory is left: a run waits rather than run Windows out of memory
    pipeline.py    Runner: walks the job folder read-only, copies to temp, hashes, dispatches to handlers, stores
    readers.py     Markdown-first readers (pandoc, pandas, markitdown, pdfplumber, ezdxf, LandXML, JobXML, point files)
    extract.py     the ArtCraft handlers (the readers' fallback), images, text and archives
    word_format.py, sheet_format.py     how a Word document / an Excel workbook is formatted (props, for comparing)
    survey_formats.py  descriptions of point clouds, GIS, plot styles and other files with no text to store
    drawings.py    a drawing's setup and its Civil 3D objects (ODA conversion, proxy graphics)
    dxfstream.py   a drawing too big to load, read as a stream of DXF tags
    dwgsections.py a DWG no converter can read: its properties and needed files, a page at a time
    dxftext.py     reads the words out of a DXF (extract.handle_cad, the fallback for drawings)
    sections.py    how section views are annotated (read with each drawing; `kb.py sections`)
    render.py      pictures of drawings, on request (`analyze.py show`)
    mail.py        handlers for single emails (.msg/.eml/.mht) and mailboxes (.pst/.ost/.mbox)
    outlook.py     emails from Outlook folders linked to a job (`analyze.py outlook`), through a plug-in's mail source
    readonly.py    the guard that refuses any write into the job folder or onto any network drive, and the proof
                   the job folder is unchanged
    updates.py     what changed since the last run (file_changes, file_versions, moves, removals)
    backups.py     checked backups of a job's database, every 3 hours of a run and at its end

  The database
    projectdb.py   the project database: where it is, opening it, compressed text, search (docs/suite-knowledge.md)
    store.py       the analyzer's thread-safe handle on the project database

  The connections (end of a run, `analyze.py intel`; rebuilt from the database, no job file opened)
    references.py  references between files (xrefs, links, paths): found while each file is read (in its temporary
                   copy), resolved here against the files table
    scan.py        one file's scan, kept, so an update reads only what changed
    signals.py     the text detectors (dates, amounts, document numbers, stations, people, changes)
    intel.py, insights.py   automatic connections (people, places, timeline, threads, versions, stories, checks)
    series.py      the latest version of each document or drawing (`kb.py latest`, the MCPs' `latest`)
    drawing_history.py  how drawings (and Word and Excel files) changed over time
    people.py      who worked on the job and when (`kb.py people`)

  What people do with it (kb.py)
    knowledge.py   the checked knowledge base used by kb.py (facts, summaries, questions, rules)
    practices.py   the suite's good practices (<shared>\\practices.json)
    views.py, report.py, links.py       reports written on request, linking to the job's own files
    transfer.py    export, import and merge of project databases

  Around it (standard library only, so they start before the packages are installed)
    packages.py    installs the Python packages, for a Python they're all published for
    actions.py, window.py   the desktop window: every command in plain words, started in the background
    tray.py        the window's icon by the clock: X hides the window there, its menu opens or closes it
    control.py     a person and the command line on one window (the repo's control.py)
    connector.py   the MCP server for Claude over actions.ACTIONS (the repo's connector.py, `analyze.py claude`)
    plugins.py     plug-ins with pages of their own and capabilities (an MCP server, the Outlook mail source)

Nothing in the package writes to the job folder: every tool works on a temporary copy, and readonly.py refuses any
write there (and any write to a network drive). The window, connector and control.py change no database themselves:
each command runs as its own process, which carries the guard.

How it fits the suite: each job's database is shared with Civil 3D MCP and TBC MCP (docs/suite-knowledge.md), and
Outlook Classic Reader is loaded as a plug-in; see docs/SUITE-MAP.md.
"""

# Shown by `analyze.py --version` / `kb.py --version` and recorded in packages (transfer.py). Bump by hand when
# behaviour changes noticeably, add a section to CHANGELOG.md, and tag the commit vX.Y.Z.
__version__ = "0.4.0"
