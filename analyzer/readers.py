"""Markdown-first readers: turn each file into the form an AI reads best, and fall back to ArtCraft when they can't.

An AI reads Markdown best (headings, lists, real tables), and a file's text is stored in parts (a page, a slide, a
sheet, a layout), each labelled. These readers produce exactly that; extract.py's ArtCraft handlers stay as the
fallback for any file a reader here can't open (and keep jobs nothing here covers: images, archives, Visio .vsdx).

    kind      reader                                         falls back to
    word      .docx/.docm/.dotx/.dotm/.odt/.rtf: pandoc       extract.handle_word (WordCraft)
              (tracked changes and comments kept);
              .doc/.dot: LibreOffice -> .docx -> pandoc
    pdf       pdfplumber: text and tables per page; scanned   extract.handle_pdf (PdfCraft)
              pages OCR'd with PdfCraft, then Tesseract;
              PdfCraft's fake-redaction check
    sheet     pandas: every sheet as a Markdown table         markitdown, then
              (+ sheet visibility from openpyxl); .xls too    extract.handle_sheet (GridCraft)
    slides    markitdown: every slide with its notes;         extract.handle_slides (zip + XML)
              .ppt/.pps: LibreOffice -> .pptx first
    visio     .vsd: LibreOffice -> PDF -> pdfplumber          extract.handle_visio (.vsdx)
    publisher .pub: LibreOffice -> PDF -> pdfplumber          -
    cad       ezdxf on the DXF (a DWG is converted to DXF by  extract.handle_cad (CADCraft + dxftext)
              ODA File Converter, else CADCraft): text,
              MTEXT, tables, dimension text, block
              attributes (title block fields), xrefs, images
              and underlays, layers, Civil 3D objects and
              (with ODA) their labels
    landxml   LandXML (.xml / .landxml): units, coordinate    extract.handle_text
              system, alignments with stations, profiles,
              surfaces, pipe networks, points
    jobxml    Trimble JobXML (.jxl): job, coordinate system,   extract.handle_text
              instruments, points, observations
    text      .xml that is LandXML or JobXML goes to the       extract.handle_text
              readers above; point files (PNEZD) get a
              summary; everything else is plain text

Every reader works on job.local (a temporary copy) and writes only into job.scratch(); external programs (pandoc,
LibreOffice, CADCraft, PdfCraft, Tesseract) go through tools.run. `job.reader` records which reader produced the text.
A fallback is noted in the file's props (reader.fallback = why the first reader gave up).
"""

from __future__ import annotations

import csv
import json
import re
import threading
import time
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

from . import dxftext, extract, readonly, sections, signals, tools
from .job import Job, PasswordProtected, Skip
from .tools import ToolError

OCR_MIN_CHARS_PER_PAGE = extract.OCR_MIN_CHARS_PER_PAGE
HEAVY_PDF_PAGE = 1500  # drawing objects on a PDF page above which pdfium reads its text instead of pdfplumber
# Seconds of page-by-page OCR (Tesseract, after PdfCraft) one PDF may take. Big scanned survey sheets took 40
# minutes each in the first big run for a few words of map text; past this the remaining pages are left, and the
# summary and facts["pdf_ocr"] say how many.
OCR_BUDGET_SECONDS = 600
# Title-block attribute tags (upper case, spaces/underscores ignored) and the field name they're stored under.
TITLE_TAGS = {
    "SHEET": "sheet", "SHEETNO": "sheet", "SHEETNUMBER": "sheet", "SHT": "sheet", "SHTNO": "sheet",
    "DWGNO": "drawing_number", "DRAWINGNO": "drawing_number", "DRAWINGNUMBER": "drawing_number",
    "TITLE": "title", "SHEETTITLE": "title", "DWGTITLE": "title", "DRAWINGTITLE": "title", "TITLE1": "title",
    "TITLE2": "title_2", "DATE": "date", "ISSUEDATE": "date", "REV": "revision", "REVISION": "revision",
    "REVNO": "revision", "SCALE": "scale", "PROJECT": "project", "PROJECTNAME": "project", "PROJECTNO": "project_number",
    "JOBNO": "project_number", "JOB": "project_number", "DRAWNBY": "drawn_by", "DRAWN": "drawn_by",
    "CHECKEDBY": "checked_by", "CHECKED": "checked_by", "APPROVEDBY": "approved_by", "APPROVED": "approved_by",
    "DESIGNEDBY": "designed_by", "DESIGNED": "designed_by", "CLIENT": "client", "OWNER": "client",
    # The US Army Corps of Engineers A/E/C CADD standard's sheet block (AEC_SHEET_INFO) and plot stamp
    # (AEC_PRODUCTION_DATA: AEC_PROD_2 is when it was plotted, AEC_PROD_4 the login of who plotted it).
    "AECDRAWER": "drawn_by", "AECCHECKER": "checked_by", "AECDESIGNER": "designed_by", "AECREVIEWER": "approved_by",
    "AECSHEETID": "sheet", "AECSHTTITLE1": "title", "AECSHTTITLE2": "title_2", "AECSHTTITLE3": "title_3",
    "AECPROD2": "plotted", "AECPROD4": "plotted_by",
}


def _reset(job: Job) -> None:
    """Forget what a reader put in the job before it gave up, so the fallback starts clean."""
    job.sections.clear()
    job.facts.clear()
    job.summary.clear()
    job.warnings.clear()
    job.refs.clear()
    job.author = job.doc_date = job.reader = None


# Loading a DXF whole with ezdxf takes about this many times its size in memory (a 3.5 GB DXF passed 15 GB unfinished;
# DXFs of a few hundred MB, from 200-300 MB drawings, took 1-2 GB; 2.5, the first guess, let drawings through that ran
# out at the 5.8 GB reader cap).
DXF_MEMORY_FACTOR = 4
# A drawing is loaded whole only if that fits in this share of the PC's physical memory (and under the reader cap);
# bigger ones are read as a stream (dxfstream). Past physical memory Windows pages the reader to disk and it crawls long
# before the cap stops it (a reader at 5.9 GB on this 7 GB PC had 0.3 GB in memory and barely moved for 10 minutes).
# With 7 GB, DXFs up to about 1 GB are loaded whole.
MEMORY_SHARE = 0.6


def memory_bytes() -> int:
    """The PC's physical memory (Windows), or 8 GB when it can't be told."""
    try:
        import ctypes

        class Status(ctypes.Structure):
            """Windows' MEMORYSTATUSEX, filled by GlobalMemoryStatusEx (sizes in bytes)."""
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                        ("free", ctypes.c_ulonglong), ("page_total", ctypes.c_ulonglong),
                        ("page_free", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong),
                        ("virtual_free", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]

        status = Status()
        status.length = ctypes.sizeof(Status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.total)
    except (AttributeError, OSError):
        pass
    return 8 * 1024**3


class NotThisFormat(Exception):
    """The file isn't what its name says (a .dwg that doesn't start like a drawing: a crashed save, a leftover of
    AutoCAD's Recover). No other reader is tried: the file ends `failed` with this reason."""


def _with_fallback(primary, fallback, name: str, last_resort=None):
    """A handler that runs `primary` and, if it fails for any reason other than a password, Skip, NotThisFormat or a
    refused write, starts over with `fallback` (an extract.py handler), noting why in the props. When both fail,
    `last_resort(job, why)` may still keep part of the file (True: it did, and the file ends `partial`)."""

    def handler(job: Job) -> None:
        """Read `job` with the primary reader, else start over with the fallback, else the last resort (see above).
        A password, Skip, NotThisFormat, MemoryError or a refused write is passed on as it is: another reader
        wouldn't do better."""
        try:
            primary(job)
        except (PasswordProtected, Skip, NotThisFormat, MemoryError, readonly.SourceWriteRefused):
            raise
        except Exception as error:  # noqa: BLE001 - any reader failure means: try the ArtCraft handler
            _reset(job)
            if fallback is None:
                raise
            try:
                fallback(job)
            except (PasswordProtected, Skip, readonly.SourceWriteRefused):
                raise
            except Exception as second:  # noqa: BLE001 - say why the first reader failed too, not only the fallback
                why = (f"{name} failed ({type(error).__name__}: {str(error)[:300]}); the fallback reader failed too "
                       f"({str(second)[:300]})")
                _reset(job)
                if last_resort is not None and last_resort(job, why):
                    return
                raise RuntimeError(why) from second
            job.reader = job.reader or fallback.__name__.replace("handle_", "artcraft-")
            job.facts.setdefault("reader", {})["fallback"] = f"{name}: {type(error).__name__}: {error}"[:500]

    handler.__name__ = f"read_{name}"
    return handler


