"""Drawings, read as completely as possible without Civil 3D: how each one is set up (its profile), the Civil 3D
objects in it with their labels, and (drawing_history.py) how drawings changed over time.

Where this sits
---------------
readers._read_cad calls convert() for a .dwg (ODA File Converter when installed, else CADCraft), loads the DXF with
ezdxf, reads its text as before, then calls read_civil() and profile() here. What they return becomes:
    text part "Civil 3D objects"   which Civil 3D objects the drawing holds, how many, on which layers
    text part "Civil 3D labels"    the text of every Civil 3D object's labels, one object per line (point number,
                                   elevation and description; station, offset and elevation labels; section views)
    text part "Drawing setup"      the profile in Markdown, for an AI to read
    props "drawing"                the profile as data, compared across drawings by drawing_history.py

Why ODA File Converter
----------------------
CADCraft can't show what a Civil 3D object is. Older versions left the objects out of their DXF (a 207 MB drawing came
out with its plain AutoCAD lines and blocks only); 0.14 keeps them with their layers, but each with an empty picture
(8 bytes), so no linework and no label text. Civil 3D saves, with each of its objects, a picture of it (proxy
graphics), so programs without Civil 3D can show it; ODA File Converter (free, from the Open Design Alliance) keeps those objects as ACAD_PROXY_ENTITY with their
pictures and class names. ezdxf decodes the pictures into lines, arcs and text. What this gives: every Civil 3D
object's type, layer, linework and label text, as drawn. What it can't give: the engineering model inside (a
surface's triangles as data, an alignment's design geometry, style settings), which only Civil 3D itself reads
(Civil 3D MCP). ODA is started with its window hidden (tools._hidden) on a temporary copy, never on the job's file.

Memory: a 207 MB drawing becomes a DXF of several hundred MB, which ezdxf loads in about 15 s with about 1 GB; the copy
cap (pipeline.Runner._copy_room) counts a drawing four times its size for the DXF next to it.
"""

from __future__ import annotations

import re
import shutil
import struct
from collections import Counter, defaultdict
from pathlib import Path

from . import tools
from .tools import ToolError

# Civil 3D object types, by their DXF class name, as a person says them. Others show as their class name.
CIVIL_NAMES = {
    "AECC_COGO_POINT": "COGO point", "AECC_TIN_SURFACE": "TIN surface", "AECC_GRID_SURFACE": "grid surface",
    "AECC_TIN_VOLUME_SURFACE": "volume surface", "AECC_ALIGNMENT": "alignment", "AECC_PROFILE": "profile",
    "AECC_PROFILE_VIEW": "profile view", "AECC_PROFILE_PROJECTION": "profile projection",
    "AECC_FEATURE_LINE": "feature line", "AECC_SAMPLE_LINE": "sample line", "AECC_SAMPLE_LINE_GROUP": "sample line group",
    "AECC_GRAPH_SECTION_VIEW": "section view", "AECC_SECTION": "section", "AECC_SECTION_PROJECTION": "section projection",
    "AECC_CORRIDOR": "corridor", "AECC_ASSEMBLY": "assembly", "AECC_SUBASSEMBLY": "subassembly",
    "AECC_PIPE": "pipe", "AECC_STRUCTURE": "structure", "AECC_PRESSURE_PART": "pressure part",
    "AECC_PARCEL_SEGMENT": "parcel segment", "AECC_PARCEL_FACE": "parcel", "AECC_GRADING": "grading",
    "AECC_POINT_GROUP": "point group", "AECC_SURVEY_FIGURE": "survey figure",
    "AECC_ALIGNMENT_STATION_LABEL_GROUP": "alignment station labels",
    "AECC_ALIGNMENT_MINOR_STATION_LABEL_GROUP": "alignment minor station labels",
    "AECC_STATION_OFFSET_LABEL": "station-offset label", "AECC_OFFSET_ELEVATION_LABEL": "offset-elevation label",
    "AECC_SECTION_CROSSING_LABEL": "section crossing label", "AECC_SURFACE_ELEVATION_LABEL": "spot elevation label",
    "AECC_SURFACE_SLOPE_LABEL": "slope label", "AECC_SURFACE_CONTOUR_LABEL_GROUP": "contour labels",
    "AECC_GENERAL_SEGMENT_LABEL": "line/curve label", "AECC_NOTE_LABEL": "note label",
}
# The most label lines kept per drawing ("Civil 3D labels"); every object is still counted.
MAX_LABEL_LINES = 25_000
# How long ODA File Converter may take on one drawing (the biggest seen took under 30 s).
ODA_TIMEOUT = 1800


