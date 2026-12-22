"""Read a DWG file's small sections a page at a time, without converting the drawing: who saved it and when, the
files it needs (xrefs, images, fonts) and the kinds of objects in it.

Why: ODA File Converter (and the fallback, ArtCraft) convert the whole drawing at once. A few drawings, usually
ones holding a huge surface or a scan, make the converter use far more memory than the computer has, and it
crashes; the fallback refuses files over 512 MB. A DWG (AutoCAD 2004 format and later: AC1018, AC1024, AC1027,
AC1032) is a set of pages of at most 0x7400 bytes, each compressed on its own, listed in a page map. The sections
read here are a few pages each, so a 600 MB drawing is read in well under a second with a few MB of memory. The
drawing itself (AcDb:AcDbObjects, its entities) is not read: that needs the whole DWG object format.

Layout (the Open Design Alliance's "Open Design Specification for .dwg files", R2004 section):
  bytes 0-5      the version, 'AC1032'
  0x80-0xEB      the file header, XOR-scrambled with a fixed pseudo-random sequence (_unscramble): where the page
                 map and the section map are
  page map       (page number, size) pairs; page n starts after the pages before it, from 0x100
  section map    each section's name ('AcDb:SummaryInfo'...) and its pages
  a data page    a 32-byte header XOR-scrambled with its own address, then the compressed data (_decompress)

AC1021 (AutoCAD 2007) uses another layout and isn't read here; nor is anything older than AC1018.

    >>> _decompress(bytes([0x02]) + b"ABCDE" + bytes([0x11, 0, 0]), 5)
    b'ABCDE'
"""

from __future__ import annotations

import re
import struct
from pathlib import Path

# The versions this layout covers (AC1021, AutoCAD 2007, differs).
VERSIONS = {"AC1018": "AutoCAD 2004", "AC1024": "AutoCAD 2010", "AC1027": "AutoCAD 2013", "AC1032": "AutoCAD 2018"}
PAGE_MAP_TYPE = 0x41630E3B
SECTION_MAP_TYPE = 0x4163003B
DATA_PAGE_TYPE = 0x4163043B
# The largest section read whole: the small ones are a few pages; a mistake in a damaged file stops here.
MAX_SECTION = 16 * 1024 * 1024


class NotReadable(Exception):
    """The file isn't a DWG this module reads (another version, or damaged); the message says why."""


def _unscramble(data: bytes) -> bytes:
    """The file header as written: XOR with the bytes of a linear congruential sequence starting at seed 1."""
    out = bytearray(len(data))
    seed = 1
    for i, b in enumerate(data):
        seed = (seed * 0x343FD + 0x269EC3) & 0xFFFFFFFF
        out[i] = b ^ ((seed >> 16) & 0xFF)
    return bytes(out)


def _decompress(src: bytes, size: int) -> bytes:
    """Undo the DWG 2004 compression (an LZ77 variant) of one page: literal runs and back-references into what is
    already decompressed, until the 0x11 end mark or `size` bytes. Raises NotReadable on data that doesn't follow
    the scheme."""
    out = bytearray()
    pos = 0

    def byte() -> int:
        """The next byte of the compressed data; NotReadable when the page ends before the scheme says it should."""
        nonlocal pos
        if pos >= len(src):
            raise NotReadable("a compressed page ends early")
        pos += 1
        return src[pos - 1]

    def literal_length() -> tuple[int, int]:
        """(length of a literal run, the opcode read instead when there is none, else 0)."""
        b = byte()
        if 0x01 <= b <= 0x0F:
            return b + 3, 0
        if b == 0:
            total = 0x0F
            while (b := byte()) == 0:
                total += 0xFF
            return total + b + 3, 0
        return 0, b

    def long_count() -> int:
        """A length that doesn't fit in one byte: a 0 byte adds 255 and the count goes on in the next byte, until a
        non-zero byte ends it."""
        b = byte()
        if b:
            return b
        total = 0xFF
        while (b := byte()) == 0:
            total += 0xFF
        return total + b

    def two_byte_offset() -> tuple[int, int]:
        """(offset, literal length in the low 2 bits of the first byte)."""
        first, second = byte(), byte()
        return (first >> 2) | (second << 6), first & 0x03

    length, opcode = literal_length()
    out += src[pos:pos + length]
    pos += length
    while len(out) < size:
        if opcode == 0:
            opcode = byte()
        if opcode == 0x11:
            break
        if opcode >= 0x40:
            count = (opcode >> 4) - 1
            offset = (byte() << 2) | ((opcode & 0x0C) >> 2)
            literal = opcode & 0x03
        elif opcode >= 0x21:
            count = opcode - 0x1E
            offset, literal = two_byte_offset()
        elif opcode == 0x20:
            count = long_count() + 0x21
            offset, literal = two_byte_offset()
        elif opcode >= 0x10:
            # As in LZO, which this scheme comes from: bit 3 adds 16 KB to the distance back, the low 3 bits are the
            # count (0: a long count follows).
            count = (opcode & 0x07) or long_count() + 7
            count += 2
            offset, literal = two_byte_offset()
            offset += 0x3FFF + ((opcode & 0x08) << 11)
        else:
            raise NotReadable(f"an unknown compression code {opcode:#x}")
        start = len(out) - offset - 1
        if start < 0:
            raise NotReadable("a compressed page points before its start")
        for i in range(count):  # byte by byte: the copy may overlap what it is writing
            out.append(out[start + i])
        if literal:
            opcode = 0
        else:
            literal, opcode = literal_length()
        out += src[pos:pos + literal]
        pos += literal
    return bytes(out[:size])


