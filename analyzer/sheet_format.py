"""How an Excel workbook is formatted, sheet by sheet (with openpyxl): what the Markdown tables leave out.
Stored next to the text so an AI knows how each tab is laid out and calculated, and compared between versions of a
workbook (drawing_history.document_events, the same way as Word documents).

    profile(xlsx)      the format as data (props "workbook")
    profile_text(p)    the same in Markdown (text part "Workbook format")
    changes(a, b)      what changed between two versions' formats, as sentences

What a profile holds, per sheet: visibility, tab color, used range, frozen panes, gridlines, zoom, column widths
that aren't the default, custom row heights, merged ranges, fonts / fills / borders / number formats / alignment in
use (how many cells each), formulas (how many, the functions used, the commonest shapes with cell references taken
out: "=SUM(R:R)"), conditional formatting and data validation rules, tables and their styles, charts and pictures,
autofilter, and the print setup (orientation, paper, fit to page, print area and titles, margins, header and footer).
For the workbook: sheet order, defined names, the default font, who wrote it and with what program.

Big workbooks (over FULL_READ_MB) are read cell by cell without loading them whole (openpyxl read-only): cell
formats and formulas are still counted, but column widths, merged cells, conditional formatting, validation and
print setup aren't available that way. At most MAX_CELLS cells per sheet are looked at.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

FULL_READ_MB = 15
MAX_CELLS = 200_000
TOP = 12  # how many of each kind of format are listed
# A cell, range, column or row reference, with its sheet ('Cut Depth'!$A$1:$B$9, A:A, 3:3, Data!C5); not a
# function name such as LOG10( and not the middle of a word.
_REF = re.compile(r"(?:'[^'!,()]+'!|(?<![\w.])[A-Za-z_][\w.]*!)?(?<![\w.$])(?:\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?"
                  r"|\$?[A-Z]{1,3}:\$?[A-Z]{1,3}|\$?\d+:\$?\d+)(?![\w(])")
_FUNC = re.compile(r"([A-Z][A-Z0-9.]+)\(")
PAPERS = {"1": "Letter", "3": "Tabloid", "5": "Legal", "8": "A3", "9": "A4", "17": "11x17", "24": "ANSI C",
          "25": "ANSI D", "26": "ANSI E"}


def _color(c) -> str | None:
    """An openpyxl Color as 'FF0000', 'theme 4', 'indexed 10' (None when unset or automatic)."""
    if c is None:
        return None
    try:
        if c.type == "rgb" and isinstance(c.rgb, str) and c.rgb not in ("00000000", "FF000000"):
            return c.rgb[-6:]
        if c.type == "theme":
            return f"theme {c.theme}" + (f" tint {round(c.tint, 2)}" if c.tint else "")
        if c.type == "indexed" and c.indexed not in (64, None):
            return f"indexed {c.indexed}"
    except (AttributeError, TypeError):
        pass
    return None


def _font(f) -> str:
    """An openpyxl Font in a few words: 'Calibri 11 bold FF0000' (name, size, bold / italic / underline, color)."""
    bits = [f.name or "?", f"{f.sz:g}" if f.sz else ""]
    bits += [w for w, on in (("bold", f.b), ("italic", f.i), ("underline", f.u)) if on]
    color = _color(f.color)
    if color:
        bits.append(color)
    return " ".join(b for b in bits if b)


def _border(b) -> str | None:
    """A cell's border: 'all thin' when the four sides share one style, else each side that has one ('left thin,
    bottom double'); None for no border."""
    sides = [f"{n} {s.style}" for n, s in (("left", b.left), ("right", b.right), ("top", b.top), ("bottom", b.bottom))
             if s is not None and s.style]
    if not sides:
        return None
    styles = {s.split(" ", 1)[1] for s in sides}
    return f"all {styles.pop()}" if len(sides) == 4 and len(styles) == 1 else ", ".join(sides)


def _shape(formula: str) -> str:
    """A formula with its cell references replaced by R, so copies down a column count as one shape. Text in
    quotes ("EQ", "P") is kept as written."""
    parts = re.split(r'("[^"]*")', formula)
    return "".join(p if p.startswith('"') else _REF.sub("R", p.replace(" ", "")) for p in parts)[:120]


def _frozen(ws) -> str | None:
    """The cell where the panes are frozen ('F2': rows 1 and columns A-E stay in view), None when not frozen."""
    from openpyxl.utils import get_column_letter

    pane = ws.sheet_view.pane if ws.sheet_view is not None else None
    if pane is None or pane.state not in ("frozen", "frozenSplit"):
        return None
    return f"{get_column_letter(int(pane.xSplit or 0) + 1)}{int(pane.ySplit or 0) + 1}"


