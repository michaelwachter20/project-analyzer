"""Which handler each file extension goes to.

Every file the pipeline meets (on the source, or found inside an archive / email / mailbox) is given a "kind" by
`kind_of()` from its name alone, before any byte is read. The kind decides what happens next in pipeline.py:

    a handler kind ("word", "pdf", "sheet", "cad", "slides", "visio", "publisher", "image", "text", "landxml",
    "jobxml", "pointcloud", "plotstyle", "gis", "sqlite", "rinex", "archive", "email", "mailbox")
        -> the file is copied to a temporary folder and the handler registered under that name in readers.HANDLERS,
           extract.HANDLERS or mail.HANDLERS reads it.
    "media"    known audio/video format: hashed and recorded, status `no_reader`, nothing extracted.
    "noreader" known format no installed tool can read (old binary Office, Revit, GIS, ...): status `no_reader`, but
               file paths written inside the raw bytes are still collected as references (references.binary_paths).
    "unknown"  extension not in the table: the pipeline peeks at the first 64 KB and treats the file as "text" if it
               looks like text (Runner._sniff_unknown), otherwise status `no_reader`.
    "ignored"  OS litter and Office lock files: recorded with status `ignored`, never opened.

The kind is stored in the `files.kind` column and shown in the reports. analyze.py's `survey` command
also uses `kind_of()` (with its own per-kind time estimates in SECONDS_PER_FILE), so a new kind should get an entry
there too.

How to add a new file type
--------------------------
1. Map its extension(s) here: `_register("mykind", "ext1 ext2")` (an existing kind, or a new name).
2. If it's a new kind, write a handler `def handle_mykind(job: Job) -> None` in readers.py (or extract.py / mail.py) and add it to
   that module's HANDLERS dict under the same name. Without a registered handler, the pipeline marks such files
   `no_reader` ("no handler for mykind").
3. What the handler does is described in job.py (Job) and in extract.py's module docstring.
Changing the mapping only affects files processed from then on: files already finished in an earlier run are not
redone unless their size or modification time changes (see store.Store.upsert_discovered).
"""

from __future__ import annotations

import re

# Extension (lower case, with the leading dot, e.g. ".pdf") -> kind name. Filled by the _register calls below.
KIND_BY_EXT: dict[str, str] = {}


def _register(kind: str, exts: str) -> None:
    """Map each space-separated extension in `exts` (written without dots) to `kind`.

    A later call for the same extension overwrites an earlier one, so each extension should appear only once.
    Example: _register("pdf", "pdf") makes KIND_BY_EXT[".pdf"] == "pdf".
    """
    for ext in exts.split():
        KIND_BY_EXT["." + ext] = kind


# Word processors: pandoc (readers.py; old .doc via LibreOffice first), WordCraft as the fallback.
_register("word", "docx docm dotx dotm doc dot rtf odt")
_register("pdf", "pdf")
# Excel workbooks, new and old (binary .xls): pandas (readers.py), markitdown and GridCraft as the fallbacks.
_register("sheet", "xlsx xlsm xltx xltm xls")
# AutoCAD drawings, DXF exchange files and drawing templates: ezdxf (readers.py; DWG converted to DXF by CADCraft).
_register("cad", "dwg dxf dwt")
# PowerPoint: markitdown (readers.py); old binary .ppt/.pps/.pot are converted by LibreOffice first.
_register("slides", "pptx pptm ppsx potx ppt pps pot")
# Visio: .vsdx with extract.handle_visio; old binary .vsd through LibreOffice (to PDF).
_register("visio", "vsdx vsdm vsd")
# Publisher: through LibreOffice (to PDF).
_register("publisher", "pub")
# Survey and design exchange formats with their own readers (readers.py). LandXML saved as .xml is recognised by its
# content (readers._read_text).
_register("landxml", "landxml")
_register("jobxml", "jxl")
# Single messages. .mht web archives are MIME documents, so mail._parse_mime reads them like an .eml.
_register("email", "msg eml mht")
# Outlook data files (.pst/.ost, read with libpff) and Unix mbox files (Python's mailbox module).
_register("mailbox", "pst ost mbox")
# .kmz is Google Earth's zipped KML. .zip/.kmz are unpacked with Python's zipfile; the rest with 7-Zip.
# Note ".tar.gz" is a two-part extension handled separately in kind_of()/ext_of().
_register("archive", "zip kmz 7z rar tar gz tgz bz2 xz")
# Photos and scans: details (EXIF date, camera, GPS), a preview, and OCR for writing (extract.handle_image).
_register("image", "jpg jpeg png tif tiff bmp gif webp heic heif jfif")
# Anything that is (usually) plain text: notes, logs, data exports, web pages, scripts, AutoCAD support/LISP files,
# GIS/GPS exchange files (kml, gpx, landxml) and surveying exports (fbk, rw5, crd, pts, xyz, las...). Some of these
# extensions are also used for binary formats; extract.handle_text then raises Skip and the file ends up `no_reader`.
_register(
    "text",
    "txt text md markdown log csv tsv json jsonl xml html htm xhtml ini cfg conf config yml yaml toml "
    "bat cmd ps1 psm1 sh py js ts cs vb vbs sql lsp lisp scr dcl pgp kml gpx fbk rw5 crd srt vtt "
    "nfo readme rpt lst prn dat asc pts xyz",
)
# Survey, scanning, GIS and plotting files described rather than read as text (survey_formats.py): point cloud headers
# (LAS/LAZ LiDAR, E57 scans; a .las that is AutoCAD layer states is read as text), AutoCAD plot style tables, shapefiles
# and their dBASE attribute tables, SQLite databases (survey software, GeoPackage). RINEX GNSS files (.25o, .25n...)
# are recognised by their extension's pattern in kind_of().
_register("pointcloud", "las laz e57")
_register("plotstyle", "ctb stb")
_register("gis", "shp dbf")
_register("sqlite", "sqlite sqlite3 gpkg")
_register("rinex", "rnx obs")
# Formats we know but can't read the content of with the installed tools.
# Audio and video: hashed and listed only (no reference scan either: their bytes hold no useful paths).
_register("media", "mp4 mov avi wmv mkv m4v mpg mpeg 3gp mp3 wav m4a wma aac flac ogg")
# OneNote, Project, Access, GIS (shapefile parts, MrSID, ECW), MicroStation, Revit, Navisworks, SketchUp, 3ds Max;
# survey and scanning: Trimble RealWorks scans, Trimble Business Center projects and their backups (.vce~), Trimble
# GNSS raw data. The pipeline still scans their first bytes for file paths.
_register("noreader", "one mpp accdb mdb shx sid ecw dgn rvt rfa nwd nwc skp max 3ds "
          "rwcx rwp rwi vce vce~ t01 t02 t04")

