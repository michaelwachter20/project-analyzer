"""Reading a drawing too big to load whole: its DXF read as a stream of tags.

ezdxf loads a whole drawing into memory, about DXF_MEMORY_FACTOR times its DXF's size: a 600 MB DWG makes a 2-3.5 GB
DXF that needs 5-15 GB, more than a reader may use on a small PC (memory.reader_limit). This module goes through the
DXF once, tag by tag, from a memory-mapped file (the file's pages aren't counted as the process's memory), and keeps
only what the drawing reader reports: the text of each layout (TEXT, MTEXT, dimensions, tables, multileaders), block
attributes and title blocks, text inside block definitions, layers, references (xrefs, images, underlays) and the
Civil 3D objects by kind and layer. Not read this way: Civil 3D labels (inside the objects' pictures) and the drawing
setup (drawings.profile), which need the loaded drawing.

DXF structure used (both binary and text DXF):
  - a tag is (group code, value); code 0 starts an entity / object / table entry, or a SECTION / ENDSEC;
  - 330 is the owner's handle (the first 330 outside a 102 "{...}" group); 5 the handle (105 for DIMSTYLE);
  - CLASSES lists custom classes in order: a proxy entity's class id (91) counts from 500 in that list;
  - TABLES / BLOCK_RECORD: handle -> block name ('*Model_Space', '*Paper_Space', '*Paper_Space0', 'TITLE'...);
  - BLOCKS: each BLOCK's name (2), flags (70: 4 = xref) and xref path (1); entities owned by the block's record;
  - ENTITIES: model space and the active paper space; an INSERT with attributes is followed by its ATTRIBs and a SEQEND;
  - a DIMENSION and an ACAD_TABLE name the hidden block (2) that holds what the sheet shows of them ('*D12', '*T3');
  - an R12 DXF has no owner handles: 67 = 1 puts an entity in paper space, and a block's entities follow its BLOCK;
  - OBJECTS: LAYOUT objects (name 1, tab order 71, their block record = the 330 of subclass AcDbLayout); IMAGEDEF and
    PDFDEFINITION / DWFDEFINITION / DGNDEFINITION (file name 1, name 2: dxftext.LINKED_FILES).
"""

from __future__ import annotations

import mmap
import re
import struct
from collections import Counter, defaultdict
from pathlib import Path

from ezdxf.lldxf.tagger import BINARY_DATA, BYTES, DOUBLE, INT16, INT32, INT64
from ezdxf.tools.text import plain_mtext, plain_text

from .dxftext import LINKED_FILES

BINARY_SENTINEL = b"AutoCAD Binary DXF\r\n\x1a\x00"
# Group codes whose value the reader uses as a number in a text DXF (in a binary DXF the value is typed already).
_INTS = {66, 67, 70, 71, 91}
_FLOATS = {42}
# Entities that belong to the one before them, not counted as objects of their own.
_PARTS = {"ATTRIB", "VERTEX", "SEQEND"}
# The only group codes a record keeps (_records): a polyline's thousands of coordinates are dropped as they stream by.
_KEEP = {1, 2, 3, 5, 8, 42, 66, 67, 70, 71, 91, 100, 102, 304, 330}


def _encoding(head: bytes) -> str:
    """The text encoding from the start of the DXF: UTF-8 from AutoCAD 2007 (AC1021) on, else its code page."""
    m = re.search(rb"\$ACADVER.{1,12}?(AC\d{4})", head, re.S)
    if m and m.group(1).decode() >= "AC1021":
        return "utf8"
    m = re.search(rb"\$DWGCODEPAGE.{1,12}?ANSI_(\d+)", head, re.S)
    return f"cp{m.group(1).decode()}" if m else "cp1252"


