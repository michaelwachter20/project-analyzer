"""Project analyzer: extract the content of every file in a folder tree so it can be read and analysed.

This package holds the engine behind ``analyze.py`` (extraction and automatic connections) and ``kb.py`` (the checked
knowledge base). The modules, in pipeline order:

    kinds.py       which handler kind each file extension maps to ("pdf", "word", "archive", "ignored", ...)
    job.py         Job (one file a handler works on) and Child (a file found inside another file), plus the
                   exceptions a handler raises to say "password protected" (PasswordProtected) or "can't read" (Skip)
    tools.py       runs the external programs (WordCraft, PdfCraft, GridCraft, CADCraft, 7-Zip); raises ToolError
    extract.py     handlers for documents, PDFs, sheets, drawings, slides, Visio, images, text and archives
    dxftext.py     reads the words out of a DXF copy of a drawing (used by extract.handle_cad)
    mail.py        handlers for single emails (.msg/.eml/.mht) and mailboxes (.pst/.ost/.mbox)
    pipeline.py    Runner: walks the source read-only, copies, hashes, dispatches to handlers, writes the outputs
    store.py       the SQLite database (analysis.db): tables files, meta, refs
    references.py  resolves references between files (xrefs, links, paths) after extraction
    intel.py, insights.py, signals.py   automatic connections (people, places, timeline, threads, versions, checks)
    knowledge.py, views.py              the checked knowledge base used by kb.py
    report.py      REPORT.md and inventory.csv
    shared.py      sharing results with other tools

Nothing in the package writes to the analysed (source) folder: every tool works on a local copy.
"""

# Shown by `analyze.py --version` / `kb.py --version` and recorded in packages (transfer.py). Bump by hand when
# behaviour changes noticeably, add a section to CHANGELOG.md, and tag the commit vX.Y.Z.
__version__ = "0.1.0"