def _sheet(ws, full: bool) -> dict:
    """One worksheet's format, as the module docstring lists it.

    Cells are looked at row by row (at most MAX_CELLS; "cells_capped" says when the sheet had more), skipping empty
    cells with no style: their fonts, solid fills, borders, number formats other than General, alignment, and the
    formulas with their functions and shapes. Each kind lists its TOP commonest with how many cells use it.

    Args:
        ws: an openpyxl worksheet.
        full: the workbook was loaded whole. False (read-only mode, a big workbook) gives only the cell counts above:
            column widths, row heights, merged cells, rules, validation, tables, charts and print setup need the
            whole workbook.

    Returns:
        {"name", "state", "cells", "fonts", ...}, without the entries that are empty or 0 (name and state stay).
    """
    s: dict = {"name": ws.title, "state": getattr(ws, "sheet_state", "visible")}
    fonts, fills, borders, numbers, align = Counter(), Counter(), Counter(), Counter(), Counter()
    funcs, shapes = Counter(), Counter()
    cells = formulas = 0
    # A workbook loaded whole knows which cells it has; going through its rows instead made every cell of the used
    # range, a million rows of them for one stray cell at the bottom of a sheet.
    rows = [[cell for _place, cell in sorted(ws._cells.items())]] if full else ws.iter_rows()
    for row in rows:
        for cell in row:
            if cells >= MAX_CELLS:
                break
            value = getattr(cell, "value", None)
            if value is None and not getattr(cell, "has_style", False):
                continue
            cells += 1
            try:
                fonts[_font(cell.font)] += 1
                fill = cell.fill
                if fill is not None and fill.fill_type == "solid":
                    color = _color(fill.fgColor)
                    if color:
                        fills[color] += 1
                border = _border(cell.border)
                if border:
                    borders[border] += 1
                if cell.number_format and cell.number_format != "General":
                    numbers[cell.number_format] += 1
                a = cell.alignment
                for name, on in (("wrap", a.wrap_text), (f"horizontal {a.horizontal}", a.horizontal),
                                 (f"vertical {a.vertical}", a.vertical not in (None, "bottom")),
                                 (f"rotated {a.text_rotation}", a.text_rotation)):
                    if on:
                        align[name] += 1
            except (AttributeError, TypeError, IndexError):
                pass
            if isinstance(value, str) and value.startswith("="):
                formulas += 1
                funcs.update(_FUNC.findall(value))
                shapes[_shape(value)] += 1
        if cells >= MAX_CELLS:
            s["cells_capped"] = MAX_CELLS
            break
    s["used_range"] = getattr(ws, "dimensions", None) if full else None
    s["cells"] = cells
    s["fonts"] = dict(fonts.most_common(TOP))
    s["fills"] = dict(fills.most_common(TOP))
    s["borders"] = dict(borders.most_common(TOP))
    s["number_formats"] = dict(numbers.most_common(TOP))
    s["alignment"] = dict(align.most_common(TOP))
    s["formulas"] = formulas
    s["functions"] = dict(funcs.most_common(TOP * 2))
    s["formula_shapes"] = dict(shapes.most_common(TOP))
    if not full:
        return {k: v for k, v in s.items() if v not in (None, {}, 0) or k in ("name", "state")}
    props = ws.sheet_properties
    s["tab_color"] = _color(props.tabColor) if props is not None else None
    view = ws.sheet_view
    s["frozen_at"] = _frozen(ws)
    s["gridlines"] = view.showGridLines if view is not None and view.showGridLines is False else None
    s["zoom"] = view.zoomScale if view is not None and view.zoomScale not in (None, 100) else None
    default_width = ws.sheet_format.defaultColWidth or 8.43
    widths = {}
    for key, dim in ws.column_dimensions.items():
        if dim.width and abs(dim.width - default_width) > 0.5 and not dim.hidden:
            span = key if dim.min == dim.max else f"{key}:{dim.max}"
            widths[span] = round(dim.width, 1)
    s["column_widths"] = dict(list(widths.items())[:40])
    s["hidden_columns"] = [k for k, d in ws.column_dimensions.items() if d.hidden][:20]
    heights = Counter(round(d.height, 1) for d in ws.row_dimensions.values() if d.height)
    s["row_heights"] = {f"{h:g}": n for h, n in heights.most_common(6)}
    merged = [str(r) for r in ws.merged_cells.ranges]
    s["merged"] = {"count": len(merged), "first": merged[:8]} if merged else None
    rules = Counter()
    for rng in ws.conditional_formatting:
        for rule in rng.rules:
            rules[rule.type + (f" {rule.operator}" if rule.operator else "")] += 1
    s["conditional_formatting"] = dict(rules)
    checks = Counter()
    for dv in ws.data_validations.dataValidation if ws.data_validations else []:
        checks[(dv.type or "any") + (f" {dv.formula1}"[:60] if dv.type == "list" and dv.formula1 else "")] += 1
    s["data_validation"] = dict(checks)
    s["tables"] = {t.name: (t.tableStyleInfo.name if t.tableStyleInfo else None) for t in ws.tables.values()}
    s["charts"] = len(getattr(ws, "_charts", []))
    s["pictures"] = len(getattr(ws, "_images", []))
    s["autofilter"] = ws.auto_filter.ref if ws.auto_filter and ws.auto_filter.ref else None
    setup, fit = ws.page_setup, ws.sheet_properties.pageSetUpPr if ws.sheet_properties else None
    printing = {"orientation": setup.orientation, "paper": PAPERS.get(str(setup.paperSize), setup.paperSize),
                "scale": setup.scale if setup.scale not in (None, 100) else None}
    if fit is not None and fit.fitToPage:
        printing["fit_to"] = f"{setup.fitToWidth or 1} wide x {setup.fitToHeight or 'any'} tall"
    if ws.print_area:
        printing["area"] = ws.print_area if isinstance(ws.print_area, str) else ", ".join(ws.print_area)
    if ws.print_title_rows or ws.print_title_cols:
        printing["titles"] = ", ".join(t for t in (ws.print_title_rows, ws.print_title_cols) if t)
    m = ws.page_margins
    if m is not None:
        printing["margins_in"] = {k: round(getattr(m, k), 2) for k in ("left", "right", "top", "bottom")}
    for part, hf in (("header", ws.oddHeader), ("footer", ws.oddFooter)):
        text = " | ".join(x.text for x in (hf.left, hf.center, hf.right) if x is not None and x.text)
        if text:
            printing[part] = text[:200]
    s["print"] = {k: v for k, v in printing.items() if v not in (None, "")}
    return {k: v for k, v in s.items() if v not in (None, {}, [], 0) or k in ("name", "state")}


