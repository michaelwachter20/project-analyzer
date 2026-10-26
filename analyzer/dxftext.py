"""Pull the words out of an ASCII DXF: text, multiline text, attributes, leaders, tables, block and layer names.

CADCraft's `info` reports what a drawing contains but not what it says, so drawings are converted to DXF and
read here. Title blocks usually live in block definitions or paper space, so every section is read.

Where this sits in the pipeline
-------------------------------
analyzer/extract.py's drawing handler (for .dwg/.dxf/.dwt files) converts a DWG to DXF with `cadcraft convert` (a .dxf
is used as is), calls `parse()` on the file's bytes, then:
  - writes `describe(parsed)` into the file's content.txt as the "Drawing contents" section, which intel.py later scans
    for names, dates, sheet numbers, stations ... (signals._TITLE_BLOCK expects the 'TAG = value' lines written here);
  - records each entry of `parsed.references` (xrefs, attached images, PDF/DWF/DGN underlays) as a reference in the
    `refs` table, so references.py can check whether the linked files exist in the analysed folder.
This module reads only the bytes it is given; it writes nothing and has no state between calls.

The DXF format in two paragraphs
--------------------------------
An ASCII DXF is a long list of line pairs: a "group code" line (a number saying what the next line means) and a value
line. Code 0 starts something new (a SECTION, an entity such as TEXT or INSERT, a table entry such as LAYER, an
ENDSEC ...). Code 2 right after "0 SECTION" names the section (HEADER, CLASSES, TABLES, BLOCKS, ENTITIES, OBJECTS).
Inside an entity, other codes carry its properties: 8 = layer, 1 = main text, 2 = name (block name, attribute tag),
67 = 1 when the entity is in paper space, and so on.

The parser walks the pairs once, collecting the codes of the current entity in `fields`; when the next code 0 arrives
it "flushes" the finished entity: decides what it is and keeps what's useful (its text, the block it inserts, the layer
it defines, the file it links to).

Known limits
------------
- Binary DXF is refused (ValueError); the caller reports it as a warning.
- Bytes are decoded as UTF-8 (DXF files of AutoCAD 2007 and later); a file that isn't valid UTF-8 is decoded as
  Windows-1252, the code page older DXF files almost always use in the US and Europe. (Drawings in other code pages,
  e.g. Cyrillic or Asian, would need $DWGCODEPAGE from the header; their special characters may come out wrong.)
- Lines are split on line breaks only (CR LF, LF or CR), never on other characters str.splitlines() would split on
  (form feed, U+2028...), so such a character inside a text value can't shift the code/value pairing.
- Only the group codes listed in TEXT_CODES are read; text inside custom (proxy) objects, e.g. Civil 3D labels, is not
  available in DXF and is only counted (proxy_classes).
- clean_text removes MTEXT formatting codes; the parameterless underline/overline/strike-through switches
  (\\L \\l \\O \\o \\K \\k) are removed on their own, so '{\\LNOTE} 2' becomes 'NOTE 2'.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

# Which group codes carry readable text, per entity type.
# Entity type -> group codes whose values are kept. When an entity has several of these codes, the values are joined in
# the order they appear in the file (see flush()).
#   TEXT 1               the single-line text
#   MTEXT 3, 1           multiline text: long text is split into 250-character chunks under code 3, followed by the
#                        final chunk under code 1; joined without a separator they give the full text
#   ATTRIB / ATTDEF 1    attribute value (in an inserted block) / default value (in the block definition); the
#                        attribute's tag (code 2) is added in front by flush(): 'DRAWN_BY = J. SMITH'
#   MULTILEADER / MLEADER 304   the leader's text
#   ACAD_TABLE 1, 3      table cell text
#   DIMENSION 1          text that overrides the measured value ('<>' stands for the measurement and is dropped)
#   TOLERANCE 1          geometric-tolerance text
TEXT_CODES: dict[str, tuple[str, ...]] = {
    "TEXT": ("1",),
    "MTEXT": ("3", "1"),
    "ATTRIB": ("1",),
    "ATTDEF": ("1",),
    "MULTILEADER": ("304",),
    "MLEADER": ("304",),
    "ACAD_TABLE": ("1", "3"),
    "DIMENSION": ("1",),
    "TOLERANCE": ("1",),
}


@dataclass
class DxfText:
    """Everything parse() keeps from one DXF file. describe() turns it into readable text.

    Attributes:
        texts: one tuple per text-bearing entity, in file order: (where, layer, entity type, cleaned text).
            'where' is 'model space', 'paper space', 'block <name>' (inside a block definition, e.g. a title block)
            or 'dimension' (inside the anonymous *D blocks AutoCAD draws dimensions with). Layer may be ''.
            Example: ('block TITLEBLOCK', 'TB', 'ATTRIB', 'DRAWN_BY = J. SMITH').
        inserts: block name -> how many INSERT entities place it (in model space, paper space and inside other blocks).
        layers: layer names from the LAYER table, in file order.
        entity_counts: entity type -> count, for the ENTITIES and BLOCKS sections (BLOCK records themselves included).
            Kept for completeness; describe() does not print it.
        proxy_classes: 'proxy class #<n>' -> count of ACAD_PROXY_ENTITY / ACAD_PROXY_OBJECT records. <n> is the
            application class number from group code 91 (classes are numbered by their order in the CLASSES section),
            not a readable class name; 'proxy' when the code is missing.
        references: files the drawing points to: (kind, path as saved in the drawing, name). kind is 'xref',
            'linked image', 'PDF underlay', 'DWF underlay', 'DGN underlay' or 'underlay'; name is the xref's block name
            ('' for images and underlays). The path is often on the original project's drive.
    """
    texts: list[tuple[str, str, str, str]] = field(default_factory=list)  # (where, layer, type, text)
    inserts: Counter = field(default_factory=Counter)  # block name -> times inserted
    layers: list[str] = field(default_factory=list)
    entity_counts: Counter = field(default_factory=Counter)
    proxy_classes: Counter = field(default_factory=Counter)  # e.g. Civil 3D objects stored as proxies
    references: list[tuple[str, str, str]] = field(default_factory=list)  # (kind, path as saved, name)


# Object types (in the OBJECTS section) that define an attached file, -> the reference kind recorded for them.
# For each, group code 1 holds the file path as saved in the drawing.
_LINKED_FILES = {"IMAGEDEF": "linked image", "PDFDEFINITION": "PDF underlay", "DWFDEFINITION": "DWF underlay",
                 "DGNDEFINITION": "DGN underlay", "UNDERLAYDEFINITION": "underlay"}


# MTEXT inline formatting codes that take parameters: a backslash, one code letter, then its parameters up to an
# optional ';'.
#   \A alignment, \C / \c colour, \F / \f font, \H height, \Q slant, \T tracking, \W width, \p paragraph settings,
#   \a \q (lowercase variants).
# Examples removed: '\fArial|b1|i0;' '\H2.5x;' '\C1;'.
_FORMAT_CODES = re.compile(r"\\[ACFHQTWfcpaq][^;\\{}]*;?")
# On/off switches with NO parameters: \L \l underline, \O \o overline, \K \k strike-through. Only the two characters
# are removed, so '{\LNOTE} 2' keeps its text: 'NOTE 2'. (They must not go through _FORMAT_CODES, whose parameter part
# would swallow the following words.)
_TOGGLE_CODES = re.compile(r"\\[LlOoKk]")
# Stacked text (fractions, tolerances): '\S1/2;', '\S1#2;' or '\S+0.1^-0.1;'. Group 1 is the top part (anything up to
# '^', '#' or '/'), group 2 the bottom part up to ';'. Rewritten as 'top/bottom'.
_STACK = re.compile(r"\\S([^;^#/]*)[\^#/]([^;]*);")
# Unicode escapes: '\U+00B0' -> '°'. Group 1 is four hex digits.
_UNICODE = re.compile(r"\\U\+([0-9A-Fa-f]{4})")
# AutoCAD's %% control codes for symbols (either case): %%c diameter, %%d degree, %%p plus/minus.
_SPECIAL = {"%%c": "Ø", "%%C": "Ø", "%%d": "°", "%%D": "°", "%%p": "±", "%%P": "±"}


def clean_text(value: str) -> str:
    """Turn a raw DXF text value (with MTEXT formatting codes) into plain text.

    Order of the steps matters:
      1. '\\U+XXXX' escapes -> the character.
      2. '\\P' (paragraph break) -> newline, '\\~' (non-breaking space) -> space, '\\\\' (escaped backslash) -> '\\'.
      3. Stacked fractions '\\S1#2;' -> '1/2'.
      4. Formatting codes (font, height, colour ...) removed, then grouping braces { } removed.
      5. '%%c' / '%%d' / '%%p' -> 'Ø' / '°' / '±'; '%%u' / '%%o' (underline/overline toggles) removed.
    Other '%%nnn' character codes are left as they are.

    Args:
        value: the text as stored in the DXF (one value, or several MTEXT chunks already joined).

    Returns:
        The plain text, stripped of surrounding whitespace; may contain newlines.
        Example: r'{\\fArial|b1;Hello}\\PWorld %%c12 \\S1#2;' -> 'Hello\\nWorld Ø12 1/2'.
    """
    value = _UNICODE.sub(lambda m: chr(int(m.group(1), 16)), value)
    value = value.replace("\\P", "\n").replace("\\~", " ").replace("\\\\", "\\")
    value = _STACK.sub(lambda m: f"{m.group(1)}/{m.group(2)}", value)
    value = _TOGGLE_CODES.sub("", value)
    value = _FORMAT_CODES.sub("", value)
    value = value.replace("{", "").replace("}", "")
    for code, char in _SPECIAL.items():
        value = value.replace(code, char)
    value = re.sub(r"%%[uUoO]", "", value)
    return value.strip()


def parse(data: bytes) -> DxfText:
    """Read an ASCII DXF and collect its texts, inserted blocks, layers, proxy objects and linked files.

    Args:
        data: the whole DXF file as bytes.

    Returns:
        A DxfText (see its docstring for the shape of each field).

    Raises:
        ValueError: when the data is a binary DXF (it starts with 'AutoCAD Binary DXF'). Malformed ASCII input does not
            raise; whatever can be paired up is read.
    """
    if data.startswith(b"AutoCAD Binary DXF"):
        raise ValueError("binary DXF is not supported")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        # Not UTF-8: a DXF older than AutoCAD 2007 in its Windows code page (almost always 1252 in the US/Europe).
        text = data.decode("cp1252", errors="replace")
    # Split on line breaks only: str.splitlines() would also split on form feed, U+2028 etc. inside a text value.
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    result = DxfText()

    # Parser state while walking the code/value pairs:
    section = ""  # current section name ('ENTITIES', 'BLOCKS', 'TABLES' ...); '' between sections
    block = ""  # name of the block definition being read (BLOCKS section), '' outside one
    etype = ""  # type of the entity/record being collected ('TEXT', 'INSERT', 'LAYER' ...); '' when none
    fields: list[tuple[str, str]] = []  # (group code, value) pairs of that entity, in file order; values not stripped

    def flush() -> None:
        """Finish the entity collected in `etype`/`fields` and record what it contributes to `result`.

        Called each time a new code 0 starts, and once at the end of the file. Reads the enclosing `section` and
        `block` to decide where a text lives. Branches return early once they have recorded what they need, so after
        the counting step an entity contributes to at most one of: layers, inserts, proxy_classes or texts. (Linked
        file definitions return before being counted; BLOCK records are checked for xrefs and then counted.)
        """
        if not etype:
            return
        # Files the drawing points to: xrefs (blocks flagged external) and attached images / underlays.
        if etype in _LINKED_FILES:
            path = next((v for c, v in fields if c == "1"), "").strip()
            if path:
                result.references.append((_LINKED_FILES[etype], path, ""))
            return
        if etype == "BLOCK" and section == "BLOCKS":
            # Block flags (code 70) are a bit field; bit value 4 means "this block is an external reference (xref)".
            # Code 1 then holds the path of the referenced drawing. The flags may be padded with spaces or negative,
            # hence the strip/lstrip before the digit check.
            flags = next((v for c, v in fields if c == "70"), "0").strip()
            path = next((v for c, v in fields if c == "1"), "").strip()
            if flags.lstrip("-").isdigit() and int(flags) & 4 and path:
                result.references.append(("xref", path, block))
            # No return: the BLOCK record is still counted below.
        if section in ("ENTITIES", "BLOCKS"):
            result.entity_counts[etype] += 1
        if section == "TABLES" and etype == "LAYER":
            name = next((v for c, v in fields if c == "2"), "")
            if name:
                result.layers.append(name)
            return
        if section == "CLASSES" and etype == "CLASS":
            return
        if etype == "INSERT":
            # A placed block; code 2 is the name of the block it shows.
            name = next((v for c, v in fields if c == "2"), "")
            if name:
                result.inserts[name] += 1
            return
        if etype in ("ACAD_PROXY_ENTITY", "ACAD_PROXY_OBJECT"):
            # Custom objects from another application (e.g. Civil 3D) that AutoCAD can't interpret: only counted.
            cls = next((v for c, v in fields if c == "91"), "")
            result.proxy_classes[f"proxy class #{cls}" if cls else "proxy"] += 1
            return
        codes = TEXT_CODES.get(etype)
        if not codes:
            return
        # Values of the text codes, in file order (for MTEXT that puts the code 3 chunks before the final code 1).
        parts = [v for c, v in fields if c in codes]
        if etype == "DIMENSION":
            # '' or '<>' means "show the measured value", which is not stored as text: nothing to keep.
            parts = [p for p in parts if p and p != "<>"]
        # MTEXT chunks are pieces of one string, so they are glued together; other multi-value entities (table cells)
        # are separate texts, joined with ' | '.
        joined = clean_text("".join(parts) if etype == "MTEXT" else " | ".join(p for p in parts if p))
        if not joined:
            return
        layer = next((v for c, v in fields if c == "8"), "")
        if etype in ("ATTRIB", "ATTDEF"):
            # Put the attribute's tag in front: 'SHEET_NO = C-101'. signals._TITLE_BLOCK relies on this 'TAG = value'
            # form to find 'DRAWN BY = ...' style names.
            tag = next((v for c, v in fields if c == "2"), "")
            if tag:
                joined = f"{tag} = {joined}"
        # Group code 67 = 1 marks an entity in paper space (a layout) rather than model space.
        paper = any(c == "67" and v.strip() == "1" for c, v in fields)
        if section == "BLOCKS" and block.upper().startswith("*D"):
            where = "dimension"  # anonymous blocks AutoCAD draws dimensions with
        elif section == "BLOCKS" and block and not block.lower().startswith(("*model_space", "*paper_space")):
            # A real block definition (title block, symbol, detail ...). *Model_Space and *Paper_Space* are block
            # records that hold the layouts' own entities, so they are treated as model/paper space instead.
            where = f"block {block}"
        elif paper or block.lower().startswith("*paper_space"):
            where = "paper space"
        else:
            where = "model space"
        result.texts.append((where, layer, etype, joined))

    # Walk the file two lines at a time: lines[i] is the group code, lines[i + 1] its value. A trailing unpaired line
    # is ignored.
    for i in range(0, len(lines) - 1, 2):
        code = lines[i].strip()
        value = lines[i + 1]
        if code == "0":
            # A new entity/marker starts: finish the previous one first, then reset the collection.
            flush()
            etype, fields = value.strip(), []
            if etype == "SECTION":
                # The section name follows as code 2 (handled below).
                section = ""
            elif etype == "ENDSEC":
                # Clear etype so the ENDSEC marker itself is never flushed as an entity.
                section, block, etype = "", "", ""
            elif etype == "ENDBLK":
                # End of a block definition: later entities are no longer "inside" it.
                block, etype = "", ""
            continue
        if etype == "SECTION" and code == "2":
            section = value.strip()
            # The SECTION marker is not an entity; nothing to flush for it.
            etype = ""
            continue
        if etype == "BLOCK" and code == "2" and section == "BLOCKS":
            # Remember the block's name so the entities that follow (until ENDBLK) know which block they belong to.
            block = value.strip()
        fields.append((code, value))
    # The last entity has no following code 0 to trigger it.
    flush()
    return result


def describe(result: DxfText, max_texts: int = 20000) -> str:
    """Render a parsed drawing as plain text for content.txt (the "Drawing contents" section).

    Output, in this order (sections are omitted when empty):
        Layers (N): A, B, C
        Blocks inserted (N kinds): TITLEBLOCK x12, NORTH x3, ...      (the 100 most used)
        Proxy objects (...): proxy class #500 x40, ...
        <blank line>
        Text in the drawing (N items):
        [block TITLEBLOCK, layer TB] DRAWN_BY = J. SMITH
        [model space] 12+50 BEGIN CURVE
        ...

    Each text appears once per place: repeated (where, text) pairs are skipped (a title block attribute repeated on
    every layout is written once per 'where'). The layer is shown only when there is one.

    Args:
        result: the output of parse().
        max_texts: most text lines to write; after that a '... N more not shown' line ends the list, where N counts
            only the distinct (where, text) pairs left out.

    Returns:
        The text, lines separated by '\\n' (no trailing newline). An empty string when nothing was found.
    """
    out: list[str] = []
    if result.layers:
        out.append(f"Layers ({len(result.layers)}): " + ", ".join(result.layers))
    if result.inserts:
        top = ", ".join(f"{name} x{n}" for name, n in result.inserts.most_common(100))
        out.append(f"Blocks inserted ({len(result.inserts)} kinds): {top}")
    if result.proxy_classes:
        out.append(
            "Proxy objects (custom objects from another program, e.g. Civil 3D; only their outline is stored): "
            + ", ".join(f"{k} x{n}" for k, n in result.proxy_classes.most_common())
        )
    if result.texts:
        out.append("")
        # The count shown here includes duplicates; the list below doesn't.
        out.append(f"Text in the drawing ({len(result.texts)} items):")
        seen: set[tuple[str, str]] = set()  # (where, text) pairs already written
        shown = 0
        for where, layer, etype, text in result.texts:
            key = (where, text)
            if key in seen:
                continue
            seen.add(key)
            if shown >= max_texts:
                distinct = len({(w, t) for w, _, _, t in result.texts})
                out.append(f"... {distinct - shown} more not shown")
                break
            out.append(f"[{where}{', layer ' + layer if layer else ''}] {text}")
            shown += 1
    return "\n".join(out)
