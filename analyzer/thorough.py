"""Reading a job's scanned PDF pages thoroughly: `analyze.py pdfs`, through a PDF reader plug-in (PDF Crosscheck).

A run reads a PDF with pdfplumber and OCRs a page only when its text layer is nearly empty, with one OCR engine and
nothing to check it against (readers._read_pdf). A misread number on a scanned page ("108.48" for "108.40") goes into
the job quietly, and a scan whose old OCR layer is poor (a scanner's own, saved as invisible text) isn't OCR'd at all.
A plug-in that offers `pdf_reader` (plugins.py) reads a page with every reader and OCR engine the computer has, votes
word by word, and says where they disagreed. That takes about a minute a page on an ordinary laptop, so it is a step
of its own, run on request (or by `update --thorough-pdfs MINUTES`), never part of a run:

1. **Sort the pages.** Every PDF of the job (on disk, not a copy of another, read) whose pages haven't been sorted at
   its current contents goes to the plug-in's `pages` command, many at once: each page is text, mixed or scan, and a
   scan may have an old OCR layer. Kept in the file's props as `pdf_pages.*` with the file's sha256, so it's done once.
2. **Choose.** Files with scanned pages that haven't been read thoroughly at their current contents, the fewest
   scanned pages first (many short forms done before one long report), then the newest. A file with more scanned
   pages than `max_pages` waits until asked for (a 175-page records scan would take a night).
3. **Read**, one file at a time so the plug-in can plan for the whole computer: a temporary copy (the job folder is
   only read; the copy must still match the sha256 read last time, else the file changed and waits for the next run),
   only its scanned pages (`--pages`), Markdown without the [?n] marks.
4. **Store.** The file's parts for those pages ("p.3") are replaced by the cross-checked reading; its other parts stay.
   Its row says `reader` "... + pdf-crosscheck" with a new `chars` and `finished`: that changes the file's stamp
   (scan.Scans), so the next connections pass scans this file again and nothing else. `pdf_crosscheck.*` props keep
   the plug-in's version, the pages read, how many places were marked, and the disagreements on important words (a
   number, "not") as JSON, at most MAX_DOUBTS: insights.py makes them a check worth a look ("unsure reading").
5. **Stop** between files when `minutes` are spent or `analyze.py stop` asks; the next time goes on from there.

A file read again by a later run (its contents changed) loses its props and its text with them, so it is sorted and
read again too. Copies of a file (duplicate_of) show its text without storing it twice (Store.get_text).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import projectdb, readonly
from .pipeline import long_path
from .store import Store

log = logging.getLogger("analyzer")

PAGES_KEY = "pdf_pages"          # props: pdf_pages.sha256, .count, .scanned (JSON page numbers), .ocr_layer, .error
DONE_KEY = "pdf_crosscheck"      # props: pdf_crosscheck.sha256, .version, .pages, .marked, .doubts (JSON)
SORT_BATCH = 40                  # PDFs sorted by one `pages` process
MAX_DOUBTS = 50                  # disagreements on important words kept per file
READER_SUFFIX = " + pdf-crosscheck"
NO_READER = ("No PDF reader plug-in is set up. Install PDF Crosscheck (Plug-ins > Install a plug-in), set it up, and "
             "install its engines (PDF Crosscheck > Install PDF engines).")
# Seconds the plug-in may take on one file: generous, since an engine can take minutes a page on a slow computer.
SECONDS_PER_PAGE = 300
SECONDS_START = 600


class ThoroughError(Exception):
    """The PDF reader plug-in isn't there, or it failed in a way that stops the whole step."""


def reader_command() -> list[str]:
    """How the PDF reader plug-in is run: [its Python, "-m", its module]. Raises ThoroughError when none is set up."""
    from . import plugins

    found = plugins.with_capability("pdf_reader")
    if not found:
        raise ThoroughError(NO_READER)
    return [str(found.python), "-m", found.pdf_reader["module"]]


# --- the file's own props under one prefix -------------------------------------------------------------------------

def get_props(store: Store, file_id: str, prefix: str) -> dict[str, str]:
    """A file's props under `prefix` ("pdf_pages"), without the prefix: {"sha256": ..., "scanned": "[1, 3]"}."""
    rows = store.query("SELECT key, value FROM props WHERE file_id = ? AND key LIKE ?", (file_id, prefix + ".%"))
    return {r["key"][len(prefix) + 1:]: r["value"] for r in rows}


def set_props(store: Store, file_id: str, prefix: str, values: dict) -> None:
    """Replace a file's props under `prefix` with `values` (lists and dicts as JSON); the file's other props stay.
    Not committed."""
    store.query("DELETE FROM props WHERE file_id = ? AND key LIKE ?", (file_id, prefix + ".%"))
    for key, value in values.items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        store.query("INSERT INTO props(file_id, key, value) VALUES (?, ?, ?)", (file_id, f"{prefix}.{key}", text))