def civil_name(dxf_class: str) -> str:
    """'AECC_COGO_POINT' -> 'COGO point'; unknown Civil 3D classes keep their class name."""
    return CIVIL_NAMES.get(dxf_class, dxf_class)


# --- converting -----------------------------------------------------------------------------------------------------


def convert(dwg: Path, scratch: Path) -> tuple[Path, str]:
    """A DXF of the drawing at `dwg` (a temporary copy) in `scratch`, and the program that made it: ODA File
    Converter when installed (keeps Civil 3D objects), else CADCraft. Raises ToolError when neither makes one."""
    if tools.available("oda"):
        source, target = scratch / "oda-in", scratch / "oda-out"
        source.mkdir(parents=True, exist_ok=True)
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(dwg, source / "drawing.dwg")
        # Input folder, output folder, output version, output type, recurse 0, audit 0, file filter. Binary DXF
        # ("DXB", written as .dxf) is half the size of text DXF and reads the same in ezdxf; ODA's audit pass would
        # take four times as long, and a damaged drawing is still read, in ezdxf's recover mode (readers._read_cad).
        tools.run("oda", [str(source), str(target), "ACAD2018", "DXB", "0", "0", "*.DWG"], timeout=ODA_TIMEOUT,
                  cwd=str(scratch))
        (source / "drawing.dwg").unlink(missing_ok=True)
        made = target / "drawing.dxf"
        if made.is_file() and made.stat().st_size:
            return made, "oda"
        errors = " ".join(p.read_text(errors="replace")[:300] for p in target.glob("*.err"))
        raise ToolError("oda", f"no DXF made{': ' + errors if errors else ''}")
    dxf = scratch / "drawing.dxf"
    tools.run("cadcraft", ["convert", str(dwg), str(dxf)], timeout=600, cwd=str(scratch))
    return dxf, "cadcraft"


# --- Civil 3D objects -------------------------------------------------------------------------------------------------


def proxy_class(doc, entity) -> str:
    """The Civil 3D (or other) class of an ACAD_PROXY_ENTITY, from its class id (91) and the drawing's CLASSES list:
    class ids count from 500 in the order the classes are listed. '?' when it can't be told."""
    tags = getattr(entity, "acdb_proxy_entity", None)
    class_id = next((t.value for t in tags if t.code == 91), None) if tags else None
    if not isinstance(class_id, int) or class_id < 500:
        return "?"
    classes = _class_list(doc)
    return classes[class_id - 500] if class_id - 500 < len(classes) else "?"


def _class_list(doc) -> list[str]:
    """The names of the drawing's classes in their order (a proxy entity's class id counts from 500 in it),
    listed once per drawing and kept on the document."""
    cached = getattr(doc, "_analyzer_classes", None)
    if cached is None:
        cached = [c.dxf.name for c in doc.classes]
        doc._analyzer_classes = cached
    return cached


# Picture commands that draw text (TEXT, TEXT2, UNICODE_TEXT, UNICODE_TEXT2 in ezdxf.proxygraphic).
_TEXT_COMMANDS = {10, 11, 36, 38}


