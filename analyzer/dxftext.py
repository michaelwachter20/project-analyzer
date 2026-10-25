"""Pull the words out of an ASCII DXF: text, multiline text, attributes, leaders, tables, block and layer names.

CADCraft's `info` reports what a drawing contains but not what it says, so drawings are converted to DXF and
read here. Title blocks usually live in block definitions or paper space, so every section is read.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

# Which group codes carry readable text, per entity type.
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
    texts: list[tuple[str, str, str, str]] = field(default_factory=list)  # (where, layer, type, text)
    inserts: Counter = field(default_factory=Counter)  # block name -> times inserted
    layers: list[str] = field(default_factory=list)
    entity_counts: Counter = field(default_factory=Counter)
    proxy_classes: Counter = field(default_factory=Counter)  # e.g. Civil 3D objects stored as proxies
    references: list[tuple[str, str, str]] = field(default_factory=list)  # (kind, path as saved, name)


_LINKED_FILES = {"IMAGEDEF": "linked image", "PDFDEFINITION": "PDF underlay", "DWFDEFINITION": "DWF underlay",
                 "DGNDEFINITION": "DGN underlay", "UNDERLAYDEFINITION": "underlay"}


_FORMAT_CODES = re.compile(r"\\[ACFHLOQTWfcpaqlo][^;\\{}]*;?")
_STACK = re.compile(r"\\S([^;^#/]*)[\^#/]([^;]*);")
_UNICODE = re.compile(r"\\U\+([0-9A-Fa-f]{4})")
_SPECIAL = {"%%c": "Ø", "%%C": "Ø", "%%d": "°", "%%D": "°", "%%p": "±", "%%P": "±"}


def clean_text(value: str) -> str:
    value = _UNICODE.sub(lambda m: chr(int(m.group(1), 16)), value)
    value = value.replace("\\P", "\n").replace("\\~", " ").replace("\\\\", "\\")
    value = _STACK.sub(lambda m: f"{m.group(1)}/{m.group(2)}", value)
    value = _FORMAT_CODES.sub("", value)
    value = value.replace("{", "").replace("}", "")
    for code, char in _SPECIAL.items():
        value = value.replace(code, char)
    value = re.sub(r"%%[uUoO]", "", value)
    return value.strip()


def parse(data: bytes) -> DxfText:
    if data.startswith(b"AutoCAD Binary DXF"):
        raise ValueError("binary DXF is not supported")
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    result = DxfText()

    section = ""
    block = ""
    etype = ""
    fields: list[tuple[str, str]] = []

    def flush() -> None:
        if not etype:
            return
        # Files the drawing points to: xrefs (blocks flagged external) and attached images / underlays.
        if etype in _LINKED_FILES:
            path = next((v for c, v in fields if c == "1"), "").strip()
            if path:
                result.references.append((_LINKED_FILES[etype], path, ""))
            return
        if etype == "BLOCK" and section == "BLOCKS":
            flags = next((v for c, v in fields if c == "70"), "0").strip()
            path = next((v for c, v in fields if c == "1"), "").strip()
            if flags.lstrip("-").isdigit() and int(flags) & 4 and path:
                result.references.append(("xref", path, block))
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
            name = next((v for c, v in fields if c == "2"), "")
            if name:
                result.inserts[name] += 1
            return
        if etype in ("ACAD_PROXY_ENTITY", "ACAD_PROXY_OBJECT"):
            cls = next((v for c, v in fields if c == "91"), "")
            result.proxy_classes[f"proxy class #{cls}" if cls else "proxy"] += 1
            return
        codes = TEXT_CODES.get(etype)
        if not codes:
            return
        parts = [v for c, v in fields if c in codes]
        if etype == "DIMENSION":
            parts = [p for p in parts if p and p != "<>"]
        joined = clean_text("".join(parts) if etype == "MTEXT" else " | ".join(p for p in parts if p))
        if not joined:
            return
        layer = next((v for c, v in fields if c == "8"), "")
        if etype in ("ATTRIB", "ATTDEF"):
            tag = next((v for c, v in fields if c == "2"), "")
            if tag:
                joined = f"{tag} = {joined}"
        paper = any(c == "67" and v.strip() == "1" for c, v in fields)
        if section == "BLOCKS" and block.upper().startswith("*D"):
            where = "dimension"  # anonymous blocks AutoCAD draws dimensions with
        elif section == "BLOCKS" and block and not block.lower().startswith(("*model_space", "*paper_space")):
            where = f"block {block}"
        elif paper or block.lower().startswith("*paper_space"):
            where = "paper space"
        else:
            where = "model space"
        result.texts.append((where, layer, etype, joined))

    for i in range(0, len(lines) - 1, 2):
        code = lines[i].strip()
        value = lines[i + 1]
        if code == "0":
            flush()
            etype, fields = value.strip(), []
            if etype == "SECTION":
                section = ""
            elif etype == "ENDSEC":
                section, block, etype = "", "", ""
            elif etype == "ENDBLK":
                block, etype = "", ""
            continue
        if etype == "SECTION" and code == "2":
            section = value.strip()
            etype = ""
            continue
        if etype == "BLOCK" and code == "2" and section == "BLOCKS":
            block = value.strip()
        fields.append((code, value))
    flush()
    return result


def describe(result: DxfText, max_texts: int = 20000) -> str:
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
        out.append(f"Text in the drawing ({len(result.texts)} items):")
        seen: set[tuple[str, str]] = set()
        shown = 0
        for where, layer, etype, text in result.texts:
            key = (where, text)
            if key in seen:
                continue
            seen.add(key)
            if shown >= max_texts:
                out.append(f"... {len(result.texts) - shown} more not shown")
                break
            out.append(f"[{where}{', layer ' + layer if layer else ''}] {text}")
            shown += 1
    return "\n".join(out)
