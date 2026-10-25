"""Which handler each file extension goes to."""

from __future__ import annotations

KIND_BY_EXT: dict[str, str] = {}


def _register(kind: str, exts: str) -> None:
    for ext in exts.split():
        KIND_BY_EXT["." + ext] = kind


_register("word", "docx docm dotx dotm doc dot rtf odt")
_register("pdf", "pdf")
_register("sheet", "xlsx xlsm xltx xltm xls")
_register("cad", "dwg dxf dwt")
_register("slides", "pptx pptm ppsx potx")
_register("visio", "vsdx vsdm")
_register("email", "msg eml mht")
_register("mailbox", "pst ost mbox")
_register("archive", "zip kmz 7z rar tar gz tgz bz2 xz")
_register("image", "jpg jpeg png tif tiff bmp gif webp heic heif jfif")
_register(
    "text",
    "txt text md markdown log csv tsv json jsonl xml html htm xhtml ini cfg conf config yml yaml toml "
    "bat cmd ps1 psm1 sh py js ts cs vb vbs sql lsp lisp scr dcl pgp kml gpx landxml fbk rw5 crd srt vtt "
    "nfo readme rpt lst prn dat asc pts xyz las",
)
# Formats we know but can't read the content of with the installed tools.
_register("media", "mp4 mov avi wmv mkv m4v mpg mpeg 3gp mp3 wav m4a wma aac flac ogg")
_register("noreader", "ppt pps vsd one mpp pub accdb mdb shp shx dbf sid ecw dgn rvt rfa nwd nwc skp max 3ds")

# Files that are never worth reading: OS litter and Office lock files.
IGNORED_NAMES = {"thumbs.db", "desktop.ini", ".ds_store", "ehthumbs.db"}
IGNORED_DIRS = {"$recycle.bin", "system volume information", "$extend", "found.000"}


def kind_of(name: str) -> str:
    lower = name.lower()
    if lower in IGNORED_NAMES or lower.startswith("~$") or lower.startswith("._"):
        return "ignored"
    if lower.endswith(".tar.gz"):
        return "archive"
    dot = lower.rfind(".")
    ext = lower[dot:] if dot > 0 else ""
    return KIND_BY_EXT.get(ext, "unknown")


def ext_of(name: str) -> str:
    lower = name.lower()
    if lower.endswith(".tar.gz"):
        return ".tar.gz"
    dot = lower.rfind(".")
    return lower[dot:] if dot > 0 else ""
