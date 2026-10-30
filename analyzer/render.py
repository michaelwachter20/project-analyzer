"""Pictures of drawings: one PNG per layout, drawn the way a plot looks (white paper, dark lines), Civil 3D objects
included (their saved pictures, see drawings.py). For a person or an AI to see what a drawing looks like and how a
sheet's look changed between versions (`analyze.py show`).

How: ezdxf's drawing front end turns every entity (proxies included) into lines, paths and filled areas, recorded
with ezdxf's Recorder; they are then drawn into a Pillow image, scaled to fit. No other package is needed (Pillow is
already a requirement). Text is drawn as its outline, as ezdxf renders it.

Limits: hatches and fills are drawn as solid areas; very dense drawings (hundreds of thousands of lines) take a
minute or two.
"""

from __future__ import annotations

import shutil
from pathlib import Path

# Long side of the picture, in pixels.
SIZE = 3000
MARGIN = 20


_fonts_added = False


def _add_cad_fonts() -> None:
    """Let ezdxf use the SHX fonts of an installed AutoCAD (romans.shx, simplex.shx ...; the files are only read,
    AutoCAD isn't started). Without them, text in those fonts would be drawn as boxes."""
    global _fonts_added
    if _fonts_added:
        return
    _fonts_added = True
    from ezdxf.fonts import fonts

    from .tools import PROGRAM_FILES

    for folder in sorted((PROGRAM_FILES / "Autodesk").glob("*/Fonts")):
        try:
            fonts.font_manager.scan_folder(folder)
        except Exception:  # noqa: BLE001 - a font folder that can't be read: those fonts fall back
            pass


def _rgb(color: str, filled: bool = False) -> tuple[int, int, int]:
    """'#rrggbb' -> (r, g, b). White and near-white lines become black, as on a plot on white paper; a white filled
    area stays white (it is a mask: a wipeout, a text background, a symbol's inside)."""
    color = (color or "#000000").lstrip("#")[:6].ljust(6, "0")
    rgb = tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))
    if min(rgb) > 200:
        return (255, 255, 255) if filled else (0, 0, 0)
    return rgb


def _no_text_masks(doc) -> None:
    """Switch off the background masks of notes (MTEXT and MULTILEADER "background mask"), in the loaded copy only:
    ezdxf fills them in black instead of the paper's color, which hides the note. A mask only hides the linework
    behind a note, so the picture loses nothing that matters."""
    for space in [*doc.layouts, *doc.blocks]:
        for e in space.query("MTEXT MULTILEADER"):
            try:
                if e.dxftype() == "MTEXT":
                    e.dxf.discard("bg_fill")
                elif e.context.mtext is not None:
                    e.context.mtext.has_bg_fill = 0
                    e.context.mtext.use_window_bg_color = 0
            except Exception:  # noqa: BLE001 - an odd note keeps its mask
                pass


def _note_frame(doc, handle, outlines) -> bool:
    """True for the plain filled rectangle ezdxf draws behind a MULTILEADER's note (in black, hiding it): one closed
    four-cornered outline belonging to a MULTILEADER. Its arrowheads (triangles) and letters are kept."""
    if len(outlines) != 1 or len(outlines[0]) != 5:
        return False
    entity = doc.entitydb.get(handle) if handle else None
    return entity is not None and entity.dxftype() == "MULTILEADER"


def _fill_even_odd(image, outlines, fill) -> None:
    """Fill a shape made of several outlines the way CAD and fonts do (even-odd): each outline flips what is inside,
    so a letter's holes (O, A, R) stay open whichever way its outlines turn. Filling all outlines as one polygon
    would turn every word into a solid bar."""
    from PIL import Image, ImageChops, ImageDraw

    if len(outlines) == 1:
        ImageDraw.Draw(image).polygon(outlines[0], fill=fill)
        return
    xs = [x for points in outlines for x, _ in points]
    ys = [y for points in outlines for _, y in points]
    left, top = max(int(min(xs)) - 1, 0), max(int(min(ys)) - 1, 0)
    right, bottom = min(int(max(xs)) + 2, image.width), min(int(max(ys)) + 2, image.height)
    if right <= left or bottom <= top:
        return
    size = (right - left, bottom - top)
    if size[0] * size[1] > 4_000_000 and len(outlines) > 200:
        # A huge hatch of many outlines: filled outline by outline (holes aren't kept), to stay fast.
        for points in outlines:
            ImageDraw.Draw(image).polygon(points, fill=fill)
        return
    mask = Image.new("1", size, 0)
    for points in outlines:
        one = Image.new("1", size, 0)
        ImageDraw.Draw(one).polygon([(x - left, y - top) for x, y in points], fill=1)
        mask = ImageChops.logical_xor(mask, one)
    image.paste(Image.new("RGB", size, fill), (left, top), mask)


