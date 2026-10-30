"""How a Word document is formatted, read from the .docx itself (its XML parts, with the standard library): what
pandoc's Markdown leaves out. Stored next to the text so an AI knows how the document is laid out, and compared
between versions of a document (drawing_history.py does the same for drawings).

    profile(docx)      the format as data (props "document")
    profile_text(p)    the same in Markdown (text part "Document format")
    changes(a, b)      what changed between two versions' formats, as sentences

What a profile holds:
    page setup per section (paper, orientation, margins, columns, a different first page), default and theme fonts,
    the paragraph and character styles defined (font, size, bold, color, based on) and how often each is used,
    direct formatting in the text (fonts, sizes, bold, italic, underline, colors, highlights: how often each),
    paragraph alignment, list numbering formats, tables (how many, their styles), pictures, header and footer text
    with their fields (PAGE, NUMPAGES, FILENAME ...), fields in the text (TOC, REF, SEQ ...), tracked changes and
    comments (how many, by whom), the template and the program that wrote it.

Old .doc files are converted to .docx by LibreOffice first (readers._read_word), so they get a profile too; .odt and
.rtf don't (their formats differ).
"""

from __future__ import annotations

import re
import zipfile
from collections import Counter
from xml.etree import ElementTree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
TWIPS_PER_INCH = 1440
# Paper sizes by their size in inches (portrait), for naming a section's paper.
PAPERS = {(8.5, 11.0): "Letter", (8.5, 14.0): "Legal", (11.0, 17.0): "Tabloid", (8.27, 11.69): "A4",
          (11.69, 16.54): "A3", (22.0, 34.0): "ANSI D", (24.0, 36.0): "Arch D", (17.0, 22.0): "ANSI C"}


def _xml(z: zipfile.ZipFile, name: str):
    """The parsed part `name` of the .docx, or None when it isn't in the file or isn't well-formed XML."""
    try:
        return ElementTree.fromstring(z.read(name))
    except (KeyError, ElementTree.ParseError):
        return None


def _val(el, tag: str, attr: str = "val"):
    """The w:<attr> of the child w:<tag> of `el` (None when absent)."""
    child = el.find(W + tag) if el is not None else None
    return child.get(W + attr) if child is not None else None


def _run_format(rpr) -> dict:
    """A run's (or style's) character formatting: font, size in points, bold, italic, underline, color, highlight."""
    if rpr is None:
        return {}
    out = {}
    fonts = rpr.find(W + "rFonts")
    if fonts is not None:
        font = fonts.get(W + "ascii") or fonts.get(W + "hAnsi") or fonts.get(W + "asciiTheme")
        if font:
            out["font"] = font
    size = _val(rpr, "sz")
    if size and size.isdigit():
        out["size"] = int(size) / 2
    for tag in ("b", "i", "caps", "strike"):
        el = rpr.find(W + tag)
        if el is not None and el.get(W + "val", "true") not in ("0", "false"):
            out[{"b": "bold", "i": "italic"}.get(tag, tag)] = True
    underline = _val(rpr, "u")
    if underline and underline != "none":
        out["underline"] = underline
    color = _val(rpr, "color")
    if color and color.lower() not in ("auto", "000000"):
        out["color"] = color
    highlight = _val(rpr, "highlight")
    if highlight:
        out["highlight"] = highlight
    return out


def _paper(width: float, height: float) -> str:
    """The paper's name for a page size in inches, either way round ('Letter', 'Arch D'), else its size
    ('9 x 12 in')."""
    short, long = sorted((width, height))
    for (w, h), name in PAPERS.items():
        if abs(short - w) < 0.05 and abs(long - h) < 0.05:
            return name
    return f"{width:g} x {height:g} in"


def _sections(body) -> list[dict]:
    """Each section's page setup, in order: paper and orientation, margins in inches, columns (when more than one)
    and whether its first page is different; a setting the section doesn't give is left out."""
    out = []
    for sect in body.iter(W + "sectPr"):
        size, margins, cols = sect.find(W + "pgSz"), sect.find(W + "pgMar"), sect.find(W + "cols")
        entry = {}
        if size is not None and size.get(W + "w") and size.get(W + "h"):
            width, height = int(size.get(W + "w")) / TWIPS_PER_INCH, int(size.get(W + "h")) / TWIPS_PER_INCH
            entry["paper"] = _paper(round(width, 2), round(height, 2))
            entry["orientation"] = size.get(W + "orient") or ("landscape" if width > height else "portrait")
        if margins is not None:
            entry["margins_in"] = {k: round(int(v) / TWIPS_PER_INCH, 2) for k in ("top", "bottom", "left", "right",
                                                                                  "header", "footer")
                                   if (v := margins.get(W + k)) and v.lstrip("-").isdigit()}
        if cols is not None and cols.get(W + "num", "1") != "1":
            entry["columns"] = int(cols.get(W + "num"))
        if sect.find(W + "titlePg") is not None:
            entry["different_first_page"] = True
        out.append(entry)
    return out


