"""How a drawing's section views are annotated: for each Civil 3D section view, its station and every leader,
dimension, Civil 3D label and note in it, placed at its offset and elevation, then the patterns that repeat (the
annotations most views carry, where, on which layer and in which style). So the way someone labels sections can be
read back and followed (`kb.py sections`; Civil 3D MCP reads the "Section views" text part).

Where the numbers come from
---------------------------
A section view (ACAD_PROXY_ENTITY of class AECC_GRAPH_SECTION_VIEW) carries a picture of itself (proxy graphics,
drawings.py): its grid as polylines and its text: the title (the station, "12+50"), the offset labels along the
bottom and the elevation labels down the sides. Those labels, each snapped to the nearest grid line, give a straight
line from drawing X to offset and from drawing Y to elevation (fit_axis), whatever the view's scale or exaggeration.
The annotations are the drawing's own entities near the view (assign): a leader at the point of its arrow, a
dimension at its two measured points, a Civil 3D label and a note at their text.

    view_frame(texts, grid_x, grid_y, box)   one view's station and its offset/elevation mapping (no ezdxf)
    place(frame, kind, points, **details)   one annotation placed in a view
    summarize(views)                        the repeated annotations, for one drawing or a whole job
    read(doc)                               all of it from a loaded drawing (ezdxf)

A drawing too big to load whole (dxfstream.py) gets no section records.

Who calls it: readers._read_loaded_cad calls read() for each drawing it loads, while the job is read (in the reader's
temporary copy, never the job folder); kb.py `sections` calls summarize() over what was stored. Nothing here writes.

    >>> f = view_frame([("12+50", 0, 21, 0, 1.5), ("0", 24.6, -2, 90, 0.8), ("10", 34.6, -2, 90, 0.8),
    ...                 ("100", -2, -0.4, 0, 0.8), ("110", -2, 9.6, 0, 0.8)], [0, 25, 35, 50], [0, 10, 20], (0, 50, 0, 20))
    >>> f["station"], round(f["offset"](35), 3), round(f["elevation"](10), 3)
    ('12+50', 10.0, 110.0)
"""

from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict

SECTION_VIEW = "AECC_GRAPH_SECTION_VIEW"
# A station as a section view's title writes it: '12+50', '360+00.00', 'STA 12+50', 'STA. 1+234.56' (metric).
STATION = re.compile(r"(?:STA\.?\s*)?(\d{1,4})\+(\d{2,3}(?:\.\d+)?)", re.I)
_NUMBER = re.compile(r"^[-+]?\d+(?:\.\d+)?$")
# The most views kept in full per drawing (props "sections"); every view still counts in the summary.
MAX_VIEWS_KEPT = 200
# The most annotations kept per view.
MAX_PER_VIEW = 80
# How far outside a view's grid an annotation still belongs to it: a share of the view's height (labels and leader
# text often sit just below or above the grid), and at least this many drawing units.
PAD_SHARE = 0.35
PAD_MIN = 3.0


def station_value(text: str) -> float | None:
    """'12+50.25' -> 1250.25 (feet or meters along the alignment); None for text that isn't a station."""
    m = STATION.search(text or "")
    return float(m.group(1)) * (1000 if len(m.group(2).split(".")[0]) == 3 else 100) + float(m.group(2)) if m else None


def fit_axis(pairs: list[tuple[float, float]]) -> tuple[float, float] | None:
    """The straight line value = a * position + b through (position, value) pairs (least squares), or None with
    fewer than two different positions.

    >>> fit_axis([(0, 100), (10, 110), (20, 120)])
    (1.0, 100.0)
    """
    if len({p for p, _ in pairs}) < 2:
        return None
    n = len(pairs)
    mp = sum(p for p, _ in pairs) / n
    mv = sum(v for _, v in pairs) / n
    var = sum((p - mp) ** 2 for p, _ in pairs)
    a = sum((p - mp) * (v - mv) for p, v in pairs) / var
    return a, mv - a * mp


def _snap(value: float, grid: list[float], reach: float) -> float:
    """`value` moved to the nearest of `grid` within `reach`, else left as it is."""
    near = min(grid, key=lambda g: abs(g - value), default=None)
    return near if near is not None and abs(near - value) <= reach else value


