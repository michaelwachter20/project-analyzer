"""How the job's drawings changed over time, from the profile readers._read_cad stores for each one (props "drawing",
see drawings.profile): series of the same drawing in date order with what changed between versions, and the job's
way of drawing over time (when each layer, block and label format first and last appears).

    series(store)      the drawings grouped into series, each in date order
    changes(a, b)      what changed from one version's profile to the next, as sentences
    events(store)      timeline events of kind 'drawing change' (Intel.build adds them to intel_events, so the
                       MCPs' timelines show them)
    practices(store)   first and last appearance of every layer, block, label format and kind of Civil 3D object
    render(store, dir) DRAWINGS.md: the series with their changes, and the practices by month
    document_events / render_documents   the same for Word documents (props "document", word_format.py) and Excel
                       workbooks (props "workbook", sheet_format.py): timeline kind 'document change', DOCUMENTS.md

A series is the same drawing file name (dates, "current", "copy", "(2)", "VOID" and "rev N" taken out) with the same
title-block title, wherever it is in the job folder: the copy in each delivery package, or the all-points drawing
saved month by month. A drawing's date is its title-block date when it has one, else the file's modified date (the
date inside a converted drawing is the conversion's, so it isn't used).

Found automatically, like the rest of intel: what changed is exact (layers, blocks, styles, label formats compared
as data), but whether two files are versions of one drawing is decided by their names and titles.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

from . import projectdb, signals
from .drawings import civil_name

# How many names a change sentence lists before "and N more".
MAX_NAMES = 12
# Words of a file name that say which version it is, not what it is: 'C-104 Rev B', 'C-104_rev2', 'Plan 20260214 final'.
# Bounded by anything but a letter or digit: \b would miss them after an underscore. 'old' and 'new' only count after
# the start: 'New Culvert' and 'Old Culvert' are two things, 'Culvert old' a version of one. Keep equal to Civil 3D
# MCP's and TBC MCP's SERIES_REMOVE.
# Six digits are a date only when they read as one, MMDDYY or YYMMDD ('031226', '260312'): 'Parcel 100200' and 'Parcel
# 100300' are two parcels, '330500 Pipe' and '334100 Pipe' two spec sections. YYMMDD stops at 2029 and neither takes
# the year 00: '321216 Paving' and '033000 Concrete' are sections too.
_SIX_DIGIT_DATE = (r"(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?:0[1-9]|[1-3]\d|9\d)|"
                   r"(?:0[1-9]|[12]\d|9\d)(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])")
_REMOVE = re.compile(r"(?i)(?<![a-z0-9])(?:\d{8}|" + _SIX_DIGIT_DATE
                     + r"|\d{2}[-_ ]\d{2}[-_ ]\d{2,4}|current|copy|backup|bak|(?<!^)old|(?<!^)new|test|void|"
                     r"draft|final|rev(?:ision)?[\s_.-]*(?:\d+|[a-z])?|v\d+|to)(?![a-z0-9])|\(\d+\)")


def series_key(name: str, title: str | None) -> str:
    """'all points 20250301 current.dwg' -> 'all points'; 'C-101-R (2).dwg' -> 'c 101 r'; the
    title-block title (normalized the same way) is added when there is one."""
    stem = Path(name).stem
    key = re.sub(r"[\s_.-]+", " ", _REMOVE.sub(" ", stem)).strip().lower()
    if title:
        key += " / " + re.sub(r"[\s_.-]+", " ", _REMOVE.sub(" ", title)).strip().lower()
    return key or stem.lower()


def _date(title_date: str | None, mtime: str | None) -> tuple[str, str]:
    """(YYYY-MM-DD, where it came from): the title-block date if it reads as one, else the file's modified date."""
    if title_date:
        found = signals.find_dates(title_date)
        if found and found[0][2] == "day":
            return found[0][1], "title block"
    return (mtime or "")[:10], "file date"


def load(store, key: str = "drawing") -> list[dict]:
    """Every drawing (or, with key "document", Word document) of the job folder with a profile: id, path, name,
    date, dated_by, title_block, profile."""
    rows = store.query(
        "SELECT f.id, f.path, f.name, f.mtime, p.value FROM files f JOIN props p ON p.file_id = f.id "
        f"WHERE p.key = ? AND f.status IN ('done', 'partial') AND {projectdb.job_files_only('f.path')}", (key,))
    titles: dict[str, dict] = defaultdict(dict)
    for r in store.query("SELECT file_id, key, value FROM props WHERE key LIKE 'title_block.%'"):
        titles[r["file_id"]][r["key"].split(".", 1)[1]] = r["value"]
    out = []
    for r in rows:
        try:
            p = json.loads(r["value"])
        except ValueError:
            continue
        tb = titles.get(r["id"], {})
        day, dated_by = _date(tb.get("date"), r["mtime"])
        out.append({"id": r["id"], "path": r["path"], "name": r["name"], "date": day, "dated_by": dated_by,
                    "title_block": tb, "profile": p})
    return out