def profile(xlsx) -> dict | None:
    """The workbook's format (see the module docstring), or None when openpyxl can't open it."""
    import openpyxl

    path = Path(xlsx)
    full = path.stat().st_size <= FULL_READ_MB * 1024 * 1024
    try:
        wb = openpyxl.load_workbook(str(path), read_only=not full, data_only=False, keep_links=False)
    except Exception:  # noqa: BLE001 - not an openpyxl workbook (or damaged): the text is still read
        return None
    try:
        p: dict = {"full": full, "sheets": [_sheet(ws, full) for ws in wb.worksheets]}
        p["sheet_order"] = [ws.title for ws in wb.worksheets]
        if getattr(wb, "chartsheets", None):
            p["chart_sheets"] = [c.title for c in wb.chartsheets]
        try:
            names = list(wb.defined_names.keys()) if hasattr(wb.defined_names, "keys") else \
                [d.name for d in wb.defined_names.definedName]
            p["defined_names"] = sorted(n for n in names if not n.startswith("_xlnm"))[:40]
        except (AttributeError, TypeError):
            pass
        try:
            p["default_font"] = _font(wb._fonts[0])
        except (AttributeError, IndexError, TypeError):
            pass
        props = wb.properties
        if props is not None:
            p["written_by"] = {k: str(v) for k, v in (("creator", props.creator), ("last_modified_by",
                               props.lastModifiedBy), ("modified", props.modified)) if v}
        return {k: v for k, v in p.items() if v not in (None, [], {})}
    finally:
        wb.close()


def _counts(d: dict, limit: int = 6) -> str:
    """The first `limit` entries of a {format: cells} dict as text: 'Calibri 11 (120), Arial 10 bold (8)'."""
    return ", ".join(f"{k} ({v})" for k, v in list(d.items())[:limit])