class DwgSections:
    """One DWG file's page map and section map, read from its first pages; sections are read on request.

    >>> # DwgSections(path).names() -> ['AcDb:Security', 'AcDb:FileDepList', 'AcDb:SummaryInfo', ...]
    """

    def __init__(self, path: Path):
        """Open the file (read-only) and read its page and section maps; NotReadable, with the file closed again,
        when they can't be read."""
        self.path = Path(path)
        self.f = open(self.path, "rb")
        try:
            self._read_maps()
        except (struct.error, ValueError, IndexError) as error:
            self.f.close()
            raise NotReadable(f"its page or section map can't be read ({error})") from error
        except NotReadable:
            self.f.close()
            raise

    def close(self) -> None:
        """Close the file."""
        self.f.close()

    def __enter__(self):
        """`with DwgSections(path) as dwg:` closes the file afterwards."""
        return self

    def __exit__(self, *exc):
        """Close the file; an error inside the `with` goes on."""
        self.close()

    def _read(self, at: int, n: int) -> bytes:
        """`n` bytes of the file from offset `at`; NotReadable when the file ends before them (cut short or damaged)."""
        self.f.seek(at)
        data = self.f.read(n)
        if len(data) < n:
            raise NotReadable("the file ends early (cut short or damaged)")
        return data

    def _system_page(self, at: int, kind: int) -> bytes:
        """A page of the page map or section map: a 20-byte header, then compressed data."""
        page_type, size, packed, method = struct.unpack("<4I", self._read(at, 16))
        if page_type != kind or size > MAX_SECTION or packed > MAX_SECTION:
            raise NotReadable("its page map isn't where its header says")
        data = self._read(at + 20, packed)
        return _decompress(data, size) if method == 2 else data[:size]

    def _read_maps(self) -> None:
        """Read the version, the file header, the page map and the section map, filling self.version, self.pages
        (page number -> (file offset, size)) and self.sections (name -> size, pages, compressed, encrypted).

        Raises NotReadable for a version this doesn't read, a damaged header, or a section map missing from the page
        map; struct and index errors from damaged maps are turned into NotReadable by __init__."""
        self.version = self._read(0, 6).decode("ascii", "replace")
        if self.version not in VERSIONS:
            raise NotReadable(f"it is a {self.version!r} file; this reads {', '.join(VERSIONS)}")
        header = _unscramble(self._read(0x80, 0x6C))
        if not header.startswith(b"AcFssFcAJMB"):
            raise NotReadable("its file header is damaged")
        page_map_at = struct.unpack_from("<Q", header, 0x54)[0] + 0x100
        section_map_id = struct.unpack_from("<I", header, 0x5C)[0]
        pages = self._system_page(page_map_at, PAGE_MAP_TYPE)
        self.pages: dict[int, tuple[int, int]] = {}  # page number -> (file offset, size)
        at, i = 0x100, 0
        while i + 8 <= len(pages):
            number, size = struct.unpack_from("<iI", pages, i)
            i += 8
            if number < 0:
                i += 16  # a gap: parent, left, right, 0
            else:
                self.pages[number] = (at, size)
            at += size
        if section_map_id not in self.pages:
            raise NotReadable("its section map isn't in its page map")
        smap = self._system_page(self.pages[section_map_id][0], SECTION_MAP_TYPE)
        count = struct.unpack_from("<I", smap, 0)[0]
        i = 20
        self.sections: dict[str, dict] = {}
        for _ in range(count):
            size, page_count, max_size, _unknown, compressed, sid, encrypted = struct.unpack_from("<QIIIIII", smap, i)
            name = smap[i + 32:i + 96].split(b"\0", 1)[0].decode("ascii", "replace")
            i += 96
            parts = []
            for _ in range(page_count):
                number, packed, start = struct.unpack_from("<IIQ", smap, i)
                i += 16
                parts.append((number, packed, start))
            if name:
                self.sections[name] = {"size": size, "max": max_size, "compressed": compressed == 2,
                                       "encrypted": encrypted == 1, "pages": parts}

    def names(self) -> list[str]:
        """The names of the file's sections ('AcDb:SummaryInfo', 'AcDb:FileDepList'...), in the section map's order."""
        return list(self.sections)

    def read(self, name: str) -> bytes:
        """A section's data, decompressed, its pages in order. Raises NotReadable for one too big to read whole,
        or encrypted (a password-protected drawing)."""
        section = self.sections.get(name)
        if section is None:
            raise NotReadable(f"it has no {name} section")
        if section["size"] > MAX_SECTION:
            raise NotReadable(f"its {name} section is {section['size']:,} bytes, more than is read whole")
        if section["encrypted"]:
            raise NotReadable(f"its {name} section is encrypted (a password-protected drawing)")
        out = bytearray()
        for number, packed, start in section["pages"]:
            if number not in self.pages:
                raise NotReadable(f"a page of its {name} section is missing")
            at = self.pages[number][0]
            mask = 0x4164536B ^ at
            head = struct.unpack("<8I", self._read(at, 32))
            page_type, _sid, data_size, page_size, page_start = (v ^ mask for v in head[:5])
            if page_type != DATA_PAGE_TYPE or data_size > 0x10000:
                raise NotReadable(f"a page of its {name} section is damaged")
            data = self._read(at + 32, data_size)
            data = _decompress(data, page_size) if section["compressed"] else data[:page_size]
            out[page_start:page_start + len(data)] = data
        return bytes(out[:section["size"]])


