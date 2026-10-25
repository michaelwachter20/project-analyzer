"""One handler per kind of file. Each reads `job.local` and fills in the job's text, facts and children."""

from __future__ import annotations

import html
import json
import re
import shutil
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

from . import dxftext, tools
from .job import Child, Job, PasswordProtected, Skip
from .tools import ToolError

MAX_TEXT_BYTES = 50 * 1024 * 1024
MAX_SHEET_ROWS_IN_TEXT = 2000
OCR_MIN_CHARS_PER_PAGE = 30


def _json(stdout: str) -> dict:
    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        return {}


def _check_password(error: ToolError) -> None:
    if error.password_protected:
        raise PasswordProtected(error.message) from error


# --- Word, RTF, ODT: WordCraft ----------------------------------------------------------------------------------------


def handle_word(job: Job) -> None:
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
    job.author = props.get("creator") or props.get("lastModifiedBy") or None
    job.doc_date = props.get("created") or props.get("modified") or None

    text = tools.run("wordcraft", ["text", path], timeout=300).stdout
    has_markup = bool(info.get("comments")) or bool(info.get("trackChanges"))
    if has_markup:
        # The markup view keeps the text and adds the comments and tracked changes.
        markup = job.out / "markup.md"
        try:
            tools.run("wordcraft", ["convert", path, str(markup), "--markup"], timeout=300)
            text = markup.read_text(encoding="utf-8", errors="replace")
            job.summary.append("comments/tracked changes included")
        except ToolError as error:
            job.warn(f"markup view failed: {error.message}")

    props_lines = [f"{k}: {v}" for k, v in props.items() if v not in ("", None)]
    job.add_text("Document properties", "\n".join(props_lines))
    job.add_text("Text", text)
    job.summary.insert(0, f"{info.get('pages', '?')} pages, {info.get('words', '?')} words")
    if info.get("comments"):
        job.summary.append(f"{info['comments']} comments")


# --- PDF: PdfCraft, with OCR for scanned pages ------------------------------------------------------------------------


def handle_pdf(job: Job) -> None:
    path = str(job.local)
    try:
        info = _json(tools.run("pdfcraft", ["info", path], timeout=300).stdout)
    except ToolError as error:
        _check_password(error)
        raise
    job.facts["info"] = info
    pages = int(info.get("pages") or 0)
    job.author = info.get("author") or None
    for key in ("title", "author", "creator", "producer", "creation_date", "mod_date"):
        if info.get(key):
            job.facts[key] = info[key]

    try:
        text = tools.run("pdfcraft", ["text", path], timeout=120 + 2 * pages).stdout
    except ToolError as error:
        _check_password(error)
        raise
    page_texts = text.split("\f")
    thin = [i for i, t in enumerate(page_texts[:pages or None]) if len(t.strip()) < OCR_MIN_CHARS_PER_PAGE]
    ocr_used = False
    if thin:
        # Pages with (almost) no text are scans or pictures. OCR only fills in pages without a text layer.
        out_dir = job.scratch() / "ocr"
        try:
            tools.run(
                "pdfcraft",
                ["batch", path, "--steps", "ocr", "--out-dir", str(out_dir)],
                timeout=120 + 20 * max(pages, 1),
            )
            produced = next(out_dir.glob("*.pdf"), None)
            if produced:
                text = tools.run("pdfcraft", ["text", str(produced)], timeout=120 + 2 * pages).stdout
                page_texts = text.split("\f")
                ocr_used = True
        except ToolError as error:
            job.warn(f"OCR failed on {len(thin)} scanned pages: {error.message}")

    body = "\n\n".join(f"--- Page {i + 1} ---\n{t.strip()}" for i, t in enumerate(page_texts) if t.strip())
    meta_lines = [f"{k}: {job.facts[k]}" for k in ("title", "author", "creator", "producer") if k in job.facts]
    job.add_text("Document properties", "\n".join(meta_lines))
    job.add_text("Text" + (" (scanned pages read with OCR)" if ocr_used else ""), body)
    job.summary.append(f"{pages} pages")
    if ocr_used:
        job.summary.append(f"OCR on {len(thin)} pages")
    elif thin and len(thin) == pages:
        job.summary.append("no readable text")
    if info.get("attachments"):
        job.warn(f"has {info['attachments']} embedded attachments that were not extracted")
    if info.get("acroform_fields") or info.get("fields"):
        job.summary.append("form")

    # Black boxes drawn over text that is still there underneath.
    try:
        tools.run("pdfcraft", ["audit", path], timeout=120 + pages)
    except ToolError as error:
        if "findings" in error.message:
            job.warn(f"possible fake redactions (text still readable under black boxes): {error.message[:500]}")
            job.summary.append("FAKE REDACTIONS?")