def picture_texts(entity) -> list[str] | None:
    """The text a proxy's picture draws (its labels), in drawing order; [] when it draws none, None when the picture
    can't be read. Only the text commands are decoded: a surface's picture can hold tens of thousands of lines,
    which are stepped over by their headers. A picture that ends early keeps the text before the end."""
    from ezdxf.proxygraphic import ProxyGraphic

    data = getattr(entity, "proxy_graphic", None)
    if not data:
        return []
    if len(data) < 8:
        return None
    texts, offset = [], 8
    while offset + 8 <= len(data):
        size, command = struct.unpack_from("<2L", data, offset)
        if size < 8:
            return texts or None
        if command in _TEXT_COMMANDS and offset + size <= len(data):
            try:
                texts += _texts(ProxyGraphic(struct.pack("<2L", 8 + size, 1) + data[offset:offset + size])
                                .virtual_entities())
            except Exception:  # noqa: BLE001 - one unreadable text command: the others are kept
                pass
        offset += size
    return texts


def _texts(entities) -> list[str]:
    """The text of the TEXT and MTEXT entities among `entities`, each on one line with its spaces evened out; other
    entities, empty texts and texts that can't be read are left out."""
    out = []
    for e in entities:
        kind = e.dxftype()
        try:
            text = e.dxf.text if kind == "TEXT" else e.plain_text() if kind == "MTEXT" else ""
        except Exception:  # noqa: BLE001
            text = ""
        text = " ".join(str(text).split())
        if text:
            out.append(text)
    return out


def read_civil(doc) -> dict:
    """Every Civil 3D object of the drawing (ACAD_PROXY_ENTITY with an AECC class) in model space and the layouts.

    Returns {"objects": {class: count}, "layers": {class: {layer: count}}, "labels": {class: [label line, ...]},
    "label_count": objects with label text, "unread": objects whose picture couldn't be read}. Objects drawn
    without text (a point shown as a marker only, a surface's contours) have no label line: that is how they look. A label line is the text of one
    object's picture joined with " | " ("1001 | 10.250 | EP", "TOP OF WALL | STA: 12+50.00 | OFF: -0.50").
    """
    objects: Counter = Counter()
    layers: dict[str, Counter] = defaultdict(Counter)
    labels: dict[str, list[str]] = defaultdict(list)
    kept = found = unread = 0
    for layout in doc.layouts:
        for entity in layout.query("ACAD_PROXY_ENTITY"):
            name = proxy_class(doc, entity)
            if not name.startswith("AECC"):
                continue
            objects[name] += 1
            layers[name][entity.dxf.get("layer", "0")] += 1
            texts = picture_texts(entity)
            if texts is None:
                unread += 1
                texts = []
            if texts:
                found += 1
                if kept < MAX_LABEL_LINES:
                    labels[name].append(" | ".join(texts)[:300])
                    kept += 1
    return {"objects": dict(objects), "layers": {k: dict(v) for k, v in layers.items()},
            "labels": dict(labels), "label_count": found, "unread": unread}


# --- label formats -------------------------------------------------------------------------------------------------

_NUMBER = re.compile(r"[-+]?\d+(?:\.(\d+))?")


def label_pattern(line: str, common: set[str]) -> str:
    """The format of one label line, for comparing how labels are written: each number becomes # (with its decimals,
    #.###), words that most labels of the kind share stay as they are, other words become A; only the first 8 parts
    (" | ") count. 'TOP OF WALL | EL. 10.51'' -> 'TOP OF WALL | EL. #.##''   '1001 | 10.250 | EP' -> '# | #.### | A'."""
    def number(m: re.Match) -> str:
        """'#' for a whole number, '#.##' for one with two decimals."""
        return "#" + ("." + "#" * len(m.group(1)) if m.group(1) else "")

    def word(m: re.Match) -> str:
        """The word as it is when most labels share it, else 'A'."""
        return m.group(0) if m.group(0).upper() in common else "A"

    line = " | ".join(line.split(" | ")[:8])
    return re.sub(r"[A-Za-z][A-Za-z']*", word, _NUMBER.sub(number, line))


def label_formats(labels: dict[str, list[str]], top: int = 3) -> dict[str, list[tuple[str, float]]]:
    """Per Civil 3D class, its most used label formats (label_pattern) with their share of its labels."""
    out = {}
    for name, lines in labels.items():
        if not lines:
            continue
        words = Counter(w.upper() for line in lines for w in set(re.findall(r"[A-Za-z][A-Za-z']*", line)))
        common = {w for w, n in words.items() if n >= 0.3 * len(lines)}
        patterns = Counter(label_pattern(line, common) for line in lines)
        out[name] = [(p, round(n / len(lines), 3)) for p, n in patterns.most_common(top)]
    return out