def profile_text(p: dict) -> str:
    """The format in Markdown ("Workbook format")."""
    lines = [f"Sheets: {', '.join(p.get('sheet_order', []))}"
             + (f"; chart sheets: {', '.join(p['chart_sheets'])}" if p.get("chart_sheets") else "")
             + (f"; default font {p['default_font']}" if p.get("default_font") else "")]
    if p.get("defined_names"):
        lines.append("Defined names: " + ", ".join(p["defined_names"]))
    if not p.get("full"):
        lines.append("(Large workbook: cell formats and formulas only; widths, merged cells, rules and print setup "
                     "not read.)")
    for s in p.get("sheets", []):
        head = f"## Sheet {s['name']}" + (f" ({s['state']})" if s.get("state") != "visible" else "")
        bits = [f"range {s['used_range']}" if s.get("used_range") else "", f"tab color {s['tab_color']}"
                if s.get("tab_color") else "", f"frozen at {s['frozen_at']}" if s.get("frozen_at") else "",
                "no gridlines" if s.get("gridlines") is False else "", f"zoom {s['zoom']}%" if s.get("zoom") else ""]
        lines += ["", head]
        if any(bits):
            lines.append(", ".join(b for b in bits if b))
        for key, label in (("fonts", "Fonts"), ("fills", "Fills"), ("borders", "Borders"),
                           ("number_formats", "Number formats"), ("alignment", "Alignment")):
            if s.get(key):
                lines.append(f"{label}: " + _counts(s[key]))
        if s.get("column_widths"):
            lines.append("Column widths: " + ", ".join(f"{k} {v}" for k, v in list(s["column_widths"].items())[:20]))
        if s.get("hidden_columns"):
            lines.append("Hidden columns: " + ", ".join(s["hidden_columns"]))
        if s.get("merged"):
            lines.append(f"Merged cells: {s['merged']['count']} ({', '.join(s['merged']['first'])})")
        if s.get("formulas"):
            lines.append(f"Formulas: {s['formulas']:,}" + ("; functions: " + _counts(s["functions"], 12)
                                                           if s.get("functions") else ""))
            for shape, n in list(s.get("formula_shapes", {}).items())[:6]:
                lines.append(f"- `{shape}` ({n})")
        for key, label in (("conditional_formatting", "Conditional formatting"),
                           ("data_validation", "Data validation"), ("tables", "Tables")):
            if s.get(key):
                lines.append(f"{label}: " + ", ".join(f"{k} ({v})" for k, v in s[key].items()))
        extras = [f"{s['charts']} charts" if s.get("charts") else "", f"{s['pictures']} pictures"
                  if s.get("pictures") else "", f"filter {s['autofilter']}" if s.get("autofilter") else ""]
        if any(extras):
            lines.append(", ".join(e for e in extras if e))
        if s.get("print"):
            lines.append("Print: " + ", ".join(f"{k} {v}" for k, v in s["print"].items()))
    return "\n".join(lines)


def changes(a: dict, b: dict) -> list[str]:
    """What changed in the format from version `a` to `b` (both profile()), one sentence each."""
    out = []
    oa, ob = a.get("sheet_order", []), b.get("sheet_order", [])
    if set(ob) - set(oa):
        out.append("sheets added: " + ", ".join(s for s in ob if s not in oa)[:200])
    if set(oa) - set(ob):
        out.append("sheets removed: " + ", ".join(s for s in oa if s not in ob)[:200])
    if [s for s in oa if s in ob] != [s for s in ob if s in oa]:
        out.append("sheet order changed")
    sa = {s["name"]: s for s in a.get("sheets", [])}
    sb = {s["name"]: s for s in b.get("sheets", [])}
    for name in [n for n in ob if n in sa and n in sb]:
        x, y = sa[name], sb[name]
        said = []
        for key, label in (("number_formats", "number formats"), ("fonts", "fonts"), ("fills", "fills"),
                           ("functions", "functions"), ("conditional_formatting", "conditional formatting"),
                           ("data_validation", "data validation"), ("tables", "tables")):
            new, old = set(y.get(key, {})) - set(x.get(key, {})), set(x.get(key, {})) - set(y.get(key, {}))
            if new:
                said.append(f"new {label} {', '.join(sorted(map(str, new))[:5])}")
            if old and key in ("functions", "conditional_formatting", "data_validation", "tables"):
                said.append(f"{label} no longer used {', '.join(sorted(map(str, old))[:5])}")
        if x.get("column_widths") != y.get("column_widths") and (x.get("column_widths") or y.get("column_widths")):
            said.append("column widths changed")
        if (x.get("merged") or {}).get("count") != (y.get("merged") or {}).get("count"):
            said.append(f"merged cells {(x.get('merged') or {}).get('count', 0)} -> "
                        f"{(y.get('merged') or {}).get('count', 0)}")
        fx, fy = x.get("formulas", 0), y.get("formulas", 0)
        if fx != fy and abs(fy - fx) >= max(5, 0.1 * fx):
            said.append(f"formulas {fx:,} -> {fy:,}")
        for key in ("frozen_at", "tab_color", "state"):
            if x.get(key) != y.get(key):
                said.append(f"{key.replace('_', ' ')} {x.get(key)} -> {y.get(key)}")
        px, py = x.get("print", {}), y.get("print", {})
        for key in sorted(set(px) | set(py)):
            if px.get(key) != py.get(key):
                said.append(f"print {key} {px.get(key)} -> {py.get(key)}")
        if said:
            out.append(f"sheet {name}: " + "; ".join(said[:8]))
    return out