# --- Spreadsheets: GridCraft ------------------------------------------------------------------------------------------


def handle_sheet(job: Job) -> None:
    path = str(job.local)
    try:
        info = _json(tools.run("gridcraft", ["info", path, "--json"], timeout=300).stdout)
    except ToolError as error:
        _check_password(error)
        raise
    job.facts["info"] = info
    sheets = info.get("sheets") or []
    sheet_dir = job.out / "sheets"
    total_rows = 0
    for index, sheet in enumerate(sheets, start=1):
        name = sheet.get("name") or f"Sheet{index}"
        try:
            csv_text = tools.run("gridcraft", ["cat", path, "--sheet", name, "--csv"], timeout=600).stdout
        except ToolError as error:
            job.warn(f"sheet '{name}' could not be read: {error.message}")
            continue
        sheet_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)[:60]
        (sheet_dir / f"{index:02d}_{safe}.csv").write_text(csv_text, encoding="utf-8")
        rows = csv_text.splitlines()
        total_rows += len(rows)
        notes = []
        if sheet.get("visibility") and sheet["visibility"] != "Visible":
            notes.append(sheet["visibility"].lower())
        if sheet.get("comments"):
            notes.append(f"{sheet['comments']} comments")
        if sheet.get("charts"):
            notes.append(f"{len(sheet['charts'])} charts")
        title = f"Sheet '{name}' (range {sheet.get('usedRange', '?')}{', ' + ', '.join(notes) if notes else ''})"
        if len(rows) > MAX_SHEET_ROWS_IN_TEXT:
            shown = "\n".join(rows[:MAX_SHEET_ROWS_IN_TEXT])
            shown += f"\n... {len(rows) - MAX_SHEET_ROWS_IN_TEXT} more rows in sheets/{index:02d}_{safe}.csv"
            job.add_text(title, shown)
        else:
            job.add_text(title, csv_text)
    if info.get("names"):
        job.add_text("Named ranges", json.dumps(info["names"], indent=1))
    job.summary.append(f"{len(sheets)} sheets, {total_rows} rows")


# --- Drawings: CADCraft (info + picture), words read from a DXF copy ---------------------------------------------------


def handle_cad(job: Job) -> None:
    path = str(job.local)
    try:
        info = _json(tools.run("cadcraft", ["info", path], timeout=600).stdout)
    except ToolError as error:
        _check_password(error)
        raise
    for key in ("selection", "undo", "view", "dirty", "blockEditor"):
        info.pop(key, None)
    job.facts["info"] = info

    try:
        tools.run("cadcraft", ["convert", path, str(job.out / "preview.png"), "--view", "extents"], timeout=600)
    except ToolError as error:
        job.warn(f"picture of the drawing failed: {error.message}")

    # External references, as saved in the drawing (often the original project's drive): Reference Manager.
    xref_lines = []
    try:
        listing = tools.run("cadcraft", ["run", path, "--cmd", "xref {}"], timeout=600, cwd=str(job.local.parent)).stdout
        first = next((l for l in listing.splitlines() if l.strip().startswith("{")), "")
        for x in (_json(first).get("xrefs") or []):
            if x.get("path"):
                job.add_ref("xref", x["path"], x.get("name") or "")
                xref_lines.append(f"{x.get('name')}: {x['path']} ({x.get('type', '')})")
    except ToolError as error:
        job.warn(f"external references could not be listed: {error.message}")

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
        names = [l.get("name", str(l)) if isinstance(l, dict) else str(l) for l in layouts]
        lines.append("Layouts (sheets): " + ", ".join(names))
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
            for kind, ref_path, name in parsed.references:
                job.add_ref(kind, ref_path, name)
            job.add_text("Drawing contents", dxftext.describe(parsed))
        except (ValueError, OSError) as error:
            job.warn(f"reading the drawing's text failed: {error}")
    job.summary.append(f"{info.get('entityCount', '?')} objects, {texts} text items, {len(layouts)} layouts")
    if has_skipped:
        job.summary.append("has unread custom objects")