# LibreOffice settings written into each private profile before it starts: never update links when a document is
# loaded (Writer, Calc and the drawing/presentation apps), so a linked file in its original place (often on a
# network drive) is never opened, and never save anything back. Link = 2 means "never".
_LO_SETTINGS = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>2</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>2</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Save/Document"><prop oor:name="AutoSave" oor:op="fuse"><value>false</value></prop></item>
</oor:items>
"""


def _never_update_links(profile: Path) -> None:
    """Write _LO_SETTINGS into the private LibreOffice profile `profile` (in temp) before LibreOffice first starts
    with it: links are never updated and macros never run, so converting a file never makes LibreOffice open (or
    change) another file, such as a linked workbook at its original place on a network drive."""
    user = profile / "user"
    user.mkdir(parents=True, exist_ok=True)
    settings = user / "registrymodifications.xcu"
    if not settings.exists():
        settings.write_text(_LO_SETTINGS, encoding="utf-8")


def _libreoffice(job: Job, source: Path, to: str) -> Path:
    """Convert `source` (in temp) with LibreOffice headless into job.scratch()/lo/, using a private profile (so runs
    never share or lock LibreOffice's settings) and returning the new file. `to` is a format such as "docx", "pptx"
    or "pdf". Raises ToolError when nothing comes out."""
    scratch = job.scratch()
    out = scratch / "lo"
    out.mkdir(exist_ok=True)
    profile = (scratch / "lo-profile").resolve()
    _never_update_links(profile)
    tools.run("soffice", ["--headless", "--norestore", "--nolockcheck", "--nodefault", "--nofirststartwizard",
                          f"-env:UserInstallation={profile.as_uri()}", "--convert-to", to, "--outdir",
                          str(out.resolve()), str(Path(source).resolve())], timeout=600, cwd=str(scratch))
    produced = next(out.glob(f"*.{to.split(':')[0]}"), None)
    if not produced:
        raise ToolError("soffice", f"conversion to {to} produced nothing")
    return produced


# --- Word: pandoc ---------------------------------------------------------------------------------------------------


_CORE_NS = {"dc": "http://purl.org/dc/elements/1.1/", "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
            "dcterms": "http://purl.org/dc/terms/"}


def _docx_properties(path: Path) -> dict:
    """Title, author, last modified by, created, modified from docProps/core.xml ({} when absent)."""
    try:
        with zipfile.ZipFile(path) as z:
            root = ElementTree.fromstring(z.read("docProps/core.xml"))
    except (KeyError, zipfile.BadZipFile, ElementTree.ParseError, OSError):
        return {}
    props = {}
    for key, tag in (("title", "dc:title"), ("subject", "dc:subject"), ("creator", "dc:creator"),
                     ("last_modified_by", "cp:lastModifiedBy"), ("created", "dcterms:created"),
                     ("modified", "dcterms:modified")):
        el = root.find(tag, _CORE_NS)
        if el is not None and (el.text or "").strip():
            props[key] = el.text.strip()
    return props


def _read_word(job: Job) -> None:
    """Read a Word document (.docx, .docm, .doc, .odt, .rtf...) with pandoc into one "Text" part of Markdown.

    Tracked insertions, deletions and comments are kept, marked as pandoc marks them, and counted in the summary. An
    old .doc or .dot is converted to .docx by LibreOffice first. For a .docx (a converted one too) it also keeps the
    document's format (props "document" and the part "Document format", compared between versions) and its
    properties (author, dates: the file's author and document date come from them). .odt and .rtf get the text only.
    Raises when pandoc or LibreOffice fails, so the fallback reader is tried."""
    source = job.local
    if job.ext in (".doc", ".dot"):
        source = _libreoffice(job, job.local, "docx")
        job.summary.append("converted by LibreOffice")
    fmt = {".odt": "odt", ".rtf": "rtf"}.get(job.ext, "docx")
    # --track-changes=all keeps insertions, deletions and comments, marked: [inserted]{.insertion author="..."}.
    text = tools.run("pandoc", ["-f", fmt, "-t", "markdown-smart", "--track-changes=all", "--wrap=none",
                                str(source)], timeout=600, cwd=str(job.scratch())).stdout
    if fmt == "docx":
        from . import word_format

        layout = word_format.profile(source)
        if layout:
            # One JSON value (props "document"), compared between versions (drawing_history.document_events).
            job.facts["document"] = json.dumps(layout, separators=(",", ":"), default=str)
            job.add_text("Document format", word_format.profile_text(layout))
        props = _docx_properties(source)
        if props:
            job.facts["doc"] = props
            job.author = props.get("creator") or props.get("last_modified_by")
            job.doc_date = extract.office_date(props.get("created"), props.get("modified"), props.get("creator"),
                                               props.get("last_modified_by"))
            job.add_text("Document properties", "\n".join(f"{k}: {v}" for k, v in props.items()))
    marks = len(re.findall(r"\{\.(?:insertion|deletion|comment-start)", text))
    job.add_text("Text", text)
    words = len(re.findall(r"\w+", text))
    job.summary.insert(0, f"{words} words")
    if marks:
        job.summary.append(f"{marks} tracked changes/comments")
    job.reader = "pandoc"


# --- PDF: pdfplumber ------------------------------------------------------------------------------------------------


def _md_table(rows: list[list]) -> str:
    """A table (first row = header) as a Markdown table; cells' line breaks become spaces, '|' is escaped."""
    rows = [[re.sub(r"\s+", " ", str(c or "")).replace("|", "\\|").strip() for c in r] for r in rows if r]
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(lines)


def _pdf_date(value: str | None) -> str | None:
    """'D:20260901120000-05'00'' -> '2026-09-01T12:00:00' (None when it isn't a PDF date)."""
    m = re.match(r"D?:?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?", str(value or ""))
    if not m:
        return None
    y, mo, d, h, mi, s = m.groups()
    if not mo:
        return y
    date = f"{y}-{mo}" + (f"-{d}" if d else "")
    return date + (f"T{h}:{mi or '00'}:{s or '00'}" if d and h else "")


def _ocr_pdfcraft(job: Job, path: Path, pages: int) -> list[str]:
    """PdfCraft's OCR of the whole document: the text of each page of the OCR'd copy ([] if it produced nothing)."""
    out_dir = job.scratch() / "ocr"
    tools.run("pdfcraft", ["batch", str(path), "--steps", "ocr", "--out-dir", str(out_dir)],
              timeout=120 + 20 * max(pages, 1))
    produced = next(out_dir.glob("*.pdf"), None)
    if not produced:
        return []
    return tools.run("pdfcraft", ["text", str(produced)], timeout=120 + 2 * pages).stdout.split("\f")


def _ocr_tesseract(job: Job, page) -> str:
    """Tesseract's reading of one pdfplumber page, rendered at 300 dpi into scratch ('' when it can't)."""
    image = job.scratch() / f"page{page.page_number}.png"
    page.to_image(resolution=300).save(str(image))
    try:
        return tools.run("tesseract", [str(image), "stdout"], timeout=300, cwd=str(job.scratch())).stdout
    finally:
        image.unlink(missing_ok=True)


def _pdfium_pages(path: Path) -> list[tuple[str, int]] | None:
    """Each page's text and number of drawing objects, read by pdfium (fast, C); None when pdfium can't open it.
    Pages with more than HEAVY_PDF_PAGE objects (drawing sheets) keep this text; the others are read by pdfplumber,
    which also finds tables."""
    try:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(str(path))
    except Exception:  # noqa: BLE001 - pdfplumber reads it (or reports the problem) instead
        return None
    try:
        found = []
        for i in range(len(pdf)):
            page = pdf[i]
            text = page.get_textpage().get_text_bounded().replace("\r\n", "\n")
            found.append((text, sum(1 for _ in page.get_objects(max_depth=1))))
        return found
    except Exception:  # noqa: BLE001
        return None
    finally:
        pdf.close()


def _pdf_marks(page) -> tuple[int, int]:
    """(comments and markups with text, filled form fields) on a PDF page: words a person sees there that aren't part
    of the page's own text (a Bluebeam note, a form filled in Acrobat). (0, 0) when they can't be looked at."""
    from pdfminer.pdftypes import resolve1

    markups = filled = 0
    try:
        for annot in page.annots:
            data = annot.get("data") or {}
            kind = getattr(resolve1(data.get("Subtype")), "name", "")
            if kind == "Widget":
                value = resolve1(data.get("V")) or resolve1((resolve1(data.get("Parent")) or {}).get("V"))
                filled += bool(value) and getattr(value, "name", "") != "Off"   # an unticked box is "Off"
            elif kind not in ("Link", "Popup") and resolve1(data.get("Contents")):
                markups += 1
    except Exception:  # noqa: BLE001 - only a note in the summary; the page's text is what matters
        pass
    return markups, filled


def _pdf_has_files(pdf) -> bool:
    """True when the PDF has files attached inside it (its catalog's EmbeddedFiles)."""
    from pdfminer.pdftypes import resolve1

    try:
        return bool(resolve1((resolve1(pdf.doc.catalog.get("Names")) or {}).get("EmbeddedFiles")))
    except Exception:  # noqa: BLE001 - as in _pdf_marks
        return False


def _read_pdf(job: Job, path: Path | None = None, label_prefix: str = "p.") -> None:
    """Read a PDF page by page with pdfplumber, its tables as Markdown, with OCR for pages that have no text.

    Pages with many drawing objects (a drawing sheet, over HEAVY_PDF_PAGE) take their text from pdfium instead, which
    is much faster and finds no tables. Pages with fewer than OCR_MIN_CHARS_PER_PAGE characters (scans) are OCR'd:
    PdfCraft once for the whole document, then Tesseract for each page still thin, until OCR_BUDGET_SECONDS are
    spent (the summary and facts["pdf_ocr"] say how many pages were left); an OCR reading replaces a page's text only
    when it is longer. The PDF's metadata gives the file's author and document date. For the job's own file, PdfCraft
    also audits it for fake redactions (text still readable under black boxes), which become a warning.

    Args:
        job: the file being read; its parts are added as label_prefix + page number.
        path: the PDF to read when it isn't the job's file (LibreOffice's PDF of a Visio drawing, say).
        label_prefix: the part labels' prefix ("p." -> "p.1", "p.2"...).

    Raises:
        PasswordProtected: the PDF is encrypted or needs a password.
    """
    import pdfplumber
    from pdfminer.pdfdocument import PDFPasswordIncorrect

    path = path or job.local
    try:
        pdf = pdfplumber.open(str(path))
    except PDFPasswordIncorrect as error:
        raise PasswordProtected("the PDF is password protected") from error
    except Exception as error:  # noqa: BLE001
        if "password" in str(error).lower() or "encrypt" in str(error).lower():
            raise PasswordProtected(f"the PDF is encrypted: {error}") from error
        raise
    fast = _pdfium_pages(path)
    with pdf:
        meta = {k.lower(): str(v) for k, v in (pdf.metadata or {}).items() if v and isinstance(v, (str, int, float))}
        pages = len(pdf.pages)
        texts, thin, markups, filled = [], [], 0, 0
        for page in pdf.pages:
            marks = _pdf_marks(page)
            markups, filled = markups + marks[0], filled + marks[1]
            light = fast is None or page.page_number > len(fast) or fast[page.page_number - 1][1] <= HEAVY_PDF_PAGE
            tables = []
            if light:
                text = page.extract_text() or ""
                try:
                    for table in page.extract_tables():
                        md = _md_table(table)
                        if md:
                            tables.append(md)
                except Exception:  # noqa: BLE001 - tables are a bonus; the text is kept
                    pass
            else:
                # A drawing sheet's linework makes pdfplumber take 10+ s a page; pdfium reads its text in milliseconds.
                text = fast[page.page_number - 1][0]
            page.flush_cache()
            if len(text.strip()) < OCR_MIN_CHARS_PER_PAGE:
                thin.append(page.page_number - 1)
            texts.append([text, tables])
        attached = _pdf_has_files(pdf)
        ocr_pages = 0
        if thin:
            ocr = []
            try:
                ocr = _ocr_pdfcraft(job, path, pages)
            except ToolError as error:
                job.warn(f"PdfCraft OCR failed: {error.message}")
            started, left = time.monotonic(), 0
            for i in thin:
                found = ocr[i].strip() if i < len(ocr) else ""
                if len(found) < OCR_MIN_CHARS_PER_PAGE and time.monotonic() - started > OCR_BUDGET_SECONDS:
                    left += 1
                elif len(found) < OCR_MIN_CHARS_PER_PAGE and tools.available("tesseract"):
                    try:
                        found = _ocr_tesseract(job, pdf.pages[i]).strip() or found
                    except (ToolError, OSError) as error:
                        job.warn(f"Tesseract OCR failed on page {i + 1}: {error}")
                if len(found) > len(texts[i][0].strip()):
                    texts[i][0] = found
                    ocr_pages += 1
    if meta:
        job.facts["pdf"] = meta
        job.author = meta.get("author") or None
        job.doc_date = _pdf_date(meta.get("creationdate"))
        job.add_text("Document properties", "\n".join(f"{k}: {v}" for k, v in meta.items()
                                                      if k in ("title", "author", "subject", "creator", "producer")))
    for i, (text, tables) in enumerate(texts):
        body = text.strip()
        if tables:
            body += "\n\n" + "\n\n".join(tables)
        job.add_text(f"{label_prefix}{i + 1}", body)
    job.summary.append(f"{pages} pages")
    if ocr_pages:
        job.summary.append(f"OCR on {ocr_pages} pages")
    if thin and left:
        job.summary.append(f"OCR stopped at the time limit: {left} scanned pages not read")
        job.facts["pdf_ocr"] = {"pages_not_read": left, "time_limit_seconds": OCR_BUDGET_SECONDS}
    elif thin and len(thin) == pages and not ocr_pages:
        job.summary.append("no readable text")
    if sum(len(t[1]) for t in texts):
        job.summary.append(f"{sum(len(t[1]) for t in texts)} tables")
    # Said, so the file isn't taken for fully read: neither shows in a page's text.
    if markups:
        job.summary.append(f"{markups} comments / markups not read")
    if filled:
        job.summary.append(f"{filled} filled form fields not read")
    if attached:
        job.summary.append("files attached inside, not read")
    if path == job.local:
        try:
            tools.run("pdfcraft", ["audit", str(path)], timeout=120 + pages)
        except ToolError as error:
            if "findings" in error.message:
                job.warn(f"possible fake redactions (text still readable under black boxes): {error.message[:500]}")
                job.summary.append("FAKE REDACTIONS?")
    job.reader = "pdfplumber"


# --- Office through markitdown --------------------------------------------------------------------------------------

_markitdown = None
_markitdown_lock = threading.Lock()


def _markdown_of(path: Path) -> str:
    """markitdown's Markdown for an Office file (one shared converter; created on first use, it loads slowly)."""
    global _markitdown
    with _markitdown_lock:
        if _markitdown is None:
            from markitdown import MarkItDown

            _markitdown = MarkItDown(enable_plugins=False)
        result = _markitdown.convert(str(path))
    return getattr(result, "markdown", None) or result.text_content


def _cell_text(value) -> str:
    """One spreadsheet cell as it reads in Excel: numbers with up to Excel's own 15 digits, a date without a midnight
    nobody typed.

    >>> _cell_text(2145678.25), _cell_text(12), _cell_text(0.1 + 0.2), _cell_text("N/A"), _cell_text(None)
    ('2145678.25', '12', '0.3', 'N/A', '')
    >>> import datetime; _cell_text(datetime.datetime(2026, 3, 5))
    '2026-03-05'
    """
    if value is None or value != value:   # NaN, and pandas' empty date
        return ""
    if isinstance(value, float):
        return f"{value:.15g}"
    text = str(value)
    return text[:-9] if hasattr(value, "year") and text.endswith(" 00:00:00") else text


def _sheet_tables(path: Path) -> list[tuple[str, str]]:
    """[(sheet name, its cells as a Markdown table)] of a workbook, each cell as it was written.

    Read with pandas directly, not through markitdown, which takes pandas' guesses: a column of coordinates came out as
    2.145678e+06, 'N/A' and 'None' as empty cells, and 5 as 5.0 beside an empty cell. A run of empty rows is kept as one
    (a stray cell at the bottom of a sheet made a million of them), and none at the end."""
    import pandas

    tables = []
    with pandas.ExcelFile(str(path)) as book:
        for name in book.sheet_names:
            frame = book.parse(name, header=None, dtype=object, keep_default_na=False)
            rows: list[list[str]] = []
            for row in frame.itertuples(index=False, name=None):
                cells = [_cell_text(v) for v in row]
                if any(c.strip() for c in cells) or (rows and any(rows[-1])):
                    rows.append(cells if any(c.strip() for c in cells) else [""] * len(cells))
            while rows and not any(rows[-1]):
                rows.pop()
            tables.append((str(name), _md_table(rows)))
    return tables


def _read_sheet(job: Job) -> None:
    """Read a spreadsheet: one part per sheet ("Sheet Budget"), its cells as a Markdown table (_sheet_tables; markitdown,
    which repairs some workbooks pandas refuses, when that fails).

    For the .xlsx family, a hidden or very hidden sheet says so in its label ("Sheet Old (hidden)") and in
    facts["sheets_hidden"]. The workbook's format is kept too (_workbook_format)."""
    try:
        tables, job.reader = _sheet_tables(job.local), "pandas"
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - pandas and its engines raise many types for odd workbooks
        # Empty cells come as 'NaN' there (signals.blank_cells). Without sheet headings it is one "Text" part.
        text = signals.blank_cells(_markdown_of(job.local))
        found = re.split(r"^## (.+)$", text, flags=re.M)
        tables, job.reader = list(zip(found[1::2], found[2::2])) or [("", text)], "markitdown"
    hidden = {}
    if job.ext in (".xlsx", ".xlsm", ".xltx", ".xltm"):
        try:
            import openpyxl

            wb = openpyxl.load_workbook(str(job.local), read_only=True)
            hidden = {ws.title: ws.sheet_state for ws in wb.worksheets if ws.sheet_state != "visible"}
            wb.close()
        except Exception:  # noqa: BLE001 - visibility is a bonus
            pass
    for name, body in tables:
        name = name.strip()
        note = f" ({hidden[name]})" if name in hidden else ""
        job.add_text(f"Sheet {name}{note}" if name else "Text", body.strip() or "(empty)")
    if hidden:
        job.facts["sheets_hidden"] = hidden
    rows = sum(len(re.findall(r"^\|", body, flags=re.M)) for _name, body in tables)
    job.summary.append(f"{sum(bool(n) for n, _ in tables)} sheets, {rows} table rows")
    _workbook_format(job)


def _workbook_format(job: Job) -> None:
    """How the workbook is formatted, tab by tab (sheet_format.profile): props "workbook" (one JSON value, compared
    between versions by drawing_history.document_events) and the text part "Workbook format". An old .xls is
    converted to .xlsx by LibreOffice first; when that isn't possible the text alone is kept."""
    from . import sheet_format

    source = job.local
    if job.ext not in (".xlsx", ".xlsm", ".xltx", ".xltm"):
        # The tool's key is "soffice" (tools.TOOLS). "libreoffice" raised KeyError here, which the reader's fallback
        # swallowed: every old .xls was then read without its workbook format.
        if job.ext != ".xls" or not tools.available("soffice"):
            return
        try:
            source = _libreoffice(job, job.local, "xlsx")
        except ToolError as error:
            job.warn(f"format not read (LibreOffice couldn't convert it): {error.message}")
            return
    layout = sheet_format.profile(source)
    if layout:
        job.facts["workbook"] = json.dumps(layout, separators=(",", ":"), default=str)
        job.add_text("Workbook format", sheet_format.profile_text(layout))


def _read_slides(job: Job) -> None:
    """Read a presentation with markitdown: one part per slide ("Slide 3"), split at markitdown's slide-number
    comments; one "Text" part when there are none. An old .ppt, .pps or .pot is converted to .pptx by LibreOffice
    first."""
    source = job.local
    if job.ext in (".ppt", ".pps", ".pot"):
        source = _libreoffice(job, job.local, "pptx")
        job.summary.append("converted by LibreOffice")
    text = _markdown_of(source)
    slides = re.split(r"<!-- Slide number: (\d+) -->", text)
    count = 0
    for number, body in zip(slides[1::2], slides[2::2]):
        job.add_text(f"Slide {number}", body.strip())
        count += 1
    if not count:
        job.add_text("Text", text)
    job.summary.insert(0, f"{count} slides")
    job.reader = "markitdown"


def _read_via_pdf(job: Job) -> None:
    """Formats only LibreOffice opens (Visio .vsd, Publisher .pub): to PDF, then read like a PDF (pages "p.N")."""
    produced = _libreoffice(job, job.local, "pdf")
    _read_pdf(job, produced)
    job.summary.append("converted by LibreOffice")
    job.reader = "libreoffice+pdfplumber"


# --- Drawings: ezdxf ------------------------------------------------------------------------------------------------


def _norm_tag(tag: str) -> str:
    """An attribute tag as TITLE_TAGS lists it: upper case, without spaces, underscores, dots, dashes or '#'
    ('Dwg_No.' -> 'DWGNO')."""
    return re.sub(r"[\s_.\-#]", "", tag.upper())


def _layer_of(entity) -> str:
    """An entity's layer; "0" for the few entity types ezdxf keeps without one (RTEXT from Express Tools), which
    would otherwise make the whole drawing fall back to the other reader."""
    try:
        return entity.dxf.get("layer", "0")
    except Exception:  # noqa: BLE001 - ezdxf raises DXFAttributeError for an attribute the type doesn't define
        return "0"


# How AutoCAD's crash-recovery files (name_recover.dwg) start: their first 6 bytes, always the same.
_RECOVER_HEAD = bytes.fromhex("2923be84e16c")


def _read_cad(job: Job) -> None:
    """A drawing: its text per layout, title blocks, block attributes, xrefs and layers; with ODA File Converter also
    every Civil 3D object and its labels; and how the drawing is set up (drawings.profile, compared over time by
    drawing_history.py). A .dwg is converted on its temporary copy (drawings.convert)."""
    from . import drawings

    dxf_path, made_by = job.local, "dxf"
    if job.ext in (".dwg", ".bak", ".sv$"):   # a backup or autosave read as the drawing has no other copy
        with open(job.local, "rb") as f:
            head = f.read(6)
        if not (head.startswith(b"AC") and head[2:3].isdigit()):  # AC1032, AC1027 ... (AC1.50 for the oldest)
            if head == _RECOVER_HEAD:
                raise NotThisFormat("not a DWG file: it starts exactly like the _recover.dwg files AutoCAD leaves after "
                                    "a crash, so it is probably a crash-recovery file saved under the drawing's name; "
                                    "AutoCAD's Recover or Drawing Recovery Manager may open it")
            raise NotThisFormat(f"not a DWG file: it doesn't start like one ({head!r}); probably damaged or a crashed "
                                "save")
    if job.ext != ".dxf":
        dxf_path, made_by = drawings.convert(job.local, job.scratch())
    too_big = dxf_path.stat().st_size * DXF_MEMORY_FACTOR
    from . import memory

    # Loaded whole when the estimate fits MEMORY_SHARE of the physical memory and the memory a reader may use
    # (memory.reader_limit; past it the reader gets a clean MemoryError). A drawing beyond it, or one that runs out of
    # memory anyway, is read as a stream instead (dxfstream: text, title blocks, references, layers, Civil 3D objects
    # by kind; flat memory).
    from . import dxfstream

    if too_big > min(memory.reader_limit() or float("inf"), memory_bytes() * MEMORY_SHARE):
        dxfstream.read(job, dxf_path, made_by)
        return
    import gc

    doc = _load_dxf(job, dxf_path)
    if doc is not None:
        try:
            _read_loaded_cad(job, doc, made_by)
            return
        except MemoryError:
            # Ran out reading the loaded drawing: start again as a stream, from nothing.
            job.sections.clear()
            job.refs.clear()
            job.summary.clear()
            for key in ("cad", "drawing", "title_block", "title_blocks"):
                job.facts.pop(key, None)
    # Out of memory: the half-loaded drawing is let go first (outside the except blocks, whose error would keep it).
    doc = None
    gc.collect()
    dxfstream.read(job, dxf_path, made_by)


# The kinds of file a DWG says it needs (AcDb:FileDepList), as references.py names references.
_NEEDED_KINDS = {"Acad:XRef": "xref", "Acad:Image": "linked image", "Acad:PDF": "PDF underlay",
                 "Acad:DGN": "DGN underlay", "Acad:DWF": "DWF underlay", "Acad:PointCloud": "point cloud"}
_DWG_LABELS = {"title": "Title", "subject": "Subject", "author": "Author", "keywords": "Keywords",
               "comments": "Comments", "last_saved_by": "Last saved by", "revision": "Revision",
               "hyperlink_base": "Hyperlink base", "created": "Created", "modified": "Last saved"}


def _read_dwg_pages(job: Job, why: str) -> bool:
    """When no converter could read a drawing (one that takes more memory to convert than the computer has, or more
    than the fallback accepts): what its own small sections say, read a page at a time (dwgsections: who saved it
    and when, the files it needs, how many kinds of objects it declares), without the drawing itself. The file ends
    `partial`, saying why. False when even those can't be read (another DWG version, or damaged)."""
    from . import dwgsections

    if job.ext not in (".dwg", ".bak", ".sv$"):
        return False
    try:
        found = dwgsections.read_all(job.local)
    except (dwgsections.NotReadable, OSError):
        return False
    props = found.get("properties", {})
    lines = [f"Format: {found['version']} ({found['product']} format)"]
    if found.get("saved_by"):
        lines.append("Saved by: " + "; ".join(found["saved_by"]))
    lines += [f"{label}: {props[key]}" for key, label in _DWG_LABELS.items() if props.get(key)]
    lines += [f"{key}: {value}" for key, value in props.get("custom", {}).items() if value]
    job.add_text("Drawing properties", "\n".join(lines))
    needed = found.get("files", [])
    if needed:
        job.add_text("Files it needs", "\n".join(
            f"{f['kind'].replace('Acad:', '')}: {f['path']}" + (f" (last found at {f['found']})"
                                                                if f["found"] and f["found"] != f["path"] else "")
            for f in needed))
        for f in needed:
            if f["kind"] in _NEEDED_KINDS:
                job.add_ref(_NEEDED_KINDS[f["kind"]], f["path"], "")
    types = found.get("types", [])
    civil = [t for t in types if t.upper().startswith("AECC")]
    if types:
        job.add_text("Object types", f"{len(types)} kinds of objects declared"
                     + (f", {len(civil)} of them Civil 3D's (it was made with Civil 3D)" if civil else "")
                     + ". Which of them it holds, and how many, can only be read from the drawing itself.")
    job.facts["dwg"] = {"version": found["version"], "saved_by": "; ".join(found.get("saved_by", [])),
                        **{k: v for k, v in props.items() if k != "custom"}}
    job.author = props.get("author") or props.get("last_saved_by") or None
    job.summary.append("not converted: its properties" + (" and the files it needs" if needed else "")
                       + " read from its pages")
    job.warn(f"the drawing itself couldn't be read ({why[:400]}); only its properties"
             + (" and the files it needs" if needed else "") + " (analyzer/dwgsections.py)")
    job.reader = "dwg pages"
    return True


def _load_dxf(job: Job, dxf_path: Path):
    """The DXF loaded whole by ezdxf (in recover mode when damaged), or None when it runs out of memory loading."""
    import ezdxf
    from ezdxf import recover

    try:
        try:
            return ezdxf.readfile(str(dxf_path))
        except ezdxf.DXFStructureError:
            doc, auditor = recover.readfile(str(dxf_path))
            if auditor.has_errors:
                job.warn(f"drawing damaged; read in recover mode ({len(auditor.errors)} errors)")
            return doc
    except MemoryError:
        return None


def dimension_value(measured) -> str:
    """A dimension's measurement as text, to 4 decimals ("" when there is none): 12345.678 stays 12345.678.

    >>> dimension_value(12345.678), dimension_value(60.0), dimension_value(None)
    ('12345.678', '60', '')
    """
    return f"{round(measured, 4):.12g}" if isinstance(measured, (int, float)) else ""


def _read_loaded_cad(job: Job, doc, made_by: str) -> None:
    """_read_cad's work on a drawing loaded whole: text per layout, title blocks, text in blocks, references, Civil 3D
    objects and labels, the drawing setup, layers."""
    from . import drawings

    def text_of(e) -> str | None:
        """The readable text of one entity: a TEXT's or MTEXT's plain text, a dimension's text (as drawn; without its
        drawing, its override with '<>' replaced by the measurement, else the measurement), a multileader's text. None
        for other entities, and for one that can't be read."""
        kind = e.dxftype()
        try:
            if kind == "TEXT":
                return e.plain_text()
            if kind == "MTEXT":
                return e.plain_text()
            if kind == "DIMENSION":
                shown = " ".join(drawn_in(e))
                if shown:
                    return shown
                override = (e.dxf.get("text") or "").strip()
                measured = dimension_value(e.get_measurement() if hasattr(e, "get_measurement") else None)
                return override.replace("<>", measured) if override and override != "<>" else measured or None
            if kind in ("MULTILEADER", "MLEADER"):
                ctx = getattr(e, "context", None)
                mtext = getattr(ctx, "mtext", None)
                if mtext is not None:
                    from ezdxf.tools.text import plain_mtext

                    return plain_mtext(mtext.default_content)
        except Exception:  # noqa: BLE001 - one odd entity mustn't stop the drawing
            return None
        return None

    def drawn_in(e) -> list[str]:
        """The texts in the hidden block AutoCAD draws a dimension (*D12) or a table (*T3) with: what the sheet shows, a
        dimension with its units and scale factor (60', where the drawing measures 1.5), a table cell by cell."""
        block = doc.blocks.get(e.dxf.get("geometry") or "")
        texts = [text_of(x) for x in block if x.dxftype() in ("TEXT", "MTEXT")] if block is not None else []
        return [" ".join(t.split()) for t in texts if t and t.strip()]

    def lines_of(e) -> list[str]:
        """The entity's text as lines: one for each cell of a table, one for anything else with text."""
        if e.dxftype() == "ACAD_TABLE":
            return drawn_in(e)
        t = text_of(e)
        return [" ".join(t.split())] if t and t.strip() else []

    layer_counts: Counter = Counter()
    total = 0
    layouts = []
    title_blocks = {}
    for layout in doc.layouts:
        name = layout.name
        lines, attrs = [], []
        for e in layout:
            total += 1
            layer_counts[_layer_of(e)] += 1
            lines += lines_of(e)
            if e.dxftype() == "INSERT":
                fields = {}
                for a in getattr(e, "attribs", []):
                    value = " ".join((a.dxf.get("text") or "").split())
                    if value:
                        attrs.append(f"{e.dxf.name} / {a.dxf.tag}: {value}")
                        key = TITLE_TAGS.get(_norm_tag(a.dxf.tag))
                        if key:
                            fields.setdefault(key, value)
                if len(fields) >= 2 and name not in title_blocks:
                    title_blocks[name] = fields
        if not lines and not attrs:
            continue
        body = "\n".join(lines)
        if attrs:
            body += ("\n\n" if body else "") + "Block attributes:\n" + "\n".join(attrs)
        layouts.append(name)
        job.add_text("Model" if name.lower() == "model" else f"Layout {name}", body)
        if name in title_blocks:
            job.add_text(f"Title block {name}", "\n".join(f"{k}: {v}" for k, v in title_blocks[name].items()))

    # Text that lives inside block definitions (title-block labels, standard notes), once each.
    block_text = []
    for block in doc.blocks:
        if block.name.startswith("*") or block.block_record.is_xref:
            continue
        for e in block:
            block_text += [f"{block.name}: {line}" for line in lines_of(e)]
    if block_text:
        job.add_text("Text in blocks", "\n".join(dict.fromkeys(block_text)))

    # References: xrefs, raster images, PDF/DWF/DGN underlays.
    for block in doc.blocks:
        if block.block_record.is_xref:
            path = block.block.dxf.get("xref_path", "")
            if path:
                job.add_ref("xref", path, block.name)
    for obj in doc.objects:
        kind = obj.dxftype()
        if kind in dxftext.LINKED_FILES:
            name = obj.dxf.get("name", "") if kind != "IMAGEDEF" else ""
            job.add_ref(dxftext.LINKED_FILES[kind], obj.dxf.get("filename", ""), name)

    # Civil 3D objects: kept by ODA File Converter as proxies with their pictures, read here with their labels.
    # Older CADCraft drops them, and then only the CLASSES section says which kinds the drawing has; CADCraft 0.14 keeps
    # them with empty pictures, so they are counted and reported as unread.
    civil = drawings.read_civil(doc)
    if civil["objects"]:
        objects_text, labels_text = drawings.civil_text(civil)
        job.add_text("Civil 3D objects", objects_text)
        if labels_text:
            job.add_text("Civil 3D labels", labels_text)
        if civil["unread"]:
            job.warn(f"{civil['unread']} Civil 3D objects' pictures couldn't be read")
        biggest = sorted(civil["objects"].items(), key=lambda kv: -kv[1])[:4]
        job.summary.append(f"{sum(civil['objects'].values()):,} Civil 3D objects ("
                           + ", ".join(f"{drawings.civil_name(k)} {n:,}" for k, n in biggest) + ")")
        # How the section views are annotated (sections.py): props "sections" (one JSON value) and a text part.
        if civil["objects"].get(sections.SECTION_VIEW):
            try:
                found = sections.read(doc)
            except Exception as error:  # noqa: BLE001 - the drawing is still read without its section records
                job.warn(f"section views not read: {type(error).__name__}: {error}"[:300])
                found = None
            if found:
                job.facts["sections"] = json.dumps(found, separators=(",", ":"), default=str)
                job.add_text("Section views", sections.text(found))
    elif made_by == "cadcraft":
        # Older CADCraft drops Civil 3D objects; the CLASSES section still counts them (with Civil 3D's style records,
        # which every Civil 3D drawing has, so this is only said when the objects themselves couldn't be read).
        custom = {c.dxf.name: c.dxf.get("instance_count", 0) for c in doc.classes if c.dxf.name.startswith("AECC")}
        listed = {k: v for k, v in custom.items() if v}
        if listed:
            job.facts["cad"] = {"civil3d_objects": ", ".join(f"{k} {v}" for k, v in sorted(listed.items()))}
            job.summary.append("has Civil 3D objects (install ODA File Converter to read them)")
    setup = drawings.profile(doc, civil if civil["objects"] else None)
    # One JSON value (props key "drawing"): flattened, a profile would be thousands of rows per drawing.
    job.facts["drawing"] = json.dumps(setup, separators=(",", ":"), default=str)
    job.add_text("Drawing setup", drawings.profile_text(setup))
    job.add_text("Layers", "\n".join(f"{name}: {n}" for name, n in layer_counts.most_common()))
    if len(title_blocks) == 1:
        job.facts["title_block"] = next(iter(title_blocks.values()))
    elif title_blocks:
        job.facts["title_blocks"] = title_blocks
    summary = [f"{total} objects", f"{len(layouts)} layouts with text", f"{len(layer_counts)} layers"]
    job.summary[:0] = summary
    job.reader = "oda+ezdxf" if made_by == "oda" else "ezdxf"


# --- Civil formats --------------------------------------------------------------------------------------------------


def station(value: float) -> str:
    """The suite's station format: 1250.0 -> '12+50', 1250.25 -> '12+50.25' (decimals only when they matter)."""
    sign = "-" if value < 0 else ""
    value = round(abs(value), 2)
    hundreds, rest = int(value // 100), value % 100
    return f"{sign}{hundreds}+{rest:05.2f}" if round(rest, 2) != int(rest) else f"{sign}{hundreds}+{int(rest):02d}"


def _local(tag: str) -> str:
    """An XML tag without its namespace ('{http://www.landxml.org/schema/LandXML-1.2}Surface' -> 'Surface')."""
    return tag.rsplit("}", 1)[-1]


# The most points of a LandXML listed in its "Points" part (they are all counted); more is a survey database, not text.
MAX_POINT_ROWS = 20_000


LANDXML_FULL_BYTES = 200 * 1024 * 1024   # bigger LandXML files get the summary pass (_landxml_summary)
NAMED = ("Surface", "Alignment", "Profile", "ProfAlign", "CgPoints", "PipeNetwork", "Contours", "Parcel", "Feature",
         "PlanFeature")


def _landxml_summary(job: Job) -> None:
    """A huge LandXML file (contours or a surface exported from TBC, 1-2 GB): read as a stream that keeps no text, so
    memory stays flat whatever one element holds (a contour keeps all its points in one string). Units, coordinate
    system, how many of each element there are and the names of surfaces, alignments, profiles, point groups and
    contours; the coordinates aren't kept."""
    from xml.parsers import expat

    counts: Counter = Counter()
    names: dict[str, list[str]] = {}
    found: dict[str, dict] = {}
    data = [0]

    def start(tag, attrs):
        """At each element: count it, and keep the units, the coordinate system and the names of named elements
        (surfaces, alignments..., at most 200 of each kind)."""
        local = tag.rsplit(":", 1)[-1].rsplit("}", 1)[-1]
        counts[local] += 1
        if local in ("Imperial", "Metric"):
            found["units"] = {k: v for k, v in attrs.items() if k.endswith("Unit")} | {"system": local}
        elif local == "CoordinateSystem":
            found["crs"] = {k: v for k, v in attrs.items() if v}
        elif local in NAMED and attrs.get("name") and len(names.setdefault(local, [])) < 200:
            names[local].append(attrs["name"])

    def characters(text):
        """Count the characters of text without keeping them."""
        data[0] += len(text)

    parser = expat.ParserCreate()
    parser.StartElementHandler = start
    parser.CharacterDataHandler = characters
    parser.buffer_text = False
    with open(job.local, "rb") as f:
        while chunk := f.read(4 * 1024 * 1024):
            parser.Parse(chunk, False)
    parser.Parse(b"", True)
    lines = [f"LandXML, {job.local.stat().st_size / 1024**2:,.0f} MB (summarized: the coordinates aren't kept)."]
    if found.get("units"):
        lines.append("Units: " + ", ".join(f"{k} {v}" for k, v in found["units"].items()))
    if found.get("crs"):
        lines.append("Coordinate system: " + ", ".join(f"{k} {v}" for k, v in found["crs"].items()))
    for tag, listed in names.items():
        lines.append(f"{tag} ({counts[tag]:,}): " + ", ".join(listed[:40]) + (" ..." if len(listed) > 40 else ""))
    lines.append("Elements: " + ", ".join(f"{tag} {n:,}" for tag, n in counts.most_common(15)))
    job.facts["landxml"] = {"elements": dict(counts.most_common(30)), "names": {k: v[:40] for k, v in names.items()},
                            **found}
    job.add_text("LandXML summary", "\n".join(lines))
    job.summary.append("LandXML (summarized): " + ", ".join(f"{counts[t]:,} {t.lower()}" for t in NAMED if counts[t])[:200])
    job.reader = "landxml summary"


def _read_landxml(job: Job) -> None:
    """LandXML: a summary in Markdown plus parts for points, structures and pipes. Big files (surfaces of many GB) are
    streamed in constant memory: every element read as a whole is cleared and taken off its parent, and the points
    table keeps the first MAX_POINT_ROWS points (all are counted). Over LANDXML_FULL_BYTES the summary pass is used
    instead (_landxml_summary): one element can hold more text than fits in memory."""
    if job.local.stat().st_size > LANDXML_FULL_BYTES:
        return _landxml_summary(job)
    summary, points, structs, pipes = [], [], [], []
    surfaces, alignments, profiles = [], [], []
    units, crs = {}, {}
    current_surface = None
    point_count = 0
    open_elements = []   # the elements started and not ended yet, outermost first
    for event, el in ElementTree.iterparse(str(job.local), events=("start", "end")):
        tag = _local(el.tag)
        if event == "start":
            open_elements.append(el)
            if tag == "Surface":
                current_surface = {"name": el.get("name", "?"), "points": 0, "faces": 0, "zmin": None, "zmax": None}
            continue
        if tag in ("Imperial", "Metric"):
            units = {k: v for k, v in el.attrib.items() if k in ("linearUnit", "areaUnit", "volumeUnit", "angularUnit")}
            units["system"] = tag
        elif tag == "CoordinateSystem":
            crs = {k: v for k, v in el.attrib.items() if v}
        elif tag == "P" and current_surface is not None:
            current_surface["points"] += 1
            parts = (el.text or "").split()
            if len(parts) >= 3:
                try:
                    z = float(parts[2])
                    current_surface["zmin"] = z if current_surface["zmin"] is None else min(current_surface["zmin"], z)
                    current_surface["zmax"] = z if current_surface["zmax"] is None else max(current_surface["zmax"], z)
                except ValueError:
                    pass
        elif tag == "F" and current_surface is not None:
            current_surface["faces"] += 1
        elif tag == "Surface" and current_surface is not None:
            surfaces.append(current_surface)
            current_surface = None
        elif tag == "Alignment":
            start = float(el.get("staStart", "0") or 0)
            length = float(el.get("length", "0") or 0)
            equations = sum(_local(c.tag) == "StaEquation" for c in el)
            alignments.append(f"{el.get('name', '?')}: {station(start)} to {station(start + length)} ({length:.2f})"
                              + (f"; has {equations} station equation{'s' if equations > 1 else ''}, not applied here, "
                                 "so stations past the first differ" if equations else ""))
        elif tag == "ProfAlign":
            pvis = [c for c in el if _local(c.tag) in ("PVI", "ParaCurve", "CircCurve")]
            profiles.append(f"{el.get('name', '?')}: {len(pvis)} PVIs/curves")
        elif tag == "Struct":
            inverts = [f"{i.get('flowDir', '')} {i.get('elev', '')}".strip() for i in el if _local(i.tag) == "Invert"]
            structs.append([el.get("name", "?"), el.get("elevRim", ""), el.get("elevSump", ""), "; ".join(inverts)])
        elif tag == "Pipe":
            size = next((c.get("diameter") or c.get("span") for c in el if _local(c.tag) in ("CircPipe", "EggPipe",
                                                                                            "ElliPipe", "RectPipe")), "")
            pipes.append([el.get("name", "?"), el.get("refStart", ""), el.get("refEnd", ""), size or "",
                          el.get("slope", ""), el.get("length", "")])
        elif tag == "CgPoint":
            point_count += 1
            if len(points) < MAX_POINT_ROWS:
                coords = (el.text or "").split()
                points.append([el.get("name", el.get("pntRef", "")), *(coords + ["", "", ""])[:3], el.get("code", "")])
        open_elements.pop()
        # Free memory as the file streams by, but only once an element has been read as a whole: clearing a child
        # (an Invert, a CircPipe) as soon as it ends would lose it before its parent (Struct, Pipe) is read. It is
        # also taken off its parent: a cleared but attached element still costs memory, and a surface has hundreds of
        # millions of them. (The parser reads ahead, so later siblings may already be attached; elements are removed
        # in order, so this one is at or near the front.)
        if tag in ("P", "F", "Surface", "Alignment", "ProfAlign", "Struct", "Pipe", "CgPoint"):
            el.clear()
            if open_elements:
                try:
                    open_elements[-1].remove(el)
                except ValueError:
                    pass
    if units:
        summary.append("Units: " + ", ".join(f"{k} {v}" for k, v in units.items()))
    if crs:
        summary.append("Coordinate system: " + ", ".join(f"{k} {v}" for k, v in crs.items()))
    if alignments:
        summary.append("Alignments:\n" + "\n".join(f"- {a}" for a in alignments))
    if profiles:
        summary.append("Profiles:\n" + "\n".join(f"- {p}" for p in profiles))
    for s in surfaces:
        rng = f", elevations {s['zmin']:g} to {s['zmax']:g}" if s["zmin"] is not None else ""
        summary.append(f"Surface {s['name']}: {s['points']:,} points, {s['faces']:,} faces{rng}")
    job.add_text("LandXML", "\n\n".join(summary) or "(no alignments, surfaces, networks or points)")
    if structs:
        job.add_text("Structures", _md_table([["Structure", "Rim", "Sump", "Inverts"], *structs]))
    if pipes:
        job.add_text("Pipes", _md_table([["Pipe", "From", "To", "Size", "Slope", "Length"], *pipes]))
    if points:
        job.add_text("Points", _md_table([["Point", "Northing", "Easting", "Elevation", "Code"], *points]))
        if point_count > len(points):
            job.warn(f"only the first {len(points):,} of {point_count:,} points are listed")
    job.facts["landxml"] = {"units": units, "coordinate_system": crs, "alignments": alignments,
                            "surfaces": {s["name"]: f"{s['points']} points" for s in surfaces},
                            "structures": len(structs), "pipes": len(pipes), "points": point_count}
    job.summary.append(", ".join(x for x in (f"{len(alignments)} alignments" if alignments else "",
                                             f"{len(surfaces)} surfaces" if surfaces else "",
                                             f"{len(structs)} structures" if structs else "",
                                             f"{len(pipes)} pipes" if pipes else "",
                                             f"{point_count} points" if point_count else "") if x) or "LandXML")
    job.reader = "landxml"


def _read_jobxml(job: Job) -> None:
    """Trimble JobXML (.jxl): job name and date, coordinate system, instruments, reduced points, observation count."""
    tree = ElementTree.parse(str(job.local))
    root = tree.getroot()
    info = [f"Job: {root.get('jobName', '?')}", f"Created: {root.get('TimeStamp', '?')}"]
    crs = []
    for el in root.iter():
        tag = _local(el.tag)
        if tag in ("SystemName", "ZoneName", "DatumName") and (el.text or "").strip():
            crs.append(f"{tag[:-4].lower()} {el.text.strip()}")
    if crs:
        info.append("Coordinate system: " + ", ".join(dict.fromkeys(crs)))
    instruments = []
    for el in root.iter():
        if _local(el.tag) == "InstrumentRecord":
            fields = {_local(c.tag): (c.text or "").strip() for c in el}
            instruments.append(" ".join(v for k, v in fields.items() if k in ("Type", "Model", "Serial") and v))
    if instruments:
        info.append("Instruments: " + "; ".join(dict.fromkeys(i for i in instruments if i)))
    observations = sum(1 for el in root.iter() if _local(el.tag) == "PointRecord")
    points = []
    for el in root.iter():
        if _local(el.tag) != "Point" or not any(_local(c.tag) == "Grid" for c in el):
            continue
        fields = {_local(c.tag): c for c in el}
        grid = {_local(c.tag): (c.text or "").strip() for c in fields["Grid"]}
        points.append([(fields.get("Name").text or "").strip() if "Name" in fields else "",
                       grid.get("North", ""), grid.get("East", ""), grid.get("Elevation", ""),
                       (fields.get("Code").text or "").strip() if "Code" in fields and fields["Code"].text else ""])
    info.append(f"Observations: {observations}")
    job.add_text("JobXML", "\n".join(info))
    if points:
        job.add_text("Points", _md_table([["Point", "North", "East", "Elevation", "Code"], *points]))
    job.facts["jobxml"] = {"job": root.get("jobName"), "coordinate_system": ", ".join(dict.fromkeys(crs)),
                           "points": len(points), "observations": observations}
    job.doc_date = root.get("TimeStamp") or None
    job.summary.append(f"{len(points)} points, {observations} observations")
    job.reader = "jobxml"


_NUMBER = re.compile(r"^-?\d+(?:\.\d+)?$")


def point_rows(text: str) -> list[list[str]] | None:
    """The rows of a PNEZD / PENZD point file (point, northing, easting, elevation, description), or None when the
    text isn't one: at least 5 lines, and 80% of them `name` + 3 numbers (+ optional description)."""
    lines = [l for l in text.splitlines() if l.strip()]
    if len(lines) < 5:
        return None
    delim = "," if text.count(",") >= len(lines) else None
    rows, good = [], 0
    for line in lines:
        parts = next(csv.reader([line])) if delim else line.split()
        parts = [p.strip() for p in parts]
        if len(parts) >= 4 and all(_NUMBER.match(p) for p in parts[1:4]):
            good += 1
            rows.append(parts[:4] + [" ".join(parts[4:])])
    return rows if good >= 0.8 * len(lines) else None


BIG_TABLE_BYTES = 5 * 1024 * 1024   # a numeric table (point cloud as XYZ, scan export) bigger than this is summarized
SAMPLE_LINES = 200


def _numeric_table(job: Job) -> bool:
    """A big text file that is a table of numbers (X,Y,Z[,class...] from a scan or drone survey, a grid of points):
    summarized instead of stored, since its text is millions of coordinates. The whole file is read as a stream:
    rows, columns, each numeric column's minimum and maximum (the extents), and its first SAMPLE_LINES lines.
    False (nothing done) when it isn't one."""
    if job.local.stat().st_size <= BIG_TABLE_BYTES:
        return False
    with open(job.local, "r", encoding="utf-8", errors="replace") as f:
        head = [f.readline() for _ in range(50)]
        lines = [l for l in head if l.strip()]
        if len(lines) < 20:
            return False
        delim = "," if sum(l.count(",") for l in lines) >= len(lines) else (";" if sum(l.count(";") for l in lines)
                                                                             >= len(lines) else None)
        split = (lambda l: l.strip().split(delim)) if delim else (lambda l: l.split())
        body = lines[1:] if not all(_NUMBER.match(p.strip()) for p in split(lines[0]) if p.strip()) else lines
        if sum(1 for l in body if all(_NUMBER.match(p.strip()) for p in split(l) if p.strip())) < 0.9 * len(body):
            return False
        header = [] if body is lines else [p.strip() for p in split(lines[0])]
        sample = [l.rstrip("\n") for l in lines[:SAMPLE_LINES]]
        rows, low, high = 0, {}, {}
        f.seek(0)
        for number, line in enumerate(f):
            if number == 0 and header:
                continue
            parts = split(line)
            if not parts or not parts[0].strip():
                continue
            rows += 1
            if len(sample) < SAMPLE_LINES:
                sample.append(line.rstrip("\n"))
            for i, part in enumerate(parts[:12]):
                try:
                    value = float(part)
                except ValueError:
                    continue
                if i not in low or value < low[i]:
                    low[i] = value
                if i not in high or value > high[i]:
                    high[i] = value
    names = header or [f"column {i + 1}" for i in range(max(low, default=-1) + 1)]
    def show(value: float) -> str:
        """A number with at most 3 decimals and no trailing zeros (12.500 -> '12.5', 10.0 -> '10')."""
        return f"{value:.3f}".rstrip("0").rstrip(".")

    ranges = {names[i] if i < len(names) else f"column {i + 1}": f"{show(low[i])} to {show(high[i])}" for i in sorted(low)}
    job.facts["table"] = {"rows": rows, "columns": len(names), "ranges": ranges}
    job.add_text("Table summary", f"{rows:,} rows of numbers, columns {', '.join(names)}.\n"
                 + "\n".join(f"{k}: {v}" for k, v in ranges.items()) + "\n(The rows aren't stored; the file is the source.)")
    job.add_text("First lines", "\n".join(sample[:SAMPLE_LINES]))
    job.summary.append(f"table of {rows:,} rows ({', '.join(names[:4])}), summarized")
    job.reader = "numeric table"
    return True


def _read_text(job: Job) -> None:
    """Text files: LandXML and JobXML go to their readers, whatever the file is called (TBC keeps the field jobs it
    imports as files with no extension in a project's InternalData folder); point files get a summary; the rest is
    plain text."""
    with open(job.local, "rb") as f:
        head = f.read(4096).decode("utf-8", errors="replace")
    if "<LandXML" in head:
        return _read_landxml(job)
    if "<JOBFile" in head:
        return _read_jobxml(job)
    if _numeric_table(job):
        return
    extract.handle_text(job)
    if job.ext in (".csv", ".txt", ".pts", ".pnt", ".xyz", ".asc", ".prn") and job.sections:
        rows = point_rows(job.sections[-1][1])
        if rows:
            n = [float(r[1]) for r in rows]
            e = [float(r[2]) for r in rows]
            z = [float(r[3]) for r in rows]
            codes = Counter(r[4].split()[0] for r in rows if r[4])
            job.facts["points"] = {"count": len(rows), "northing": f"{min(n):g} to {max(n):g}",
                                   "easting": f"{min(e):g} to {max(e):g}", "elevation": f"{min(z):g} to {max(z):g}",
                                   "codes": dict(codes.most_common(20))}
            job.add_text("Point file summary", f"{len(rows)} points (point, northing, easting, elevation, code). "
                         f"Northing {min(n):g} to {max(n):g}, easting {min(e):g} to {max(e):g}, "
                         f"elevation {min(z):g} to {max(z):g}. Codes: "
                         + ", ".join(f"{c} {k}" for c, k in codes.most_common(20)))
            job.summary.append(f"point file, {len(rows)} points")
            job.reader = "points"


from .survey_formats import HANDLERS as _SURVEY_HANDLERS  # noqa: E402

HANDLERS = {
    **_SURVEY_HANDLERS,
    "word": _with_fallback(_read_word, extract.handle_word, "pandoc"),
    "pdf": _with_fallback(_read_pdf, extract.handle_pdf, "pdfplumber"),
    "sheet": _with_fallback(_read_sheet, extract.handle_sheet, "pandas / markitdown"),
    "slides": _with_fallback(_read_slides, extract.handle_slides, "markitdown"),
    "visio": lambda job: (_with_fallback(_read_via_pdf, None, "libreoffice")(job) if job.ext == ".vsd"
                          else extract.handle_visio(job)),
    "publisher": _with_fallback(_read_via_pdf, None, "libreoffice"),
    "cad": _with_fallback(_read_cad, extract.handle_cad, "ezdxf", last_resort=_read_dwg_pages),
    "landxml": _with_fallback(_read_landxml, extract.handle_text, "landxml"),
    "jobxml": _with_fallback(_read_jobxml, extract.handle_text, "jobxml"),
    "text": _with_fallback(_read_text, extract.handle_text, "text"),
}