# --- profile ----------------------------------------------------------------------------------------------------------


def _julian(value) -> str | None:
    """A DXF Julian date ($TDUPDATE) as 'YYYY-MM-DD HH:MM', or None."""
    try:
        from ezdxf.tools.juliandate import calendardate

        return calendardate(float(value)).strftime("%Y-%m-%d %H:%M") if value else None
    except Exception:  # noqa: BLE001
        return None


UNITS = {0: "unitless", 1: "inches", 2: "feet", 4: "millimeters", 5: "centimeters", 6: "meters", 21: "US survey feet"}


def profile(doc, civil: dict | None = None) -> dict:
    """How the drawing is set up, as data (props "drawing"): units and dates from the header, layers with their
    properties, blocks in use with how often and their attribute tags, text and dimension styles, linetypes, layouts
    with paper size and viewport scales, xrefs and images, and the Civil 3D objects and label formats (read_civil)."""
    header = doc.header
    layers = {}
    xref_layers = 0
    for layer in doc.layers:
        dxf = layer.dxf
        if "|" in dxf.name:
            xref_layers += 1   # an xref's layer: it belongs to that drawing
            continue
        layers[dxf.name] = {"color": layer.get_color() if hasattr(layer, "get_color") else dxf.get("color", 7),
                            "true_color": dxf.get("true_color"), "linetype": dxf.get("linetype", "Continuous"),
                            "lineweight": dxf.get("lineweight", -3), "on": layer.is_on(), "frozen": layer.is_frozen(),
                            "plot": bool(dxf.get("plot", 1))}
    inserts: Counter = Counter()
    tags: dict[str, set[str]] = defaultdict(set)
    viewports = []
    layouts = []
    for layout in doc.layouts:
        for e in layout.query("INSERT"):
            name = e.dxf.get("name", "")
            if name and not name.startswith("*"):
                inserts[name] += 1
                for a in getattr(e, "attribs", []):
                    tags[name].add(a.dxf.get("tag", ""))
        if layout.name.lower() != "model":
            dxf_layout = layout.dxf_layout.dxf
            scales = []
            for vp in layout.query("VIEWPORT"):
                if vp.dxf.get("id", 2) == 1:   # the layout's own paper-space viewport
                    continue
                height, view = vp.dxf.get("height", 0), vp.dxf.get("view_height", 0)
                if height and view:
                    scales.append(round(view / height, 3))
            layouts.append({"name": layout.name, "paper": dxf_layout.get("paper_size", ""),
                            "width_mm": round(dxf_layout.get("paper_width", 0), 1),
                            "height_mm": round(dxf_layout.get("paper_height", 0), 1),
                            "viewport_scales": sorted(set(scales))})
            viewports += scales
    styles = {s.dxf.name: {"font": s.dxf.get("font", ""), "height": round(s.dxf.get("height", 0), 4),
                           "width": round(s.dxf.get("width", 1), 3)} for s in doc.styles if s.dxf.name}
    dimstyles = {d.dxf.name: {"text_height": round(d.dxf.get("dimtxt", 0), 4), "arrow": round(d.dxf.get("dimasz", 0), 4),
                              "scale": round(d.dxf.get("dimscale", 1), 4), "decimals": d.dxf.get("dimdec", 4)}
                 for d in doc.dimstyles}
    xrefs = {b.name: b.block.dxf.get("xref_path", "") for b in doc.blocks if b.block_record.is_xref}
    images = sorted({o.dxf.get("filename", "") for o in doc.objects if o.dxftype() == "IMAGEDEF"} - {""})
    out = {
        "version": header.get("$ACADVER", ""), "units": UNITS.get(header.get("$INSUNITS", 0), header.get("$INSUNITS", 0)),
        # $TDUPDATE isn't used: the converter writes its own time there. The file's modified date stands in.
        "created": _julian(header.get("$TDCREATE")), "xref_layers": xref_layers,
        "ltscale": header.get("$LTSCALE", 1), "dimscale": header.get("$DIMSCALE", 1),
        "layers": layers, "blocks": dict(inserts.most_common()), "block_tags": {k: sorted(v) for k, v in tags.items()},
        "text_styles": styles, "dim_styles": dimstyles, "linetypes": sorted(lt.dxf.name for lt in doc.linetypes),
        "layouts": layouts, "xrefs": xrefs, "images": images,
    }
    if civil:
        out["civil3d"] = civil["objects"]
        out["civil3d_layers"] = civil["layers"]
        out["label_formats"] = label_formats(civil["labels"])
    return out