def view_frame(texts: list[tuple[str, float, float, float, float]], grid_x: list[float], grid_y: list[float],
               box: tuple[float, float, float, float]) -> dict:
    """One section view from its picture: `texts` (text, x, y, rotation in degrees, height) at their insertion points,
    the X of its vertical grid lines, the Y of its horizontal ones, and its grid's box (x0, x1, y0, y1).

    Returns {"station" (title text or None), "station_value", "box", "offset" (drawing X -> offset, or None),
    "elevation" (drawing Y -> elevation, or None)}. Offset labels are the numbers below the grid, elevation labels
    the numbers left or right of it; a label's centre (its insertion point moved by half its height, across the
    text) is snapped to the nearest grid line within 1.5 heights before fitting.
    """
    x0, x1, y0, y1 = box
    stations = [(h, t) for t, x, y, r, h in texts if station_value(t) is not None]
    title = max(stations)[1] if stations else None
    offsets, elevations = [], []
    for text, x, y, rotation, height in texts:
        if not _NUMBER.match(text.strip()):
            continue
        value = float(text)
        upright = abs(((rotation + 180) % 360) - 180) < 45   # reads left to right
        # Beside the grid first: the bottom elevation label ("0" at the corner) also sits a little under its line.
        if (x < x0 or x > x1) and y0 - height <= y <= y1 + height:      # beside it: an elevation label
            centre = y + (height / 2 if upright else 0)
            elevations.append((_snap(centre, grid_y, 1.5 * height), value))
        elif y < y0 + 0.5 * height:                                         # under the grid: an offset label
            centre = x + (0 if upright else -height / 2 if rotation % 360 < 180 else height / 2)
            offsets.append((_snap(centre, grid_x, 1.5 * height + (len(text) * height if upright else 0)), value))

    def axis(pairs):
        """A function from drawing coordinate to offset or elevation, fitted to the labels; None with too few."""
        line = fit_axis(pairs)
        return (lambda position: line[0] * position + line[1]) if line else None

    return {"station": title, "station_value": station_value(title) if title else None, "box": box,
            "offset": axis(offsets), "elevation": axis(elevations)}


def place(frame: dict, kind: str, points: list[tuple[float, float]], **details) -> dict:
    """One annotation in a view: {"kind", "at": [[offset, elevation], ...] (rounded to 0.01; None for an axis the view
    has no labels for), **details}."""
    def convert(x, y):
        """A drawing point as [offset, elevation] in the view."""
        o = frame["offset"](x) if frame["offset"] else None
        e = frame["elevation"](y) if frame["elevation"] else None
        return [None if o is None else _number(o), None if e is None else _number(e)]

    return {"kind": kind, "at": [convert(x, y) for x, y in points], **{k: v for k, v in details.items() if v not in (None, "")}}


def assign(frames: list[dict], x: float, y: float) -> int | None:
    """The index of the view `(x, y)` belongs to: inside its grid's box widened by PAD_SHARE of its height (at least
    PAD_MIN), the nearest box centre when several qualify; None when none."""
    best = None
    for i, f in enumerate(frames):
        x0, x1, y0, y1 = f["box"]
        pad = max(PAD_MIN, PAD_SHARE * (y1 - y0))
        if x0 - pad <= x <= x1 + pad and y0 - pad <= y <= y1 + pad:
            d = (x - (x0 + x1) / 2) ** 2 + (y - (y0 + y1) / 2) ** 2
            if best is None or d < best[0]:
                best = (d, i)
    return best[1] if best else None


def signature(a: dict) -> tuple:
    """What makes annotations "the same" across views: kind, text with its numbers as '#', layer, style, and for a
    dimension its direction ('FOUNDATION CENTERLINE', 'SECT-ANNO', 'Standard'; 'dimension', 'vertical', ...)."""
    text = re.sub(r"[-+]?\d+(?:\.\d+)?", "#", " ".join(str(a.get("text", "")).split()))
    return (a["kind"], text[:80], a.get("layer", ""), a.get("style", ""), a.get("direction", ""))


def _number(value: float) -> float:
    """Rounded to 0.01, with -0.0 written as 0.0."""
    return round(value, 2) + 0.0


def clusters(values: list[float], gap: float = 1.0) -> list[float]:
    """The medians of `values` grouped where they're less than `gap` apart, in order, at most 4: where an annotation
    sits when it's placed at more than one offset ('ROW LIMITS' on both sides).

    >>> clusters([-25.0, 25.0, -24.8, 25.1])
    [-24.9, 25.05]
    """
    groups: list[list[float]] = []
    for v in sorted(values):
        if groups and v - groups[-1][-1] < gap:
            groups[-1].append(v)
        else:
            groups.append([v])
    groups.sort(key=len, reverse=True)
    return sorted(_number(statistics.median(g)) for g in groups[:4])