def _utf16(data: bytes, i: int) -> tuple[str, int]:
    """An int16 character count, then that many UTF-16 characters (the null at the end dropped)."""
    n = struct.unpack_from("<H", data, i)[0]
    text = data[i + 2:i + 2 + 2 * n].decode("utf-16-le", "replace")
    return text.split("\0", 1)[0], i + 2 + 2 * n


def _ansi(data: bytes, i: int) -> tuple[str, int]:
    """An int16 byte count, then that many bytes in the drawing's code page (AC1018)."""
    n = struct.unpack_from("<H", data, i)[0]
    return data[i + 2:i + 2 + n].decode("cp1252", "replace").split("\0", 1)[0], i + 2 + n


def _julian(data: bytes, i: int) -> str | None:
    """An AutoCAD date: int32 Julian day and int32 milliseconds of the day, as ISO text; None when unset."""
    from datetime import datetime, timedelta

    day, ms = struct.unpack_from("<ii", data, i)
    if day < 2_400_000 or day > 2_600_000:
        return None
    when = datetime(1970, 1, 1) + timedelta(days=day - 2440588, milliseconds=ms)
    return when.strftime("%Y-%m-%dT%H:%M:%S")


def summary_info(data: bytes, version: str) -> dict:
    """AcDb:SummaryInfo: the drawing's properties (DWGPROPS): title, subject, author, keywords, comments, who saved it
    last, revision, hyperlink base, then the created and modified dates and the custom properties."""
    read = _ansi if version == "AC1018" else _utf16
    out: dict = {}
    i = 0
    for key in ("title", "subject", "author", "keywords", "comments", "last_saved_by", "revision", "hyperlink_base"):
        out[key], i = read(data, i)
    i += 8  # total editing time
    out["created"], out["modified"] = _julian(data, i), _julian(data, i + 8)
    i += 16
    custom = {}
    count = struct.unpack_from("<H", data, i)[0]
    i += 2
    for _ in range(count):
        name, i = read(data, i)
        value, i = read(data, i)
        if name:
            custom[name] = value
    if custom:
        out["custom"] = custom
    return {k: v for k, v in out.items() if v}