def _binary_tags(data, encoding: str):
    """(code, value) from binary DXF `data` (bytes or mmap), decoded the way ezdxf.lldxf.tagger.binary_tags_loader
    does, but with find() so a memory map works too. R12 binary DXF (one-byte codes) is decoded too."""
    m = re.search(rb"\$ACADVER.{1,12}?(AC\d{4})", data[:1024], re.S)
    r12 = bool(m) and m.group(1).decode() <= "AC1009"
    index, end = 22, len(data)
    unpack = struct.unpack_from
    while index < end:
        code = data[index]
        if r12:
            if code == 255:
                code = (data[index + 2] << 8) | data[index + 1]
                index += 3
            else:
                index += 1
        else:
            code = (data[index + 1] << 8) | code
            index += 2
        if code in BINARY_DATA:
            length = data[index]
            index += 1 + length
            yield code, None
        elif code in INT16:
            yield code, unpack("<h", data, index)[0]
            index += 2
        elif code in DOUBLE:
            yield code, unpack("<d", data, index)[0]
            index += 8
        elif code in INT32:
            yield code, unpack("<i", data, index)[0]
            index += 4
        elif code in INT64:
            yield code, unpack("<q", data, index)[0]
            index += 8
        elif code in BYTES:
            yield code, data[index]
            index += 1
        else:
            stop = data.find(b"\x00", index)
            if stop < 0:
                stop = end
            yield code, data[index:stop].decode(encoding, errors="replace")
            index = stop + 1


def _text_tags(f, encoding: str):
    """(code, value) from a text DXF opened in binary mode: a line with the code, then a line with the value."""
    while True:
        code_line = f.readline()
        if not code_line:
            return
        value_line = f.readline()
        try:
            code = int(code_line)
        except ValueError:
            continue
        value = value_line.rstrip(b"\r\n").decode(encoding, errors="replace")
        if code in _INTS:
            try:
                value = int(value)
            except ValueError:
                value = 0
        elif code in _FLOATS:
            try:
                value = float(value)
            except ValueError:
                value = None
        yield code, value


def _records(tags):
    """Group the tag stream into records: (section name, record type, [(code, value), ...] with the codes in _KEEP)
    for every code-0 record inside a section. SECTION / ENDSEC / EOF themselves aren't yielded."""
    section, kind, body, want_name = "", None, [], False
    for code, value in tags:
        if code == 0:
            if kind is not None and kind not in ("SECTION", "ENDSEC"):
                yield section, kind, body
            kind, body = value, []
            if value == "SECTION":
                want_name = True
            elif value == "ENDSEC":
                section = ""
            elif value == "EOF":
                return
            continue
        if want_name and code == 2:
            section, want_name = value, False
            continue
        if code in _KEEP:
            body.append((code, value))
    if kind is not None and kind not in ("SECTION", "ENDSEC", "EOF"):
        yield section, kind, body


def _owner(body) -> str | None:
    """The record's owner handle: the first 330 outside a 102 '{...}' group."""
    inside = False
    for code, value in body:
        if code == 102:
            inside = isinstance(value, str) and value.startswith("{")
        elif code == 330 and not inside:
            return value
    return None


def _first(body, code, default=None):
    """The value of the first group code `code` in a record's body, or `default` when it has none."""
    return next((v for c, v in body if c == code), default)


def _text(kind: str, body) -> str | None:
    """The readable text of one entity, as readers._read_cad's text_of gives it for a loaded one (a dimension's here is
    what to use when the block it is drawn with has no text: _scan)."""
    from .readers import dimension_value

    try:
        if kind == "TEXT":
            return plain_text(_first(body, 1, "") or "")
        if kind == "MTEXT":
            raw = "".join(v for c, v in body if c == 3) + (_first(body, 1, "") or "")
            return plain_mtext(raw)
        if kind == "DIMENSION":
            override = (_first(body, 1, "") or "").strip()
            shown = dimension_value(_first(body, 42))
            if override and override != "<>":
                return override.replace("<>", shown)
            return shown or None
        if kind in ("MULTILEADER", "MLEADER"):
            # 304 is its text, and also how the list of its leader lines starts.
            content = next((v for c, v in body if c == 304 and v != "LEADER_LINE{"), None)
            return plain_mtext(content) if content else None
    except Exception:  # noqa: BLE001 - one odd entity mustn't stop the drawing
        return None
    return None


