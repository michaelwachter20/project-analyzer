"""Project Analyzer: read every file of a job folder (only read it) and keep what it says in the job's database.

This package holds the engine behind ``analyze.py`` (reading and automatic connections) and ``kb.py`` (the checked
knowledge base). The modules, in pipeline order:

    kinds.py       which handler kind each file extension maps to ("pdf", "word", "landxml", "ignored", ...)
    job.py         Job (one file a handler works on) and Child (a file found inside another file), plus the
                   exceptions a handler raises to say "password protected" (PasswordProtected) or "can't read" (Skip)
    tools.py       runs the external programs (ArtCraft CLIs, 7-Zip, LibreOffice, pandoc, Tesseract); raises ToolError
    readers.py     Markdown-first readers (pandoc, markitdown, pdfplumber, ezdxf, LandXML, JobXML, point files)
    extract.py     the ArtCraft handlers (the readers' fallback), images, text and archives
    dxftext.py     reads the words out of a DXF (extract.handle_cad, the fallback for drawings)
    mail.py        handlers for single emails (.msg/.eml/.mht) and mailboxes (.pst/.ost/.mbox)
    pipeline.py    Runner: walks the job folder read-only, copies to temp, hashes, dispatches to handlers, stores
    readonly.py    the guard that refuses any write into the job folder or onto any network drive, and the proof
                   the job folder is unchanged
    projectdb.py   the project database: where it is, opening it, compressed text, search (docs/suite-knowledge.md)
    store.py       the analyzer's thread-safe handle on the project database
    references.py  resolves references between files (xrefs, links, paths)
    intel.py, insights.py, signals.py   automatic connections (people, places, timeline, threads, versions, checks)
    knowledge.py   the checked knowledge base used by kb.py (facts, summaries, questions, rules)
    practices.py   the suite's good practices (<shared>\\practices.json)
    views.py, report.py, links.py       reports written on request, linking to the job's own files
    transfer.py    export, import and merge of project databases
    actions.py, window.py   the desktop window: every command in plain words, started in the background
    tray.py        the window's icon by the clock: X hides the window there, its menu opens or closes it

Nothing in the package writes to the job folder: every tool works on a temporary copy, and readonly.py refuses any
write there.
"""

# Shown by `analyze.py --version` / `kb.py --version` and recorded in packages (transfer.py). Bump by hand when
# behaviour changes noticeably, add a section to CHANGELOG.md, and tag the commit vX.Y.Z.
__version__ = "0.3.4"