# --- which files ---------------------------------------------------------------------------------------------------

def job_pdfs(store: Store) -> list[dict]:
    """The job's PDFs this step can read: top-level files on disk in a folder of the job, read, not a copy of another,
    not gone. Each row has "disk", where it is on this computer."""
    source = store.get_meta("source_root")
    folders = projectdb.job_folders(store.get_meta("job_folders"))
    found = []
    for row in store.query(
            "SELECT id, path, name, sha256, size, mtime, reader FROM files WHERE kind = 'pdf' AND depth = 0 "
            "AND status = 'done' AND duplicate_of IS NULL AND sha256 IS NOT NULL "
            "AND id NOT IN (SELECT file_id FROM props WHERE key IN ('gone', 'moved_to')) ORDER BY path"):
        disk = projectdb.on_disk(row["path"], source, folders)
        if disk:
            found.append({**dict(row), "disk": disk})
    return found


def scanned_pages(store: Store, row: dict) -> list[int] | None:
    """The file's scanned pages as last sorted at its current contents ([] for one the plug-in couldn't open), or
    None when it hasn't been sorted since it last changed."""
    kept = get_props(store, row["id"], PAGES_KEY)
    if kept.get("sha256") != row["sha256"]:
        return None
    return [] if "error" in kept else json.loads(kept.get("scanned") or "[]")


def queue(store: Store, max_pages: int = 40) -> tuple[list[dict], list[dict]]:
    """(to read, waiting): the files with scanned pages not yet read thoroughly at their current contents, the fewest
    scanned pages first, then the newest; those with more than `max_pages` (0: no limit) wait. Each row has "pages"."""
    ready, waiting = [], []
    for row in job_pdfs(store):
        pages = scanned_pages(store, row)
        if not pages or get_props(store, row["id"], DONE_KEY).get("sha256") == row["sha256"]:
            continue
        row["pages"] = pages
        (waiting if max_pages and len(pages) > max_pages else ready).append(row)
    return _in_order(ready), _in_order(waiting)


def _in_order(rows: list[dict]) -> list[dict]:
    """Fewest scanned pages first; among the same number, the newest first (mtime is ISO text, so it sorts as text)."""
    return sorted(sorted(rows, key=lambda r: str(r["mtime"] or ""), reverse=True), key=lambda r: len(r["pages"]))


# --- copying and running the plug-in -------------------------------------------------------------------------------