def scan(dxf_path: Path) -> dict:
    """Everything the stream reader keeps from the DXF at `dxf_path` (binary or text). Returns {
        "layouts": [(layout name, [text lines], [attribute lines], {title-block field: value})], Model first, then
                   paper space layouts in tab order (only those with text or attributes),
        "block_text": ["BLOCK: text", ...] (once each), "refs": [(kind, path, name)], "layers": Counter,
        "objects": total entities (attributes, vertices and SEQENDs not counted),
        "civil": {"objects": {class: count}, "layers": {class: Counter}, "labels": {}, "unread": 0},
    }"""
    from .readers import TITLE_TAGS, _norm_tag

    with open(dxf_path, "rb") as f:
        head = f.read(1024)
        encoding = _encoding(head)
        if head.startswith(BINARY_SENTINEL):
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
                return _scan(_binary_tags(data, encoding), TITLE_TAGS, _norm_tag)
        f.seek(0)
        return _scan(_text_tags(f, encoding), TITLE_TAGS, _norm_tag)


def _scan(tags, title_tags: dict, norm_tag) -> dict:
    """Go once through a DXF's group codes and keep what the reader needs; scan() opens the file and calls this.

    Everything is collected per owner (the block record an entity is in), and only owners that are a layout (Model or
    a paper space layout) count toward the text, attributes, title blocks, layers and Civil 3D objects, as for a
    drawing loaded by ezdxf; text in an ordinary block definition goes to "block_text" instead (not in anonymous '*'
    blocks or xrefs). An INSERT's ATTRIBs right after it make up one title block when at least 2 of their tags are
    title-block fields, and only the owner's first such block is kept. A Civil 3D object is counted by its class,
    whether written as itself ('AECC_...') or as a proxy entity whose class id points into the CLASSES section.

    Args:
        tags: (group code, value) pairs, from _binary_tags or _text_tags.
        title_tags: readers.TITLE_TAGS, a normalized attribute tag -> title-block field ("DWGNO" -> "number").
        norm_tag: readers._norm_tag, which normalizes a tag for that lookup.

    Returns:
        The dict scan() describes: "layouts", "block_text", "refs", "layers", "objects" and "civil".
    """
    classes: list[str] = []
    record_names: dict[str, str] = {}          # block record handle -> block name
    blocks: dict[str, dict] = {}               # block record handle -> {"name", "xref"}
    layouts: dict[str, tuple[str, int]] = {}   # block record handle -> (layout name, tab order)
    # owner (block record) handle -> text lines; a dimension or table is (kind, the block it is drawn with, its own
    # text) until every block is known (shown below).
    lines: dict[str, list] = defaultdict(list)
    attrs: dict[str, list[str]] = defaultdict(list)   # owner handle -> "BLOCK / TAG: value"
    titles: dict[str, dict] = {}                       # owner handle -> title-block fields of its first title block
    refs: list[tuple[str, str, str]] = []
    # Per owner, as for the text: only what is in a layout is counted, like a loaded drawing's layouts.
    layers: dict[str, Counter] = defaultdict(Counter)   # owner -> {layer: entities}
    civil: dict[str, Counter] = defaultdict(Counter)    # owner -> {(Civil 3D class, layer): objects}
    insert: dict | None = None   # the INSERT whose ATTRIBs follow: {"owner", "name", "fields"}
    block_here = ""              # the block being defined: its handle, or its name in an R12 DXF

    def close_insert():
        """Finish the INSERT whose attributes were being collected: its fields become its owner's title block when it
        has at least 2 and the owner has none yet."""
        nonlocal insert
        if insert and len(insert["fields"]) >= 2 and insert["owner"] not in titles:
            titles[insert["owner"]] = insert["fields"]
        insert = None

    for section, kind, body in _records(tags):
        if section == "CLASSES" and kind == "CLASS":
            classes.append(_first(body, 1, "") or "")
        elif section == "TABLES" and kind == "BLOCK_RECORD":
            handle, name = _first(body, 5), _first(body, 2)
            if handle and name:
                record_names[handle] = name
        elif section == "BLOCKS" and kind == "BLOCK":
            owner = block_here = _owner(body) or _first(body, 2, "") or ""
            flags = _first(body, 70, 0) or 0
            path = _first(body, 1, "") or ""
            blocks[owner] = {"name": _first(body, 2, "") or record_names.get(owner, ""), "xref": bool(flags & 4)}
            if flags & 4 and path:
                refs.append(("xref", path, blocks[owner]["name"]))
        elif section in ("ENTITIES", "BLOCKS") and kind not in ("BLOCK", "ENDBLK"):
            if kind == "ATTRIB" and insert is not None:
                value = " ".join((_first(body, 1, "") or "").split())
                tag = _first(body, 2, "") or ""
                if value:
                    attrs[insert["owner"]].append(f"{insert['name']} / {tag}: {value}")
                    key = title_tags.get(norm_tag(tag))
                    if key:
                        insert["fields"].setdefault(key, value)
                continue
            close_insert()
            if kind in _PARTS:
                continue
            owner = _owner(body) or (block_here if section == "BLOCKS" else
                                     "*Paper_Space" if _first(body, 67) == 1 else "*Model_Space")
            layer = _first(body, 8, "0") or "0"
            layers[owner][layer] += 1
            if kind == "INSERT":
                insert = {"owner": owner, "name": _first(body, 2, "") or "", "fields": {}}
            elif kind == "ACAD_PROXY_ENTITY":
                class_id = _first(body, 91)
                name = classes[class_id - 500] if isinstance(class_id, int) and 0 <= class_id - 500 < len(classes) else "?"
                if name.startswith("AECC"):
                    civil[owner][(name, layer)] += 1
            elif kind.startswith("AECC"):
                civil[owner][(kind, layer)] += 1
            t = " ".join((_text(kind, body) or "").split())
            if kind in ("DIMENSION", "ACAD_TABLE"):
                lines[owner].append((kind, _first(body, 2, "") or "", t))
            elif t:
                lines[owner].append(t)
        elif section == "OBJECTS":
            close_insert()
            if kind == "LAYOUT":
                # Codes 1 and 71 mean the layout's name and tab order in its AcDbLayout part (in the AcDbPlotSettings
                # part before it, 1 is the page setup's name).
                name, order, record, subclass = "", 0, None, ""
                for code, value in body:
                    if code == 100:
                        subclass = value
                    elif subclass == "AcDbLayout":
                        if code == 330:
                            record = value
                        elif code == 1:
                            name = value or ""
                        elif code == 71:
                            order = value or 0
                if record:
                    layouts[record] = (name, order)
            elif kind in LINKED_FILES:
                refs.append((LINKED_FILES[kind], _first(body, 1, "") or "",
                             "" if kind == "IMAGEDEF" else _first(body, 2, "") or ""))
    close_insert()

    handles = {name.upper(): handle for handle, name in record_names.items()}
    handles.update({block["name"].upper(): handle for handle, block in blocks.items() if block["name"]})

    def shown(handle: str) -> list[str]:
        """An owner's text lines, each dimension and table given by the text of the block it is drawn with."""
        out = []
        for line in lines.get(handle, []):
            if isinstance(line, str):
                out.append(line)
                continue
            kind, block, own = line
            drawn = [t for t in lines.get(handles.get(block.upper(), ""), []) if isinstance(t, str)]
            out += drawn if kind == "ACAD_TABLE" else [" ".join(drawn) or own] if drawn or own else []
        return out

    def layout_of(handle: str) -> str | None:
        """The layout name of a block record, or None for a block definition. Without LAYOUT objects (an old DXF),
        '*Model_Space' is Model and '*Paper_Space…' a layout of that name."""
        if handle in layouts:
            return layouts[handle][0]
        name = record_names.get(handle) or blocks.get(handle, {}).get("name", "") or handle
        if name.lower() == "*model_space":
            return "Model"
        if name.lower().startswith("*paper_space"):
            return name
        return None

    out_layouts, block_text = [], []
    in_layouts = [h for h in set(layers) | set(lines) | set(attrs) if layout_of(h) is not None]
    layer_counts, civil_objects, civil_layers = Counter(), Counter(), defaultdict(Counter)
    for h in in_layouts:
        layer_counts.update(layers.get(h, {}))
        for (name, layer), n in civil.get(h, {}).items():
            civil_objects[name] += n
            civil_layers[name][layer] += n
    owners = set(lines) | set(attrs)
    order = sorted((h for h in owners if layout_of(h) is not None),
                   key=lambda h: (layout_of(h).lower() != "model", layouts.get(h, ("", 0))[1], layout_of(h)))
    for h in order:
        if shown(h) or attrs.get(h):
            out_layouts.append((layout_of(h), shown(h), attrs.get(h, []), titles.get(h, {})))
    for h in owners - set(order):
        block = blocks.get(h) or {"name": record_names.get(h, "?"), "xref": False}
        if block["name"].startswith("*") or block["xref"]:
            continue
        block_text += [f"{block['name']}: {t}" for t in shown(h)]
    return {"layouts": out_layouts, "block_text": list(dict.fromkeys(block_text)), "refs": refs,
            "layers": layer_counts, "objects": sum(layer_counts.values()), "civil": {"objects": dict(civil_objects), "layers": dict(civil_layers), "labels": {},
                                        "unread": 0}}