def _fields(root) -> Counter:
    """The fields in a part: { 'PAGE': 2, 'TOC': 1 ... } from simple fields and field codes."""
    found: Counter = Counter()
    for el in root.iter(W + "fldSimple"):
        name = (el.get(W + "instr") or "").split()
        if name:
            found[name[0].upper()] += 1
    for el in root.iter(W + "instrText"):
        name = (el.text or "").split()
        if name and name[0].isalpha():
            found[name[0].upper()] += 1
    return found


def _text(root) -> str:
    """The text of a part (a header or footer), its paragraphs joined by ' / ', at most 300 characters."""
    paragraphs = []
    for p in root.iter(W + "p"):
        text = "".join(t.text or "" for t in p.iter(W + "t")).strip()
        if text:
            paragraphs.append(text)
    return " / ".join(paragraphs)[:300]


def profile(docx) -> dict:
    """The format of a .docx (see the module docstring). {} when it isn't a readable .docx."""
    try:
        z = zipfile.ZipFile(docx)
    except (zipfile.BadZipFile, OSError):
        return {}
    with z:
        document = _xml(z, "word/document.xml")
        if document is None:
            return {}
        body = document.find(W + "body")
        styles_root = _xml(z, "word/styles.xml")
        out: dict = {"sections": _sections(body) if body is not None else []}

        # Fonts: the document defaults and the theme's heading/body fonts.
        if styles_root is not None:
            defaults = styles_root.find(f"{W}docDefaults/{W}rPrDefault/{W}rPr")
            out["default_font"] = _run_format(defaults)
        theme = _xml(z, "word/theme/theme1.xml")
        if theme is not None:
            major, minor = theme.find(f".//{A}majorFont/{A}latin"), theme.find(f".//{A}minorFont/{A}latin")
            out["theme_fonts"] = {"headings": major.get("typeface") if major is not None else None,
                                  "body": minor.get("typeface") if minor is not None else None}

        # Styles defined, and how often each is used.
        names, defined = {}, {}
        if styles_root is not None:
            for style in styles_root.iter(W + "style"):
                sid, name = style.get(W + "styleId"), _val(style, "name") or style.get(W + "styleId")
                names[sid] = name
                entry = {"type": style.get(W + "type"), **_run_format(style.find(W + "rPr"))}
                based = _val(style, "basedOn")
                if based:
                    entry["based_on"] = based
                if style.get(W + "customStyle") in ("1", "true"):
                    entry["custom"] = True
                defined[name] = entry
        used: Counter = Counter()
        alignment: Counter = Counter()
        direct: dict[str, Counter] = {"fonts": Counter(), "sizes": Counter(), "colors": Counter(),
                                      "highlights": Counter(), "bold": Counter(), "italic": Counter(),
                                      "underline": Counter()}
        if body is not None:
            for p in body.iter(W + "p"):
                ppr = p.find(W + "pPr")
                used[names.get(_val(ppr, "pStyle"), _val(ppr, "pStyle") or "Normal")] += 1
                align = _val(ppr, "jc")
                if align:
                    alignment[align] += 1
            for r in body.iter(W + "r"):
                rpr = r.find(W + "rPr")
                if rpr is None:
                    continue
                style = _val(rpr, "rStyle")
                if style:
                    used[names.get(style, style)] += 1
                f = _run_format(rpr)
                for key, bucket in (("font", "fonts"), ("size", "sizes"), ("color", "colors"),
                                    ("highlight", "highlights")):
                    if key in f:
                        direct[bucket][str(f[key])] += 1
                for key in ("bold", "italic", "underline"):
                    if key in f:
                        direct[key]["runs"] += 1
        out["styles_used"] = dict(used.most_common(40))
        # Only the styles in use (Word marks its own linked styles "custom" in every document, so that says little).
        out["styles_defined"] = {name: e for name, e in defined.items() if name in used}
        out["custom_styles"] = sorted(name for name, e in defined.items() if e.get("custom") and name in used)
        out["direct_formatting"] = {k: dict(v.most_common(12)) for k, v in direct.items() if v}
        # Theme font references ("minorHAnsi", "majorHAnsi") by the theme's font names.
        theme_fonts = out.get("theme_fonts") or {}

        def named(font):
            """A theme font reference ('minorHAnsi', 'majorHAnsi') as the theme's body or headings font when it names
            one; any other font as it is."""
            if isinstance(font, str) and font.startswith(("minor", "major")):
                return theme_fonts.get("body" if font.startswith("minor") else "headings") or font
            return font

        for entry in [out.get("default_font") or {}, *out["styles_defined"].values()]:
            if "font" in entry:
                entry["font"] = named(entry["font"])
        if "fonts" in out["direct_formatting"]:
            out["direct_formatting"]["fonts"] = {named(k): v for k, v in out["direct_formatting"]["fonts"].items()}
        out["alignment"] = dict(alignment)

        # Lists: which numbering formats and level texts.
        numbering = _xml(z, "word/numbering.xml")
        formats: Counter = Counter()
        if numbering is not None:
            for lvl in numbering.iter(W + "lvl"):
                if lvl.get(W + "ilvl") == "0":
                    formats[f"{_val(lvl, 'numFmt')} {_val(lvl, 'lvlText') or ''}".strip()] += 1
        out["list_formats"] = dict(formats.most_common(10))

        # Tables, pictures, fields, tracked changes, comments.
        tables = list(body.iter(W + "tbl")) if body is not None else []
        table_styles = Counter(names.get(_val(t.find(W + "tblPr"), "tblStyle"), _val(t.find(W + "tblPr"), "tblStyle"))
                               for t in tables if _val(t.find(W + "tblPr"), "tblStyle"))
        out["tables"] = {"count": len(tables), "styles": dict(table_styles)}
        out["pictures"] = sum(1 for _ in document.iter(W + "drawing")) + sum(1 for _ in document.iter(W + "pict"))
        out["fields"] = dict(_fields(document))
        authors: Counter = Counter()
        for tag in ("ins", "del"):
            for el in document.iter(W + tag):
                authors[el.get(W + "author", "?")] += 1
        out["tracked_changes"] = {"count": sum(authors.values()), "by": dict(authors.most_common(5))}
        comments = _xml(z, "word/comments.xml")
        out["comments"] = sum(1 for _ in comments.iter(W + "comment")) if comments is not None else 0

        # Headers and footers: their text and fields.
        parts = []
        for name in sorted(n for n in z.namelist() if re.match(r"word/(header|footer)\d*\.xml$", n)):
            root = _xml(z, name)
            if root is not None:
                text, fields = _text(root), dict(_fields(root))
                if text or fields:
                    parts.append({"part": name.split("/")[-1][:-4], "text": text, "fields": fields})
        out["headers_footers"] = parts
        app = _xml(z, "docProps/app.xml")
        if app is not None:
            ns = "{http://schemas.openxmlformats.org/officeDocument/2006/extended-properties}"
            out["template"] = (app.findtext(ns + "Template") or "").strip() or None
            out["application"] = (app.findtext(ns + "Application") or "").strip() or None
            pages = app.findtext(ns + "Pages")
            out["pages"] = int(pages) if pages and pages.isdigit() else None
    return out