# --- PowerPoint and Visio (Office Open XML, read directly) -------------------------------------------------------------

_NS_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def _core_properties(zf: zipfile.ZipFile, job: Job) -> None:
    try:
        root = ElementTree.fromstring(zf.read("docProps/core.xml"))
    except (KeyError, ElementTree.ParseError):
        return
    props = {}
    for el in root:
        tag = el.tag.split("}")[-1]
        if el.text and el.text.strip():
            props[tag] = el.text.strip()
    job.facts["properties"] = props
    job.author = props.get("creator") or props.get("lastModifiedBy")
    job.doc_date = props.get("created") or props.get("modified")
    job.add_text("Document properties", "\n".join(f"{k}: {v}" for k, v in props.items()))


def _numbered(names: list[str], pattern: str) -> list[str]:
    found = [(int(m.group(1)), n) for n in names if (m := re.fullmatch(pattern, n))]
    return [n for _, n in sorted(found)]


def _drawingml_text(xml: bytes) -> str:
    root = ElementTree.fromstring(xml)
    paragraphs = []
    for p in root.iter(f"{_NS_A}p"):
        line = "".join(t.text or "" for t in p.iter(f"{_NS_A}t"))
        if line.strip():
            paragraphs.append(line)
    return "\n".join(paragraphs)


def handle_slides(job: Job) -> None:
    try:
        zf = zipfile.ZipFile(job.local)
    except zipfile.BadZipFile as error:
        raise PasswordProtected("not a readable PowerPoint file (possibly password protected)") from error
    with zf:
        _core_properties(zf, job)
        names = zf.namelist()
        slides = _numbered(names, r"ppt/slides/slide(\d+)\.xml")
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
    with zipfile.ZipFile(job.local) as zf:
        _core_properties(zf, job)
        pages = _numbered(zf.namelist(), r"visio/pages/page(\d+)\.xml")
        for number, page in enumerate(pages, start=1):
            root = ElementTree.fromstring(zf.read(page))
            texts = ["".join(el.itertext()).strip() for el in root.iter() if el.tag.endswith("}Text")]
            job.add_text(f"Page {number}", "\n".join(t for t in texts if t))
    job.summary.append(f"{len(pages)} pages")


# --- Images: details, a preview, and OCR for any writing in them ------------------------------------------------------


def _gps(value) -> str | None:
    try:
        def deg(parts, ref):
            d, m, s = (float(x) for x in parts)
            v = d + m / 60 + s / 3600
            return -v if ref in ("S", "W") else v

        lat = deg(value[2], value[1])
        lon = deg(value[4], value[3])
        return f"{lat:.6f}, {lon:.6f}"
    except Exception:  # noqa: BLE001 - malformed EXIF is common
        return None