# Files that are never worth reading: OS litter and Office lock files.
# (Exact names, compared in lower case. Office lock files "~$name.docx" and macOS "._name" resource-fork files are
# recognised by their prefix in kind_of() instead.)
IGNORED_NAMES = {"thumbs.db", "desktop.ini", ".ds_store", "ehthumbs.db"}
# Folders skipped entirely when walking the source (Windows system folders found at the root of a drive). Compared in
# lower case. Used by Runner.discover and by analyze.py's survey.
IGNORED_DIRS = {"$recycle.bin", "system volume information", "$extend", "found.000"}


def kind_of(name: str) -> str:
    """The kind of a file, from its name (not its path, not its content).

    Returns "ignored" for OS litter / lock files, the mapped kind for a known extension, or "unknown".
    A name whose only dot is the first character (".gitignore") has no extension and is "unknown", unless the name
    is a known extension on its own (".pdf": a file saved without typing a name), which is read as that kind.

    >>> kind_of("Plan Set.PDF"), kind_of("~$Report.docx"), kind_of("data.tar.gz"), kind_of("README")
    ('pdf', 'ignored', 'archive', 'unknown')
    """
    lower = name.lower()
    # "~$..." = Office owner/lock file left next to an open document; "._..." = macOS metadata file on non-Mac drives.
    # .dwl and .dwl2 are AutoCAD's lock files, there only while someone has the drawing open.
    if lower in IGNORED_NAMES or lower.startswith("~$") or lower.startswith("._") or lower.endswith((".dwl", ".dwl2")):
        return "ignored"
    if lower.endswith(".tar.gz"):
        return "archive"
    ext = ext_of(name)
    if ext not in KIND_BY_EXT and re.fullmatch(r"\.\d\d[onglmhbcpq]", ext):
        return "rinex"   # RINEX: two-digit year + o (observations), n / g / l... (navigation)
    return KIND_BY_EXT.get(ext, "unknown")


def ext_of(name: str) -> str:
    """The extension of a file name, lower case with the dot ("" when there is none); ".tar.gz" counts as one.

    This is what is stored in `files.ext` and what handlers compare against (e.g. `job.ext == ".msg"`).

    A leading dot marks a hidden name (".gitignore": no extension), except for a name that is a known extension on
    its own (".pdf", saved without typing a name).

    >>> ext_of("Site Plan.DWG"), ext_of("backup.tar.gz"), ext_of(".gitignore"), ext_of(".pdf")
    ('.dwg', '.tar.gz', '', '.pdf')
    """
    lower = name.lower()
    if lower.endswith(".tar.gz"):
        return ".tar.gz"
    dot = lower.rfind(".")
    if dot == 0 and lower in KIND_BY_EXT:
        return lower
    return lower[dot:] if dot > 0 else ""