def _string32(data: bytes, i: int, wide: bool) -> tuple[str, int]:
    """An int32 byte count, then the text: UTF-16 from AutoCAD 2007 on (`wide`), the drawing's code page before."""
    n = struct.unpack_from("<I", data, i)[0]
    raw = data[i + 4:i + 4 + n]
    return raw.decode("utf-16-le" if wide else "cp1252", "replace").rstrip("\0"), i + 4 + n


def file_dependencies(data: bytes, version: str = "AC1032") -> list[dict]:
    """AcDb:FileDepList: the files the drawing needs, [{"kind": 'Acad:XRef' / 'Acad:Image' / 'Acad:Text' (a font)...,
    "path": as saved, "found": where AutoCAD last found it, "size": its size then}]."""
    if not data:
        return []  # an empty section: it needs no other files
    wide = version != "AC1018"
    i = 0
    count = struct.unpack_from("<I", data, i)[0]
    i += 4
    features = []
    for _ in range(count):
        name, i = _string32(data, i, wide)
        features.append(name)
    count = struct.unpack_from("<I", data, i)[0]
    i += 4
    out = []
    for _ in range(count):
        path, i = _string32(data, i, wide)
        found, i = _string32(data, i, wide)
        _fingerprint, i = _string32(data, i, wide)
        _version, i = _string32(data, i, wide)
        feature, _stamp, size, _affects, _refs = struct.unpack_from("<iIIhi", data, i)
        i += 18
        out.append({"kind": features[feature] if 0 <= feature < len(features) else "?", "path": path,
                    "found": found, "size": size})
    return out


# A class name in AcDb:Classes: 'AcDbRasterImage', 'AeccDbSurfaceTin', 'AECC_TIN_SURFACE'.
_CLASS_NAME = re.compile(rb"(?:[A-Za-z][A-Za-z0-9_]{5,60})")


def object_types(data: bytes) -> list[str]:
    """The custom object types the drawing declares (AcDb:Classes): their names, found as text however the bits
    fall (the section is bit-packed, so each of the 8 bit offsets is tried; plain and UTF-16 text). Civil 3D's start
    with 'Aecc' / 'AECC_'. Approximate: a list of names, not a parse."""
    found: set[str] = set()
    whole = int.from_bytes(data, "little")
    for shift in range(8):
        shifted = (whole >> shift).to_bytes(len(data), "little")
        for m in _CLASS_NAME.finditer(shifted):
            found.add(m.group(0).decode("ascii"))
        for m in re.finditer(rb"(?:[A-Za-z0-9_]\x00){6,60}", shifted):
            found.add(m.group(0).decode("utf-16-le"))
    keep = {n for n in found if re.match(r"(?:AcDb|Aecc|AECC_|AcAec|AEC_|Acad|ACAD_|AcMap|AcIm|AcPointCloud)", n)}
    return sorted(keep)


def saved_by(data: bytes) -> list[str]:
    """AcDb:AppInfo: the program that last saved the drawing and its version ('Autodesk Civil 3D 2025', 'R25.0...'),
    as the UTF-16 texts the section holds (its layout differs between versions, its texts don't)."""
    texts = [m.group(0).decode("utf-16-le") for m in re.finditer(rb"(?:[ -~]\x00){4,200}", data)]
    # Not the notices every file carries ('This file is a Trusted DWG last saved by an Autodesk application...',
    # '...last saved by an Open Design Alliance (ODA) application'): the program and version say the same.
    return [t for t in dict.fromkeys(texts)
            if not t.startswith(("<", "AppInfo")) and "Data" not in t and "last saved by" not in t][:4]


def read_all(path: Path) -> dict:
    """What can be read of a DWG without converting it: {"version", "product", "saved_by", "properties", "files",
    "types", "sections", "problems"}; raises NotReadable when its layout can't be read at all."""
    with DwgSections(path) as dwg:
        out = {"version": dwg.version, "product": VERSIONS[dwg.version], "sections": dwg.names(), "problems": []}
        for key, name, parse in (("properties", "AcDb:SummaryInfo", lambda d: summary_info(d, dwg.version)),
                                 ("saved_by", "AcDb:AppInfo", saved_by),
                                 ("files", "AcDb:FileDepList", lambda d: file_dependencies(d, dwg.version)),
                                 ("types", "AcDb:Classes", object_types)):
            if name not in dwg.sections:
                continue  # an older drawing without it (FileDepList is only there when it needs other files)
            try:
                out[key] = parse(dwg.read(name))
            except (NotReadable, struct.error, ValueError, IndexError, UnicodeError) as error:
                out["problems"].append(f"{name}: {error}")
        return out