def series(store, drawings: list[dict] | None = None) -> dict[str, list[dict]]:
    """Series with two or more drawings, each in date order (then path), keyed by series_key."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for d in drawings if drawings is not None else load(store):
        groups[series_key(d["name"], d["title_block"].get("title"))].append(d)
    return {k: sorted(v, key=lambda d: (d["date"], d["path"])) for k, v in groups.items() if len(v) > 1}


def _names(items) -> str:
    """Names for a change sentence: names of one shape (digits apart: a layer per survey day such as V-NODE-24-01-02)
    are grouped as 'V-NODE-##-##-## (14)' when there are three or more; at most MAX_NAMES are listed."""
    shapes: dict[str, list[str]] = defaultdict(list)
    for name in items:
        shapes[re.sub(r"\d+", lambda m: "#" * len(m.group(0)), name)].append(name)
    listed = []
    for shape, names in sorted(shapes.items()):
        listed += [f"{shape} ({len(names)})"] if len(names) >= 3 else sorted(names)
    more = len(listed) - MAX_NAMES
    return ", ".join(listed[:MAX_NAMES]) + (f" and {more} more" if more > 0 else "")


def _structure(pattern: str) -> str:
    """A label format without its words ('# | #.### | CL ##' -> '# | #.### | A ##'): what a description says
    changes from point to point; the decimals, separators and layout are the format."""
    return re.sub(r"[A-Za-z][A-Za-z']*", "A", pattern)


def changes(a: dict, b: dict) -> list[str]:
    """What changed from profile `a` to profile `b` (both drawings.profile), one sentence each, most telling first:
    title-block revision and date, Civil 3D objects, label formats, layers (added, gone, changed), blocks, text and
    dimension styles, layouts, xrefs. [] when nothing compared differs."""
    out = []
    la, lb = a.get("layers", {}), b.get("layers", {})
    added, gone = set(lb) - set(la), set(la) - set(lb)
    ca, cb = a.get("civil3d", {}), b.get("civil3d", {})
    for kind in sorted(set(ca) | set(cb)):
        if kind not in ca:
            out.append(f"Civil 3D {civil_name(kind)} added ({cb[kind]:,})")
        elif kind not in cb:
            out.append(f"Civil 3D {civil_name(kind)} no longer in it (was {ca[kind]:,})")
        elif ca[kind] != cb[kind] and abs(cb[kind] - ca[kind]) >= max(2, 0.1 * ca[kind]):
            out.append(f"{civil_name(kind)}: {ca[kind]:,} -> {cb[kind]:,}")
    fa, fb = a.get("label_formats", {}), b.get("label_formats", {})
    for kind in sorted(set(fa) & set(fb)):
        if not (fa[kind] and fb[kind]):
            continue
        # Changed only when the newer drawing's main format (most labels) has a structure the older one hardly had.
        new, share = fb[kind][0]
        before = sum(s for p, s in fa[kind] if _structure(p) == _structure(new))
        if share >= 0.5 and before < 0.2:
            out.append(f"{civil_name(kind)} label format: `{fa[kind][0][0]}` -> `{new}`")
    if added:
        out.append(f"layers added: {_names(added)}")
    if gone:
        out.append(f"layers gone: {_names(gone)}")
    changed = []
    for name in sorted(set(la) & set(lb)):
        diffs = [f"{k} {la[name].get(k)} -> {lb[name].get(k)}" for k in ("color", "linetype", "lineweight", "on",
                                                                          "frozen", "plot")
                 if la[name].get(k) != lb[name].get(k)]
        if diffs:
            changed.append(f"{name} ({', '.join(diffs)})")
    if changed:
        out.append(f"layers changed: {_names(changed)}")
    ba, bb = set(a.get("blocks", {})), set(b.get("blocks", {}))
    if bb - ba:
        out.append(f"blocks now used: {_names(bb - ba)}")
    if ba - bb:
        out.append(f"blocks no longer used: {_names(ba - bb)}")
    for label, key, fields in (("text style", "text_styles", ("font", "height")),
                               ("dimension style", "dim_styles", ("text_height", "scale"))):
        sa, sb = a.get(key, {}), b.get(key, {})
        for name in sorted(set(sa) & set(sb)):
            diffs = [f"{f} {sa[name].get(f)} -> {sb[name].get(f)}" for f in fields if sa[name].get(f) != sb[name].get(f)]
            if diffs:
                out.append(f"{label} {name}: {', '.join(diffs)}")
        if set(sb) - set(sa):
            out.append(f"{label}s added: {_names(set(sb) - set(sa))}")
    pa = {l["name"]: l for l in a.get("layouts", [])}
    pb = {l["name"]: l for l in b.get("layouts", [])}
    for name in sorted(set(pa) & set(pb)):
        if pa[name].get("viewport_scales") != pb[name].get("viewport_scales"):
            out.append(f"layout {name} viewport scales {pa[name].get('viewport_scales')} -> "
                       f"{pb[name].get('viewport_scales')}")
    if set(pb) - set(pa):
        out.append(f"layouts added: {_names(set(pb) - set(pa))}")
    xa, xb = set(a.get("xrefs", {})), set(b.get("xrefs", {}))
    if xb - xa:
        out.append(f"xrefs added: {_names(xb - xa)}")
    if xa - xb:
        out.append(f"xrefs gone: {_names(xa - xb)}")
    return out


def _title_changes(a: dict, b: dict) -> list[str]:
    """What changed in the title block between two versions of a drawing, one line per field that differs
    ('title block revision B -> C'); a field empty in both doesn't count."""
    ta, tb = a["title_block"], b["title_block"]
    return [f"title block {k} {ta.get(k) or '-'} -> {tb.get(k) or '-'}" for k in ("revision", "date")
            if ta.get(k) != tb.get(k) and (ta.get(k) or tb.get(k))]