def layout_png(doc, layout_name: str, out: Path, size: int = SIZE) -> Path | None:
    """Draw one layout ('Model' or a paper layout) of a loaded ezdxf document into `out` (PNG). None when the layout
    has nothing to draw."""
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.config import BackgroundPolicy, Configuration, ProxyGraphicPolicy
    from ezdxf.addons.drawing.recorder import (FilledPathsRecord, PathRecord, PointsRecord, Recorder,
                                               SolidLinesRecord)
    from PIL import Image, ImageDraw

    _add_cad_fonts()
    _no_text_masks(doc)
    layout = doc.layouts.get(layout_name)
    # As plotted: layers set not to plot are left out (viewport grids, construction lines), on white paper, so
    # masks (text backgrounds, wipeouts) are white and white lines are drawn dark.
    for layer in doc.layers:
        if not layer.dxf.get("plot", 1):
            layer.off()
    recorder = Recorder()
    config = Configuration(proxy_graphic_policy=ProxyGraphicPolicy.SHOW, background_policy=BackgroundPolicy.WHITE)

    class Tolerant(Frontend):
        """Skips (and counts) an entity ezdxf can't draw (a block reference that leads to the wrong kind of object
        in an embedded xref, say), so one odd entity doesn't lose the whole picture."""
        skipped = 0

        def draw_entity(self, entity, properties):
            """Draw one entity, or count it as skipped when ezdxf can't."""
            try:
                super().draw_entity(entity, properties)
            except Exception:  # noqa: BLE001
                Tolerant.skipped += 1

    Tolerant(RenderContext(doc), recorder, config=config).draw_layout(layout, finalize=True)
    player = recorder.player()
    box = player.bbox()
    if not box.has_data or box.size.x <= 0 or box.size.y <= 0:
        return None
    # A paper layout is framed to its sheet (the layout's limits), so a stray mark far off the sheet doesn't shrink
    # it to a corner of the picture; the drawing's extent is used when the limits aren't set.
    if layout_name.lower() != "model":
        from ezdxf.math import BoundingBox2d, Vec2

        low, high = layout.dxf_layout.dxf.get("limmin"), layout.dxf_layout.dxf.get("limmax")
        if low is not None and high is not None and high[0] - low[0] > 1 and high[1] - low[1] > 1:
            box = BoundingBox2d([Vec2(low[0], low[1]), Vec2(high[0], high[1])])
    scale = (size - 2 * MARGIN) / max(box.size.x, box.size.y)
    width, height = int(box.size.x * scale) + 2 * MARGIN, int(box.size.y * scale) + 2 * MARGIN
    x0, y0 = box.extmin.x, box.extmin.y

    def px(v) -> tuple[float, float]:
        """A drawing point as a pixel of the picture (the picture's y runs down, the drawing's up)."""
        return (v.x - x0) * scale + MARGIN, height - ((v.y - y0) * scale + MARGIN)

    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    flat = max(box.size.x, box.size.y) / size / 2   # curve flattening: half a pixel
    for record, props in player.recordings():
        color = _rgb(props.color)
        fill = _rgb(props.color, filled=True)
        line = max(1, int(round((props.lineweight or 0.25) * scale * 0.05))) if props.lineweight else 1
        line = min(line, 6)
        if isinstance(record, PointsRecord):
            points = [px(v) for v in record.points.vertices()]
            if len(points) > 2:
                draw.polygon(points, fill=fill)
            elif len(points) == 2:
                draw.line(points, fill=color, width=line)
            elif points:
                draw.point(points, fill=color)
        elif isinstance(record, SolidLinesRecord):
            vertices = list(record.lines.vertices())
            for a, b in zip(vertices[::2], vertices[1::2]):
                draw.line([px(a), px(b)], fill=color, width=line)
        elif isinstance(record, PathRecord):
            points = [px(v) for v in record.path.flattening(flat)]
            if len(points) > 1:
                draw.line(points, fill=color, width=line)
        elif isinstance(record, FilledPathsRecord):
            outlines = []
            for path in record.paths:
                for part in (path.sub_paths() if path.has_sub_paths else [path]):
                    points = [px(v) for v in part.flattening(flat)]
                    if len(points) > 2:
                        outlines.append(points)
            if not outlines or _note_frame(doc, props.handle, outlines):
                continue
            _fill_even_odd(image, outlines, fill)
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(out)
    return out