def copy_checked(row: dict, folder: Path) -> Path | None:
    """A temporary copy of the file in `folder`, or None when it's gone or isn't what was read last (its sha256
    differs: it changed, and the next run reads it first). Reading the job folder is all this does there."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{row['id']}.pdf"
    digest = hashlib.sha256()
    try:
        with open(long_path(row["disk"]), "rb") as src, open(target, "wb") as dst:
            for chunk in iter(lambda: src.read(1 << 20), b""):
                digest.update(chunk)
                dst.write(chunk)
    except OSError as error:
        log.info("not read thoroughly, %s: %s", row["path"], error)
        target.unlink(missing_ok=True)
        return None
    if digest.hexdigest() != row["sha256"]:
        target.unlink(missing_ok=True)
        return None
    return target


def _run(command: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def sort_pages(store: Store, command: list[str], work: Path, say=print, stop=lambda: False) -> int:
    """Sort the pages of every job PDF not sorted at its current contents (step 1). Returns how many were sorted."""
    todo = [r for r in job_pdfs(store) if scanned_pages(store, r) is None]
    if todo:
        say(f"Looking at which pages are scanned in {len(todo):,} PDFs...")
    done = 0
    for start in range(0, len(todo), SORT_BATCH):
        if stop():
            break
        batch = todo[start:start + SORT_BATCH]
        copies = {}
        for row in batch:
            copy = copy_checked(row, work / "sort")
            if copy:
                copies[str(copy)] = row
        if not copies:
            continue
        try:
            said = _run([*command, "pages", *copies], timeout=60 + 30 * len(copies))
        except subprocess.TimeoutExpired:
            say("  the PDF reader took too long to sort a batch of PDFs; they're tried again next time.")
            continue
        finally:
            for copy in copies:
                Path(copy).unlink(missing_ok=True)
        for line in said.stdout.decode("utf-8", "replace").splitlines():
            try:
                data = json.loads(line)
            except ValueError:
                continue
            row = copies.get(str(data.get("file")))
            if not row:
                continue
            if "error" in data:
                set_props(store, row["id"], PAGES_KEY, {"sha256": row["sha256"], "error": str(data["error"])[:300]})
            else:
                pages = data.get("pages") or []
                set_props(store, row["id"], PAGES_KEY, {
                    "sha256": row["sha256"], "count": len(pages),
                    "scanned": [p["page"] for p in pages if p.get("kind") == "scan"],
                    "ocr_layer": [p["page"] for p in pages if p.get("ocr_layer")]})
            done += 1
        store.commit()
    return done


_PAGE_START = re.compile(r"^<!-- page (\d+)\b[^>]*-->\s*$", re.M)


def page_texts(markdown: str) -> dict[int, str]:
    """The plug-in's Markdown cut into its pages: {page number: text}. Pages start at a `<!-- page N -->` line (both
    halves of two pages scanned side by side carry the same N and are joined); what comes before the first page (the
    title, the note on where it came from) and the other comments are left out.

    >>> page_texts("# Elm St\\n\\n<!-- Read from x.pdf -->\\n\\n<!-- page 2 -->\\n\\nRim 108.40\\n\\n<!-- page 3 -->\\nCO 4")
    {2: 'Rim 108.40', 3: 'CO 4'}
    """
    found: dict[int, list[str]] = {}
    starts = list(_PAGE_START.finditer(markdown))
    for at, start in enumerate(starts):
        end = starts[at + 1].start() if at + 1 < len(starts) else len(markdown)
        body = re.sub(r"<!--.*?-->", "", markdown[start.end():end], flags=re.S).strip()
        found.setdefault(int(start.group(1)), []).append(body)
    return {page: "\n\n".join(b for b in bodies if b) for page, bodies in found.items()}


def _real_text(text: str) -> bool:
    """True when a page's reading has words of the page's own: not empty, and not only the plug-in's note that no
    engine could read it.

    >>> _real_text("Rim 108.40"), _real_text(""), _real_text("> No engine could read this page.")
    (True, False, False)
    """
    left = re.sub(r"(?im)^>\s*no engine could read this page\.?\s*$", "", text or "").strip()
    return bool(left)


DOUBT_CHARS = 40                 # a reading in a check, at most (a disagreement can span a few words)


def _short(text: str) -> str:
    """A reading cut to DOUBT_CHARS characters at a word's end ("by Robin Lee, March 14, 2025 and ..." -> "... ...").

    >>> _short("108.40"), _short("the rim of MH-3 is 108.40 and the invert of MH-4 is 100.62")
    ('108.40', 'the rim of MH-3 is 108.40 and the...')
    """
    text = " ".join(text.split())
    return text if len(text) <= DOUBT_CHARS else text[:DOUBT_CHARS].rsplit(" ", 1)[0] + "..."


def doubts(data: dict) -> list[dict]:
    """The disagreements on important words in the plug-in's JSON, as kept: [{"page", "chosen", "others"}], each
    reading short (_short), at most three others."""
    kept = []
    for flag in data.get("flags") or []:
        if not flag.get("important"):
            continue
        chosen = str(flag.get("chosen") or "").strip()
        others = sorted({str(v).strip() for v in (flag.get("readings") or {}).values()} - {chosen, ""})
        if others:
            kept.append({"page": flag.get("page"), "chosen": _short(chosen),
                         "others": list(dict.fromkeys(_short(o) for o in others))[:3]})
    return kept[:MAX_DOUBTS]


def read_file(store: Store, row: dict, command: list[str], work: Path, ai: bool = False) -> dict:
    """Read one file's scanned pages with the plug-in and store them (steps 3 and 4). With `ai`, the plug-in's AI
    models read too (`--ai`); without it, never: each takes every core and gigabytes of memory while it reads. Returns
    {"pages", "marked", "doubts"} or {"skipped": why}."""
    copy = copy_checked(row, work / "read")
    if not copy:
        return {"skipped": "it changed since it was read, or it's gone: the next update reads it first"}
    out = work / "out" / row["id"]
    pages = ",".join(str(p) for p in row["pages"])
    try:
        said = _run([*command, "read", str(copy), "--pages", pages, "--out", str(out), "--no-marks",
                     *(["--ai"] if ai else [])],
                    timeout=SECONDS_START + SECONDS_PER_PAGE * len(row["pages"]))
    except subprocess.TimeoutExpired:
        return {"skipped": "the PDF reader took too long"}
    finally:
        copy.unlink(missing_ok=True)
    md, data_file = out / f"{copy.stem}.md", out / f"{copy.stem}.json"
    if said.returncode != 0 or not md.is_file():
        last = said.stdout.decode("utf-8", "replace").strip().splitlines()[-1:] or ["no reason given"]
        return {"skipped": f"the PDF reader couldn't read it ({last[0][:200]})"}
    texts = page_texts(md.read_text(encoding="utf-8"))
    data = json.loads(data_file.read_text(encoding="utf-8")) if data_file.is_file() else {}
    shutil.rmtree(out, ignore_errors=True)
    # Never put a page's old text away for nothing: a page missing from the reading, empty, or only the plug-in's note
    # that no engine could read it (no OCR engine installed) leaves the whole file as it was, to be read next time.
    unread = [p for p in row["pages"] if not _real_text(texts.get(p, ""))]
    if unread:
        return {"skipped": f"the PDF reader couldn't read page{'s' if len(unread) != 1 else ''} "
                           f"{', '.join(map(str, unread))} (are its OCR engines installed?); nothing was changed"}
    found = doubts(data)
    replace_pages(store, row["id"], texts)
    set_props(store, row["id"], DONE_KEY, {
        "sha256": row["sha256"], "version": str(data.get("version") or ""), "pages": sorted(texts),
        "marked": len(data.get("flags") or []), **({"doubts": found} if found else {})})
    store.commit()
    return {"pages": len(texts), "marked": len(data.get("flags") or []), "doubts": len(found)}


def replace_pages(store: Store, file_id: str, texts: dict[int, str]) -> None:
    """Put `texts` in place of the file's parts "p.N" for those pages, keeping its other parts in their order, and
    mark the file as read thoroughly (reader, chars, finished: its stamp changes). Not committed."""
    parts = [(label, text) for label, text in store.get_text(file_id)]
    labels = {label: i for i, (label, _t) in enumerate(parts)}
    for page, text in sorted(texts.items()):
        label = f"p.{page}"
        if label in labels:
            parts[labels[label]] = (label, text)
        else:
            parts.append((label, text))
    # Pages in page order after whatever else the file has ("Document properties" first).
    others = [p for p in parts if not re.fullmatch(r"p\.\d+", p[0] or "")]
    numbered = sorted((p for p in parts if re.fullmatch(r"p\.\d+", p[0] or "")), key=lambda p: int(p[0][2:]))
    chars = store.put_text(file_id, others + numbered)
    reader = store.query("SELECT reader FROM files WHERE id = ?", (file_id,))[0]["reader"] or ""
    store.query("UPDATE files SET reader = ?, chars = ?, finished = ? WHERE id = ?",
                (reader if reader.endswith(READER_SUFFIX) else reader + READER_SUFFIX, chars, projectdb.js_now(),
                 file_id))


# --- the step --------------------------------------------------------------------------------------------------------

def run(store: Store, minutes: float = 60, max_pages: int = 40, command: list[str] | None = None, say=print,
        stop=lambda: False, clock=time.monotonic, read: bool = True, ai: bool = False) -> dict:
    """Sort, choose and read (see the module's description) until `minutes` are spent, `stop()` says so or nothing is
    left. Sorting a big job's pages takes a while too (each PDF is copied), so it also stops when the time is spent
    and goes on next time; with `read` False (only to see what's waiting) it sorts them all and reads nothing. Returns {"sorted", "read", "pages", "doubts", "skipped": [(name, why)], "left", "left_pages", "waiting",
    "waiting_pages"}. Raises ThoroughError when no PDF reader plug-in is set up."""
    command = command or reader_command()
    deadline = clock() + minutes * 60
    work = readonly.temp_root()
    result = {"sorted": 0, "read": 0, "pages": 0, "doubts": 0, "skipped": []}
    try:
        result["sorted"] = sort_pages(store, command, work, say,
                                      lambda: stop() or (read and clock() >= deadline))
        ready, waiting = queue(store, max_pages) if read else ([], [])
        for at, row in enumerate(ready):
            if stop() or clock() >= deadline:
                break
            say(f"Reading {row['name']} ({len(row['pages'])} scanned page{'s' if len(row['pages']) != 1 else ''}; "
                f"{at + 1} of {len(ready)})...")
            got = read_file(store, row, command, work, ai)
            if "skipped" in got:
                result["skipped"].append((row["name"], got["skipped"]))
                say(f"  not read: {got['skipped']}")
                continue
            result["read"] += 1
            result["pages"] += got["pages"]
            result["doubts"] += got["doubts"]
            say(f"  {got['pages']} pages, {got['marked']} places the readers disagreed"
                + (f", {got['doubts']} on a number or a 'not'" if got["doubts"] else ""))
        left, waiting = queue(store, max_pages)
        result.update(left=len(left), left_pages=sum(len(r["pages"]) for r in left), waiting=len(waiting),
                      waiting_pages=sum(len(r["pages"]) for r in waiting))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return result