def profile_text(p: dict) -> str:
    """The format in Markdown ("Document format")."""
    lines = []
    for i, s in enumerate(p.get("sections", []), 1):
        margins = ", ".join(f"{k} {v}" for k, v in s.get("margins_in", {}).items())
        lines.append(f"Section {i}: {s.get('paper', '?')} {s.get('orientation', '')}, margins (in) {margins}"
                     + (f", {s['columns']} columns" if s.get("columns") else "")
                     + (", different first page" if s.get("different_first_page") else ""))
    font = p.get("default_font") or {}
    theme = p.get("theme_fonts") or {}
    lines.append(f"Default font: {font.get('font') or theme.get('body') or '?'} {font.get('size', '')} pt; theme "
                 f"fonts: headings {theme.get('headings')}, body {theme.get('body')}")
    if p.get("styles_used"):
        lines.append("Styles used (paragraphs and runs): " + ", ".join(f"{k} {v}" for k, v in p["styles_used"].items()))
    for name, s in p.get("styles_defined", {}).items():
        detail = ", ".join(f"{k} {v}" for k, v in s.items() if k not in ("type",))
        if detail:
            lines.append(f"- {name}: {detail}")
    if p.get("direct_formatting"):
        lines.append("Direct formatting: " + "; ".join(f"{k}: " + ", ".join(f"{a} {b}" for a, b in v.items())
                                                     for k, v in p["direct_formatting"].items()))
    if p.get("alignment"):
        lines.append("Paragraph alignment: " + ", ".join(f"{k} {v}" for k, v in p["alignment"].items()))
    if p.get("list_formats"):
        lines.append("List formats: " + ", ".join(f"`{k}` {v}" for k, v in p["list_formats"].items()))
    tables = p.get("tables", {})
    lines.append(f"Tables: {tables.get('count', 0)}" + (f" (styles: {', '.join(tables['styles'])})"
                                                        if tables.get("styles") else "")
                 + f"; pictures: {p.get('pictures', 0)}; fields: "
                 + (", ".join(f"{k} {v}" for k, v in p.get("fields", {}).items()) or "none"))
    changes = p.get("tracked_changes", {})
    if changes.get("count") or p.get("comments"):
        lines.append(f"Tracked changes: {changes.get('count', 0)} (by {', '.join(changes.get('by', {}))}); "
                     f"comments: {p.get('comments', 0)}")
    for part in p.get("headers_footers", []):
        lines.append(f"{part['part']}: {part['text']}" + (f" [fields: {', '.join(part['fields'])}]"
                                                          if part["fields"] else ""))
    if p.get("template") or p.get("application"):
        lines.append(f"Template {p.get('template') or '-'}; written by {p.get('application') or '?'}"
                     + (f"; {p['pages']} pages" if p.get("pages") else ""))
    return "\n".join(lines)