def embed_xrefs(doc, folder: Path | None, scratch: Path, depth: int = 2) -> list[str]:
    """Put each xref's drawing into `doc`, the way AutoCAD shows a sheet: an xref's path is looked up next to the
    drawing (`folder`, its folder in the job folder), its DWG copied into `scratch` (the job's file is only read)
    and converted (drawings.convert), its own xrefs embedded too (up to `depth` levels). Returns what couldn't be
    found or read ("name: why"); those stay out of the picture."""
    import logging

    import ezdxf
    from ezdxf import xref

    from . import drawings

    # ezdxf notes every field it can't copy along ("copy process ignored FIELD"); that's harmless for a picture.
    logging.getLogger("ezdxf").setLevel(logging.ERROR)
    missing = []
    for block in list(doc.blocks):
        if not block.block_record.is_xref:
            continue
        written = block.block.dxf.get("xref_path", "")
        target = Path(written.replace("\\", "/")) if written else None
        if target is not None and not target.is_absolute() and folder is not None:
            target = folder / target
        if target is None or not target.is_file():
            missing.append(f"{block.name}: not found ({written})")
            continue
        try:
            work = scratch / f"xref-{len(list(scratch.glob('xref-*')))}"
            work.mkdir(parents=True)
            copy = work / ("source" + target.suffix.lower())
            shutil.copyfile(target, copy)
            dxf = copy if copy.suffix == ".dxf" else drawings.convert(copy, work)[0]
            loaded = ezdxf.readfile(str(dxf))
            if depth > 1:
                missing += embed_xrefs(loaded, target.parent, work, depth - 1)
            # ezdxf checks the path itself before calling load_fn: it looks in search_paths (the drawing's own
            # folder in the job, only read), not next to the converted copy.
            xref.embed(block, load_fn=lambda _path, d=loaded: d, search_paths=[str(target.parent)])
        except Exception as error:  # noqa: BLE001 - one xref that can't be read mustn't lose the picture
            missing.append(f"{block.name}: {type(error).__name__}: {str(error)[:120]}")
    return missing


def drawing_pngs(dxf: Path, out_dir: Path, stem: str, layouts: list[str] | None = None,
                 xref_folder: Path | None = None) -> tuple[list[Path], list[str]]:
    """Every layout of a DXF (or the named ones) as <out_dir>\\<stem> - <layout>.png, with its xrefs when
    `xref_folder` (the drawing's folder in the job) is given. Returns (the pictures made, xrefs left out)."""
    import ezdxf

    doc = ezdxf.readfile(str(dxf))
    missing = embed_xrefs(doc, xref_folder, out_dir / "xrefs") if xref_folder else []
    made = []
    names = layouts or [layout.name for layout in doc.layouts]
    for name in names:
        safe = "".join("_" if c in '<>:"/\\|?*' else c for c in name)
        png = layout_png(doc, name, out_dir / f"{stem} - {safe}.png")
        if png:
            made.append(png)
    shutil.rmtree(out_dir / "xrefs", ignore_errors=True)
    return made, missing