def steps(group: list[dict], compare=None) -> list[dict]:
    """The versions of one series with what changed from the one before: [{"from", "to", "changes"}]. `compare`:
    the profile comparison (default: drawings' `changes`)."""
    compare = compare or changes
    out = []
    for before, after in zip(group, group[1:]):
        found = _title_changes(before, after) + compare(before["profile"], after["profile"])
        out.append({"from": before, "to": after, "changes": found})
    return out


def events(store, drawings: list[dict] | None = None) -> list[tuple]:
    """Timeline events (intel_events rows) of kind 'drawing change': one per version that differs from the one
    before it in its series, dated by the newer one."""
    out = []
    for key, group in series(store, drawings).items():
        for step in steps(group):
            if step["changes"]:
                text = "; ".join(step["changes"][:6]) + (" ..." if len(step["changes"]) > 6 else "")
                out.append((step["to"]["date"], "day", "drawing change", "medium",
                            f"{step['to']['name']}: {text}", step["to"]["id"], ""))
    return out


def _formats():
    """(props key, label, changes function) for each kind of document whose format is compared."""
    from .sheet_format import changes as workbook_changes
    from .word_format import changes as document_changes

    return (("document", "Word documents", document_changes), ("workbook", "Excel workbooks", workbook_changes))


def document_events(store) -> list[tuple]:
    """Timeline events of kind 'document change': versions of a Word document or Excel workbook whose format
    changed."""
    out = []
    for key, _label, compare in _formats():
        for group in series(store, load(store, key)).values():
            for step in steps(group, compare):
                if step["changes"]:
                    text = "; ".join(step["changes"][:5]) + (" ..." if len(step["changes"]) > 5 else "")
                    out.append((step["to"]["date"], "day", "document change", "medium",
                                f"{step['to']['name']}: {text}", step["to"]["id"], ""))
    return out


def render_documents(store, to_dir: Path, linker=None) -> Path:
    """DOCUMENTS.md in `to_dir`: versions of each Word document and Excel workbook with how its format changed.
    Returns the file."""
    link = (lambda d: linker.md(d["id"])) if linker else (lambda d: d["path"])
    lines = ["# Documents and workbooks over time", "",
             "*Found automatically from each file's format, compared as data: for Word, page setup, fonts, styles, "
             "lists, tables, headers and footers; for Excel, each tab's formats, column widths, formulas, rules and "
             "print setup. Versions are matched by file name.*", ""]
    for key, label, compare in _formats():
        documents = load(store, key)
        groups = series(store, documents)
        lines += [f"## {label} ({len(documents):,} read)", ""]
        for _series, group in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            lines.append(f"### {group[-1]['name']} ({len(group)} versions, {group[0]['date']} to "
                         f"{group[-1]['date']})")
            lines.append(f"- {group[0]['date']} {link(group[0])}: first version")
            for step in steps(group, compare):
                said = "; ".join(step["changes"]) if step["changes"] else "no change in format"
                lines.append(f"- {step['to']['date']} {link(step['to'])}: {said}")
            lines.append("")
        if not groups:
            lines += ["None has more than one version.", ""]
    to_dir.mkdir(parents=True, exist_ok=True)
    path = to_dir / "DOCUMENTS.md"
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return path