def profile_text(p: dict) -> str:
    """The profile in Markdown ("Drawing setup"), short enough to read: what matters to see how the drawing is set
    up and to compare it with others."""
    lines = [f"Created {p.get('created') or '?'}, units {p.get('units')}, LTSCALE {p.get('ltscale')}, "
             f"DIMSCALE {p.get('dimscale')}" + (f", {p['xref_layers']} xref layers" if p.get("xref_layers") else "")]
    if p.get("layouts"):
        lines.append("Layouts: " + "; ".join(
            f"{l['name']} ({l['paper'] or str(l['width_mm']) + ' x ' + str(l['height_mm']) + ' mm'}"
            + (f", viewport scales {', '.join(str(s) for s in l['viewport_scales'])}" if l["viewport_scales"] else "")
            + ")" for l in p["layouts"]))
    layers = p.get("layers", {})
    lines += ["", f"Layers ({len(layers)}, without the xrefs' own): name, color, linetype, lineweight, state"]
    for name, l in sorted(layers.items()):
        state = ", ".join(s for s, on in (("off", not l["on"]), ("frozen", l["frozen"]), ("no plot", not l["plot"])) if on)
        lines.append(f"- {name}: {l['color']}, {l['linetype']}, {l['lineweight']}" + (f", {state}" if state else ""))
    if p.get("blocks"):
        lines += ["", "Blocks in use (times used; attribute tags):"]
        lines += [f"- {name}: {n}" + (f"; {', '.join(p['block_tags'][name])}" if p["block_tags"].get(name) else "")
                  for name, n in list(p["blocks"].items())[:200]]
    if p.get("text_styles"):
        lines += ["", "Text styles: " + "; ".join(f"{n} ({s['font']}, height {s['height']})"
                                                 for n, s in p["text_styles"].items())]
    if p.get("dim_styles"):
        lines.append("Dimension styles: " + "; ".join(f"{n} (text {d['text_height']}, scale {d['scale']})"
                                                      for n, d in p["dim_styles"].items()))
    if p.get("xrefs"):
        lines.append("Xrefs: " + "; ".join(f"{n} = {path}" for n, path in p["xrefs"].items()))
    if p.get("civil3d"):
        lines += ["", "Civil 3D objects: " + ", ".join(f"{civil_name(k)} {n}" for k, n in sorted(p["civil3d"].items()))]
        for name, formats in p.get("label_formats", {}).items():
            lines.append(f"- {civil_name(name)} labels: " + "; ".join(f"`{f}` ({share:.0%})" for f, share in formats))
    return "\n".join(lines)


def civil_text(civil: dict) -> tuple[str, str]:
    """The "Civil 3D objects" and "Civil 3D labels" text parts (Markdown)."""
    rows = ["| Object | Count | Layers |", "|---|---|---|"]
    for name, n in sorted(civil["objects"].items(), key=lambda kv: -kv[1]):
        layers = ", ".join(f"{layer} ({count})" for layer, count in Counter(civil["layers"][name]).most_common(4))
        rows.append(f"| {civil_name(name)} | {n:,} | {layers} |")
    labels = []
    for name, lines in sorted(civil["labels"].items(), key=lambda kv: -len(kv[1])):
        labels += [f"## {civil_name(name)} ({len(lines):,})", *lines, ""]
    return "\n".join(rows), "\n".join(labels).strip()