def read(job, dxf_path: Path, made_by: str) -> None:
    """Fill `job` from the drawing's DXF the way readers._read_cad does for a loaded drawing, from scan(): text per
    layout, title blocks, text in blocks, references, Civil 3D objects (by kind and layer), layers. The summary and
    facts["cad"]["read_as"] say it was read as a stream, and what that leaves out."""
    from . import drawings

    found = scan(dxf_path)
    for name, lines, attrs, fields in found["layouts"]:
        body = "\n".join(lines)
        if attrs:
            body += ("\n\n" if body else "") + "Block attributes:\n" + "\n".join(attrs)
        job.add_text("Model" if name.lower() == "model" else f"Layout {name}", body)
        if fields:
            job.add_text(f"Title block {name}", "\n".join(f"{k}: {v}" for k, v in fields.items()))
    if found["block_text"]:
        job.add_text("Text in blocks", "\n".join(found["block_text"]))
    for kind, path, name in found["refs"]:
        if path:
            job.add_ref(kind, path, name)
    civil = found["civil"]
    if civil["objects"]:
        objects_text, _labels = drawings.civil_text(civil)
        job.add_text("Civil 3D objects", objects_text)
        biggest = sorted(civil["objects"].items(), key=lambda kv: -kv[1])[:4]
        job.summary.append(f"{sum(civil['objects'].values()):,} Civil 3D objects ("
                           + ", ".join(f"{drawings.civil_name(k)} {n:,}" for k, n in biggest) + ")")
    job.add_text("Layers", "\n".join(f"{name}: {n}" for name, n in found["layers"].most_common()))
    titles = {name: fields for name, _l, _a, fields in found["layouts"] if fields}
    if len(titles) == 1:
        job.facts["title_block"] = next(iter(titles.values()))
    elif titles:
        job.facts["title_blocks"] = titles
    job.facts["cad"] = {"read_as": "stream (too big to load whole on this PC): text, title blocks, references, "
                                   "layers and Civil 3D objects by kind; not the Civil 3D labels or the drawing setup"}
    with_text = sum(1 for _n, lines, attrs, _f in found["layouts"] if lines or attrs)
    job.summary[:0] = [f"{found['objects']} objects", f"{with_text} layouts with text",
                       f"{len(found['layers'])} layers", "read as a stream (too big to load whole)"]
    job.reader = ("oda+" if made_by == "oda" else "") + "dxf stream"
