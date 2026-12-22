"""Readers for survey, scanning, GIS and plotting files whose content can't be stored as text but whose description
can (standard library only, nothing to install). Each one stores the details as props and a short Markdown part.

    pointcloud   LAS / LAZ (LiDAR; from the public header and its coordinate-system records) and E57 (scans; from the
                 XML section every E57 file carries): point count, extents, date, software or scanner, coordinate
                 system, and for E57 each scan's name, scanner and position. The points themselves aren't read. A .las
                 that isn't LiDAR (AutoCAD saves layer states as .las) is read as text.
    plotstyle    AutoCAD plot style tables, .ctb (by color) and .stb (named): what each pen or style plots as (color,
                 screening, lineweight), with styles that plot alike grouped. Tells how the company's sheets print.
    gis          Esri shapefiles (.shp: geometry type, feature count, extents) and their attribute tables (.dbf: the
                 fields and the records, as a table).
    sqlite       SQLite databases (.sqlite, .gpkg; survey software keeps its data in them): every table with its
                 columns and row count, and the rows of small tables.
    rinex        RINEX GNSS observation and navigation files (.25o, .25n, .obs, .rnx): the header only (receiver,
                 antenna, approximate position as latitude / longitude / height, interval, first and last
                 observation, satellites). The observations, tens of MB of numbers, aren't stored.

Every reader works on the temporary copy (job.local) and raises Skip when the content isn't what the name says.
"""

from __future__ import annotations

import json
import math
import mmap
import re
import sqlite3
import struct
import zlib
from datetime import datetime, timedelta
from xml.etree import ElementTree

from .job import Job, Skip

MAX_TABLE_ROWS = 500       # rows of a .dbf or SQLite table stored as text
MAX_TABLE_CHARS = 400_000  # text stored for all the tables of one file


