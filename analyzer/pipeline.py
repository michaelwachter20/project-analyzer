"""Walk the source, copy each file to the local disk, extract it, and record everything in the store.

The source is only ever read: every tool works on a local copy, so nothing on the source drive is changed.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import os
import shutil
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from . import extract, mail, references
from .job import Child, Job, PasswordProtected, Skip
from .kinds import IGNORED_DIRS, ext_of, kind_of
from .store import Store, now
from .tools import ToolError

log = logging.getLogger("analyzer")

HANDLERS = {**extract.HANDLERS, **mail.HANDLERS}
UNREADABLE_KINDS = {"media", "noreader"}
GENERATED_SECTIONS = {"Drawing summary", "Document properties", "Image details", "Files inside"}
CHUNK = 4 * 1024 * 1024


def long_path(path: Path | str) -> str:
    """Windows paths over 260 characters only work with the \\\\?\\ prefix."""
    text = os.path.abspath(str(path))
    if os.name != "nt" or text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def remove_tree(path: Path | str) -> None:
    shutil.rmtree(long_path(path), ignore_errors=True)


def file_id(logical_path: str) -> str:
    return hashlib.sha1(logical_path.lower().encode("utf-8")).hexdigest()[:16]


def iso_time(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds")


def safe_name(name: str, limit: int = 80) -> str:
    cleaned = "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in name).strip(" .")
    if len(cleaned) > limit:
        stem, dot, ext = cleaned.rpartition(".")
        cleaned = (stem[: limit - len(ext) - 1] + "." + ext) if dot and len(ext) <= 10 else cleaned[:limit]
    return cleaned or "file"


class KeepAwake:
    """Ask Windows not to sleep while the run is going (the screen may still turn off)."""

    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001

    def __enter__(self):
        if os.name == "nt":
            ctypes.windll.kernel32.SetThreadExecutionState(self.ES_CONTINUOUS | self.ES_SYSTEM_REQUIRED)
        return self

    def __exit__(self, *exc):
        if os.name == "nt":
            ctypes.windll.kernel32.SetThreadExecutionState(self.ES_CONTINUOUS)


class Runner:
    def __init__(self, source: Path, out: Path, workers: int = 4, max_depth: int = 6):
        self.source = source
        self.out = out
        self.files_dir = out / "files"
        self.tmp_dir = out / "_tmp"
        self.workers = workers
        self.max_depth = max_depth
        out.mkdir(parents=True, exist_ok=True)
        self.files_dir.mkdir(exist_ok=True)
        self.store = Store(out / "analysis.db")
        self.stop = threading.Event()
        self.interrupted = False
        self.progress = {"done": 0, "total": 0, "bytes": 0, "children": 0, "started": time.time()}
        self.active: dict[int, str] = {}
        self._child_counter = 0

    # --- discovery ------------------------------------------------------------------------------------------------

    def discover(self) -> tuple[int, int]:
        """Walk the source and record every file. Returns (files found, files that need processing)."""
        found = needing = 0
        root = long_path(self.source)

        def on_error(error: OSError) -> None:
            log.warning("cannot read folder %s: %s", getattr(error, "filename", "?"), error)

        for dirpath, dirnames, filenames in os.walk(root, onerror=on_error, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d.lower() not in IGNORED_DIRS)
            for name in sorted(filenames):
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, root)
                try:
                    st = os.stat(full, follow_symlinks=False)
                except OSError as error:
                    log.warning("cannot read %s: %s", rel, error)
                    continue
                kind = kind_of(name)
                row = {
                    "id": file_id(rel),
                    "path": rel,
                    "name": name,
                    "ext": ext_of(name),
                    "kind": kind,
                    "size": st.st_size,
                    "mtime": iso_time(st.st_mtime),
                    "ctime": iso_time(st.st_ctime),
                    "status": "ignored" if kind == "ignored" else "pending",
                }
                found += 1
                if self.store.upsert_discovered(row) and kind != "ignored":
                    needing += 1
                if found % 5000 == 0:
                    self.store.commit()
                    log.info("found %d files so far...", found)
        self.store.commit()
        return found, needing

    # --- running ----------------------------------------------------------------------------------------------------

    def run(self) -> None:
        self.store.set_meta("source", str(self.source))
        if not self.store.get_meta("first_started"):
            self.store.set_meta("first_started", now())
        self.store.set_meta("last_started", now())
        log.info("Looking through %s ...", self.source)
        found, needing = self.discover()
        pending = self.store.pending_top_level()
        log.info("%d files on the source; %d to process this run", found, len(pending))
        self.progress.update(total=len(pending), started=time.time())

        reporter = threading.Thread(target=self._report_progress, daemon=True)
        reporter.start()
        with KeepAwake(), ThreadPoolExecutor(max_workers=self.workers) as pool:
            try:
                for _ in pool.map(self._process_top_safe, pending):
                    if self.stop.is_set():
                        break
            except KeyboardInterrupt:
                log.warning("Stopping: finishing the files in progress. Run the same command again to resume.")
                self.interrupted = True
                self.stop.set()
                pool.shutdown(wait=True, cancel_futures=True)
        self.stop.set()
        self.store.set_meta("last_finished", now())
        self.store.commit()
        remove_tree(self.tmp_dir)
        log.info("Run finished: %d files processed, %d files found inside them", self.progress["done"],
                 self.progress["children"])

    def _report_progress(self) -> None:
        while not self.stop.wait(30):
            p = self.progress
            elapsed = time.time() - p["started"]
            rate = p["done"] / elapsed if elapsed else 0
            left = (p["total"] - p["done"]) / rate if rate else 0
            log.info(
                "progress: %d/%d files (%.1f%%), %d found inside them, %.1f GB read, %.0f min elapsed, ~%.0f min left | now: %s",
                p["done"], p["total"], 100 * p["done"] / max(p["total"], 1), p["children"], p["bytes"] / 1024**3,
                elapsed / 60, left / 60, "; ".join(list(self.active.values())[:3]),
            )

    def _process_top_safe(self, row) -> None:
        if self.stop.is_set():
            return
        thread = threading.get_ident()
        self.active[thread] = row["path"]
        try:
            self._process_top(row)
        except Exception:  # noqa: BLE001 - one bad file must never stop the run
            log.error("unexpected failure on %s:\n%s", row["path"], traceback.format_exc())
            self.store.update(row["id"], status="failed", error="analyzer crashed on this file (see log)",
                              finished=now())
        finally:
            self.active.pop(thread, None)
            self.progress["done"] += 1
            self.store.commit()

    def _process_top(self, row) -> None:
        file_id_ = row["id"]
        self.store.reset_children(file_id_)
        out_dir = self.files_dir / file_id_[:2] / file_id_
        remove_tree(out_dir)
        self.store.update(file_id_, status="running", started=now(), error=None, summary=None)
        src = long_path(self.source / row["path"])
        kind = row["kind"]

        if kind in UNREADABLE_KINDS:
            sha = self._hash(src, from_source=True)
            if kind == "noreader":  # sheet sets, Revit, GIS...: their contents can't be read, but paths inside them can
                self._save_refs(file_id_, file_id_, [("path inside file", p, "") for p in references.binary_paths(Path(src))])
            self.store.update(file_id_, sha256=sha, status="no_reader", finished=now(),
                              summary=f"{kind}: no installed tool reads {row['ext'] or 'this'} files")
            return

        work = self.tmp_dir / file_id_
        work.mkdir(parents=True, exist_ok=True)
        local = work / ("source" + (row["ext"] if len(row["ext"]) <= 16 else ""))
        try:
            sha = self._copy_and_hash(src, local)
            if kind == "unknown":
                kind = self._sniff_unknown(local)
                if kind == "unknown":
                    self._save_refs(file_id_, file_id_, [("path inside file", p, "") for p in references.binary_paths(local)])
                    self.store.update(file_id_, sha256=sha, status="no_reader", finished=now(),
                                      summary=f"unknown file type {row['ext'] or '(no extension)'}")
                    return
                self.store.update(file_id_, kind=kind)
            self.store.update(file_id_, sha256=sha)
            copy_of = self.store.find_extracted_copy(sha, file_id_)
            if copy_of:
                self.store.update(file_id_, status="duplicate", duplicate_of=copy_of, finished=now(),
                                  summary="same content as another file")
                return
            job = Job(id=file_id_, path=row["path"], name=row["name"], ext=row["ext"], kind=kind, local=local,
                      out=out_dir, tmp=work / "scratch", depth=0)
            self._extract(job, size=row["size"], mtime=row["mtime"])
        finally:
            remove_tree(work)

    # --- extraction ---------------------------------------------------------------------------------------------------

    def _extract(self, job: Job, size: int | None, mtime: str | None) -> None:
        job.out.mkdir(parents=True, exist_ok=True)
        job.on_child = lambda child: self._process_child(child, job)
        status, error = "done", None
        handler = HANDLERS.get(job.kind)
        try:
            if handler is None:
                raise Skip(f"no handler for {job.kind}")
            handler(job)
        except PasswordProtected as exc:
            status, error = "password", str(exc)[:1000]
        except Skip as exc:
            status, error = "no_reader", str(exc)
        except ToolError as exc:
            status, error = "failed", str(exc)[:2000]
        except Exception as exc:  # noqa: BLE001
            status, error = "failed", f"{type(exc).__name__}: {exc}"[:2000]
            log.debug("handler failure on %s:\n%s", job.path, traceback.format_exc())
        if status == "done" and job.warnings:
            status = "partial"
        # References to other files: links stored in Office files, and paths written anywhere in the text.
        if job.ext in references.OOXML_EXTS and job.local.is_file():
            for kind, target in references.ooxml_links(job.local):
                job.add_ref(kind, target)
        for title, body in job.sections:
            if title in GENERATED_SECTIONS:
                continue  # written by the analyzer (e.g. the xref list), not text from the file itself
            for p in references.find_paths(body):
                job.add_ref("path in text", p, title)
        self._save_refs(job.id, self._root_of(job), job.refs)
        warnings = "; ".join(job.warnings) if job.warnings else None
        self._write_outputs(job, size, mtime, status, error or warnings)
        self.store.update(
            job.id,
            status=status,
            error=error or warnings,
            chars=job.chars,
            summary=", ".join(job.summary) or None,
            doc_date=job.doc_date,
            author=job.author,
            finished=now(),
        )

    def _write_outputs(self, job: Job, size, mtime, status, error) -> None:
        header = [
            f"# {job.path}",
            f"Type: {job.kind} ({job.ext or 'no extension'}) | Size: {size if size is not None else '?'} bytes | "
            f"Modified: {mtime or '?'}",
        ]
        if job.author or job.doc_date:
            header.append(f"Author/sender: {job.author or '?'} | Date inside the file: {job.doc_date or '?'}")
        if job.summary:
            header.append("Summary: " + ", ".join(job.summary))
        if status != "done":
            header.append(f"Status: {status}" + (f" ({error})" if error else ""))
        body = "\n\n".join(f"## {title}\n\n{text}" for title, text in job.sections)
        (job.out / "content.txt").write_text("\n".join(header) + "\n\n" + body + "\n", encoding="utf-8")
        if job.facts:
            (job.out / "facts.json").write_text(json.dumps(job.facts, indent=1, default=str), encoding="utf-8")

    def _process_child(self, child: Child, parent: Job) -> None:
        self._child_counter += 1
        self.progress["children"] += 1
        if self._child_counter % 200 == 0:
            self.store.commit()
        logical = f"{parent.path}::{child.inner}"
        cid = file_id(logical + f"#{parent.id}")
        name = child.inner.replace("\\", "/").rsplit("/", 1)[-1] or "file"
        depth = parent.depth + 1
        kind = child.kind or kind_of(name)
        row = {
            "id": cid, "root_id": self._root_of(parent), "parent_id": parent.id, "depth": depth, "path": logical,
            "name": name, "ext": ext_of(name) if not child.kind else "", "kind": kind,
            "size": len(child.data) if child.data is not None else (child.src.stat().st_size if child.src else None),
            "mtime": child.mtime, "ctime": None,
        }
        self.store.insert_child(row)
        out_dir = self.files_dir / cid[:2] / cid

        if depth > self.max_depth:
            self.store.update(cid, status="failed", error=f"nested more than {self.max_depth} levels deep", finished=now())
            return

        if child.text is not None:
            # Already rendered (one message from a mailbox): write it, then handle its attachments.
            job = Job(id=cid, path=logical, name=name, ext="", kind=kind, local=Path(), out=out_dir,
                      tmp=self.tmp_dir / cid, depth=depth, doc_date=child.doc_date, author=child.author)
            job.out.mkdir(parents=True, exist_ok=True)
            job.add_text("Message" if kind == "email" else "Text", child.text)
            if child.summary:
                job.summary.append(child.summary)
            job.on_child = lambda grandchild: self._process_child(grandchild, job)
            for grandchild in child.children:
                job.add_child(grandchild)
            for p in references.find_paths(child.text):
                job.add_ref("path in text", p, "Message")
            self._save_refs(cid, row["root_id"], job.refs)
            self._write_outputs(job, None, child.mtime, "done", None)
            self.store.update(cid, status="done", chars=job.chars, summary=", ".join(job.summary) or None,
                              doc_date=child.doc_date, author=child.author, finished=now())
            return

        # A real file: keep it in its output folder (so attachments can be opened later) and extract it.
        out_dir.mkdir(parents=True, exist_ok=True)
        stored = out_dir / ("original_" + safe_name(name))
        if child.data is not None:
            stored.write_bytes(child.data)
        elif child.src is not None:
            shutil.move(str(child.src), stored)
        sha = self._hash(str(stored))
        self.store.update(cid, sha256=sha)
        if kind == "ignored":
            self.store.update(cid, status="ignored", finished=now())
            return
        if kind in UNREADABLE_KINDS or kind == "unknown":
            if kind == "unknown":
                kind = self._sniff_unknown(stored)
            if kind in UNREADABLE_KINDS or kind == "unknown":
                if kind != "media":
                    self._save_refs(cid, row["root_id"], [("path inside file", p, "") for p in references.binary_paths(stored)])
                self.store.update(cid, status="no_reader", finished=now(),
                                  summary=f"no installed tool reads {row['ext'] or 'this'} files")
                return
            self.store.update(cid, kind=kind)
        copy_of = self.store.find_extracted_copy(sha, cid)
        if copy_of:
            self.store.update(cid, status="duplicate", duplicate_of=copy_of, finished=now(),
                              summary="same content as another file")
            return
        job = Job(id=cid, path=logical, name=name, ext=row["ext"], kind=kind, local=stored, out=out_dir,
                  tmp=self.tmp_dir / f"{cid}_scratch", depth=depth)
        try:
            self._extract(job, size=row["size"], mtime=child.mtime)
        finally:
            remove_tree(job.tmp)

    def _save_refs(self, file_id: str, root_id: str, refs) -> None:
        rows = [(kind, raw, references.to_windows(raw), where) for kind, raw, where in refs]
        self.store.add_refs(file_id, root_id, rows)

    def _root_of(self, job: Job) -> str:
        rows = self.store.query("SELECT root_id FROM files WHERE id = ?", (job.id,))
        return rows[0]["root_id"] if rows else job.id

    # --- file helpers -------------------------------------------------------------------------------------------------

    def _copy_and_hash(self, src: str, dst: Path) -> str:
        sha = hashlib.sha256()
        with open(src, "rb") as f, open(dst, "wb") as g:
            while chunk := f.read(CHUNK):
                sha.update(chunk)
                g.write(chunk)
                self.progress["bytes"] += len(chunk)
        return sha.hexdigest()

    def _hash(self, path: str, from_source: bool = False) -> str:
        sha = hashlib.sha256()
        with open(path, "rb") as f:
            while chunk := f.read(CHUNK):
                sha.update(chunk)
                if from_source:
                    self.progress["bytes"] += len(chunk)
        return sha.hexdigest()

    @staticmethod
    def _sniff_unknown(path: Path) -> str:
        """Files with an unknown extension: read them as text if they look like text."""
        try:
            with open(path, "rb") as f:
                head = f.read(65536)
        except OSError:
            return "unknown"
        if not head:
            return "unknown"
        return "text" if extract.decode_text(head) is not None else "unknown"


def setup_logging(out: Path, verbose: bool = False) -> None:
    out.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    handler_file = logging.FileHandler(out / "log.txt", encoding="utf-8")
    handler_file.setFormatter(fmt)
    handler_console = logging.StreamHandler(sys.stdout)
    handler_console.setFormatter(fmt)
    log.handlers[:] = [handler_file, handler_console]
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
