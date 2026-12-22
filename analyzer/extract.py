"""The ArtCraft handlers: one per kind of file. Each reads `job.local` and fills in the job's text, facts and children.

Where this sits
---------------
pipeline.Runner copies each file to a temporary folder, picks the handler for its kind from HANDLERS and calls it
with a Job (see job.py). readers.py holds the Markdown-first readers (pandoc, markitdown, pdfplumber, ezdxf, the civil
formats); for most kinds they run first and fall back to the handler here when they can't read a file. Handlers never
touch the job folder: `job.local` is always a temporary copy, and anything a tool must write goes in job.scratch().
Nothing is kept on disk: the text, facts and refs go into the project database. Email and mailboxes are in mail.py.

    kind      handler         reads with
    word      handle_word     WordCraft CLI (with comments/tracked changes when there are any)
    pdf       handle_pdf      PdfCraft CLI (+ its OCR)
    sheet     handle_sheet    GridCraft CLI (every worksheet in full, as CSV text)
    cad       handle_cad      CADCraft CLI + dxftext.py
    slides    handle_slides   Python zipfile + XML (pptx)
    visio     handle_visio    Python zipfile + XML (vsdx)
    image     handle_image    Pillow, PdfCraft OCR
    text      handle_text     Python (encoding detection)
    archive   handle_archive  Python zipfile, or 7-Zip (members become children)

What a handler does (the contract, see job.py for details)
-----------------------------------------------------------
- Read `job.local`; put readable text into sections with job.add_text(title, text). Section titles listed in
  pipeline.GENERATED_SECTIONS ("Document properties", "Drawing summary", "Image details", "Files inside") are treated
  as analyzer-written and not scanned for file paths, so keep using those exact titles for such sections.
- Put structured details in job.facts (stored as the file's props), short phrases in job.summary, and the author / date
  found inside the file in job.author / job.doc_date.
- Call job.warn() for problems that still left usable text (status `partial`).
- Call job.add_child(Child(...)) for every file found inside (it is processed immediately), and job.add_ref() for
  references to other files (xrefs, links).
- Raise PasswordProtected for encrypted files (status `password`), Skip when the file can't be read by design
  (`no_reader`), and let ToolError / other exceptions through for real failures (`failed`).
- Use job.scratch() for temporary files; it is deleted afterwards.

OCR decisions
-------------
- PDF: a page counts as "scanned" when its text layer has fewer than OCR_MIN_CHARS_PER_PAGE (30) characters. If any
  page is, PdfCraft's OCR is run on the document and the text of the OCR'd copy replaces the original text.
- Images: OCR is skipped for images smaller than 200 px on their short side (icons, logos, signatures), and the OCR
  text is kept only if it holds at least 4 "words" of 3+ letters, because photos of sites produce random letters.

Timeouts
--------
Every tool call has a timeout (tools.run kills the program after it). Quick metadata calls get 2-10 minutes; calls
whose time grows with the document scale with the page count (e.g. PDF text: 120 s + 2 s per page; OCR: 120 s + 20 s
per page); 7-Zip gets an hour because large archives on slow disks take that long.

How to add a handler
--------------------
Write `def handle_<kind>(job: Job) -> None` following the contract above, add it to HANDLERS at the bottom under the
kind name, and map the file extensions to that kind in kinds.py.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import zipfile
import zlib
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

from . import dxftext, tools
from .job import Child, Job, PasswordProtected, Skip
from .tools import ToolError

# Text files: read at most the first 50 MB. Bigger "text" files are usually data dumps or logs; the rest is skipped
# with a warning (status `partial`) so memory use stays reasonable.
MAX_TEXT_BYTES = 50 * 1024 * 1024
# PDF pages with fewer characters than this in their text layer are treated as scans that need OCR. A low number,
# so pages with just a page number or a stamp still count as scanned, while real text pages never do.
OCR_MIN_CHARS_PER_PAGE = 30


def _json(stdout: str) -> dict:
    """Parse a tool's JSON output; {} when it isn't valid JSON (so callers can use .get() without checking)."""
    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        return {}


def _check_password(error: ToolError) -> None:
    """Re-raise a ToolError as PasswordProtected when its message mentions a password or encryption.

    Returns normally otherwise, and the caller then re-raises the original ToolError (`raise`), so the file ends
    `failed`. Typical use:
        try: ...tools.run(...)...
        except ToolError as error:
            _check_password(error)
            raise
    """
    if error.password_protected:
        raise PasswordProtected(error.message) from error


# --- Word, RTF, ODT: WordCraft ----------------------------------------------------------------------------------------


def handle_word(job: Job) -> None:
    """Word documents (.docx/.doc/.rtf/.odt...): properties, full text, and comments / tracked changes.

    Runs `wordcraft info` (JSON: properties, pages, words, comments, trackChanges, encrypted) and `wordcraft text`.
    When the document has comments or tracked changes, `wordcraft convert --markup` produces a Markdown version that
    includes them (written to scratch, read, and used as the text instead; if that fails: a warning, and the plain
    text is kept).
    Sets: facts["info"] (the whole info JSON), author (creator, else last modified by), doc_date (office_date:
    created, or the last save for a document made from someone else's), sections "Document properties" and "Text",
    summary "N pages, N words" (+ markup / comment notes).
    Raises PasswordProtected for encrypted documents; ToolError if info or text extraction fails.
    """
    path = str(job.local)
    try:
        info = _json(tools.run("wordcraft", ["info", path], timeout=300).stdout)
    except ToolError as error:
        _check_password(error)
        raise
    if info.get("encrypted"):
        raise PasswordProtected("the document is password protected")
    job.facts["info"] = info
    props = info.get("properties") or {}
    # `or None` turns empty strings into None, so the database gets NULL rather than "".
    job.author = props.get("creator") or props.get("lastModifiedBy") or None
    job.doc_date = office_date(props.get("created"), props.get("modified"), props.get("creator"),
                               props.get("lastModifiedBy"))

    text = tools.run("wordcraft", ["text", path], timeout=300).stdout
    has_markup = bool(info.get("comments")) or bool(info.get("trackChanges"))
    if has_markup:
        # The markup view keeps the text and adds the comments and tracked changes.
        markup = job.scratch() / "markup.md"
        try:
            tools.run("wordcraft", ["convert", path, str(markup), "--markup"], timeout=300)
            text = markup.read_text(encoding="utf-8", errors="replace")
            job.summary.append("comments/tracked changes included")
        except ToolError as error:
            job.warn(f"markup view failed: {error.message}")

    props_lines = [f"{k}: {v}" for k, v in props.items() if v not in ("", None)]
    job.add_text("Document properties", "\n".join(props_lines))
    job.add_text("Text", text)
    # insert(0, ...): the page/word count comes first in the summary, before the notes added above.
    job.summary.insert(0, f"{info.get('pages', '?')} pages, {info.get('words', '?')} words")
    if info.get("comments"):
        job.summary.append(f"{info['comments']} comments")


# --- PDF: PdfCraft, with OCR for scanned pages ------------------------------------------------------------------------


def handle_pdf(job: Job) -> None:
    """PDFs: metadata, the text of every page, OCR for scanned pages, and a check for fake redactions.

    Steps:
      1. `pdfcraft info` -> facts["info"], plus title/author/creator/producer/creation_date/mod_date as top-level
         facts; job.author = the PDF's author field. (doc_date is not set from the PDF dates.)
      2. `pdfcraft text` -> text with pages separated by form feeds (\\f).
      3. Pages with fewer than OCR_MIN_CHARS_PER_PAGE characters are "thin" (scans or pictures). If there are any,
         `pdfcraft batch --steps ocr` makes an OCR'd copy in scratch and its text replaces the original text.
         OCR failure is a warning, not an error.
      4. Sections "Document properties" and "Text" (or "Text (scanned pages read with OCR)"), with "--- Page N ---"
         markers. Summary: "N pages", "OCR on N pages" / "no readable text", "form".
      5. `pdfcraft audit`: if it reports findings (text still present under black boxes), a warning and
         "FAKE REDACTIONS?" in the summary.
    Embedded attachments inside the PDF are NOT extracted (only a warning says how many there are).
    Raises PasswordProtected for encrypted PDFs; ToolError if info or text extraction fails.
    """
    path = str(job.local)
    try:
        info = _json(tools.run("pdfcraft", ["info", path], timeout=300).stdout)
    except ToolError as error:
        _check_password(error)
        raise
    job.facts["info"] = info
    # 0 when the tool didn't report a page count; the code below then treats every page found as a candidate.
    pages = int(info.get("pages") or 0)
    job.author = info.get("author") or None
    for key in ("title", "author", "creator", "producer", "creation_date", "mod_date"):
        if info.get(key):
            job.facts[key] = info[key]

    try:
        # Timeout grows with the document: 2 minutes plus 2 s per page.
        text = tools.run("pdfcraft", ["text", path], timeout=120 + 2 * pages).stdout
    except ToolError as error:
        _check_password(error)
        raise
    # One entry per page; the text output separates pages with a form feed character.
    page_texts = text.split("\f")
    # Indexes of pages with (almost) no text. Only the first `pages` entries are checked, because a trailing form feed
    # leaves an empty last entry that isn't a page ([:None] = all entries, when the page count is unknown).
    thin = [i for i, t in enumerate(page_texts[:pages or None]) if len(t.strip()) < OCR_MIN_CHARS_PER_PAGE]
    ocr_used = False
    if thin:
        # Pages with (almost) no text are scans or pictures. OCR only fills in pages without a text layer.
        out_dir = job.scratch() / "ocr"
        try:
            tools.run(
                "pdfcraft",
                ["batch", path, "--steps", "ocr", "--out-dir", str(out_dir)],
                # OCR is slow: 2 minutes plus 20 s per page (at least one page's worth).
                timeout=120 + 20 * max(pages, 1),
            )
            # The batch command writes its result PDF into out_dir; take the first one found.
            produced = next(out_dir.glob("*.pdf"), None)
            if produced:
                text = tools.run("pdfcraft", ["text", str(produced)], timeout=120 + 2 * pages).stdout
                page_texts = text.split("\f")
                ocr_used = True
        except ToolError as error:
            job.warn(f"OCR failed on {len(thin)} scanned pages: {error.message}")

    # Empty pages are left out entirely; page numbers stay those of the PDF.
    body = "\n\n".join(f"--- Page {i + 1} ---\n{t.strip()}" for i, t in enumerate(page_texts) if t.strip())
    meta_lines = [f"{k}: {job.facts[k]}" for k in ("title", "author", "creator", "producer") if k in job.facts]
    job.add_text("Document properties", "\n".join(meta_lines))
    job.add_text("Text" + (" (scanned pages read with OCR)" if ocr_used else ""), body)
    job.summary.append(f"{pages} pages")
    if ocr_used:
        job.summary.append(f"OCR on {len(thin)} pages")
    elif thin and len(thin) == pages:
        # Every page is thin and OCR didn't run or produced nothing.
        job.summary.append("no readable text")
    if info.get("attachments"):
        job.warn(f"has {info['attachments']} embedded attachments that were not extracted")
    # Either key, when present and non-zero, marks a fillable form.
    if info.get("acroform_fields") or info.get("fields"):
        job.summary.append("form")

    # Black boxes drawn over text that is still there underneath.
    # `audit` signals findings through a failing exit code, so a ToolError whose message mentions "findings" is the
    # interesting result; any other audit error is ignored (the audit is a bonus check, not required for the text).
    try:
        tools.run("pdfcraft", ["audit", path], timeout=120 + pages)
    except ToolError as error:
        if "findings" in error.message:
            job.warn(f"possible fake redactions (text still readable under black boxes): {error.message[:500]}")
            job.summary.append("FAKE REDACTIONS?")


# --- Spreadsheets: GridCraft ------------------------------------------------------------------------------------------


def handle_sheet(job: Job) -> None:
    """Spreadsheets (.xlsx/.xls...): every worksheet as CSV, plus named ranges.

    Runs `gridcraft info --json` (sheets with name, visibility, usedRange, comments, charts; named ranges), then
    `gridcraft cat --sheet NAME --csv` for each sheet. Each sheet's full CSV is a section titled
    "Sheet '<name>' (range A1:X99, hidden, N comments, N charts)" (stored compressed, so even big sheets are kept in
    full). A sheet that can't be read gives a warning and is skipped. Summary: "N sheets, N rows" (rows counted as CSV lines, so cells containing line breaks
    count extra). Raises PasswordProtected / ToolError if `info` fails.
    """
    path = str(job.local)
    try:
        info = _json(tools.run("gridcraft", ["info", path, "--json"], timeout=300).stdout)
    except ToolError as error:
        _check_password(error)
        raise
    job.facts["info"] = info
    sheets = info.get("sheets") or []
    total_rows = 0
    for index, sheet in enumerate(sheets, start=1):
        name = sheet.get("name") or f"Sheet{index}"
        try:
            # Large sheets can take a while to render: up to 10 minutes per sheet.
            csv_text = tools.run("gridcraft", ["cat", path, "--sheet", name, "--csv"], timeout=600).stdout
        except ToolError as error:
            job.warn(f"sheet '{name}' could not be read: {error.message}")
            continue
        rows = csv_text.splitlines()
        total_rows += len(rows)
        notes = []
        if sheet.get("visibility") and sheet["visibility"] != "Visible":
            # Hidden sheets are noted in the title (lower case), since they are easy to overlook in Excel.
            notes.append(sheet["visibility"].lower())
        if sheet.get("comments"):
            notes.append(f"{sheet['comments']} comments")
        if sheet.get("charts"):
            notes.append(f"{len(sheet['charts'])} charts")
        title = f"Sheet '{name}' (range {sheet.get('usedRange', '?')}{', ' + ', '.join(notes) if notes else ''})"
        job.add_text(title, csv_text)
    if info.get("names"):
        job.add_text("Named ranges", json.dumps(info["names"], indent=1))
    job.summary.append(f"{len(sheets)} sheets, {total_rows} rows")


# --- Drawings: CADCraft (info + picture), words read from a DXF copy ---------------------------------------------------


def handle_cad(job: Job) -> None:
    """AutoCAD drawings (.dwg/.dxf/.dwt): what's in them, external references, and every word in them.

    Steps (each later step is optional: its failure is a warning, status `partial`):
      1. `cadcraft info` -> facts["info"] (object counts, layouts, objects it skipped...). Fails -> ToolError.
      2. `cadcraft run --cmd "xref {}"` -> the external references as saved in the drawing (often paths on the
         original project's drive); each becomes a ref of kind "xref" (where = xref name) and a line in the summary
         section.
      3. Non-DXF drawings are converted to DXF in scratch; dxftext.parse then reads all text, attributes, tables,
         block/layer names and linked files (images, PDF/DWF/DGN underlays -> refs) from it.
    Sections: "Drawing summary" (counts, layouts, skipped objects, xrefs; analyzer-written, so not scanned for paths)
    and "Drawing contents" (dxftext.describe). Summary: "N objects, N text items, N layouts" (+ "has unread custom
    objects" when e.g. Civil 3D objects couldn't be read).
    """
    path = str(job.local)
    try:
        # Drawing calls get 10 minutes: big drawings with many xrefs/blocks are slow to open.
        info = _json(tools.run("cadcraft", ["info", path], timeout=600).stdout)
    except ToolError as error:
        _check_password(error)
        raise
    # Editor-session state that says nothing about the drawing itself; dropped to keep the props useful.
    for key in ("selection", "undo", "view", "dirty", "blockEditor"):
        info.pop(key, None)
    job.facts["info"] = info

    # External references, as saved in the drawing (often the original project's drive): Reference Manager.
    xref_lines = []
    try:
        # Runs CADCraft's "xref" command with the folder holding the local copy as working folder. The command
        # prints a JSON line ({"xrefs": [{"name", "path", "type"}, ...]}) among other output; the first line starting
        # with "{" is taken as that JSON.
        listing = tools.run("cadcraft", ["run", path, "--cmd", "xref {}"], timeout=600, cwd=str(job.local.parent)).stdout
        first = next((l for l in listing.splitlines() if l.strip().startswith("{")), "")
        for x in (_json(first).get("xrefs") or []):
            if x.get("path"):
                job.add_ref("xref", x["path"], x.get("name") or "")
                xref_lines.append(f"{x.get('name')}: {x['path']} ({x.get('type', '')})")
    except ToolError as error:
        job.warn(f"external references could not be listed: {error.message}")

    # dxftext reads ASCII DXF only, so DWG/DWT files are converted first; a DXF is read as it is.
    dxf_path = job.local
    if job.ext != ".dxf":
        dxf_path = job.scratch() / "drawing.dxf"
        try:
            tools.run("cadcraft", ["convert", path, str(dxf_path)], timeout=600)
        except ToolError as error:
            job.warn(f"conversion to DXF failed, so the drawing's text wasn't read: {error.message}")
            dxf_path = None

    lines = []
    counts = info.get("counts") or {}
    if counts:
        lines.append("Objects: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    layouts = info.get("layouts") or []
    if layouts:
        # Layouts may come as {"name": ...} objects or plain strings, depending on the tool's output.
        names = [l.get("name", str(l)) if isinstance(l, dict) else str(l) for l in layouts]
        lines.append("Layouts (sheets): " + ", ".join(names))
    # Objects the tool couldn't read: either {"count": N, ...} or a list/other value.
    skipped = info.get("skipped") or {}
    has_skipped = bool(skipped.get("count")) if isinstance(skipped, dict) else bool(skipped)
    if has_skipped:
        lines.append("Left out when reading (often Civil 3D or other custom objects): " + json.dumps(skipped))
    if xref_lines:
        lines.append("External references (as saved in the drawing): " + "; ".join(xref_lines))
    job.add_text("Drawing summary", "\n".join(lines))

    texts = 0
    if dxf_path:
        try:
            parsed = dxftext.parse(Path(dxf_path).read_bytes())
            texts = len(parsed.texts)
            # Linked images and underlays found in the DXF: (kind such as "linked image", path as saved, name).
            for kind, ref_path, name in parsed.references:
                job.add_ref(kind, ref_path, name)
            job.add_text("Drawing contents", dxftext.describe(parsed))
        except (ValueError, OSError) as error:
            job.warn(f"reading the drawing's text failed: {error}")
    job.summary.append(f"{info.get('entityCount', '?')} objects, {texts} text items, {len(layouts)} layouts")
    if has_skipped:
        job.summary.append("has unread custom objects")


# --- PowerPoint and Visio (Office Open XML, read directly) -------------------------------------------------------------

# XML namespace of DrawingML, the markup PowerPoint uses for text: paragraphs are <a:p>, text runs <a:t>.
_NS_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


# A document made from someone else's (a template, last month's report saved under a new name) keeps that one's
# "created" date. When it was last saved this many days later by someone else, its own date is the last save.
COPIED_AFTER_DAYS = 30


def office_date(created, modified, creator=None, last_modified_by=None) -> str | None:
    """The date of an Office document from its properties: when it was created, unless it was last saved more than
    COPIED_AFTER_DAYS later by someone other than its creator, which means it was made from another person's document
    or a template (the blank daily-report form, last month's letter): then when it was last saved. Either may be
    missing; ISO text in, ISO text out.

    >>> office_date("2024-07-10T19:23:00Z", "2025-09-22T18:13:00Z", "P. Smith", "R. Jones")
    '2025-09-22T18:13:00Z'
    >>> office_date("2024-07-10T19:23:00Z", "2025-09-22T18:13:00Z", "R. Jones", "R. Jones")
    '2024-07-10T19:23:00Z'
    >>> office_date("2026-10-01T08:00:00Z", "2026-10-03T08:00:00Z", "P. Smith", "R. Jones"), office_date(None, "2026-10-03")
    ('2026-10-01T08:00:00Z', '2026-10-03')
    """
    created, modified = created or None, modified or None
    if not created or not modified:
        return created or modified
    try:
        from datetime import date

        gap = (date.fromisoformat(str(modified)[:10]) - date.fromisoformat(str(created)[:10])).days
    except ValueError:
        return created
    someone_else = (str(creator or "").strip().lower() != str(last_modified_by or "").strip().lower())
    return modified if gap > COPIED_AFTER_DAYS and someone_else else created


def _core_properties(zf: zipfile.ZipFile, job: Job) -> None:
    """Read the standard Office properties (docProps/core.xml: title, creator, created, modified...) from an open
    Office Open XML zip. Sets facts["properties"], job.author (creator, else lastModifiedBy), job.doc_date
    (office_date: created, or the last save for a document made from someone else's) and a "Document properties"
    section. Does nothing if the part is missing or not valid XML."""
    try:
        root = ElementTree.fromstring(zf.read("docProps/core.xml"))
    except (KeyError, ElementTree.ParseError):
        return
    props = {}
    for el in root:
        # Tags come as "{namespace}name"; keep just the name ("creator", "created"...).
        tag = el.tag.split("}")[-1]
        if el.text and el.text.strip():
            props[tag] = el.text.strip()
    job.facts["properties"] = props
    job.author = props.get("creator") or props.get("lastModifiedBy")
    job.doc_date = office_date(props.get("created"), props.get("modified"), props.get("creator"),
                               props.get("lastModifiedBy"))
    job.add_text("Document properties", "\n".join(f"{k}: {v}" for k, v in props.items()))


def _numbered(names: list[str], pattern: str) -> list[str]:
    """The zip entry names matching `pattern` (a regex with one number group), sorted by that number.

    Needed because plain sorting puts "slide10.xml" before "slide2.xml".
    Example: _numbered(["ppt/slides/slide10.xml", "ppt/slides/slide2.xml"], r"ppt/slides/slide(\\d+)\\.xml")
             -> ["ppt/slides/slide2.xml", "ppt/slides/slide10.xml"]
    Note: this is file-name order, which is normally but not necessarily the order shown in PowerPoint.
    """
    found = [(int(m.group(1)), n) for n in names if (m := re.fullmatch(pattern, n))]
    return [n for _, n in sorted(found)]


def _drawingml_text(xml: bytes) -> str:
    """The text of one DrawingML part (a slide or notes page): one line per non-empty paragraph, runs joined.
    Raises ElementTree.ParseError on invalid XML (the handler then fails)."""
    root = ElementTree.fromstring(xml)
    paragraphs = []
    for p in root.iter(f"{_NS_A}p"):
        line = "".join(t.text or "" for t in p.iter(f"{_NS_A}t"))
        if line.strip():
            paragraphs.append(line)
    return "\n".join(paragraphs)


def _locked_office(path: Path) -> bool:
    """True for an Office file locked with a password: the old container (OLE) holding an encrypted package (new
    formats) or an encrypted summary (old .ppt), whose names are in it as UTF-16. An old .ppt that is only damaged was
    reported as password protected without this look."""
    data = path.read_bytes()
    return data.startswith(b"\xd0\xcf\x11\xe0") and any(
        name.encode("utf-16-le") in data for name in ("EncryptedPackage", "EncryptedSummary"))


def handle_slides(job: Job) -> None:
    """PowerPoint (.pptx/.pptm/.ppsx/.potx): the text of every slide plus its speaker notes, read straight from the
    zip (no external tool needed).

    Sections: "Document properties", then "Slide N" for each slide (notes appended after "[Speaker notes]").
    Summary: "N slides" (+ "N pictures/media inside"). Pictures and embedded files are counted, not extracted.
    A password-protected presentation is stored in another container than a zip (_locked_office): PasswordProtected.
    Any other file that isn't a zip (damaged, or an old .ppt LibreOffice couldn't convert) raises RuntimeError.
    """
    try:
        zf = zipfile.ZipFile(job.local)
    except zipfile.BadZipFile as error:
        if _locked_office(job.local):
            raise PasswordProtected("the presentation is password protected") from error
        raise RuntimeError("not a readable PowerPoint file (damaged, or not what its name says)") from error
    with zf:
        _core_properties(zf, job)
        names = zf.namelist()
        slides = _numbered(names, r"ppt/slides/slide(\d+)\.xml")
        # Notes page number -> entry name. Assumes notesSlideN belongs to slideN, which is how PowerPoint usually
        # numbers them (the real link is in the slide's relationships file, not read here).
        notes = {int(m.group(1)): n for n in names if (m := re.fullmatch(r"ppt/notesSlides/notesSlide(\d+)\.xml", n))}
        for number, slide in enumerate(slides, start=1):
            body = _drawingml_text(zf.read(slide))
            note_name = notes.get(number)
            if note_name:
                note = _drawingml_text(zf.read(note_name))
                if note.strip():
                    body += "\n[Speaker notes]\n" + note
            job.add_text(f"Slide {number}", body)
        media = [n for n in names if n.startswith("ppt/media/")]
    job.summary.append(f"{len(slides)} slides")
    if media:
        job.summary.append(f"{len(media)} pictures/media inside")


def handle_visio(job: Job) -> None:
    """Visio (.vsdx/.vsdm): the text of every shape, page by page, read straight from the zip.

    Sections: "Document properties", then "Page N" (one line per shape text). Summary: "N pages". Unlike
    handle_slides, a file that isn't a valid zip raises zipfile.BadZipFile (status `failed`, not `password`).
    """
    with zipfile.ZipFile(job.local) as zf:
        _core_properties(zf, job)
        pages = _numbered(zf.namelist(), r"visio/pages/page(\d+)\.xml")
        for number, page in enumerate(pages, start=1):
            root = ElementTree.fromstring(zf.read(page))
            # Every <Text> element (any namespace) holds a shape's text; itertext() also collects text inside its
            # child formatting markers.
            texts = ["".join(el.itertext()).strip() for el in root.iter() if el.tag.endswith("}Text")]
            job.add_text(f"Page {number}", "\n".join(t for t in texts if t))
    job.summary.append(f"{len(pages)} pages")


# --- Images: details, a preview, and OCR for any writing in them ------------------------------------------------------


def _georeference(img, width: int, height: int) -> dict | None:
    """Where a GeoTIFF sits on the ground, from its GeoTIFF tags: pixel size, the easting and northing it covers
    (corners of the picture), and the coordinate system's name when the file gives one. None for other images."""
    tags = getattr(img, "tag_v2", None)
    if not tags or not width or not height:
        return None
    matrix, scale, tie = tags.get(34264), tags.get(33550), tags.get(33922)
    if matrix and len(matrix) >= 8:
        a, b, _, c, d, e, _, f = matrix[:8]
    elif scale and tie and len(tie) >= 6:
        a, b, c, d, e, f = scale[0], 0.0, tie[3] - tie[0] * scale[0], 0.0, -scale[1], tie[4] + tie[1] * scale[1]
    else:
        return None
    corners = [(a * x + b * y + c, d * x + e * y + f) for x, y in ((0, 0), (width, 0), (0, height), (width, height))]
    xs, ys = [p[0] for p in corners], [p[1] for p in corners]
    citation = str(tags.get(34737) or "").replace("|", " ").strip()
    crs = None if not citation or "unknown" in citation.lower() and "=" in citation else citation[:200]
    return {"pixel": round((a * a + d * d) ** 0.5, 6), "easting": f"{min(xs):.2f} to {max(xs):.2f}",
            "northing": f"{min(ys):.2f} to {max(ys):.2f}", "crs": crs}


def _gps(value) -> str | None:
    """Turn an EXIF GPS block into "latitude, longitude" in decimal degrees (6 decimals, about 0.1 m), or None.

    `value` is the GPS IFD as a mapping of EXIF tag numbers: 1 = latitude N/S, 2 = latitude (degrees, minutes,
    seconds), 3 = longitude E/W, 4 = longitude. South and west become negative. Missing or malformed data -> None.
    Example: {1: "N", 2: (45, 30, 0), 3: "W", 4: (122, 15, 36)} -> "45.500000, -122.260000".
    """
    try:
        def deg(parts, ref):
            """(degrees, minutes, seconds) + "N"/"S"/"E"/"W" -> signed decimal degrees."""
            d, m, s = (float(x) for x in parts)
            v = d + m / 60 + s / 3600
            return -v if ref in ("S", "W") else v

        lat = deg(value[2], value[1])
        lon = deg(value[4], value[3])
        return f"{lat:.6f}, {lon:.6f}"
    except Exception:  # noqa: BLE001 - malformed EXIF is common
        return None


OCR_MAX_PIXELS = 50_000_000
HEIF_EXTS = (".heic", ".heif")


def _heif_support() -> None:
    """Let Pillow open iPhone photos (.heic): pillow-heif's opener, registered once. Without pillow-heif installed
    Pillow can't open them, and the photo gets a warning ("image details could not be read")."""
    try:
        from pillow_heif import register_heif_opener
    except ImportError:
        return
    register_heif_opener()


def handle_image(job: Job) -> None:
    """Photos and scans: size, date taken, camera, GPS position, and OCR for any writing.

    With Pillow: format, width, height, frames (pages of a multi-page TIFF / GIF frames), EXIF date taken
    (-> job.doc_date, converted to ISO form), camera make/model and GPS -> job.facts. Any Pillow problem is a warning
    (e.g. HEIC without a Pillow plugin). No picture is kept (`analyze.py show` renders one on demand).
    Then, unless the image is smaller than 200 px on its short side, PdfCraft converts it to PDF and OCRs it
    (`batch --steps convert,ocr`); the text is kept in "Writing found in the image (OCR)" only if it has at least 4
    words of 3+ letters (photos otherwise yield random letters). OCR failure is a warning.
    Sections: "Image details" (+ the OCR section). Summary: "WxH", "OCR N words", "taken <date>".
    Note: for images too small for OCR the function returns early, so "taken <date>" isn't added to the summary.
    Images over OCR_MAX_PIXELS (drone orthophotos of a billion pixels) get their details but no OCR: decoding them
    would take gigabytes of memory. Their details are read without decoding the picture (Pillow's guard against
    huge images is lifted for that, since opening only reads the header).
    """
    width = height = 0
    try:
        # Imported here so the rest of the analyzer works even when Pillow isn't installed (images then get a warning).
        from PIL import ExifTags, Image

        if job.ext in HEIF_EXTS:
            _heif_support()

        guard, Image.MAX_IMAGE_PIXELS = Image.MAX_IMAGE_PIXELS, None
        try:
            img = Image.open(job.local)
        finally:
            Image.MAX_IMAGE_PIXELS = guard
        with img:
            width, height = img.size
            job.facts.update(format=img.format, width=width, height=height, frames=getattr(img, "n_frames", 1))
            exif = img.getexif()
            # EXIF tags are numbers; translate to names ("DateTime", "Make"...) where Pillow knows them.
            tags = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
            try:
                # 0x8769 is the "Exif" sub-block, where cameras store DateTimeOriginal (the main block only has
                # DateTime, which editing software overwrites).
                tags.update({ExifTags.TAGS.get(k, k): v for k, v in exif.get_ifd(0x8769).items()})
            except Exception:  # noqa: BLE001
                pass
            taken = tags.get("DateTimeOriginal") or tags.get("DateTime")
            # A camera whose clock was never set writes 0000:00:00 00:00:00: no date.
            if taken and not str(taken).strip("\x00 ").startswith("0000"):
                # EXIF writes "2026:09:14 10:22:00"; ISO sorts and reads better.
                # (EXIF strings may carry trailing NUL bytes/spaces, stripped first. No time zone is known.)
                taken = re.sub(r"^(\d{4}):(\d{2}):(\d{2}) ", r"\1-\2-\3T", str(taken).strip("\x00 "))
                job.doc_date = taken
                job.facts["taken"] = taken
            camera = " ".join(str(tags[k]).strip("\x00 ") for k in ("Make", "Model") if tags.get(k))
            if camera:
                job.facts["camera"] = camera
            try:
                # 0x8825 is the GPS sub-block.
                gps = _gps(exif.get_ifd(0x8825))
            except Exception:  # noqa: BLE001
                gps = None
            if gps:
                job.facts["gps"] = gps
            geo = _georeference(img, width, height)
            if geo:
                job.facts["georeference"] = geo
    except Exception as error:  # noqa: BLE001 - Pillow raises many kinds of errors for odd files
        job.warn(f"image details could not be read: {error}")

    # Show each known detail; skip empty ones and a frame count of 1 (the normal case). Width and height are always
    # shown, even as 0 when Pillow couldn't open the file.
    lines = [f"{k}: {job.facts.get(k, 0)}" for k in ("format", "width", "height", "frames", "taken", "camera", "gps")
             if job.facts.get(k) not in (None, "", 1) or k in ("width", "height")]
    geo = job.facts.get("georeference")
    if geo:
        lines.append(f"georeferenced ({geo['crs'] or 'coordinate system not named'}): {geo['pixel']:g} units per pixel, "
                     f"easting {geo['easting']}, northing {geo['northing']}")
        job.summary.append("georeferenced")
    job.add_text("Image details", "\n".join(lines))

    # Under 200 px on the short side (icons, logos, email signature images): too small to hold readable writing,
    # and OCR on thousands of them would waste a lot of time.
    if width and height and min(width, height) < 200:
        job.summary.append(f"{width}x{height}, too small for OCR")
        return
    if width * height > OCR_MAX_PIXELS:
        job.summary.append(f"{width}x{height} ({width * height / 1e6:,.0f} megapixels), too big for OCR")
        if job.facts.get("taken"):
            job.summary.append(f"taken {job.facts['taken']}")
        return
    out_dir = job.scratch() / "ocr"
    try:
        source = job.local
        if job.ext in HEIF_EXTS:
            # iPhone photos: OCR gets a PNG of it (in scratch), since the OCR tool may not open HEIC.
            from PIL import Image

            source = job.scratch() / "photo.png"
            with Image.open(job.local) as img:
                img.convert("RGB").save(source)
        tools.run("pdfcraft", ["batch", str(source), "--steps", "convert,ocr", "--out-dir", str(out_dir)], timeout=300)
        produced = next(out_dir.glob("*.pdf"), None)
        text = tools.run("pdfcraft", ["text", str(produced)], timeout=120).stdout if produced else ""
        # Count only "words" with at least 3 letters; OCR of a photo of gravel or trees produces lots of 1-2 letter
        # fragments. 4 such words is the minimum to believe there is real writing (a sign, a label, a document).
        words = [w for w in text.split() if sum(c.isalpha() for c in w) >= 3]
        if len(words) >= 4:
            job.add_text("Writing found in the image (OCR)", text)
            job.summary.append(f"OCR {len(words)} words")
    except ToolError as error:
        job.warn(f"OCR failed: {error.message}")
    if width:
        job.summary.insert(0, f"{width}x{height}")
    if job.facts.get("taken"):
        job.summary.append(f"taken {job.facts['taken']}")


# --- Plain text, code, HTML, XML, CSV ---------------------------------------------------------------------------------


class _HtmlText(HTMLParser):
    """Collects the visible text of an HTML page: skips <script>/<style> contents, starts a new line at block tags
    (paragraphs, rows, list items, headings...) and puts a tab after each table cell. Used through html_to_text()."""

    def __init__(self):
        """An empty collector; feed() it the page, then join `parts`."""
        # convert_charrefs=True: entities such as &amp; and &#233; arrive already decoded in handle_data.
        super().__init__(convert_charrefs=True)
        # Text pieces in document order; joined by html_to_text.
        self.parts: list[str] = []
        # Depth of open <script>/<style> tags; text is ignored while > 0.
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        """Called by HTMLParser for each opening tag."""
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "table"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        """Called by HTMLParser for each closing tag."""
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        elif tag in ("td", "th"):
            self.parts.append("\t")

    def handle_data(self, data):
        """Called by HTMLParser for text between tags."""
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    """The readable text of an HTML document (web pages, HTML email bodies), with runs of blank lines squeezed to one.

    Falls back to crude tag stripping if the parser raises. Also used by mail.py for HTML-only emails.
    Example: html_to_text("<p>Hello <b>there</b></p><script>x()</script>") -> "Hello there"
    """
    parser = _HtmlText()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:  # noqa: BLE001 - fall back to crude tag stripping
        return html.unescape(re.sub(r"<[^>]+>", " ", markup))
    text = "".join(parser.parts)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def decode_text(data: bytes) -> str | None:
    """Decode bytes that look like text; None when they look binary.

    Order of tries:
      1. UTF-8 byte-order mark -> UTF-8 (the mark itself is dropped).
      2. UTF-16 byte-order mark (little or big endian) -> UTF-16 (common for Windows exports).
      3. A NUL byte in the first 8 KB -> binary (None). This also means UTF-16 without a byte-order mark is rejected.
      4. Valid UTF-8 -> that (also when only the last 1-3 bytes are a character cut in half: they're dropped).
      5. Otherwise Windows-1252 (Western European "ANSI", the usual encoding of older Windows text files), unless more
         than 5% of the first 8 KB are control characters other than CR, LF, tab and form feed -> binary (None).
    Undecodable bytes in steps 1, 2 and 5 become the replacement character instead of raising.
    Also used by pipeline.Runner._sniff_unknown on the first 64 KB of files with an unknown extension.
    """
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        # The "utf-16" codec reads the byte-order mark to pick the byte order, and drops it.
        return data.decode("utf-16", errors="replace")
    sample = data[:8192]
    if b"\x00" in sample:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        # A cut-off piece of a UTF-8 file (the first 50 MB of a huge file, the first 64 KB when sniffing) can end in
        # the middle of a character (UTF-8 characters are up to 4 bytes). That's still UTF-8: drop the broken tail
        # instead of decoding everything as Windows-1252, which would garble every accented letter.
        if error.start >= len(data) - 3:
            try:
                return data[:error.start].decode("utf-8")
            except UnicodeDecodeError:
                pass
        text = data.decode("cp1252", errors="replace")
        controls = sum(1 for c in text[:8192] if ord(c) < 32 and c not in "\r\n\t\f")
        return None if controls > len(text[:8192]) * 0.05 else text


def handle_text(job: Job) -> None:
    """Plain-text files (notes, CSV, XML, code, logs, survey exports...; HTML is turned into its visible text).

    Reads at most MAX_TEXT_BYTES (50 MB), decodes it with decode_text, and adds one "Text" section. Summary: "N lines".
    Raises Skip ("binary data, not text") when the content isn't text, e.g. a binary file with a .dat extension;
    the file then ends as `no_reader`. A file larger than the limit gets a warning (status `partial`).
    """
    size = job.local.stat().st_size
    with open(job.local, "rb") as f:
        data = f.read(MAX_TEXT_BYTES)
    text = decode_text(data)
    if text is None:
        raise Skip("binary data, not text")
    if job.ext in (".html", ".htm", ".xhtml"):
        text = html_to_text(text)
    job.add_text("Text", text)
    lines = text.count("\n") + 1
    job.summary.append(f"{lines} lines")
    if size > MAX_TEXT_BYTES:
        job.warn(f"only the first {MAX_TEXT_BYTES // (1024 * 1024)} MB of {size // (1024 * 1024)} MB were read")


# --- Archives: zip with Python, everything else with 7-Zip ------------------------------------------------------------

# A zip archive is unpacked only up to this total (uncompressed) size: 20 GB. Protects the output disk from "zip
# bombs" (tiny archives that unpack to enormous sizes) and from archives too big for the disk. Applies to zip/kmz only;
# 7-Zip archives have no such limit.
MAX_ARCHIVE_BYTES = 20 * 1024**3


def handle_archive(job: Job) -> None:
    """Archives: unpack and hand every file inside to the pipeline as a child (each then gets its own handler).

    Real zip files (.zip/.kmz) are read with Python's zipfile (_unzip), which can skip encrypted members and keep
    going; everything else, including a .zip that isn't really a zip, goes to 7-Zip (_un7zip).
    """
    if job.ext in (".zip", ".kmz") and zipfile.is_zipfile(job.local):
        _unzip(job)
    else:
        _un7zip(job)


def _unzip(job: Job) -> None:
    """Unpack a zip member by member into scratch and pass each one on as a child immediately.

    Members are written as m000000<ext> (short names, so long or odd member paths can't break the file system; the
    real path goes in Child.inner). Encrypted members are skipped and counted (a warning and "N password-protected"
    in the summary); members that fail to unpack are warned about and skipped; unpacking stops with a warning once the
    total uncompressed size passes MAX_ARCHIVE_BYTES. Adds a "Files inside" section listing every member and its
    size, and "N files inside" to the summary.
    """
    out_dir = job.scratch() / "unpacked"
    out_dir.mkdir(parents=True, exist_ok=True)
    encrypted = 0
    total = 0
    with zipfile.ZipFile(job.local) as zf:
        members = [m for m in zf.infolist() if not m.is_dir()]
        for index, member in enumerate(members):
            # Bit 0 of the zip "general purpose" flags means the member is encrypted.
            if member.flag_bits & 0x1:
                encrypted += 1
                continue
            # The size the member claims it will unpack to (stored in the zip, so known before unpacking).
            total += member.file_size
            if total > MAX_ARCHIVE_BYTES:
                job.warn("archive unpacks to more than 20 GB; the rest was not unpacked")
                break
            name = member.filename.replace("\\", "/")
            # The scratch file keeps the member's extension (capped at 16 characters, like the pipeline's copies).
            # The child's kind is decided from `inner`, and the file is renamed original_<name> when stored.
            suffix = Path(name).suffix[:16]
            target = out_dir / f"m{index:06d}{suffix}"
            try:
                # Streamed copy in 4 MB pieces, so huge members don't need to fit in memory.
                with zf.open(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, 4 * 1024 * 1024)
            except (zipfile.BadZipFile, zlib.error, EOFError, OSError, NotImplementedError, RuntimeError) as error:
                # BadZipFile, zlib.error, EOFError: damaged data / bad checksum / cut off; NotImplementedError: a compression method Python can't
                # unpack (e.g. Deflate64); RuntimeError: zipfile's error when it wants a password; OSError: disk errors.
                job.warn(f"could not unpack {name}: {error}")
                continue
            # Zip stores local time without a time zone; it is written as ISO text without an offset (unlike the
            # UTC times of files on the source).
            y, mo, d, h, mi, s = member.date_time
            job.add_child(Child(inner=name, src=target, mtime=f"{y:04d}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}:{s:02d}"))
    job.add_text("Files inside", "\n".join(f"{m.filename} ({m.file_size:,} bytes)" for m in members))
    job.summary.append(f"{len(members)} files inside")
    if encrypted:
        job.warn(f"{encrypted} files inside are password protected and were not unpacked")
        job.summary.append(f"{encrypted} password-protected")


def _un7zip(job: Job) -> None:
    """Unpack any archive 7-Zip understands (7z, rar, tar, gz, bz2, xz, odd zips...) into scratch, then pass every
    unpacked file on as a child.

    Unlike _unzip, everything is unpacked first (one 7-Zip run) and only then processed, so the whole archive needs
    room on the local disk at once. If 7-Zip reports an error but unpacked something, what it unpacked is processed
    and a warning names what it couldn't unpack (status `partial`). An archive in which only some files are
    encrypted therefore still has its readable files processed; 7-Zip leaves the encrypted ones out (it reports them
    as "Wrong password? : <name>"). Only when nothing at all was unpacked does a password error raise
    PasswordProtected (status `password`), and any other error is raised as is (status `failed`).
    Child mtimes are not set (7-Zip's file dates aren't read).
    """
    # Imported here, not at the top: pipeline imports this module, so a top-level import would be circular.
    from .pipeline import long_path

    # Archives often hold paths longer than Windows' 260-character limit.
    out_dir = Path(long_path(job.scratch() / "unpacked"))
    try:
        # A dummy password makes protected archives fail instead of waiting for one to be typed.
        # x = extract with full paths; -o<dir> = output folder; -y = answer yes to every question (e.g. overwrite);
        # -bd = no progress indicator. Up to an hour: big archives on slow disks take a long time.
        tools.run("7z", ["x", str(job.local), f"-o{out_dir}", "-y", "-pdummy-password", "-bd"], timeout=3600)
    except ToolError as error:
        if not out_dir.exists() or not any(p.is_file() for p in out_dir.rglob("*")):
            _check_password(error)  # nothing readable at all: the whole archive is locked (status `password`)
            raise
        # Some files came out. Name the ones 7-Zip couldn't decrypt ("... Wrong password? : Folder\locked.txt").
        locked = re.findall(r"[Ww]rong password\?? : ([^\r\n]+)", error.message)
        if locked:
            names = ", ".join(n.strip().rsplit("\\", 1)[-1] for n in locked[:10]) + (" ..." if len(locked) > 10 else "")
            job.warn(f"{len(locked)} file(s) inside are password protected and were not unpacked: {names}")
            job.summary.append(f"{len(locked)} password-protected")
        else:
            job.warn(f"7-Zip reported a problem; what it unpacked was kept: {error.message[:300]}")
    files = [p for p in out_dir.rglob("*") if p.is_file()]
    job.add_text("Files inside", "\n".join(f"{p.relative_to(out_dir).as_posix()} ({p.stat().st_size:,} bytes)"
                                           for p in files))
    for p in files:
        # inner = the path inside the archive with "/" separators, e.g. "Drawings/C-101.dwg".
        job.add_child(Child(inner=p.relative_to(out_dir).as_posix(), src=p))
    job.summary.append(f"{len(files)} files inside")


# kind (from kinds.py) -> handler. pipeline.HANDLERS merges this with mail.HANDLERS ("email", "mailbox").
HANDLERS = {
    "word": handle_word,
    "pdf": handle_pdf,
    "sheet": handle_sheet,
    "cad": handle_cad,
    "slides": handle_slides,
    "visio": handle_visio,
    "image": handle_image,
    "text": handle_text,
    "archive": handle_archive,
}