def practices(store, drawings: list[dict] | None = None) -> dict[str, dict[str, dict]]:
    """When the job's way of drawing changed: for layers, blocks, label formats and kinds of Civil 3D objects, each
    one's first and last date, how many drawings use it, and the first and last drawing.
    {"layers": {name: {"first", "last", "drawings", "first_file", "last_file"}}, "blocks": ..., "label formats": ...,
    "Civil 3D objects": ...}."""
    seen: dict[str, dict[str, dict]] = {"layers": {}, "blocks": {}, "label formats": {}, "Civil 3D objects": {}}

    def note(kind: str, name: str, d: dict) -> None:
        """Count drawing `d` as using `name` (a layer, block, label format or kind of object), moving that name's first
        and last date, and the drawings they come from, when `d` is earlier or later."""
        entry = seen[kind].setdefault(name, {"first": d["date"], "last": d["date"], "drawings": 0,
                                             "first_file": d["path"], "last_file": d["path"]})
        entry["drawings"] += 1
        if d["date"] < entry["first"]:
            entry["first"], entry["first_file"] = d["date"], d["path"]
        if d["date"] > entry["last"]:
            entry["last"], entry["last_file"] = d["date"], d["path"]

    for d in drawings if drawings is not None else load(store):
        if not d["date"]:
            continue
        p = d["profile"]
        for name in p.get("layers", {}):
            note("layers", name, d)
        for name in p.get("blocks", {}):
            note("blocks", name, d)
        for kind, formats in p.get("label_formats", {}).items():
            if formats:
                note("label formats", f"{civil_name(kind)}: `{formats[0][0]}`", d)
        for kind in p.get("civil3d", {}):
            note("Civil 3D objects", civil_name(kind), d)
    return seen


def render(store, to_dir: Path, linker=None) -> Path:
    """DRAWINGS.md in `to_dir`: the series with what changed at each version, then the practices by month (what
    first appeared, and what was last used, each month). Returns the file."""
    drawings = load(store)
    groups = series(store, drawings)
    link = (lambda d: linker.md(d["id"])) if linker else (lambda d: d["path"])
    lines = ["# Drawings over time", "",
             f"*Found automatically from {len(drawings):,} drawings' setup (layers, blocks, styles, Civil 3D objects "
             "and label formats compared as data). Versions are matched by file name and title-block title.*", ""]
    lines += [f"## Series ({len(groups)})", ""]
    for key, group in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        lines.append(f"### {group[-1]['name']} ({len(group)} versions, {group[0]['date']} to {group[-1]['date']})")
        lines.append(f"- {group[0]['date']} ({group[0]['dated_by']}) {link(group[0])}: first version")
        for step in steps(group):
            d = step["to"]
            said = "; ".join(step["changes"]) if step["changes"] else "no change in setup"
            lines.append(f"- {d['date']} ({d['dated_by']}) {link(d)}: {said}")
        lines.append("")
    seen = practices(store, drawings)
    months = sorted({e["first"][:7] for kind in seen.values() for e in kind.values() if e["first"]})
    last_month = max((e["last"][:7] for kind in seen.values() for e in kind.values() if e["last"]), default="")
    lines += ["## How the drawing practice changed, by month", "",
              "What first appears in a month (used in 2+ drawings), and what was used for the last time (not in the "
              "latest month).", ""]
    for month in months:
        first = {kind: sorted(n for n, e in items.items() if e["first"][:7] == month and e["drawings"] > 1)
                 for kind, items in seen.items()}
        last = {kind: sorted(n for n, e in items.items() if e["last"][:7] == month and month != last_month
                             and e["drawings"] > 1) for kind, items in seen.items()}
        if not any(first.values()) and not any(last.values()):
            continue
        lines.append(f"### {month}")
        for kind in seen:
            if first[kind]:
                lines.append(f"- new {kind}: {_names(first[kind])}")
            if last[kind]:
                lines.append(f"- {kind} last used: {_names(last[kind])}")
        lines.append("")
    to_dir.mkdir(parents=True, exist_ok=True)
    path = to_dir / "DRAWINGS.md"
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return path