def handle_image(job: Job) -> None:
    width = height = 0
    try:
        from PIL import ExifTags, Image

        with Image.open(job.local) as img:
            width, height = img.size
            job.facts.update(format=img.format, width=width, height=height, frames=getattr(img, "n_frames", 1))
            exif = img.getexif()
            tags = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
            try:
                tags.update({ExifTags.TAGS.get(k, k): v for k, v in exif.get_ifd(0x8769).items()})
            except Exception:  # noqa: BLE001
                pass
            taken = tags.get("DateTimeOriginal") or tags.get("DateTime")
            if taken:
                # EXIF writes "2026:09:14 10:22:00"; ISO sorts and reads better.
                taken = re.sub(r"^(\d{4}):(\d{2}):(\d{2}) ", r"\1-\2-\3T", str(taken).strip("\x00 "))
                job.doc_date = taken
                job.facts["taken"] = taken
            camera = " ".join(str(tags[k]).strip("\x00 ") for k in ("Make", "Model") if tags.get(k))
            if camera:
                job.facts["camera"] = camera
            try:
                gps = _gps(exif.get_ifd(0x8825))
            except Exception:  # noqa: BLE001
                gps = None
            if gps:
                job.facts["gps"] = gps
            preview = img.convert("RGB") if img.mode not in ("RGB", "L") else img.copy()
            preview.thumbnail((1600, 1600))
            preview.save(job.out / "preview.jpg", quality=85)
    except Exception as error:  # noqa: BLE001 - Pillow raises many kinds of errors for odd files
        job.warn(f"image details could not be read: {error}")

    lines = [f"{k}: {job.facts[k]}" for k in ("format", "width", "height", "frames", "taken", "camera", "gps")
             if job.facts.get(k) not in (None, "", 1) or k in ("width", "height")]
    job.add_text("Image details", "\n".join(lines))

    if width and height and min(width, height) < 200:
        job.summary.append(f"{width}x{height}, too small for OCR")
        return
    out_dir = job.scratch() / "ocr"
    try:
        tools.run("pdfcraft", ["batch", str(job.local), "--steps", "convert,ocr", "--out-dir", str(out_dir)], timeout=300)
        produced = next(out_dir.glob("*.pdf"), None)
        text = tools.run("pdfcraft", ["text", str(produced)], timeout=120).stdout if produced else ""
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
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "table"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        elif tag in ("td", "th"):
            self.parts.append("\t")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    parser = _HtmlText()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:  # noqa: BLE001 - fall back to crude tag stripping
        return html.unescape(re.sub(r"<[^>]+>", " ", markup))
    text = "".join(parser.parts)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def decode_text(data: bytes) -> str | None:
    """Decode bytes that look like text; None when they look binary."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    sample = data[:8192]
    if b"\x00" in sample:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
        controls = sum(1 for c in text[:8192] if ord(c) < 32 and c not in "\r\n\t\f")
        return None if controls > len(text[:8192]) * 0.05 else text


def handle_text(job: Job) -> None:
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

MAX_ARCHIVE_BYTES = 20 * 1024**3


def handle_archive(job: Job) -> None:
    if job.ext in (".zip", ".kmz") and zipfile.is_zipfile(job.local):
        _unzip(job)
    else:
        _un7zip(job)


def _unzip(job: Job) -> None:
    out_dir = job.scratch() / "unpacked"
    out_dir.mkdir(parents=True, exist_ok=True)
    encrypted = 0
    total = 0
    with zipfile.ZipFile(job.local) as zf:
        members = [m for m in zf.infolist() if not m.is_dir()]
        for index, member in enumerate(members):
            if member.flag_bits & 0x1:
                encrypted += 1
                continue
            total += member.file_size
            if total > MAX_ARCHIVE_BYTES:
                job.warn("archive unpacks to more than 20 GB; the rest was not unpacked")
                break
            name = member.filename.replace("\\", "/")
            suffix = Path(name).suffix[:16]
            target = out_dir / f"m{index:06d}{suffix}"
            try:
                with zf.open(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, 4 * 1024 * 1024)
            except (zipfile.BadZipFile, OSError, NotImplementedError, RuntimeError) as error:
                job.warn(f"could not unpack {name}: {error}")
                continue
            y, mo, d, h, mi, s = member.date_time
            job.add_child(Child(inner=name, src=target, mtime=f"{y:04d}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}:{s:02d}"))
    job.add_text("Files inside", "\n".join(f"{m.filename} ({m.file_size:,} bytes)" for m in members))
    job.summary.append(f"{len(members)} files inside")
    if encrypted:
        job.warn(f"{encrypted} files inside are password protected and were not unpacked")
        job.summary.append(f"{encrypted} password-protected")


def _un7zip(job: Job) -> None:
    from .pipeline import long_path

    # Archives often hold paths longer than Windows' 260-character limit.
    out_dir = Path(long_path(job.scratch() / "unpacked"))
    try:
        # A dummy password makes protected archives fail instead of waiting for one to be typed.
        tools.run("7z", ["x", str(job.local), f"-o{out_dir}", "-y", "-pdummy-password", "-bd"], timeout=3600)
    except ToolError as error:
        _check_password(error)
        if not out_dir.exists() or not any(out_dir.rglob("*")):
            raise
        job.warn(f"7-Zip reported a problem; what it unpacked was kept: {error.message[:300]}")
    files = [p for p in out_dir.rglob("*") if p.is_file()]
    job.add_text("Files inside", "\n".join(f"{p.relative_to(out_dir).as_posix()} ({p.stat().st_size:,} bytes)"
                                           for p in files))
    for p in files:
        job.add_child(Child(inner=p.relative_to(out_dir).as_posix(), src=p))
    job.summary.append(f"{len(files)} files inside")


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