def summarize(views: list[dict], top: int = 25) -> list[dict]:
    """The annotations that repeat across `views` (each {"annotations": [...]}): one row per signature with the number
    and share of views carrying it, how many each such view has (the most common count), where they sit (offset
    clusters, and the median elevation, of each annotation's first point) and for dimensions the range of their
    values. Most common first, at most `top`.

    >>> v = [{"annotations": [{"kind": "leader", "text": "TOP OF WALL", "at": [[0.0, 12.5]], "layer": "ANNO"}]}] * 3
    >>> row = summarize(v)[0]
    >>> row["views"], row["share"], row["offsets"], row["elevation"]
    (3, 1.0, [0.0], 12.5)
    """
    seen: Counter = Counter()
    per_view: dict[tuple, Counter] = defaultdict(Counter)
    where: dict[tuple, list] = defaultdict(list)
    values: dict[tuple, list] = defaultdict(list)
    for view in views:
        sigs: Counter = Counter()
        for a in view.get("annotations", []):
            sig = signature(a)
            sigs[sig] += 1
            if a.get("at"):
                where[sig].append(a["at"][0])
            if isinstance(a.get("value"), (int, float)):
                values[sig].append(a["value"])
        seen.update(sigs.keys())
        for sig, n in sigs.items():
            per_view[sig][n] += 1
    out = []
    for sig, count in seen.most_common(top):
        kind, text, layer, style, direction = sig
        offs = [p[0] for p in where[sig] if p and p[0] is not None]
        elevs = [p[1] for p in where[sig] if p and len(p) > 1 and p[1] is not None]
        row = {"kind": kind, "text": text, "layer": layer, "style": style, "direction": direction, "views": count,
               "share": round(count / len(views), 2) if views else 0.0,
               "per_view": per_view[sig].most_common(1)[0][0],
               "offsets": clusters(offs) if offs else None,
               "elevation": _number(statistics.median(elevs)) if elevs else None}
        if values[sig]:
            row["values"] = [round(min(values[sig]), 3), round(max(values[sig]), 3)]
        out.append({k: v for k, v in row.items() if v not in ("", None)})
    return out


def merge_summaries(summaries: list[tuple[int, list[dict]]], top: int = 40) -> list[dict]:
    """Per-drawing summaries ((views in the drawing, rows)) added up across a job: views and share over all of them,
    the offset clusters and elevation over the drawings' own, the commonest count per view, values widened. For
    `kb.py sections`."""
    total = sum(n for n, _ in summaries)
    rows: dict[tuple, dict] = {}
    offsets, elevations, per_view = defaultdict(list), defaultdict(list), defaultdict(Counter)
    for _, summary in summaries:
        for r in summary:
            sig = (r["kind"], r.get("text", ""), r.get("layer", ""), r.get("style", ""), r.get("direction", ""))
            row = rows.setdefault(sig, {k: r.get(k) for k in ("kind", "text", "layer", "style", "direction")}
                                  | {"views": 0, "drawings": 0})
            row["views"] += r["views"]
            row["drawings"] += 1
            offsets[sig] += r.get("offsets") or []
            per_view[sig][r.get("per_view", 1)] += r["views"]
            if r.get("elevation") is not None:
                elevations[sig].append(r["elevation"])
            if r.get("values"):
                lo, hi = row.get("values", r["values"])
                row["values"] = [min(lo, r["values"][0]), max(hi, r["values"][1])]
    out = []
    for sig, row in sorted(rows.items(), key=lambda kv: -kv[1]["views"])[:top]:
        row["share"] = round(row["views"] / total, 2) if total else 0.0
        row["per_view"] = per_view[sig].most_common(1)[0][0]
        if offsets[sig]:
            row["offsets"] = clusters(offsets[sig])
        if elevations[sig]:
            row["elevation"] = _number(statistics.median(elevations[sig]))
        out.append({k: v for k, v in row.items() if v not in ("", None)})
    return out