def changes(a: dict, b: dict) -> list[str]:
    """What changed in the format from version `a` to `b` (both profile()), one sentence each."""
    out = []
    sa, sb = a.get("sections", []), b.get("sections", [])
    if [(s.get("paper"), s.get("orientation")) for s in sa] != [(s.get("paper"), s.get("orientation")) for s in sb]:
        out.append(f"page setup {[(s.get('paper'), s.get('orientation')) for s in sa]} -> "
                   f"{[(s.get('paper'), s.get('orientation')) for s in sb]}")
    if [s.get("margins_in") for s in sa] != [s.get("margins_in") for s in sb]:
        out.append(f"margins {[s.get('margins_in') for s in sa][:2]} -> {[s.get('margins_in') for s in sb][:2]}")
    fa, fb = a.get("default_font") or {}, b.get("default_font") or {}
    if (fa.get("font"), fa.get("size")) != (fb.get("font"), fb.get("size")):
        out.append(f"default font {fa.get('font')} {fa.get('size')} -> {fb.get('font')} {fb.get('size')}")
    ua, ub = set(a.get("styles_used", {})), set(b.get("styles_used", {}))
    if ub - ua:
        out.append("styles now used: " + ", ".join(sorted(ub - ua)[:12]))
    if ua - ub:
        out.append("styles no longer used: " + ", ".join(sorted(ua - ub)[:12]))
    da, db = a.get("styles_defined", {}), b.get("styles_defined", {})
    for name in sorted(set(da) & set(db)):
        diffs = [f"{k} {da[name].get(k)} -> {db[name].get(k)}" for k in ("font", "size", "bold", "color")
                 if da[name].get(k) != db[name].get(k)]
        if diffs:
            out.append(f"style {name}: {', '.join(diffs)}")
    for key, label in (("list_formats", "list formats"), ("fields", "fields")):
        if set(a.get(key, {})) != set(b.get(key, {})):
            out.append(f"{label} {sorted(a.get(key, {}))} -> {sorted(b.get(key, {}))}")
    ta, tb = a.get("tables", {}).get("count", 0), b.get("tables", {}).get("count", 0)
    if ta != tb:
        out.append(f"tables {ta} -> {tb}")
    ha = {h["part"]: h["text"] for h in a.get("headers_footers", [])}
    hb = {h["part"]: h["text"] for h in b.get("headers_footers", [])}
    for part in sorted(set(ha) | set(hb)):
        if ha.get(part) != hb.get(part):
            out.append(f"{part} text '{ha.get(part, '')[:60]}' -> '{hb.get(part, '')[:60]}'")
    if a.get("template") != b.get("template"):
        out.append(f"template {a.get('template')} -> {b.get('template')}")
    return out