def _md_table(header: list[str], rows: list[list]) -> str:
    """A Markdown table of `header` and `rows`."""
    def cell(v) -> str:
        """One cell's text: '' for None, '|' escaped, on one line, at most 200 characters."""
        return str(v if v is not None else "").replace("|", "\\|").replace("\n", " ")[:200]

    lines = ["| " + " | ".join(cell(h) for h in header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return "\n".join(lines)


# --- Point clouds ---------------------------------------------------------------------------------------------------


def _wkt_name(wkt: str) -> str | None:
    """The coordinate system's name in a WKT definition ('GEOGCS["WGS 84", ...' -> 'WGS 84'), or None when it has
    none."""
    found = re.search(r'(?:PROJCS|PROJCRS|GEOGCS|GEOGCRS|COMPD_CS|COMPOUNDCRS)\s*\[\s*"([^"]+)"', wkt)
    return found.group(1) if found else None


def _las(job: Job, data: bytes) -> None:
    """Describe a LAS / LAZ point cloud from its public header, without reading the points.

    Keeps the version, point count (the 64-bit count of LAS 1.4 when set), point format, creation day (also the
    file's document date), software, system, the X / Y / Z extents and the coordinate system: its name from a WKT
    record, else the EPSG code from the GeoTIFF keys (at most 200 records are looked at). Stored as props
    "pointcloud" and the part "Point cloud".

    Args:
        job: the file being read.
        data: the start of the file (the header and its records; read_pointcloud passes the first 64 KB).

    Raises:
        Skip: too short for a LAS header.
    """
    if len(data) < 227:
        raise Skip("too short for a LAS header")
    major, minor = data[24], data[25]
    system = data[26:58].split(b"\0", 1)[0].decode("latin-1").strip()
    software = data[58:90].split(b"\0", 1)[0].decode("latin-1").strip()
    day, year = struct.unpack_from("<HH", data, 90)
    header_size, = struct.unpack_from("<H", data, 94)
    vlr_count, = struct.unpack_from("<I", data, 100)
    point_format = data[104] & 0x3F
    count, = struct.unpack_from("<I", data, 107)
    if (major, minor) >= (1, 4) and len(data) >= 255:
        count = struct.unpack_from("<Q", data, 247)[0] or count
    max_x, min_x, max_y, min_y, max_z, min_z = struct.unpack_from("<6d", data, 179)
    crs, epsg = None, None
    offset = header_size
    for _ in range(min(vlr_count, 200)):
        if offset + 54 > len(data):
            break
        user = data[offset + 2:offset + 18].split(b"\0", 1)[0].decode("latin-1")
        record, length = struct.unpack_from("<HH", data, offset + 18)
        body = data[offset + 54:offset + 54 + length]
        if user == "LASF_Projection" and record == 2112:
            crs = _wkt_name(body.decode("latin-1", "replace")) or crs
        elif user == "LASF_Projection" and record == 34735 and len(body) >= 8:
            keys = struct.unpack_from(f"<{len(body) // 2}H", body)
            for i in range(4, len(keys) - 3, 4):
                if keys[i] in (3072, 2048) and keys[i + 1] == 0:   # projected / geographic CRS, value inline
                    epsg = epsg or keys[i + 3]
        offset += 54 + length
    created = None
    if year and 1 <= day <= 366:
        created = (datetime(year, 1, 1) + timedelta(days=day - 1)).strftime("%Y-%m-%d")
    facts = {"format": f"LAS {major}.{minor}" + (" (LAZ, compressed)" if job.ext == ".laz" else ""),
             "points": count, "point_format": point_format, "created": created, "software": software or None,
             "system": system or None, "easting": f"{min_x:.2f} to {max_x:.2f}",
             "northing": f"{min_y:.2f} to {max_y:.2f}", "elevation": f"{min_z:.2f} to {max_z:.2f}",
             "crs": crs or (f"EPSG:{epsg}" if epsg else None)}
    job.facts["pointcloud"] = {k: v for k, v in facts.items() if v not in (None, "")}
    if created:
        job.doc_date = created
    job.add_text("Point cloud", "\n".join(f"{k}: {v}" for k, v in job.facts["pointcloud"].items()))
    job.summary.append(f"{count:,} points" + (f", {crs or 'EPSG:' + str(epsg)}" if crs or epsg else ""))
    job.reader = "las header"


def _e57_xml(f, size: int) -> ElementTree.Element:
    """The XML section of an E57 file, which describes its scans and images.

    The section is stored in pages that each end with a 4-byte checksum, so it is read page by page leaving those
    out. Raises Skip for a file that isn't E57, one without an XML section (damaged or not finished writing), or one
    whose section is out of range or over 50 MB."""
    head = f.read(48)
    if head[:8] != b"ASTM-E57":
        raise Skip("not an E57 file")
    _major, _minor, _length, xml_offset, xml_length, page = struct.unpack_from("<IIQQQQ", head, 8)
    page = page or 1024
    if xml_length == 0 or xml_offset < 48:
        raise Skip("an E57 file without its XML section (damaged or not finished)")
    if xml_length > 50 * 1024 * 1024 or xml_offset >= size:
        raise Skip("E57 XML section out of range")
    out = bytearray()
    position = xml_offset
    while len(out) < xml_length:
        page_start = position - position % page
        f.seek(position)
        chunk = f.read(page_start + page - 4 - position)   # up to the page's 4-byte checksum
        if not chunk:
            break
        out += chunk
        position = page_start + page
    return ElementTree.fromstring(bytes(out[:xml_length]))


def _gps_date(seconds) -> str | None:
    """A GPS time (seconds since 1980-01-06, as E57 stores it) as 'YYYY-MM-DD HH:MM' UTC, less the 18 leap seconds
    GPS time is ahead by; None when it isn't a number."""
    try:
        return (datetime(1980, 1, 6) + timedelta(seconds=float(seconds) - 18)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError):
        return None


def _e57(job: Job) -> None:
    """Describe an E57 scan file from its XML section: the scans (name, scanner, serial number, start, points,
    position and extents, at most 200 listed), how many images, the creation date (also the file's document date),
    the coordinate system and the library that wrote it. Stored as props "pointcloud" and the part "Point cloud";
    the points aren't read."""
    size = job.local.stat().st_size
    with open(job.local, "rb") as f:
        root = _e57_xml(f, size)

    def child(el, name):
        """The first child of `el` with this tag name (any namespace), or None."""
        for c in el:
            if c.tag.rsplit("}", 1)[-1] == name:
                return c
        return None

    def text(el, *path):
        """The stripped text of the element at `path` below `el` (child by child), or None when it isn't there or is
        empty."""
        for name in path:
            el = child(el, name) if el is not None else None
        return (el.text or "").strip() if el is not None and el.text else None

    scans = []
    data3d = child(root, "data3D")
    for scan in list(data3d) if data3d is not None else []:
        points = child(scan, "points")
        bounds = child(scan, "cartesianBounds")
        entry = {"name": text(scan, "name"), "scanner": " ".join(filter(None, (text(scan, "sensorVendor"),
                                                                             text(scan, "sensorModel")))) or None,
                 "serial": text(scan, "sensorSerialNumber"),
                 "started": _gps_date(text(scan, "acquisitionStart", "dateTimeValue")),
                 "points": int(points.get("recordCount", 0)) if points is not None else None}
        translation = child(child(scan, "pose"), "translation") if child(scan, "pose") is not None else None
        if translation is not None:
            entry["position"] = ", ".join(f"{float(text(translation, k) or 0):.2f}" for k in ("x", "y", "z"))
        if bounds is not None:
            entry["x"] = f"{float(text(bounds, 'xMinimum') or 0):.2f} to {float(text(bounds, 'xMaximum') or 0):.2f}"
            entry["y"] = f"{float(text(bounds, 'yMinimum') or 0):.2f} to {float(text(bounds, 'yMaximum') or 0):.2f}"
            entry["z"] = f"{float(text(bounds, 'zMinimum') or 0):.2f} to {float(text(bounds, 'zMaximum') or 0):.2f}"
        scans.append({k: v for k, v in entry.items() if v not in (None, "")})
    images = child(root, "images2D")
    facts = {"format": "E57", "scans": len(scans), "points": sum(s.get("points") or 0 for s in scans),
             "images": len(list(images)) if images is not None else 0,
             "created": _gps_date(text(root, "creationDateTime", "dateTimeValue")),
             "crs": (text(root, "coordinateMetadata") or "")[:300] or None, "software": text(root, "e57LibraryVersion")}
    job.facts["pointcloud"] = {k: v for k, v in facts.items() if v not in (None, "", 0) or k == "scans"}
    if facts["created"]:
        job.doc_date = facts["created"][:10]
    lines = [f"{k}: {v}" for k, v in job.facts["pointcloud"].items()]
    lines += ["", _md_table(["scan", "scanner", "serial", "started", "points", "position", "x", "y", "z"],
                            [[s.get(k) for k in ("name", "scanner", "serial", "started", "points", "position", "x", "y",
                                                 "z")] for s in scans[:200]])] if scans else []
    job.facts["pointcloud"]["scan_list"] = json.dumps(scans[:200], separators=(",", ":"))
    job.add_text("Point cloud", "\n".join(lines))
    job.summary.append(f"{len(scans)} scans, {facts['points']:,} points")
    job.reader = "e57 xml"


def read_pointcloud(job: Job) -> None:
    """LAS / LAZ / E57: the header and coordinate system, not the points. A .las that isn't LiDAR is read as text."""
    with open(job.local, "rb") as f:
        head = f.read(65536)
    if job.ext == ".e57":
        return _e57(job)
    if head[:4] == b"LASF":
        return _las(job, head)
    from . import readers

    readers.HANDLERS["text"](job)   # AutoCAD layer states, Log ASCII Standard... are text
    job.summary.append("not LiDAR")
    job.reader = "text (not LiDAR)"


# --- Plot styles ----------------------------------------------------------------------------------------------------


def _plot_text(data: bytes) -> str:
    """The settings text of a .ctb or .stb plot style table (zlib-compressed after a 60-byte header); Skip when it
    isn't one."""
    if not data.startswith(b"PIAFILEVERSION"):
        raise Skip("not an AutoCAD plot style table")
    return zlib.decompressobj().decompress(data[60:]).decode("latin-1")


def _blocks(text: str, name: str) -> list[dict]:
    """The entries of `name{ 0{ key=value ... } 1{ ... } }` as dicts."""
    start = text.find(name + "{")
    if start < 0:
        return []
    out, current = [], None
    for line in text[start + len(name) + 1:].splitlines():
        line = line.strip()
        if re.fullmatch(r"\d+\{", line):
            current = {}
        elif line == "}":
            if current is None:
                break
            out.append(current)
            current = None
        elif current is not None and "=" in line:
            key, value = line.split("=", 1)
            current[key] = value.lstrip('"')
    return out


def _pen(style: dict, weights: dict[int, float]) -> str:
    """What one pen or style plots as: 'black, 0.35 mm', 'object color, object lineweight, screened 50%'.
    `weights`: the table's lineweight index -> mm."""
    value = int(style.get("color", "-1006632961")) & 0xFFFFFFFF
    color = "object color" if value == 0xC3FFFFFF else f"#{value & 0xFFFFFF:06X}"
    color = {"#000000": "black", "#FFFFFF": "white"}.get(color, color)
    weight = int(style.get("lineweight", "0") or 0)
    lineweight = "object lineweight" if weight == 0 or weight not in weights else f"{weights[weight]:g} mm"
    screen = int(style.get("screen", "100") or 100)
    return f"{color}, {lineweight}" + (f", screened {screen}%" if screen != 100 else "")


def read_plotstyle(job: Job) -> None:
    """A .ctb (pens by color) or .stb (named styles): what each one plots as, grouped when alike."""
    text = _plot_text(job.local.read_bytes())
    weights = {}
    for line in text[text.find("custom_lineweight_table{"):].splitlines()[1:]:
        if line.strip() == "}":
            break
        if "=" in line:
            k, v = line.strip().split("=", 1)
            number = re.match(r"\s*(-?\d+(?:\.\d+)?)", v)   # some tables add text after the number
            if k.strip().isdigit() and number:
                weights[int(k)] = float(number.group(1))
    styles = _blocks(text, "plot_style")
    named = job.ext == ".stb"
    groups: dict[str, list[str]] = {}
    for i, style in enumerate(styles):
        label = style.get("name", str(i)).replace("Color_", "") if not named else style.get("name", str(i))
        groups.setdefault(_pen(style, weights), []).append(label)

    def span(labels: list[str]) -> str:
        """The pens or styles of one group as text: numbered pens as ranges ('colors 1-7, 250'), names (or more than
        30 labels) as a list."""
        if named or not all(x.isdigit() for x in labels):
            return ", ".join(labels[:30]) + (f" and {len(labels) - 30} more" if len(labels) > 30 else "")
        numbers, parts = sorted(int(x) for x in labels), []
        first = last = numbers[0]
        for n in numbers[1:] + [None]:
            if n is not None and n == last + 1:
                last = n
                continue
            parts.append(f"{first}" if first == last else f"{first}-{last}")
            if n is not None:
                first = last = n
        return "colors " + ", ".join(parts)

    rows = sorted(groups.items(), key=lambda kv: -len(kv[1]))
    job.facts["plotstyle"] = {"type": "named (.stb)" if named else "by color (.ctb)", "styles": len(styles),
                              "plots_as": json.dumps({pen: span(labels) for pen, labels in rows})}
    lines = [f"Plot style table, {'named styles' if named else 'pens by color'}: {len(styles)} entries"]
    lines += [f"- {span(labels)}: {pen}" for pen, labels in rows]
    job.add_text("Plot styles", "\n".join(lines))
    job.summary.append(f"{len(styles)} {'styles' if named else 'pens'}; " + "; ".join(f"{span(l)}: {p}"
                                                                                       for p, l in rows[:2])[:200])
    job.reader = "plot style"


# --- GIS: shapefiles and dBASE tables -------------------------------------------------------------------------------

SHAPE_TYPES = {0: "null", 1: "point", 3: "polyline", 5: "polygon", 8: "multipoint", 11: "point Z", 13: "polyline Z",
               15: "polygon Z", 18: "multipoint Z", 21: "point M", 23: "polyline M", 25: "polygon M",
               28: "multipoint M", 31: "multipatch"}


def _shp(job: Job, data) -> None:
    """Describe an Esri shapefile (.shp) from its header and record headers: geometry type, how many features, and
    the extents. The attributes are in the .dbf beside it, read on their own. Raises Skip when it isn't a shapefile."""
    if len(data) < 100 or struct.unpack_from(">i", data, 0)[0] != 9994:
        raise Skip("not a shapefile")
    shape = SHAPE_TYPES.get(struct.unpack_from("<i", data, 32)[0], "?")
    min_x, min_y, max_x, max_y = struct.unpack_from("<4d", data, 36)
    count, offset = 0, 100
    while offset + 8 <= len(data):
        length = struct.unpack_from(">i", data, offset + 4)[0] * 2
        count += 1
        offset += 8 + length
    job.facts["gis"] = {"geometry": shape, "features": count, "easting": f"{min_x:.2f} to {max_x:.2f}",
                        "northing": f"{min_y:.2f} to {max_y:.2f}"}
    job.add_text("Shapefile", "\n".join(f"{k}: {v}" for k, v in job.facts["gis"].items())
                 + "\n(The attributes are in the .dbf beside it; the coordinate system in the .prj.)")
    job.summary.append(f"{count:,} {shape} features")
    job.reader = "shapefile"


def _dbf(job: Job, data) -> None:
    """Read a dBASE table (.dbf, a shapefile's attributes): its fields and records as a Markdown table, at most
    MAX_TABLE_ROWS records and MAX_TABLE_CHARS characters, deleted records left out. A table with no fields (features
    without attributes) gets a one-line note. Raises Skip when the header isn't a dBASE table's."""
    if len(data) < 33:
        raise Skip("not a dBASE table")
    records, header, length = struct.unpack_from("<IHH", data, 4)
    fields, offset = [], 32
    while offset + 32 <= header and data[offset] != 0x0D:
        name = data[offset:offset + 11].split(b"\0", 1)[0].decode("latin-1")
        fields.append((name, chr(data[offset + 11]), data[offset + 16]))
        offset += 32
    if data[0] not in (0x02, 0x03, 0x04, 0x05, 0x30, 0x31, 0x43, 0x83, 0x8B, 0x8E, 0xF5) or header < 33 or \
            header + records * length > len(data) + length:
        raise Skip("not a dBASE table")
    if not fields:
        job.facts["gis"] = {"table": "dBASE", "records": records, "fields": "(none)"}
        job.add_text("Table", f"{records:,} records with no attribute fields (a shapefile's features without "
                              "attributes).")
        job.summary.append(f"{records:,} records, no fields")
        job.reader = "dbf"
        return
    rows = []
    for i in range(min(records, MAX_TABLE_ROWS)):
        start = header + i * length
        record = data[start:start + length]
        if len(record) < length or record[:1] == b"*":   # deleted
            continue
        pos, row = 1, []
        for _name, _type, size in fields:
            row.append(record[pos:pos + size].decode("latin-1", "replace").strip())
            pos += size
        rows.append(row)
    job.facts["gis"] = {"table": "dBASE", "records": records, "fields": ", ".join(f[0] for f in fields)}
    job.add_text("Table", _md_table([f[0] for f in fields], rows)[:MAX_TABLE_CHARS]
                 + (f"\n\n(First {MAX_TABLE_ROWS} of {records:,} records.)" if records > MAX_TABLE_ROWS else ""))
    job.summary.append(f"{records:,} records, {len(fields)} fields")
    job.reader = "dbf"


def read_gis(job: Job) -> None:
    """A shapefile's geometry summary, or a dBASE table's records. The file (up to 2 GB) is mapped, not loaded: only
    its headers and first records are looked at."""
    if not job.local.stat().st_size:
        raise Skip("an empty file")   # which can't be mapped either
    with open(job.local, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        (_dbf if job.ext == ".dbf" else _shp)(job, data)


# --- SQLite ---------------------------------------------------------------------------------------------------------


def read_sqlite(job: Job) -> None:
    """Every table: columns and row count; the rows of small tables, as Markdown (up to MAX_TABLE_ROWS each). A table
    SQLite can't open here (a spatial index of QGIS's, which needs an extension) is listed as not read, and the others
    are kept; text that isn't UTF-8 keeps what can be read of it."""
    with open(job.local, "rb") as f:
        if f.read(16) != b"SQLite format 3\x00":
            raise Skip("not a SQLite database")
    # The temporary copy, opened read only and immutable (no journal, no lock file next to it).
    con = sqlite3.connect(f"file:{job.local.as_posix()}?mode=ro&immutable=1", uri=True)
    con.text_factory = lambda raw: raw.decode("utf-8", "replace")
    unread = 0
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE "
                                            "'sqlite_%' ORDER BY name")]
        overview, parts, used = [], [], 0
        for table in tables:
            quoted = '"' + table.replace('"', '""') + '"'
            try:
                columns = [r[1] for r in con.execute(f"PRAGMA table_info({quoted})")]
                count = con.execute(f"SELECT count(*) FROM {quoted}").fetchone()[0]
            except sqlite3.OperationalError as error:
                if "no such module" not in str(error):
                    raise
                unread += 1
                overview.append([table, 0, f"(not read: {error})"])
                continue
            overview.append([table, count, ", ".join(columns)[:300]])
            if 0 < count and used < MAX_TABLE_CHARS:
                rows = [[v if not isinstance(v, bytes) else f"<{len(v)} bytes>" for v in r]
                        for r in con.execute(f"SELECT * FROM {quoted} LIMIT {MAX_TABLE_ROWS}")]
                body = _md_table(columns, rows)[:MAX_TABLE_CHARS - used]
                used += len(body)
                parts.append((f"Table {table}", body + (f"\n\n(First {MAX_TABLE_ROWS} of {count:,} rows.)"
                                                        if count > MAX_TABLE_ROWS else "")))
    finally:
        con.close()
    job.facts["sqlite"] = {"tables": len(tables), "rows": sum(r[1] for r in overview)}
    job.add_text("Tables", _md_table(["table", "rows", "columns"], overview))
    for label, body in parts:
        job.add_text(label, body)
    job.summary.append(f"{len(tables)} tables, {job.facts['sqlite']['rows']:,} rows"
                       + (f", {unread} not read (they need an extension)" if unread else ""))
    job.reader = "sqlite"


# --- RINEX ----------------------------------------------------------------------------------------------------------


def _lat_lon(x: float, y: float, z: float) -> tuple[float, float, float]:
    """WGS84 latitude, longitude (degrees) and ellipsoid height (m) of an ECEF position (Bowring's method)."""
    a, f = 6378137.0, 1 / 298.257223563
    b, e2 = a * (1 - f), f * (2 - f)
    ep2 = (a * a - b * b) / (b * b)
    p = math.hypot(x, y)
    theta = math.atan2(z * a, p * b)
    lat = math.atan2(z + ep2 * b * math.sin(theta) ** 3, p - e2 * a * math.cos(theta) ** 3)
    n = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    return math.degrees(lat), math.degrees(math.atan2(y, x)), p / math.cos(lat) - n


def read_rinex(job: Job) -> None:
    """A RINEX file's header (until END OF HEADER) and a count of its epochs; the observations aren't stored."""
    header, epochs, last = [], 0, None
    with open(job.local, "r", encoding="latin-1", errors="replace") as f:
        for line in f:
            header.append(line.rstrip("\n"))
            if "END OF HEADER" in line[60:]:
                break
            if len(header) > 2000:
                raise Skip("no RINEX header")
        if not header or "RINEX VERSION" not in header[0][60:]:
            raise Skip("not a RINEX file")
        observation = header[0][20:21].upper() == "O"
        for line in f:
            if observation and (line.startswith(">") or re.match(r" \d\d [ \d]\d [ \d]\d [ \d]\d [ \d]\d [ \d]\d\.", line)):
                epochs += 1
                last = line
    labels: dict[str, list[str]] = {}
    for line in header:
        labels.setdefault(line[60:].strip(), []).append(line[:60])
    get = lambda key: labels.get(key, [""])[0]  # noqa: E731
    facts = {"version": get("RINEX VERSION / TYPE")[:9].strip(),
             "type": get("RINEX VERSION / TYPE")[20:40].strip(), "program": get("PGM / RUN BY / DATE")[:20].strip(),
             "marker": get("MARKER NAME").strip() or None,
             "receiver": " ".join(get("REC # / TYPE / VERS")[20:60].split()) or None,
             "receiver_serial": get("REC # / TYPE / VERS")[:20].strip() or None,
             "antenna": " ".join(get("ANT # / TYPE")[20:40].split()) or None,
             "antenna_height": (get("ANTENNA: DELTA H/E/N")[:14].strip() or None),
             "interval": (get("INTERVAL")[:10].strip() or None),
             "first": " ".join(get("TIME OF FIRST OBS")[:43].split()) or None,
             "last": " ".join(get("TIME OF LAST OBS")[:43].split()) or None,
             "satellites": (get("# OF SATELLITES")[:6].strip() or None)}
    xyz = get("APPROX POSITION XYZ").split()
    if len(xyz) == 3:
        try:
            lat, lon, height = _lat_lon(*map(float, xyz))
            facts["approx_position"] = f"lat {lat:.7f}, lon {lon:.7f}, ellipsoid height {height:.2f} m"
        except (ValueError, ZeroDivisionError):
            pass
    if observation:
        facts["epochs"] = epochs
        if not facts["last"] and last:
            facts["last"] = " ".join(last.lstrip("> ").split()[:6])
    job.facts["rinex"] = {k: v for k, v in facts.items() if v not in (None, "")}
    first = facts.get("first")
    if first:
        parts = first.split()
        if len(parts) >= 3 and parts[0].isdigit():
            job.doc_date = f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
    job.add_text("RINEX header", "\n".join(header))
    job.add_text("GNSS session", "\n".join(f"{k}: {v}" for k, v in job.facts["rinex"].items()))
    job.summary.append(f"RINEX {facts['type'].lower() or 'file'}" + (f", {facts['receiver']}" if facts["receiver"]
                                                                       else "") + (f", {epochs:,} epochs" if epochs
                                                                                   else ""))
    job.reader = "rinex header"


HANDLERS = {"pointcloud": read_pointcloud, "plotstyle": read_plotstyle, "gis": read_gis, "sqlite": read_sqlite,
            "rinex": read_rinex}