def summary_text(views: int, rows: list[dict]) -> str:
    """The summary as lines for a person or an AI: 'leader "LIMITS" on ANNO: in 6 of 7 views (86%), 2 in each, at
    offsets -25.0 and 25.0, elevation 0.3'."""
    lines = []
    for r in rows:
        what = r["kind"] + (f" {r['direction']}" if r.get("direction") else "") + (f' "{r["text"]}"' if r.get("text") else "")
        parts = []
        if r.get("offsets"):
            shown = [str(o) for o in r["offsets"]]
            parts.append(("offset " if len(shown) == 1 else "offsets ")
                         + (", ".join(shown[:-1]) + " and " + shown[-1] if len(shown) > 1 else shown[0]))
        if r.get("elevation") is not None:
            parts.append(f"elevation {r['elevation']}")
        where = ", ".join(parts)
        each = f", {r['per_view']} in each" if r.get("per_view", 1) > 1 else ""
        extra = f", values {r['values'][0]} to {r['values'][1]}" if r.get("values") else ""
        style = f", style {r['style']}" if r.get("style") else ""
        lines.append(f"- {what} on {r.get('layer') or '?'}{style}: in {r['views']} of {views} views ({r['share']:.0%})"
                     + each + (f", at {where}" if where else "") + extra)
    return "\n".join(lines)


# --- reading a loaded drawing (ezdxf) ------------------------------------------------------------------------------


def _picture(doc, entity) -> list:
    """The entities a proxy's picture draws (ezdxf ProxyGraphic), or [] when it can't be read."""
    from ezdxf.proxygraphic import ProxyGraphic

    data = getattr(entity, "proxy_graphic", None)
    if not data:
        return []
    try:
        return list(ProxyGraphic(data, doc).virtual_entities())
    except Exception:  # noqa: BLE001 - an unreadable picture: no frame for this view
        return []


def _texts_of(entities) -> list[tuple[str, float, float, float, float]]:
    """(text, x, y, rotation, height) of the TEXT and MTEXT among `entities`."""
    out = []
    for e in entities:
        kind = e.dxftype()
        try:
            if kind == "TEXT":
                out.append((e.dxf.text.strip(), e.dxf.insert.x, e.dxf.insert.y, e.dxf.get("rotation", 0.0), e.dxf.get("height", 1.0)))
            elif kind == "MTEXT":
                out.append((e.plain_text().strip(), e.dxf.insert.x, e.dxf.insert.y, e.dxf.get("rotation", 0.0),
                            e.dxf.get("char_height", 1.0)))
        except Exception:  # noqa: BLE001
            continue
    return [t for t in out if t[0]]


def _grid(entities) -> tuple[list[float], list[float], tuple[float, float, float, float] | None]:
    """The X of the vertical segments and the Y of the horizontal ones in a view's picture, and the box around all
    its lines."""
    xs, ys, all_x, all_y = set(), set(), [], []
    for e in entities:
        kind = e.dxftype()
        try:
            points = [(p[0], p[1]) for p in e.points()] if kind == "POLYLINE" else \
                [(e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)] if kind == "LINE" else []
        except Exception:  # noqa: BLE001
            continue
        for (ax, ay), (bx, by) in zip(points, points[1:]):
            if abs(ax - bx) < 1e-6 and abs(ay - by) > 1e-6:
                xs.add(round(ax, 4))
            elif abs(ay - by) < 1e-6 and abs(ax - bx) > 1e-6:
                ys.add(round(ay, 4))
        all_x += [p[0] for p in points]
        all_y += [p[1] for p in points]
    box = (min(all_x), max(all_x), min(all_y), max(all_y)) if all_x else None
    return sorted(xs), sorted(ys), box


def _mleader_style(doc, entity) -> str:
    """The name of a multileader's style; "" when it can't be found (a damaged or missing style record)."""
    try:
        return doc.entitydb[entity.dxf.style_handle].dxf.name
    except Exception:  # noqa: BLE001
        return ""


def read(doc) -> dict | None:
    """The section views of a loaded drawing (model space) and how they're annotated: {"views": count, "kept":
    [view records, at most MAX_VIEWS_KEPT], "summary": summarize(...)}, or None when it has no section views.
    A view record: {"station", "layer", "offsets": [min, max], "elevations": [min, max], "annotations": [...]}."""
    from ezdxf.tools.text import plain_mtext

    from . import drawings

    msp = doc.modelspace()
    frames, view_layers = [], []
    for entity in msp.query("ACAD_PROXY_ENTITY"):
        if drawings.proxy_class(doc, entity) != SECTION_VIEW:
            continue
        picture = _picture(doc, entity)
        grid_x, grid_y, box = _grid(picture)
        if box is None:
            continue
        frames.append(view_frame(_texts_of(picture), grid_x, grid_y, box))
        view_layers.append(entity.dxf.get("layer", "0"))
    if not frames:
        return None
    found: list[list[dict]] = [[] for _ in frames]

    def add(points, kind, **details):
        """Place one annotation in the view its first point falls in (none: dropped), at most MAX_PER_VIEW a view."""
        if not points:
            return
        i = assign(frames, *points[0])
        if i is not None and len(found[i]) < MAX_PER_VIEW:
            found[i].append(place(frames[i], kind, points, **details))

    for e in msp:
        kind = e.dxftype()
        try:
            if kind == "MULTILEADER":
                ctx = e.context
                lines = ctx.leaders[0].lines if ctx.leaders else []
                tip = lines[0].vertices[0] if lines and lines[0].vertices else ctx.base_point
                text = plain_mtext(ctx.mtext.default_content) if ctx.mtext else ""
                add([(tip[0], tip[1])], "leader", text=" ".join(text.split()), layer=e.dxf.layer, style=_mleader_style(doc, e))
            elif kind == "DIMENSION":
                p2, p3 = e.dxf.get("defpoint2"), e.dxf.get("defpoint3")
                if p2 is None or p3 is None:
                    continue
                direction = "vertical" if abs(p2[0] - p3[0]) < abs(p2[1] - p3[1]) else "horizontal"
                value = e.get_measurement()
                add([(p2[0], p2[1]), (p3[0], p3[1])], "dimension", direction=direction,
                    value=round(float(value), 3) if isinstance(value, (int, float)) else None,
                    text=e.dxf.get("text", "").replace("<>", "").strip(), layer=e.dxf.layer, style=e.dxf.get("dimstyle", ""))
            elif kind in ("TEXT", "MTEXT"):
                text = e.dxf.text if kind == "TEXT" else e.plain_text()
                add([(e.dxf.insert.x, e.dxf.insert.y)], "note", text=" ".join(text.split()), layer=e.dxf.layer,
                    style=e.dxf.get("style", ""))
            elif kind == "ACAD_PROXY_ENTITY":
                name = drawings.proxy_class(doc, e)
                if name == SECTION_VIEW or not name.startswith("AECC") or "LABEL" not in name and "SECTION_VIEW" not in name:
                    continue
                texts = _texts_of(_picture(doc, e))
                if texts:
                    add([(texts[0][1], texts[0][2])], "label", type=drawings.civil_name(name),
                        text=" | ".join(t[0] for t in texts)[:120], layer=e.dxf.layer)
        except Exception:  # noqa: BLE001 - one odd entity doesn't stop the drawing's sections
            continue

    views = []
    for frame, layer, annotations in zip(frames, view_layers, found):
        x0, x1, y0, y1 = frame["box"]
        offs = [frame["offset"](x) for x in (x0, x1)] if frame["offset"] else None
        elevs = [frame["elevation"](y) for y in (y0, y1)] if frame["elevation"] else None
        views.append({"station": frame["station"], "layer": layer,
                      "offsets": [_number(min(offs)), _number(max(offs))] if offs else None,
                      "elevations": [_number(min(elevs)), _number(max(elevs))] if elevs else None,
                      "annotations": annotations})
    views.sort(key=lambda v: (station_value(v["station"] or "") is None, station_value(v["station"] or "") or 0))
    return {"views": len(views), "kept": views[:MAX_VIEWS_KEPT], "summary": summarize(views)}


def text(found: dict) -> str:
    """The "Section views" text part: the count, the repeated annotations (summary_text), then each kept view's
    annotations, one line each, so they're searchable."""
    lines = [f"{found['views']} section views. Annotations that repeat:", summary_text(found["views"], found["summary"]), ""]
    for v in found["kept"]:
        head = f"Section {v['station'] or '?'}"
        if v.get("offsets"):
            head += f" (offsets {v['offsets'][0]} to {v['offsets'][1]}"
            head += f", elevations {v['elevations'][0]} to {v['elevations'][1]})" if v.get("elevations") else ")"
        lines.append(head)
        for a in v["annotations"]:
            at = "; ".join(f"offset {p[0]}, elevation {p[1]}" for p in a.get("at", []) if p)
            desc = a["kind"] + (f" {a['direction']}" if a.get("direction") else "") + \
                (f" {a['value']}" if a.get("value") is not None else "") + (f' "{a["text"]}"' if a.get("text") else "")
            lines.append(f"  {desc} on {a.get('layer', '?')} at {at}")
    return "\n".join(lines)
