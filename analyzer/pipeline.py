"""Walk the job folder, read every file, and store what it says in the project database.

The job folder is only ever read. Every file is copied to a private temporary folder first and every tool works on that
copy, so nothing in the job folder is changed, locked or touched; the copy is deleted as soon as the file is done.
Nothing else is written to disk: the text, details and references of every file go into the project database
(store.py, docs/suite-knowledge.md). readonly.py refuses, for the whole run, any write under the job folder: Runner
turns it on for the job folder and its extra folders, and each reader process turns it on again (_reader_start), as
the guard lives per process. Any write to a network drive is refused too, always.

Where this sits
---------------
`analyze.py run SOURCE --project NAME` creates a Runner and calls Runner.run(). This is step 1; when it finishes (and
wasn't interrupted), analyze.py resolves references (references.py), builds the automatic connections (intel.py) and
checks that the job folder is unchanged.

What it does, per run
---------------------
1. Discovery (Runner.discover): walk the whole job folder (skipping kinds.IGNORED_DIRS, never following links) and
   record every file in `files` with its kind, size and times. Files unchanged since an earlier run that finished are
   left alone; new or changed ones become `pending`.
2. Processing (Runner.run): the pending top-level files are shared out to `workers` threads. For each one
   (Runner._process_top):
     - copy it into <temp>/<id>/ while computing its SHA-256 (one read of the job folder), then check that its size
       and modification time are still what the walk saw,
     - if a file with the same SHA-256 was already read, mark it `duplicate` and stop,
     - otherwise run the handler for its kind (HANDLERS) on the copy (Runner._extract),
     - files found inside it (archive members, attachments, mailbox messages) are handed back by the handler one at a
       time as Child objects and processed straight away, recursively, each in its own temporary folder
       (Runner._process_child),
     - store its text (compressed, searchable), details (props) and references, update its row,
     - delete the temporary copy.
3. When all are done (or Ctrl+C was pressed), store the finish time and delete the run's temporary folder.

<temp> is %TEMP%\\project-analyzer\\run-<time>-<pid>\\ (readonly.temp_root); leftover run folders older than 12 hours,
from runs that were killed, are removed when a run starts.

Key ideas
---------
- Read-only job folder + temporary copy: the tools (and Python libraries) only ever see a copy, so a buggy or crashing
  tool can't change, lock or corrupt the original, and slow network/USB drives are read once, sequentially.
- Nothing kept but the database: a file's text is stored compressed (projectdb.put_text), so even a job of terabytes
  gives a database of a small fraction of that.
- Resume: progress is in SQLite. Stopping (Ctrl+C, crash, power cut, a limit) and running the same command again
  continues where it left off: files still `pending` or `running` are (re)done from scratch, except mailboxes and
  archives (store.RESUMABLE_KINDS): what finished inside them is kept and skipped, so a mailbox of 100,000 messages
  goes on from where it stopped. Finished files are skipped unless they changed (size or modification time), or
  `--retry-failed` asks for the failed and partial ones. See store.Store.upsert_discovered / resume_children.
- Stopping is quick: Ctrl+C or a limit stops a mailbox or archive at its next message or member (Stopping).
- Reading uses every core: Python's reading work (loading a drawing's DXF, a PDF's pages) only runs one thread at a
  time, so the readers of files that hold no other files (IN_PROCESS_KINDS: documents, drawings, sheets, pictures,
  text) run in a pool of `workers` processes, each protected against writes like the main one (_handle_elsewhere).
  Archives and mailboxes stay in their thread: the files they hold are processed as they are found.
- Safety while nobody watches: every few hours a checked backup of the database (backups.py), and limits that stop
  the run on low disk space, a temporary folder or backups growing out of bounds, a database much bigger than its
  text, or most recent files failing (_check_limits). The reason is logged and kept in meta `last_stop_reason`.
- Duplicates: a file whose SHA-256 matches an already-read file (top-level or found inside something) is not read
  again; its row gets status `duplicate` and duplicate_of = the other file's id.
- Streaming children: handlers call job.add_child() for every file they find, and the child is completely processed
  before the handler continues, so a mailbox with 100,000 messages never sits in memory or on disk.
- Nesting limit: files inside files are opened up to `max_depth` levels (default 6, `--max-depth`); deeper ones are
  recorded as `failed`. This stops archive-inside-archive "bombs" from running forever.
- Long Windows paths: every job-folder path and folder removal goes through long_path(), which adds the \\\\?\\ prefix
  that lets Windows handle paths over 260 characters.
- One bad file never stops the run: every handler error becomes a status on that file; even an unexpected crash in the
  pipeline itself only marks that top-level file `failed` (Runner._process_top_safe).
- References: after each handler, file paths written in the text and links stored in Office files are collected into
  the `refs` table (resolved later by references.py).

Status values set here (files.status; see store.py for the full list)
--------------------------------------------------------------------
    pending/ignored  at discovery          running   when processing starts (children: on insert)
    done             handler finished without warnings     partial   handler finished with warnings
    failed           handler raised ToolError or another error, analyzer crash, or nested too deep
    password         handler raised PasswordProtected      no_reader  no tool for the kind, unknown binary, or Skip
    duplicate        same SHA-256 as an already-read file      no_reader  also an empty file (0 bytes), never read

How to extend
-------------
To support a new file type: map its extension to a kind in kinds.py, write `handle_<kind>(job)` in extract.py,
mail.py or readers.py and add it to that module's HANDLERS dict; HANDLERS below merges them. A handler reads
`job.local`, calls job.add_text / add_child / add_ref / warn, sets job.facts / summary / author / doc_date / reader,
and raises PasswordProtected, Skip or ToolError on failure (see job.py). Nothing in this file needs to change.

Known limits
------------
- Duplicate detection only sees files that already finished, so identical files processed at the same moment by two
  threads are both read.
- The progress counters are updated from several threads without a lock, so they can be slightly off; they are only
  used for the progress line and commit timing.
"""

from __future__ import annotations

import ctypes
import gc
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import traceback
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import backups, extract, mail, memory, projectdb, readers, readonly, references, updates
from .job import Child, Job, PasswordProtected, Skip
from .kinds import IGNORED_DIRS, ext_of, kind_of
from .store import EMPTY_SHA256, FINISHED, RESUMABLE_KINDS, Store, now
from .tools import ToolError

# Shared by every module of the analyzer; configured by setup_logging().
log = logging.getLogger("analyzer")

# kind -> handler function, from the handler modules (readers.py, the Markdown-first readers, wins over extract.py's
# ArtCraft handlers, which it falls back to). A kind with no entry here ends as `no_reader`.
HANDLERS = {**extract.HANDLERS, **mail.HANDLERS, **readers.HANDLERS}
# Kinds that are recognised but never handed to a handler (see kinds.py): they are hashed and recorded only.
UNREADABLE_KINDS = {"media", "noreader"}
# Kinds whose reader only needs a file's header, read where it is (never copied): point clouds of hundreds of MB.
READ_IN_PLACE = {"pointcloud"}
# Section titles the handlers write themselves (summaries, metadata, the list of files in an archive), as opposed to
# text taken from the file. They are not scanned for file paths: "Drawing summary" repeats the xrefs already recorded
# as "xref" refs, and the others would only produce noise (template paths in properties, member names in archives).
# Must match the titles used in extract.py / readers.py exactly.
GENERATED_SECTIONS = {"Drawing summary", "Document properties", "Image details", "Files inside", "Layers",
                      "Title block", "Drawing setup", "Civil 3D objects", "Document format"}
# Read/copy/hash files in 4 MB pieces: large enough to be fast on slow drives, small enough not to matter in memory
# (up to `workers` pieces at once).
CHUNK = 4 * 1024 * 1024
# Commit the database every this many files found inside other files, so a mailbox with 100,000 messages isn't one
# huge uncommitted transaction (and a crash loses at most this many rows of progress inside one top-level file).
COMMIT_EVERY = 200

# Limits that stop a run by themselves (Runner._check_limits, every LIMITS_EVERY seconds), so it can't fill a disk or
# go on producing garbage while nobody is watching. `run --no-limits` switches them off. Stopping loses nothing: the
# same command picks up where it stopped.
LIMITS_EVERY = 120
# A file the run was reading when it was killed or crashed, in this many runs before it finished, is left out (failed), so one file
# that takes longer than the PC stays up, or that brings the run down, can't keep the rest of the job from being read.
MAX_INTERRUPTED = 3
MIN_FREE_GB = 20            # free space left on the database's drive and on the temporary folder's drive
MAX_TEMP_GB = 100           # this run's temporary folder (copies being read, unpacked archives)
MAX_BACKUPS_FACTOR = 4.5    # all backups together, as a multiple of the database (KEEP=3 copies are about 3x)
MAX_DB_FACTOR = 2.5         # the database, as a multiple of the text stored in it, plus 2 GB
FAILURE_WINDOW = 300        # of the most recently finished files that were read...
MAX_FAILURE_SHARE = 0.6     # ...this share failing (with at least half the window counted) stops the run
# At most this many GB of job files copied into the temporary folder at the same time (`run --max-copy-gb`); the
# workers wait for room (Runner._copy_room). A single file bigger than this is read alone.
MAX_COPY_GB = 10
# A drawing bigger than this is read on its own (its DXF can take several GB of memory to read).
BIG_DRAWING_MB = 100
# When Windows can't start a reader process (no memory left for one), wait this many seconds and try again, in turn.
READER_START_WAITS = (5, 15, 40)
# The error of a file whose reader process stopped both times it was tried.
READER_STOPPED = ("the reader process stopped while reading this file, twice (out of memory, or a crash in a "
                  "converter); it was not read")
# Kinds whose reader runs in a separate process (they hand back no files found inside them; see the module docs).
IN_PROCESS_KINDS = {"cad", "pdf", "word", "sheet", "slides", "visio", "publisher", "image", "text", "landxml",
                    "jobxml", "pointcloud", "plotstyle", "gis", "sqlite", "rinex"}


class ReaderPool(ProcessPoolExecutor):
    """The reader processes. Python starts them inside submit(), one at a time as they're needed. When Windows couldn't
    start one more (short of memory: "the paging file is too small"), submit() raised, and the file being handed over
    ended `failed` though the readers already running could have taken it. Here it waits for one of those; only with
    none running does the error go on to the caller."""

    _short = False

    def _adjust_process_count(self) -> None:
        """Start one more reader if one is needed and Windows can."""
        try:
            super()._adjust_process_count()
        except OSError as error:
            if not self._processes:
                raise
            if not self._short:
                self._short = True
                log.warning("no more reader processes can start for now (%s); going on with %d", error,
                            len(self._processes))


class Stopping(BaseException):
    """Raised inside a file that is being read (from _process_child) when the run is stopping (Ctrl+C or a limit), so a
    mailbox or archive stops at its next message or member instead of running on for hours. A BaseException, so the
    handlers' `except Exception` (one damaged message mustn't stop a mailbox) lets it through. The top-level file is
    left unfinished and the next run picks it up (store.RESUMABLE_KINDS keep what was already read inside it)."""


def long_path(path: Path | str) -> str:
    """Windows paths over 260 characters only work with the \\\\?\\ prefix.

    Returns the absolute form of `path` as text, prefixed so Windows file functions accept long paths:
        C:\\Jobs\\x.pdf          -> \\\\?\\C:\\Jobs\\x.pdf
        \\\\server\\share\\x.pdf   -> \\\\?\\UNC\\server\\share\\x.pdf
    Already-prefixed paths are returned unchanged; on other operating systems only the absolute path is returned.
    Used for every source path, for removing folders, and by extract._un7zip and analyze.py / selftest.py.
    """
    # abspath also normalises "/" to "\" and removes ".." - required, because \\?\ paths are taken literally.
    text = os.path.abspath(str(path))
    if os.name != "nt" or text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        # A network path (\\server\share\...) uses the special form \\?\UNC\server\share\...
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def remove_tree(path: Path | str) -> None:
    """Delete a folder and everything in it, quietly: a missing folder or a file that can't be deleted (e.g. still
    open in another program) is ignored rather than stopping the run. Works with long paths."""
    shutil.rmtree(long_path(path), ignore_errors=True)


# Windows file attributes of a file that isn't on the disk yet: OneDrive's (and other cloud folders') "online-only"
# files. Opening one makes the cloud program download it; asking its size and dates doesn't.
RECALL_ON_DATA_ACCESS, RECALL_ON_OPEN, OFFLINE = 0x00400000, 0x00040000, 0x00001000
ONLINE_ONLY = RECALL_ON_DATA_ACCESS | RECALL_ON_OPEN | OFFLINE


def online_only(st: os.stat_result) -> bool:
    """True for a file kept only online (OneDrive's "online-only" files, from os.stat): reading it would download it."""
    return bool(getattr(st, "st_file_attributes", 0) & ONLINE_ONLY)


def file_id(logical_path: str) -> str:
    """A file's id: the first 16 hex characters of the SHA-1 of its logical path in lower case.

    Lower case because Windows paths are case-insensitive: "Plans\\A.pdf" and "plans\\a.pdf" are the same file.
    The id is stable, so the same file gets the same id (and output folder) on every run, which is what makes
    resuming and "skip unchanged files" work. 16 hex characters (64 bits) make an accidental clash between two paths
    practically impossible. Example: file_id("Drawings\\C-101.dwg") -> e.g. "3f9a0c1d2b4e5f60".
    """
    return hashlib.sha1(logical_path.lower().encode("utf-8")).hexdigest()[:16]


def iso_time(timestamp: float) -> str:
    """A file-system timestamp (seconds since 1970) as UTC ISO 8601 text, e.g. "2024-03-01T15:04:05+00:00"."""
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds")


def numbered(inner: str, n: int) -> str:
    """The n-th child with the same name gets " (n)" before its extension, keeping any folder part.

    >>> numbered("image001.png", 2), numbered("Mail/Inbox/000004 RE: hi", 3), numbered("a/b/report.v2.pdf", 2)
    ('image001 (2).png', 'Mail/Inbox/000004 RE: hi (3)', 'a/b/report.v2 (2).pdf')
    """
    folder, sep, name = inner.replace("\\", "/").rpartition("/")
    stem, dot, ext = name.rpartition(".")
    if dot and stem and len(ext) <= 10 and " " not in ext:
        name = f"{stem} ({n}).{ext}"
    else:
        name = f"{name} ({n})"
    return f"{folder}{sep}{name}"


def safe_name(name: str, limit: int = 80) -> str:
    """Make `name` usable as a Windows file name, at most `limit` characters, keeping the extension if possible.

    Characters Windows forbids (< > : " / \\ | ? * and control characters) become "_"; leading/trailing spaces and
    dots are removed (Windows drops trailing ones silently). Over-long names are cut in the stem so the extension
    survives (only if the extension is 10 characters or less). Returns "file" if nothing is left.
    Example: safe_name('RE: "Plans"?.pdf') -> 'RE_ _Plans__.pdf'.
    Kept for handlers that need a file name on disk for something found inside a file.
    """
    cleaned = "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in name).strip(" .")
    if len(cleaned) > limit:
        stem, dot, ext = cleaned.rpartition(".")
        cleaned = (stem[: limit - len(ext) - 1] + "." + ext) if dot and len(ext) <= 10 else cleaned[:limit]
    return cleaned or "file"


class KeepAwake:
    """Ask Windows not to sleep while the run is going (the screen may still turn off).

    Use as `with KeepAwake(): ...`. On entry it tells Windows the system is required (ES_SYSTEM_REQUIRED) until
    further notice (ES_CONTINUOUS); on exit it clears that again. Runs can take many hours, and a laptop going to
    sleep would pause them. Does nothing on other operating systems. The request belongs to the calling thread, so
    it must be entered by the thread that lives for the whole run (Runner.run's thread).
    """

    # Flag values from the Windows API (SetThreadExecutionState).
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001

    def __enter__(self):
        """Start preventing sleep (Windows only)."""
        if os.name == "nt":
            ctypes.windll.kernel32.SetThreadExecutionState(self.ES_CONTINUOUS | self.ES_SYSTEM_REQUIRED)
        return self

    def __exit__(self, *exc):
        """Allow sleep again. Returns None, so an exception inside the `with` block carries on normally."""
        if os.name == "nt":
            # ES_CONTINUOUS alone = "clear the earlier request".
            ctypes.windll.kernel32.SetThreadExecutionState(self.ES_CONTINUOUS)


class Runner:
    """Runs step 1 of the analysis for one job folder into one project database.

    Typical use (as in analyze.py):
        setup_logging(store)
        runner = Runner(Path(r"E:\\Project"), store, workers=4, max_depth=6)
        runner.run()           # Ctrl+C stops cleanly; run again to resume
        store.close()

    Attributes after construction:
        source           the job folder (protected by readonly.protect for the rest of the process), or with
                         user_knowledge the job's User Knowledge folder (protected the same way)
        user_knowledge   True when reading the User Knowledge folder: paths get projectdb.USER_PREFIX, no references
                         are recorded, run information goes to meta user_knowledge_*, and documents the user removed
                         from the folder are removed from the database
        store            the open Store (project database); the caller closes it
        tmp_dir          this run's temporary folder (readonly.temp_root); deleted at the end of run()
        workers          number of top-level files processed at the same time (threads)
        max_depth        how many levels of files-inside-files are opened
        stop             set when the run is over or being stopped; the progress thread and workers watch it
        interrupted      True if the user pressed Ctrl+C (analyze.py then skips the later stages)
        progress         counters for the progress line: done/total top-level files, bytes read from the job folder,
                         children found, start time
        active           thread id -> path of the top-level file that thread is working on (for the progress line)
    """

    def __init__(self, source: Path, store: Store, workers: int = 4, max_depth: int = 6, user_knowledge: bool = False,
                 retry: bool = False, limits: bool = True, backup_to: Path | None = None,
                 backup_every_hours: float = backups.BACKUP_EVERY_HOURS, max_copy_gb: float = MAX_COPY_GB,
                 later: tuple[str, ...] = (), processes: bool = True, skip: tuple[str, ...] = (),
                 download_online: bool = False, extra: tuple[tuple[str, Path], ...] = (),
                 reread: dict[str, str] | None = None):
        """Prepare a run: protect the job folder against writes and create the temporary folder. Nothing is read from
        `source` yet. `workers` defaults to 4 because most of the time is spent in external tools; `max_depth` is the
        files-inside-files limit (see the module docstring). `retry`: read failed and partial files again. `limits`:
        stop by itself when a limit is passed. Backups: every `backup_every_hours` (0 = none during the run), also
        into `backup_to`. `max_copy_gb`: at most this much copied into the temporary folder at once (_copy_room).
        `later`: kinds (e.g. "cad") left `pending` by this run, for a later run to read. `processes`: read documents
        in a pool of processes (_handle_elsewhere); False reads them in the worker threads. `skip`: folders of the
        job folder (relative, e.g. "Office\\Old projects") left out of the walk: not read, not listed.
        `download_online`: read files kept only online (OneDrive), which downloads them; without it they are listed
        with status `online` and not opened (see `online`). `extra`: the job's other folders, (name, folder) each
        (meta job_folders): walked after the job folder, their files' paths starting with projectdb.folder_prefix.
        `reread`: {kind: when asked} (meta reread): files of these kinds (e.g. "sheet") last read before then are
        read again though unchanged, after a reader got better (store.upsert_discovered)."""
        self.source = source
        self.folders = [(projectdb.folder_prefix(name), Path(folder)) for name, folder in extra]
        self.user_knowledge = user_knowledge
        self.prefix = projectdb.USER_PREFIX if user_knowledge else ""
        readonly.protect(source, *(folder for _, folder in self.folders))
        self.store = store
        self.tmp_dir = readonly.temp_root()
        self.workers = workers
        self.max_depth = max_depth
        self.stop = threading.Event()
        self.interrupted = False
        # "total" and "started" are reset in run() once the number of pending files is known.
        self.progress = {"done": 0, "total": 0, "bytes": 0, "children": 0, "started": time.time()}
        self.active: dict[int, str] = {}
        # Children processed so far in this run (all threads); used to commit every 200 children.
        self._child_counter = 0
        self.retry = retry
        self.limits = limits
        self.backup_to = backup_to
        self.backup_every = backup_every_hours * 3600
        # Why the run stopped by itself (a limit, a failed backup check); None when it didn't.
        self.stop_reason: str | None = None
        # Bytes of the files being worked on right now (their copies are in the temporary folder), and the cap.
        self.later = tuple(later)
        self.reread = dict(reread or {})
        self.skip = {s.strip().strip("\\/").replace("/", "\\").lower() for s in skip if s.strip()}
        self.processes = processes
        self._readers: ReaderPool | None = None
        self._pool_lock = threading.Lock()
        # Big drawings (over BIG_DRAWING_MB) are read one at a time; the ones whose turn hasn't come wait here.
        self._big_drawing = threading.Semaphore(1)
        self._deferred: list = []
        self._defer_lock = threading.Lock()
        self.copy_cap = int(max_copy_gb * 1024**3)
        self._copying = 0
        self._copy_lock = threading.Condition()
        # Set by discover(): the job was read before, so this run is an update whose changes are recorded (updates.py).
        self.incremental = False
        self._known: set[str] = set()
        self.run_started = projectdb.js_now()
        # What this update found, by kind of change ({"added": 3, "changed": 1}); filled at the end of run().
        self.changes: dict[str, int] = {}
        # Extra folders (their path prefix) that weren't there: their files aren't taken as removed (mark_gone).
        self._missing_folders: list[str] = []
        # Files kept only online (OneDrive) that this run didn't read: (path, size). Read with download_online.
        self.download_online = download_online
        self.online: list[tuple[str, int]] = []
        # Fingerprints of the signature pictures met in this job's emails (meta signature_pictures): the same picture
        # under another name ("image006.png") is a signature picture too.
        self._layout_lock = threading.Lock()
        self.layout_shas: set[str] = set(json.loads(store.get_meta("signature_pictures", "[]") or "[]"))

    # --- discovery ------------------------------------------------------------------------------------------------

    def discover(self) -> tuple[int, int]:
        """Walk the source and record every file. Returns (files found, files that need processing).

        Reads only names and file-system details (size, times), never contents. Each file becomes (or updates) a
        top-level `files` row via store.upsert_discovered: status `ignored` for litter, otherwise `pending` if new,
        changed or unfinished. Folders in kinds.IGNORED_DIRS are skipped; links are not followed (so a link loop
        can't make the walk endless). Folders and files that can't be read are logged as warnings and skipped.
        Commits every 5000 files (and logs progress) so a huge source shows signs of life and loses little if stopped.
        """
        found = needing = 0
        self._seen: set[str] = set()
        # An update: the job was read before. Changes are recorded (updates.py), so a file about to be read again
        # keeps its old version for comparison.
        self._known = set() if self.user_knowledge else self.store.top_level_ids()
        self.incremental = bool(self._known)
        # New files an update listed but was stopped before reading are still new to this one (_note_new_files).
        self._known -= set(json.loads(self.store.get_meta("new_files", "[]") or "[]"))
        self.store.keep_versions = self.incremental
        # Folders that couldn't be listed, as path prefixes ("drawings\\old"): the files known in them weren't looked
        # at, so they aren't taken as removed (mark_gone). The top folder itself failing makes the walk worthless.
        self.unlisted: list[str] = []
        self.lost: Path | None = None
        roots = [(prefix, long_path(folder)) for prefix, folder in [("", self.source)] + self.folders]

        def on_error(error: OSError) -> None:
            """os.walk calls this for a folder it can't list (no permission, disconnected drive...)."""
            log.warning("cannot read folder %s: %s", getattr(error, "filename", "?"), error)
            # The folder as os.walk was given it: the top folder's long-path form and the names below it, so a plain
            # comparison says which top folder it is in (nothing here touches the drive, which may be gone).
            where = str(getattr(error, "filename", "") or "")
            for prefix, root in roots:
                if where and (where.lower() == root.lower() or where.lower().startswith(root.lower().rstrip("\\") + "\\")):
                    rel = os.path.relpath(where, root)
                    if rel == ".":
                        self.unlisted.append(prefix.rstrip("\\").lower() or ".")
                    else:
                        self.unlisted.append((prefix + rel).lower())
                    break

        for prefix, root, dirpath, dirnames, filenames in self._walk(on_error):
            # Changing dirnames in place tells os.walk which subfolders to enter; sorting makes the order (and so the
            # log) the same on every run.
            here = os.path.relpath(dirpath, root)
            here = prefix.lower() + ("" if here == "." else here.lower() + "\\")
            dirnames[:] = sorted(d for d in dirnames if d.lower() not in IGNORED_DIRS and here + d.lower() not in self.skip)
            here_names = {n.lower() for n in filenames}
            for name in sorted(filenames):
                full = os.path.join(dirpath, name)
                # Path relative to the source top folder, e.g. "Drawings\\C-101.dwg": the file's logical path,
                # stored in files.path and used for its id. (Both sides carry the \\?\ prefix, so it cancels out.)
                rel = self.prefix + prefix + os.path.relpath(full, root)
                try:
                    rel.encode("utf-8")
                except UnicodeEncodeError:
                    log.warning("skipped a file whose name Windows holds but can't be stored as text: %r", rel)
                    continue
                try:
                    # follow_symlinks=False: report the link itself, not what it points at.
                    st = os.stat(full, follow_symlinks=False)
                except OSError as error:
                    log.warning("cannot read %s: %s", rel, error)
                    continue
                kind = kind_of(name)
                main = cad_leftover(name)
                if main is not None:
                    # An AutoCAD backup (.bak), autosave (.sv$) or Recover leftover (_recover.dwg): skipped when its
                    # drawing is beside it (that is read); without one it is the only copy, read as the drawing when it
                    # is a DWG.
                    if any(m in here_names for m in main):
                        kind = "ignored"
                    elif (self.download_online or not online_only(st)) and _starts_like_dwg(full):
                        kind = "cad"
                row = {
                    "id": file_id(rel),
                    "path": rel,
                    "name": name,
                    "ext": ext_of(name),
                    "kind": kind,
                    "size": st.st_size,
                    # mtime + size are what decide on the next run whether the file changed.
                    "mtime": iso_time(st.st_mtime),
                    # On Windows st_ctime is the creation time.
                    "ctime": iso_time(st.st_ctime),
                    # Status `ignored`: litter/lock files, never opened. Status `pending`: waiting to be processed.
                    "status": "ignored" if kind == "ignored" else "pending",
                }
                found += 1
                self._seen.add(row["id"])
                if kind != "ignored" and not self.download_online and online_only(st):
                    self._online(row)
                    continue
                if kind != "ignored" and kind not in self.reread and self._same_content(row, full):
                    continue
                if self.store.upsert_discovered(row, self.retry, self.reread) and kind != "ignored":
                    needing += 1
                if found % 5000 == 0:
                    self.store.commit()
                    log.info("found %d files so far...", found)
        self.store.commit()
        # A drive lost during the walk (unplugged, a network dropping): what wasn't walked yet would look removed. A
        # folder that was there at the start and isn't now, or a top folder that couldn't be listed, sets `lost`, and
        # run() stops instead of marking anything removed.
        for prefix, folder in [("", self.source)] + self.folders:
            if prefix in self._missing_folders:
                continue   # not there at the start: left out on purpose (_walk)
            if not os.path.isdir(long_path(folder)) or (prefix.rstrip("\\").lower() or ".") in self.unlisted:
                self.lost = folder
                break
        return found, needing

    def _walk(self, on_error):
        """os.walk over the job folder, then each extra folder (self.folders): yields (path prefix, top folder in its
        long-path form, dirpath, dirnames, filenames). The walk starts from the long-path form, so every path it yields
        works even beyond 260 characters. A missing extra folder is logged and left out (its files aren't taken as
        removed only if the safety check in updates.mark_gone sees too few files)."""
        for prefix, folder in [("", self.source)] + self.folders:
            if prefix and not folder.is_dir():
                log.warning("the job's folder %s isn't there (a drive not connected?); its files weren't looked at",
                            folder)
                self._missing_folders.append(prefix)
                continue
            root = long_path(folder)
            for dirpath, dirnames, filenames in os.walk(root, onerror=on_error, followlinks=False):
                yield prefix, root, dirpath, dirnames, filenames

    def on_disk(self, path: str) -> Path:
        """Where a top-level file (its stored path) is: in the job folder, or in one of the job's extra folders."""
        path = path[len(self.prefix):]
        for prefix, folder in self.folders:
            if path.startswith(prefix):
                return folder / path[len(prefix):]
        return self.source / path

    def _online(self, row: dict) -> None:
        """A file kept only online (OneDrive) that this run doesn't download: counted in `online`. A new one is listed
        with status `online` (read by a run with download_online); one read before keeps everything known about it,
        even if it changed online since (it is read again once it is on the disk, or with download_online)."""
        old = self.store.query("SELECT status, size, mtime FROM files WHERE id = ?", (row["id"],))
        if old and old[0]["status"] in FINISHED:
            if (old[0]["size"], old[0]["mtime"]) != (row["size"], row["mtime"]):
                self.online.append((row["path"], row["size"] or 0))  # changed online: not read again yet
            return
        self.online.append((row["path"], row["size"] or 0))
        if old:
            # Not upsert_discovered: for a mailbox or archive stopped half way it would set `pending`, and the run would
            # open (download) it. What was already read inside it stays.
            self.store.update(row["id"], status="online")
        else:
            self.store.upsert_discovered(dict(row, status="online"))

    def _same_content(self, row: dict, full: str) -> bool:
        """A finished file whose modified date changed but not its size: hashed (a plain read, no copy) and, when the
        content is the same (a folder copied with new dates, a file opened and saved unchanged), only its dates are
        updated, so it isn't read again (unless it failed and --retry-failed asks for it). True when nothing more is
        needed."""
        old = self.store.query("SELECT size, mtime, sha256, status FROM files WHERE id = ?", (row["id"],))
        if (not old or old[0]["mtime"] == row["mtime"] or old[0]["size"] != row["size"] or not old[0]["sha256"]
                or old[0]["status"] not in FINISHED):
            return False
        self._rehashed = getattr(self, "_rehashed", 0) + 1
        if self._rehashed % 500 == 0:
            log.info("%d files with a new date but the same size checked by their content so far...", self._rehashed)
        try:
            same = self._hash(full) == old[0]["sha256"]
        except OSError:
            return False
        if same:
            self.store.update(row["id"], mtime=row["mtime"], ctime=row["ctime"])
            self.dates_moved = True
            if self.retry:
                with self.store.lock:
                    return not self.store._needs_retry(row["id"])
        return same

    # --- running ----------------------------------------------------------------------------------------------------

    def run(self) -> None:
        """Do the whole extraction step: discover, process every pending top-level file, clean up.

        Side effects: writes meta keys source_root / first_started (first run only) / last_run_started /
        last_run_finished (only when the run finished: not when it was stopped); fills `files`, `text_*`, `props` and `refs`; logs a progress line every 30 seconds; keeps
        Windows awake. Ctrl+C sets `interrupted`, lets the files in progress finish, and returns normally (no
        exception); running again resumes. The temporary folder is deleted at the end either way.
        """
        # Other programs (the MCPs adding notes) can write while this run reads (Store.keep_committing).
        self.store.keep_committing()
        if self.user_knowledge:
            # As written, like source_root below (resolve() would make a mapped drive its \\server path).
            self.store.set_meta("user_knowledge_root", os.path.abspath(self.source))
        else:
            # Not resolve(): it turns a mapped drive into its \\server path, and the MCPs match drawings by the path
            # Civil 3D shows, L:\Jobs\1234 Elm St.
            self.store.set_meta("source_root", os.path.abspath(self.source))
            if not self.store.get_meta("first_started"):
                self.store.set_meta("first_started", now())
            self.store.set_meta("last_run_started", now())
        # A stop request left from before this run started isn't for this run.
        stop_request_file(self.store.path).unlink(missing_ok=True)
        log.info("Looking through %s ...", self.source)
        self.run_started = projectdb.js_now()
        # Files the last run was reading when it was killed or crashed (still `running`; the walk sets them back to
        # `pending`), counted before the walk.
        cut_off = self.store.cut_off_files(self.user_knowledge)
        found, needing = self.discover()
        if self.lost is not None:
            # Stopped as for a drive lost while reading (_back_to_waiting_if_lost): what the walk didn't reach isn't
            # removed, and every file waits for a run that can see the folder.
            self._stop_if(f"the job folder can't be reached ({self.lost}), so it couldn't be looked through. Is its "
                          "drive connected? Nothing was marked removed: reconnect it and read again.")
        elif self.user_knowledge:
            if self.unlisted:
                log.warning("some User Knowledge folders couldn't be listed: no document is taken as removed this time")
            else:
                for path in self.store.forget_missing(self._seen, user_knowledge=True):
                    log.info("no longer in the User Knowledge folder, removed from the database: %s", path)
        elif self.incremental:
            # Folders left out (--skip), not there at the start, or that couldn't be listed: their files weren't
            # looked at, so they aren't removed.
            removed, restored = updates.mark_gone(self.store, self._seen, self.skip | set(self.unlisted) | {
                p.lower().rstrip("\\") for p in self._missing_folders})
            if removed or restored:
                log.info("%d files are no longer in the job folder (their knowledge is kept, marked as removed); "
                         "%d are back", removed, restored)
            self._note_new_files()
        # Includes files left `running` by a crashed earlier run, which `needing` doesn't count, so the list from the
        # database (not `needing`) is the real amount of work.
        pending = self.store.pending_top_level(self.user_knowledge)
        if self._missing_folders:
            # Files of a folder that isn't there this time wait for a run that can see it.
            pending = [r for r in pending if not any(r["path"].startswith(p) for p in self._missing_folders)]
        if self.skip and not self.user_knowledge:
            # Files a stopped run listed in a folder left out since.
            pending = [r for r in pending if not any(r["path"].lower().startswith(s + "\\") for s in self.skip)]
        # Those go last (the others aren't held up by the same slow or crashing files again), and one cut off
        # MAX_INTERRUPTED runs in a row is left out as failed.
        given_up = self.store.note_cut_off(cut_off)
        for path in given_up:
            log.warning("left out: %s (the run was cut off while reading it %d times; --retry-failed tries it again)",
                        path, MAX_INTERRUPTED)
        last = self.store.cut_off_before()
        pending = sorted((r for r in pending if r["path"] not in given_up), key=lambda r: r["id"] in last)
        if self.later:
            held = [r for r in pending if r["kind"] in self.later]
            pending = [r for r in pending if r["kind"] not in self.later]
            if held:
                log.info("%d %s files left for a later run (--later); they stay pending", len(held), "/".join(self.later))
        log.info("%d files %s; %d to process this run", found,
                 "in the User Knowledge folder" if self.user_knowledge else "on the source", len(pending))
        self.progress.update(total=len(pending), started=time.time())

        # Background thread that logs progress; daemon=True so it can never keep the program alive on its own.
        reporter = threading.Thread(target=self._report_progress, daemon=True)
        reporter.start()
        if pending:
            self.open_readers()
        with KeepAwake(), ThreadPoolExecutor(max_workers=self.workers) as pool:
            try:
                # pool.map queues every file at once and yields results in order; iterating here is what lets the
                # main thread notice Ctrl+C (KeyboardInterrupt only arrives in the main thread).
                for _ in pool.map(self._process_top_safe, pending):
                    if self.stop.is_set():
                        self.interrupted = True
                        break
                # Big drawings that waited for another one, now one at a time (the others come back at once).
                while self._deferred and not self.stop.is_set():
                    with self._defer_lock:
                        later, self._deferred = self._deferred, []
                    for _ in pool.map(self._process_top_safe, later):
                        if self.stop.is_set():
                            self.interrupted = True
                            break
            except KeyboardInterrupt:
                log.warning("Stopping: finishing the files in progress. Run the same command again to resume.")
                self.interrupted = True
                # Files not started yet see `stop` and return at once (_process_top_safe); queued ones are cancelled.
                self.stop.set()
                pool.shutdown(wait=True, cancel_futures=True)
        # Also stops the progress thread.
        self.stop.set()
        if self._readers is not None:
            self._readers.shutdown(wait=True, cancel_futures=True)
            self._readers = None
        if self.stop_reason:
            self.interrupted = True
            log.error("Stopped by itself: %s. Nothing is lost: fix that, then run the same command again to go on.",
                      self.stop_reason)
            self.store.set_meta("last_stop_reason", f"{now()} {self.stop_reason}")
        if self.incremental:
            # From the last run that finished: a run stopped after a file's removal leaves it for this one to pair
            # with the addition it finds. Nothing is recorded between runs, so this reaches no further back.
            finished = self.store.get_meta("last_run_finished")
            updates.find_moves(self.store, min(finished, self.run_started) if finished else self.run_started)
            self.changes = updates.since_last(self.store, self.run_started)
            if self.changes:
                log.info("Since the last run: %s", ", ".join(f"{n} {k}" for k, n in self.changes.items()))
        if getattr(self, "dates_moved", False) and not self.user_knowledge:
            # Which version is the latest goes by these dates, so the connections are built again. Not for User
            # Knowledge: it isn't part of them (intel reads only the job's files), and it is read after they were
            # built, so the next run rebuilt them for nothing.
            self.store.set_meta("dates_changed", now())
        # Copies of files found inside another file that was read again: pointing at them again, or standing alone.
        back, alone = self.store.settle_kept_copies()
        if alone:
            log.info("%d copies of files no longer found inside the file they came from keep their own text", alone)
        orphans = self.store.requeue_orphan_duplicates()
        if orphans:
            log.warning("%d duplicate files pointed at files that no longer exist; they will be read on the next run",
                        orphans)
        # Only a run that really finished moves it: find_moves above reaches back to it, so a move whose removal fell
        # in a stopped run (Ctrl+C, `analyze.py stop`, a limit, a lost drive) is still paired by the next one. A
        # stopped run is told by last_run_started being the later of the two (analyze.py status).
        if not self.interrupted:
            # Later than every change this run recorded: the times are to the millisecond, and a quick run recorded a
            # removal in the very millisecond it finished, so the next run's find_moves (from this time on) paired it
            # again, with an unrelated file of the same content.
            time.sleep(0.002)
            if self.incremental:
                self.store.set_meta("new_files", "")
            self.store.set_meta("user_knowledge_read" if self.user_knowledge else "last_run_finished", now())
        self.store.commit()
        remove_tree(self.tmp_dir)
        log.info("Run %s: %d files processed, %d files found inside them", "stopped" if self.interrupted else "finished",
                 self.progress["done"], self.progress["children"])
        if self.online:
            from .report import size_text

            log.warning("%d files are kept only online (OneDrive, %s) and weren't read, so nothing was downloaded. "
                        "To read them: the same command with --download-online-files, or make them 'Always keep on "
                        "this device' in OneDrive first.", len(self.online), size_text(sum(s for _, s in self.online)))

    def _note_new_files(self) -> None:
        """Remember the files this update found that no run knew (meta new_files) until one finishes. They are in the
        database from the walk on, so after an update stopped before it read them the next one took them for old ones:
        never recorded as added (`kb.py whats-new`), and a file renamed in between stayed `removed`."""
        new = self._seen - self._known
        self.store.set_meta("new_files", json.dumps(sorted(new)) if new else "")

    # --- files that aren't in the source (emails read from Outlook: analyzer/outlook.py) ------------------------------

    def open_readers(self) -> None:
        """Start the reader processes: run() does, and so does a caller that hands files over itself (add_inside)."""
        if self.processes and self._readers is None:
            self._readers = self._start_readers()

    def add_inside(self, parent: Job, child: Child) -> None:
        """Record and read one file found inside `parent` (_process_child: its text, details, the files inside it),
        for a caller that hands files over itself: a top-level row that isn't a file in the source, such as an
        Outlook folder. Not thread-safe: one caller at a time."""
        self._process_child(child, parent)

    def finish(self) -> None:
        """The end of add_inside work: stop the reader processes, commit and delete the temporary folder."""
        self.stop.set()
        if self._readers is not None:
            self._readers.shutdown(wait=True, cancel_futures=True)
            self._readers = None
        self.store.commit()
        remove_tree(self.tmp_dir)

    def _report_progress(self) -> None:
        """Log one progress line every 30 seconds until `stop` is set (runs in its own thread).

        The line shows files done/total, children found, GB read from the source, elapsed time, a rough estimate of
        the time left (assuming the remaining files take as long on average as the ones so far), and up to three
        files currently being worked on.
        """
        # stop.wait(30) sleeps 30 s but wakes immediately when the run ends; it returns True then, ending the loop.
        last_limits = last_backup = time.time()
        while not self.stop.wait(30):
            if stop_requested(self.store.path):
                # `analyze.py stop` (from another window, or whoever watches the run): stop as Ctrl+C does.
                stop_request_file(self.store.path).unlink(missing_ok=True)
                log.warning("Stopping: asked to by `analyze.py stop`. Run the same command again to go on.")
                self.interrupted = True
                self.stop.set()
                break
            if self.limits and not self.user_knowledge and time.time() - last_limits >= LIMITS_EVERY:
                last_limits = time.time()
                self._stop_if(self._check_limits())
            if self.backup_every and not self.user_knowledge and time.time() - last_backup >= self.backup_every:
                last_backup = time.time()
                self._stop_if(self.backup())
            p = self.progress
            elapsed = time.time() - p["started"]
            rate = p["done"] / elapsed if elapsed else 0
            left = (p["total"] - p["done"]) / rate if rate else 0
            log.info(
                "progress: %d/%d files (%.1f%%), %d found inside them, %.1f GB read, %.0f min elapsed, ~%.0f min left | now: %s",
                p["done"], p["total"], 100 * p["done"] / max(p["total"], 1), p["children"], p["bytes"] / 1024**3,
                elapsed / 60, left / 60, "; ".join(list(self.active.values())[:3]),
            )

    @contextmanager
    def _copy_room(self, size: int):
        """Wait until a file of `size` bytes fits under the copy cap beside the files in progress, hold its room while
        it is worked on, then give it back. A file bigger than the cap waits until nothing else is in progress, then
        goes alone. Raises Stopping if the run stops while waiting (the file is left for the next run)."""
        with self._copy_lock:
            while self._copying and self._copying + size > self.copy_cap:
                if self.stop.is_set():
                    raise Stopping()
                self._copy_lock.wait(timeout=1)
            self._copying += size
        try:
            yield
        finally:
            with self._copy_lock:
                self._copying -= size
                self._copy_lock.notify_all()

    def _stop_if(self, reason: str | None) -> None:
        """Stop the run (as Ctrl+C does) when `reason` is given."""
        if reason and not self.stop.is_set():
            self.stop_reason = reason
            log.warning("Stopping: %s", reason)
            self.stop.set()

    def backup(self) -> str | None:
        """Commit, then make a checked backup of the database (backups.make). Returns why the run must stop (the
        database failed its check, or the copy couldn't be written), else None. A problem with the copy in the second
        place (backup_to) is only logged."""
        self.store.commit()
        try:
            made = backups.make(self.store.path, self.backup_to)
        except backups.BackupError as error:
            return f"backup: {error}"
        log.info("backup made: %s (%.1f MB, %.0f s)%s", made["path"], made["bytes"] / 1024**2, made["seconds"],
                 f"; also in {made['other']}" if made["other"] else "")
        if made["other_error"]:
            log.warning("the backup couldn't be copied to %s: %s", self.backup_to, made["other_error"])
        self.store.set_meta("last_backup", f"{now()} {made['path']}")
        return None

    def _check_limits(self) -> str | None:
        """Why the run must stop now, or None. See the limits at the top of this module."""
        gb = 1024**3
        db = self.store.path
        for label, place in (("the database's drive", db.parent), ("the temporary folder's drive", self.tmp_dir)):
            try:
                free = shutil.disk_usage(place).free
            except OSError:
                continue
            if free < MIN_FREE_GB * gb:
                return f"only {free / gb:.1f} GB free on {label} ({place}); at least {MIN_FREE_GB} GB are needed"
        temp = _folder_bytes(self.tmp_dir)
        if temp > MAX_TEMP_GB * gb:
            return f"the temporary folder holds {temp / gb:.1f} GB (more than {MAX_TEMP_GB} GB): {self.tmp_dir}"
        db_bytes = sum(p.stat().st_size for p in (db, db.with_name(db.name + "-wal")) if p.exists())
        kept = backups.size(backups.copies(db))
        if kept > MAX_BACKUPS_FACTOR * db_bytes + gb:
            return (f"the backups take {kept / gb:.1f} GB, far more than {backups.KEEP} copies of a "
                    f"{db_bytes / gb:.1f} GB database: {backups.folder(db)}")
        text = self.store.query("SELECT COALESCE(SUM(chars), 0) AS n FROM files")[0]["n"]
        if db_bytes > MAX_DB_FACTOR * text + 2 * gb:
            return (f"the database is {db_bytes / gb:.1f} GB for {text / gb:.1f} GB of text, much bigger than it "
                    "should be")
        recent = self.store.query(
            "SELECT status, kind FROM files WHERE finished IS NOT NULL AND status IN ('done', 'partial', 'failed') "
            "ORDER BY finished DESC LIMIT ?", (FAILURE_WINDOW,))
        failed = [r["kind"] for r in recent if r["status"] == "failed"]
        if len(recent) >= FAILURE_WINDOW // 2 and len(failed) > MAX_FAILURE_SHARE * len(recent):
            kinds = Counter(failed).most_common(3)
            return (f"{len(failed)} of the last {len(recent)} files read failed (mostly "
                    f"{', '.join(f'{kind} {n}' for kind, n in kinds)}); the log and `analyze.py status` show why")
        return None

    def _process_top_safe(self, row) -> None:
        """Process one top-level file (a `files` row) in a worker thread, never letting an error escape.

        Skips the file (leaving it `pending` for the next run) when the run is being stopped. Any unexpected
        exception is logged with its traceback and the file gets status `failed` ("analyzer crashed on this file").
        Always counts the file as done for the progress line and commits, so each top-level file's results are saved
        as soon as it finishes.
        """
        if self.stop.is_set():
            return
        # A big drawing takes gigabytes of memory to read, so they go one at a time; one whose turn hasn't come is
        # kept for later (run() goes back to it) instead of tying up a worker, so the other files keep going.
        # When a big drawing is done, this worker goes straight on with the next one that waited.
        while row is not None:
            big = row["kind"] == "cad" and (row["size"] or 0) > BIG_DRAWING_MB * 1024**2
            if big and not self._big_drawing.acquire(blocking=False):
                with self._defer_lock:
                    self._deferred.append(row)
                return
            try:
                self._process_one(row)
            finally:
                if big:
                    self._big_drawing.release()
            row = None
            if big and not self.stop.is_set():
                with self._defer_lock:
                    row = self._deferred.pop(0) if self._deferred else None

    def _back_to_waiting_if_lost(self, row) -> bool:
        """A file that failed because its whole folder went away (a drive unplugged, a network dropping) goes back to
        `pending`, and the run stops saying why. As `failed` it would never be read again, and neither would every
        file after it: a later run doesn't retry failed files, so a job would stay part read without a word. Returns
        True when that's what happened."""
        path = row["path"][len(self.prefix):]
        folder = next((f for prefix, f in self.folders if path.startswith(prefix)), self.source)
        if os.path.isdir(folder):
            return False
        now_status = self.store.query("SELECT status FROM files WHERE id = ?", (row["id"],))
        if now_status and now_status[0]["status"] in ("done", "partial", "duplicate"):
            return False   # it finished before the folder went
        self.store.update(row["id"], status="pending", error=None, finished=None)
        self._stop_if(f"the job folder can't be reached ({folder}). Is its drive connected? Files not read yet stay "
                      "waiting: reconnect it and read again.")
        return True

    def _process_one(self, row) -> None:
        """The body of _process_top_safe for a file whose turn it is."""
        self._wait_for_memory()
        if self.stop.is_set():
            return
        thread = threading.get_ident()
        self.active[thread] = row["path"]
        try:
            self._process_top(row)
            self._back_to_waiting_if_lost(row)
        except Stopping:
            # Left unfinished (committed below): the next run picks it up. A mailbox or archive stays `running` and goes
            # on from where it stopped; anything else is waiting again, so this stop isn't counted as a run that was
            # cut off while reading it (store.cut_off_files): three of those and it would be given up as failed.
            if row["kind"] not in RESUMABLE_KINDS:
                self.store.update(row["id"], status="pending")
            log.info("stopped inside %s; the next run goes on from there", row["path"])
            return
        except Exception:  # noqa: BLE001 - one bad file must never stop the run
            if self._back_to_waiting_if_lost(row):
                return
            log.error("unexpected failure on %s:\n%s", row["path"], traceback.format_exc())
            # Status `failed`: a bug or system error outside the handler (handler errors are caught in _extract).
            self.store.update(row["id"], status="failed", error="analyzer crashed on this file (see log)",
                              finished=now())
            # Files found inside it that were still being processed would otherwise stay `running` forever.
            self.store.fail_unfinished(row["id"], "the file containing it failed (see log)")
        finally:
            self.active.pop(thread, None)
            self.progress["done"] += 1
            self.store.commit()
        if self.incremental:
            try:
                updates.after_read(self.store, row["id"], added=row["id"] not in self._known)
            except Exception:  # noqa: BLE001 - recording a change must never stop the run
                log.error("could not record how %s changed:\n%s", row["path"], traceback.format_exc())

    def _process_top(self, row) -> None:
        """Process one file from the job folder: copy, hash, check for duplicates, extract.

        `row` is its `files` row (id, path, name, ext, kind, size, mtime...). Starts from a clean slate every time
        (any children, text, details and refs from an earlier attempt are removed), so redoing a file after a crash
        gives the same result as doing it once. The job-folder file is only opened for reading.
        Possible end statuses: no_reader, duplicate, or whatever _extract sets (done, partial, failed, password,
        no_reader). Exceptions are left to _process_top_safe.
        """
        file_id_ = readonly.check_id(row["id"])
        # A mailbox or archive an earlier run didn't finish (or --retry-failed) keeps what it already read inside it,
        # if its content turns out the same; anything else starts from scratch.
        resume = row["kind"] in RESUMABLE_KINDS and self.store.has_children(file_id_)
        if not resume:
            self.store.reset_children(file_id_)
        # Status `running`: being processed. If the program dies before this file finishes, the next run finds it
        # `running` (or still `pending`, if this change was never committed) and redoes it from scratch.
        self.store.update(file_id_, status="running", started=now(), error=None, summary=None)
        src = long_path(self.on_disk(row["path"]))
        kind = row["kind"]

        if row["size"] == 0:
            # An empty file has nothing to read: no copy, no reader (ODA once per empty drawing), and no failure that
            # counts towards the run's failure limit. Its fingerprint is the empty one, which is never a copy of
            # anything (store.find_extracted_copy, updates.find_moves). Status `no_reader`, as a file nothing reads.
            self.store.update(file_id_, sha256=EMPTY_SHA256, status="no_reader", finished=now(),
                              summary="empty file (0 bytes): nothing to read")
            return

        if kind in UNREADABLE_KINDS:
            # Not copied: nothing could read the copy anyway. The hash is still taken (read straight from the job
            # folder, read-only) so the file list shows it and identical files can be spotted.
            sha = self._hash(src, from_source=True)
            if kind == "noreader":  # sheet sets, Revit, GIS...: their contents can't be read, but paths inside them can
                self._save_refs(file_id_, file_id_, [("path inside file", p, "") for p in references.binary_paths(Path(src))])
            # Status `no_reader`: a known format no installed tool can read. No text is stored.
            self.store.update(file_id_, sha256=sha, status="no_reader", finished=now(),
                              summary=f"{kind}: no installed tool reads {row['ext'] or 'this'} files")
            return

        if kind in ("unknown", "text") and row["size"] and self._sniff_unknown(src) == "unknown":
            # Binary content (a LiDAR .las, an AutoCAD .bak, a scan or survey format nobody registered): nothing here
            # reads it, so it isn't copied (that would mean hundreds of GB through the temporary folder); its first
            # 64 KB were read on the drive, and it is hashed there like the unreadable kinds above.
            sha = self._hash(src, from_source=True)
            self._save_refs(file_id_, file_id_, [("path inside file", p, "") for p in references.binary_paths(Path(src))])
            # Status `no_reader`: binary content no installed tool reads.
            self.store.update(file_id_, sha256=sha, status="no_reader", finished=now(),
                              summary=(f"unknown file type {row['ext'] or '(no extension)'}" if kind == "unknown"
                                       else f"binary data with a {row['ext']} name, not text"))
            return

        # Private working folder for this file: <temp>/<id>/. The copy is named "source<ext>" (short, so the
        # tools never meet a long or odd file name) and keeps its extension because the tools decide the format by
        # it; absurdly long "extensions" (over 16 characters) are dropped.
        # The copy and everything unpacked from it stay in the temporary folder until the file is done, so the
        # file waits here until there is room under the copy cap (--max-copy-gb) beside the files in progress. An
        # archive is unpacked next to its copy, so it counts three times its size; a drawing's DXF is about four times.
        # (Drawings over BIG_DRAWING_MB are also read one at a time: see _process_top_safe.)
        if kind in READ_IN_PLACE:
            # Point clouds: only their header and coordinate system are read, straight from the job folder (read
            # only), so the tens of GB of a scan project aren't copied.
            sha = self._hash(src, from_source=True)
            self.store.update(file_id_, sha256=sha)
            copy_of = self.store.find_extracted_copy(sha, file_id_, self.user_knowledge)
            if copy_of:
                self.store.update(file_id_, status="duplicate", duplicate_of=copy_of, finished=now(),
                                  summary="same content as another file")
                return
            work = self.tmp_dir / file_id_
            job = Job(id=file_id_, path=row["path"], name=row["name"], ext=row["ext"], kind=kind, local=Path(src),
                      tmp=work / "scratch", depth=0)
            try:
                self._extract(job, size=row["size"], mtime=row["mtime"])
            finally:
                remove_tree(work)
            return

        if row["size"] and self.store.size_read_before(row["size"], file_id_, self.user_knowledge):
            # A file of a size already read (a copy elsewhere in the job, or a file moved or renamed): its fingerprint
            # is taken on the drive first, and when the content was read before it isn't copied at all.
            sha = self._hash(src, from_source=True)
            copy_of = self.store.find_extracted_copy(sha, file_id_, self.user_knowledge)
            if copy_of:
                self.store.update(file_id_, sha256=sha, status="duplicate", duplicate_of=copy_of, finished=now(),
                                  summary="same content as another file")
                return
        room = (row["size"] or 0) * {"archive": 3, "cad": 4}.get(kind, 1)
        with self._copy_room(room):
            work = self.tmp_dir / file_id_
            work.mkdir(parents=True, exist_ok=True)
            local = work / ("source" + (row["ext"] if len(row["ext"]) <= 16 else ""))
            try:
                sha = self._copy_and_hash(src, local)
                self._check_unchanged(src, row)
                if resume and sha == row["sha256"]:
                    kept = self.store.resume_children(file_id_, self.retry)
                    log.info("%s: going on from the last run (%d files inside it already read)", row["path"], kept)
                elif resume and kind == "mailbox" and self.store.keyed_mailbox(file_id_):
                    # Exported again with new mail: the messages already read keep their ids and are skipped.
                    kept = self.store.resume_children(file_id_, self.retry)
                    log.info("%s changed: reading only new messages (%d already read)", row["path"], kept)
                elif resume:
                    self.store.reset_children(file_id_)
                if kind == "unknown":
                    # Unknown extension: look at the content. Text-like files are read as text; the rest is no_reader.
                    kind = self._sniff_unknown(local)
                    if kind == "unknown":
                        self._save_refs(file_id_, file_id_, [("path inside file", p, "") for p in references.binary_paths(local)])
                        # Status `no_reader`: unknown extension and the content isn't text.
                        self.store.update(file_id_, sha256=sha, status="no_reader", finished=now(),
                                          summary=f"unknown file type {row['ext'] or '(no extension)'}")
                        return
                    self.store.update(file_id_, kind=kind)
                self.store.update(file_id_, sha256=sha)
                copy_of = self.store.find_extracted_copy(sha, file_id_, self.user_knowledge)
                if copy_of:
                    # Status `duplicate`: identical content was already read (here or inside another file); its text is
                    # stored once, with that file.
                    self.store.update(file_id_, status="duplicate", duplicate_of=copy_of, finished=now(),
                                      summary="same content as another file")
                    return
                job = Job(id=file_id_, path=row["path"], name=row["name"], ext=row["ext"], kind=kind, local=local,
                          tmp=work / "scratch", depth=0)
                self._extract(job, size=row["size"], mtime=row["mtime"])
            finally:
                # Removes the local copy and the job's scratch folder (inside `work`), whatever happened.
                remove_tree(work)

    # --- extraction ---------------------------------------------------------------------------------------------------

    def _extract(self, job: Job, size: int | None, mtime: str | None) -> None:
        """Run the handler for `job.kind` on `job.local`, collect references, store the results and the final status.

        Used for top-level files and for real-file children alike. Handler exceptions are turned into a status here
        (they never propagate):
            PasswordProtected -> `password`, Skip -> `no_reader`, ToolError or anything else -> `failed`;
            no exception -> `done`, or `partial` if the handler called job.warn().
        A refused write into the job folder (readonly.SourceWriteRefused) isn't handled here: it means a bug, so the
        file ends `failed` with the full error in the log (_process_one). Whatever text the handler added before failing is still stored. Side effects: stores the text
        (Store.put_text) and details (Store.set_props), inserts `refs` rows, updates the `files` row. Nothing is
        written to disk.
        """
        # Children found by the handler are processed immediately, inside job.add_child (see _process_child).
        job.on_child = lambda child: self._process_child(child, job)
        status, error = "done", None
        handler = HANDLERS.get(job.kind)
        try:
            if handler is None:
                raise Skip(f"no handler for {job.kind}")
            if self._readers is not None and job.kind in IN_PROCESS_KINDS:
                self._handle_elsewhere(job)
            else:
                handler(job)
        except PasswordProtected as exc:
            # Status `password`: encrypted / password protected.
            status, error = "password", str(exc)[:1000]
        except Skip as exc:
            # Status `no_reader`: unreadable by design (e.g. binary data with a .txt name, or no handler).
            status, error = "no_reader", str(exc)
        except readonly.SourceWriteRefused:
            raise
        except ToolError as exc:
            # Status `failed`: an external tool failed, timed out or is missing.
            status, error = "failed", str(exc)[:2000]
        except Exception as exc:  # noqa: BLE001
            # Status `failed`: a Python error in the handler or a library (corrupt file, unexpected format...).
            # Error texts are cut to 2000 characters to keep the database and reports readable.
            status, error = "failed", f"{type(exc).__name__}: {exc}"[:2000]
            log.debug("handler failure on %s:\n%s", job.path, traceback.format_exc())
        if status == "done" and job.warnings:
            # Status `partial`: text was extracted, but something was left out or went wrong (see the warnings).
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
        self._store_results(job)
        # When the handler failed, the error is stored and the warnings collected before it are dropped.
        self.store.update(
            job.id,
            status=status,
            error=error or warnings,
            chars=job.chars,
            # The reader that produced the text; handlers that don't say are named after their function
            # (extract.handle_text -> "text", mail.handle_email -> "email").
            reader=job.reader or (handler.__name__.replace("handle_", "") if handler else None),
            summary=", ".join(job.summary) or None,
            doc_date=job.doc_date,
            author=job.author,
            finished=now(),
        )

    def _wait_for_memory(self) -> None:
        """Before starting a file: while the PC is close to running out of memory (memory.low), wait for the files
        in progress to finish instead of adding another one (an out-of-memory Windows fails everything at once, the
        database's writes included). Logs once per wait. Goes ahead when no other file is in progress."""
        reason = memory.low()
        if not reason:
            return
        log.warning("waiting before the next file: %s (the files in progress finish first)", reason)
        while reason and self.active and not self.stop.is_set():
            time.sleep(5)
            reason = memory.low()

    def _new_readers(self, workers: int | None = None) -> ReaderPool:
        """A pool of reader processes, each write-protected like this one and using the same temporary folder, with
        the first one already started. Raises OSError when Windows can't start it."""
        pool = ReaderPool(max_workers=workers or self.workers, initializer=_reader_start,
                          initargs=(readonly.protected_roots(), os.environ.get("PROJECT_ANALYZER_TEMP", "")))
        try:
            pool.submit(os.getpid)
        except OSError:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        return pool

    def _start_readers(self) -> ReaderPool | None:
        """New reader processes, waiting a little and trying again while Windows can't start one (READER_START_WAITS):
        memory comes back as the files in progress finish. None when it never can: the run then reads in threads.
        Raises Stopping when the run stops meanwhile."""
        for wait in (*READER_START_WAITS, None):
            try:
                return self._new_readers()
            except OSError as error:
                if wait is None:
                    log.warning("reader processes can't start (%s); going on in threads", error)
                    return None
                log.warning("reader processes can't start (%s); trying again in %d s", error, wait)
            if self.stop.wait(wait):
                raise Stopping()

    def _fresh_readers_if(self, pool: ReaderPool, kept: int, path: str) -> None:
        """A reader that still holds more than memory.reader_keep_limit() after a file (a scanned book's memory, which
        Python keeps) is retired with its pool: fresh reader processes take the next files, and the old ones end once
        the files they're reading are done, which hands their memory back to Windows. (Big drawings, the worst for
        this, get a reader of their own: _read_big_drawing.)"""
        if kept <= memory.reader_keep_limit():
            return
        with self._pool_lock:
            if self._readers is not pool:
                return          # already replaced, by another file's reader
            try:
                self._readers = self._new_readers()
            except OSError as error:
                log.warning("fresh reader processes can't start (%s); the old ones go on", error)
                return
        log.info("a reader process kept %.1f GB after %s: fresh reader processes take over, and the old ones end once "
                 "their files are done", kept / 1024**3, path)
        pool.shutdown(wait=False)

    def _handle_elsewhere(self, job: Job) -> None:
        """Run the job's handler in the reader processes and copy back what it found (text, facts, summary,
        warnings, dates, author, reader, refs); its exception, if any, is raised here as the same kind. A big drawing
        gets a reader of its own (_read_big_drawing), every other file the shared ones (_read_in_pool). Only when reader
        processes can't start at all does the file get read in this process."""
        state = {"id": job.id, "path": job.path, "name": job.name, "ext": job.ext, "kind": job.kind,
                 "local": str(job.local), "tmp": str(job.tmp), "depth": job.depth, "doc_date": job.doc_date,
                 "author": job.author}
        big = job.kind == "cad" and job.local.stat().st_size > BIG_DRAWING_MB * 1024**2
        done = self._read_big_drawing(state) if big else self._read_in_pool(state)
        if done is None:
            HANDLERS[job.kind](job)
            return
        job.sections.extend(done["sections"])
        job.facts.update(done["facts"])
        job.summary.extend(done["summary"])
        job.warnings.extend(done["warnings"])
        job.refs.extend(done["refs"])
        job.doc_date, job.author, job.reader = done["doc_date"], done["author"], done["reader"]
        if done["error"]:
            kind, message = done["error"]
            if kind == "password":
                raise PasswordProtected(message)
            if kind == "skip":
                raise Skip(message)
            if kind == "tool":
                tool, _, detail = message.partition(": ")
                raise ToolError(tool, detail)
            raise RuntimeError(message)

    def _read_big_drawing(self, state: dict) -> dict | None:
        """Read a drawing over BIG_DRAWING_MB in a reader process of its own, ended right after, so Windows gets its
        gigabytes back before the next one starts. In the shared pool an idle reader kept them until every other file
        being read there was done (a pool ends its processes only then): two held 32 GB each and the run waited with
        0.6 GB left. Tried once more when its reader stops, as in _read_in_pool, but no other file is read again for
        it. The shared readers take it when one of its own can't start."""
        stopped = None
        for _attempt in range(2):
            try:
                pool = self._new_readers(1)
            except OSError as error:
                log.warning("no reader process of its own for %s (%s); the others take it", state["path"], error)
                return self._read_in_pool(state)
            try:
                return pool.submit(_read_elsewhere, state).result()
            except BrokenProcessPool as error:
                log.warning("the reader process stopped while reading %s (%s)", state["path"], error)
                stopped = error
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
        raise RuntimeError(READER_STOPPED) from stopped

    def _read_in_pool(self, state: dict) -> dict | None:
        """Hand a file to the shared reader processes and return what they found (_read_elsewhere), or None when there
        are none and it must be read in this process.

        A reader process that stops (out of memory on a huge file, a crash in a converter's library) breaks the pool:
        new reader processes are started and the files that were being read are tried once more there. A file that
        breaks them again fails ("the reader process stopped..."); it is never read in this process instead, where
        it could take the whole run down. A file handed over just after another one broke the pool isn't to blame: it
        goes to the new readers, and that isn't one of its two tries. A reader that still holds gigabytes after its
        file retires its pool (_fresh_readers_if); a file handed to that pool a moment after goes to the fresh one."""
        attempt = 0
        while True:
            pool = self._readers
            if pool is None:
                return None
            handed_over = False
            try:
                future = pool.submit(_read_elsewhere, state)
                handed_over = True
                done = future.result()
            except BrokenProcessPool as error:
                attempt += handed_over
                with self._pool_lock:
                    if self._readers is pool:
                        log.warning("a reader process stopped (%s); starting new ones", error)
                        pool.shutdown(wait=False, cancel_futures=True)
                        self._readers = self._start_readers()
                if attempt == 2:
                    raise RuntimeError(READER_STOPPED) from error
            except readonly.SourceWriteRefused:
                raise   # a bug in a reader, not a reader that stopped: the file fails, the readers go on
            except (RuntimeError, OSError) as error:
                with self._pool_lock:
                    if self._readers is not pool:
                        continue    # retired a moment ago (_fresh_readers_if): the fresh readers take it
                    log.warning("reading in separate processes stopped (%s); going on in threads", error)
                    self._readers = None
                return None
            else:
                self._fresh_readers_if(pool, done.get("kept", 0), state["path"])
                return done

    def _store_results(self, job: Job) -> None:
        """Store what the handler found: each text section as one part (labelled with its title, compressed and
        indexed for search) and job.facts as the file's props."""
        self.store.put_text(job.id, list(job.sections))
        if job.facts:
            self.store.set_props(job.id, job.facts)

    def _process_child(self, child: Child, parent: Job) -> None:
        """Record and process one file found inside `parent` (called through parent.add_child by a handler).

        Runs synchronously in the parent's worker thread, before the parent's handler continues. Steps:
          1. insert a `files` row (status `running`) with path "<parent path>::<child.inner>", depth parent+1,
             the parent's root_id and parent_id = parent.id;
          2. too deep (depth > max_depth) -> `failed`, nothing stored;
          3. a virtual child (child.text set, e.g. one mailbox message) -> store its text, process its own children
             (attachments), status `done`;
          4. a real file (child.data or child.src) -> put it in a temporary folder of its own, hash it, then:
             `ignored`, `no_reader` (unreadable or unknown binary kind), `duplicate`, or run its handler via _extract
             (which may find grandchildren and call back here, recursively); the temporary folder is then deleted.
        Commits every COMMIT_EVERY children so a huge archive or mailbox doesn't hold everything in one uncommitted
        transaction. Same-named children of one parent are numbered ("image001 (2).png"). An unexpected error while
        processing the child (disk error, a bug) marks only that child `failed`; the parent carries on.
        """
        if self.stop.is_set():
            raise Stopping()
        if self._signature_picture(child, parent):
            return
        # Not thread-safe (+= from several workers); a lost increment only shifts when the next commit happens.
        self._child_counter += 1
        self.progress["children"] += 1
        if self._child_counter % COMMIT_EVERY == 0:
            self.store.commit()
        # Two children of one parent with the same name (an email with two "image001.png" attachments) would get the
        # same id and overwrite each other, so the second becomes "image001 (2).png", the third "(3)", and so on.
        # Counted per parent, in the order the handler hands them over, so a redo gives the same names and ids.
        parent.child_names[child.inner.lower()] += 1
        seen = parent.child_names[child.inner.lower()]
        if seen > 1:
            child.inner = numbered(child.inner, seen)
        # Nested logical paths chain with "::", e.g. "Job.zip::Mail/old.pst::Inbox/000003 Hello::plan.pdf".
        logical = f"{parent.path}::{child.inner}"
        # The parent's id is mixed into the id as well, so the same inner name in two different archives differs. A
        # child with a key (a mailbox message: folder and Message-ID) takes its id from the key, so it keeps it when
        # the mailbox is exported again with new mail in between (only the new messages are then read).
        cid = file_id((f"{parent.path}::key:{child.key}" if child.key else logical) + f"#{parent.id}")
        if self.store.finished_child(cid):
            # Already read by an earlier run that stopped inside the parent (store.resume_children kept it).
            return
        try:
            self._process_child_file(child, parent, logical, cid)
        except Exception:  # noqa: BLE001 - one bad attachment or archive member must not stop its parent
            log.error("unexpected failure on %s:\n%s", logical, traceback.format_exc())
            # Status `failed` for this child only; the parent's handler carries on with its other children.
            self.store.update(cid, status="failed", error="analyzer crashed on this file (see log)", finished=now())

    def _signature_picture(self, child: Child, parent: Job) -> bool:
        """True for an email attachment that is a signature picture (mail.layout_picture), or has the same content as
        one met before (a small picture of an email): it isn't read or recorded, and its fingerprint is remembered
        (meta signature_pictures)."""
        if parent.kind != "email" or child.data is None or len(child.data) > mail.LAYOUT_PICTURE_BYTES:
            return False
        if not child.layout and kind_of(child.inner.rsplit("/", 1)[-1]) != "image":
            return False
        sha = hashlib.sha256(child.data).hexdigest()
        with self._layout_lock:
            if child.layout and sha not in self.layout_shas:
                self.layout_shas.add(sha)
                self.store.set_meta("signature_pictures", json.dumps(sorted(self.layout_shas)))
            return sha in self.layout_shas

    def _process_child_file(self, child: Child, parent: Job, logical: str, cid: str) -> None:
        """The body of _process_child, for one child whose logical path and id are already decided (see the steps
        in _process_child's docstring). Exceptions are caught by _process_child."""
        # The name is the last part of the inner path ("dir/sub/file.pdf" -> "file.pdf"); "file" if it ends in "/".
        # For mailbox messages the inner path is "<folder>/<number> <subject>", so a "/" inside a subject cuts it.
        name = child.inner.replace("\\", "/").rsplit("/", 1)[-1] or "file"
        depth = parent.depth + 1
        kind = child.kind or kind_of(name)
        row = {
            "id": cid, "root_id": self._root_of(parent), "parent_id": parent.id, "depth": depth, "path": logical,
            # A forced kind (mailbox messages: "email") means the name has no real extension, so ext is "".
            "name": name, "ext": ext_of(name) if not child.kind else "", "kind": kind,
            # Size of the bytes in memory, or of the unpacked file (measured now, before it is moved); None for a
            # virtual child.
            "size": len(child.data) if child.data is not None else (child.src.stat().st_size if child.src else None),
            "mtime": child.mtime, "ctime": None,
        }
        self.store.insert_child(row)

        if depth > self.max_depth:
            # Status `failed`: nested deeper than --max-depth; not opened (protects against endlessly nested archives).
            self.store.update(cid, status="failed", error=f"nested more than {self.max_depth} levels deep", finished=now())
            return

        if child.text is not None:
            # Already rendered (one message from a mailbox): store it, then handle its attachments.
            # local=Path() because no handler runs; tmp is never created because nothing calls job.scratch().
            job = Job(id=cid, path=logical, name=name, ext="", kind=kind, local=Path(),
                      tmp=self.tmp_dir / cid, depth=depth, doc_date=child.doc_date, author=child.author)
            # The "Message" title is what intel.py looks for to read the email headers and body.
            job.add_text("Message" if kind == "email" else "Text", child.text)
            if child.summary:
                job.summary.append(child.summary)
            if kind == "email" and mail.header_value(child.text, "Message-ID"):
                # Kept so the same message read another way (an Outlook folder, a .msg) is recognised (outlook.py).
                job.facts["email"] = {"message_id": mail.header_value(child.text, "Message-ID")}
            job.on_child = lambda grandchild: self._process_child(grandchild, job)
            for grandchild in child.children:
                job.add_child(grandchild)
            for p in references.find_paths(child.text):
                job.add_ref("path in text", p, "Message")
            self._save_refs(cid, row["root_id"], job.refs)
            self._store_results(job)
            # Status `done`: the message text was stored (there is no handler that could fail here).
            self.store.update(cid, status="done", chars=job.chars, summary=", ".join(job.summary) or None,
                              reader="mailbox", doc_date=child.doc_date,
                              author=child.author, finished=now())
            return

        # A real file: put it in a temporary folder of its own, read it, delete it.
        work = self.tmp_dir / readonly.check_id(cid)
        work.mkdir(parents=True, exist_ok=True)
        try:
            self._process_child_copy(child, row, work, kind, logical, name, depth)
        finally:
            remove_tree(work)

    def _process_child_copy(self, child: Child, row: dict, work: Path, kind: str, logical: str, name: str,
                            depth: int) -> None:
        """Step 4 of _process_child: the child's bytes in `work` (a temporary folder, deleted by the caller), then
        ignored / no_reader / duplicate / its handler."""
        cid = row["id"]
        # Named "source<ext>" like a top-level copy: short, and the tools decide the format by the extension.
        stored = work / ("source" + (row["ext"] if len(row["ext"]) <= 16 else ""))
        if child.data is not None:
            stored.write_bytes(child.data)
        elif child.src is not None:
            # Moved, not copied: the unpacked file is in the parent's scratch folder, which is deleted anyway.
            shutil.move(str(child.src), stored)
        # (If neither data nor src is set, nothing is written and the next line fails: a handler bug.)
        sha = self._hash(str(stored))
        self.store.update(cid, sha256=sha)
        if kind == "ignored":
            # Status `ignored`: litter/lock file found inside an archive. Not read.
            self.store.update(cid, status="ignored", finished=now())
            return
        if kind in UNREADABLE_KINDS or kind == "unknown":
            if kind == "unknown":
                kind = self._sniff_unknown(stored)
            if kind in UNREADABLE_KINDS or kind == "unknown":
                if kind != "media":
                    self._save_refs(cid, row["root_id"], [("path inside file", p, "") for p in references.binary_paths(stored)])
                # Status `no_reader`: known-unreadable format, or unknown extension with non-text content.
                self.store.update(cid, status="no_reader", finished=now(),
                                  summary=f"no installed tool reads {row['ext'] or 'this'} files")
                return
            # An unknown extension that turned out to be text.
            self.store.update(cid, kind=kind)
        copy_of = self.store.find_extracted_copy(sha, cid, self.user_knowledge)
        if copy_of:
            # Status `duplicate`: e.g. the same attachment in many emails is read only once.
            self.store.update(cid, status="duplicate", duplicate_of=copy_of, finished=now(),
                              summary="same content as another file")
            return
        job = Job(id=cid, path=logical, name=name, ext=row["ext"], kind=kind, local=stored, tmp=work / "scratch",
                  depth=depth)
        self._extract(job, size=row["size"], mtime=child.mtime)

    def _save_refs(self, file_id: str, root_id: str, refs) -> None:
        """Store references found in one file. `refs` is an iterable of (kind, as written, where in the file);
        each is also converted to a Windows path (references.to_windows, e.g. file:///P:/x%20y.pdf -> P:\\x y.pdf)
        for the `normalized` column. Not committed here. User knowledge records none: paths written in a guideline or
        a code book aren't references between the job's files."""
        if self.user_knowledge:
            return
        rows = [(kind, raw, references.to_windows(raw), where) for kind, raw, where in refs]
        self.store.add_refs(file_id, root_id, rows)

    def _root_of(self, job: Job) -> str:
        """The root_id (top-level file id) of `job`, read from its `files` row; the job's own id if it has no row
        yet (or is itself top-level, where root_id == id)."""
        rows = self.store.query("SELECT root_id FROM files WHERE id = ?", (job.id,))
        return rows[0]["root_id"] if rows else job.id

    # --- file helpers -------------------------------------------------------------------------------------------------

    def _check_unchanged(self, src: str, row) -> None:
        """After copying: the job-folder file must still have the size and modification time the walk recorded (it
        was only read, so a difference means something else changed it meanwhile). Logged as a warning; the end-of-run
        check (readonly.changed_files) reports it too."""
        try:
            st = os.stat(src, follow_symlinks=False)
        except OSError:
            return
        if st.st_size != row["size"] or iso_time(st.st_mtime) != row["mtime"]:
            log.warning("%s changed while it was being read (size or date differs from the walk)", row["path"])

    def _copy_and_hash(self, src: str, dst: Path) -> str:
        """Copy `src` (a job-folder file, long-path form) to `dst` and return the SHA-256 of its bytes as hex.

        Copying and hashing in the same pass means the (possibly slow) source is read only once. Counts the bytes
        read for the progress line. Raises OSError if the source can't be read or the copy can't be written.
        The copy gets the current time as its dates (file times aren't copied; they're already in the database).
        """
        sha = hashlib.sha256()
        with open(src, "rb") as f, open(dst, "wb") as g:
            while chunk := f.read(CHUNK):
                sha.update(chunk)
                g.write(chunk)
                self.progress["bytes"] += len(chunk)
        return sha.hexdigest()

    def _hash(self, path: str, from_source: bool = False) -> str:
        """The SHA-256 of the file at `path`, as hex. `from_source=True` counts the bytes as read from the source for
        the progress line (used for unreadable top-level files, which are hashed in place instead of copied)."""
        sha = hashlib.sha256()
        with open(path, "rb") as f:
            while chunk := f.read(CHUNK):
                sha.update(chunk)
                if from_source:
                    self.progress["bytes"] += len(chunk)
        return sha.hexdigest()

    @staticmethod
    def _sniff_unknown(path: Path | str) -> str:
        """Files with an unknown extension: read them as text if they look like text.

        Looks at the first 64 KB only and returns "text" when extract.decode_text accepts it (no NUL bytes, few
        control characters), otherwise "unknown". Empty or unreadable files are "unknown".
        """
        try:
            with open(path, "rb") as f:
                head = f.read(65536)
        except OSError:
            return "unknown"
        if not head:
            return "unknown"
        return "text" if extract.decode_text(head) is not None else "unknown"


def cad_leftover(name: str) -> tuple[str, ...] | None:
    """For an AutoCAD backup (X.bak), autosave (X_1_2_3a4b.sv$) or Recover leftover (X_recover.dwg): the names its
    drawing would have (lower case), to look for beside it; for a Recover leftover also X.bak (which, with no X.dwg,
    is read as the drawing). None for any other file."""
    lower = name.lower()
    if lower.endswith(".bak"):
        return (lower[:-4] + ".dwg",)
    if lower.endswith(".sv$"):
        stem = re.sub(r"(_\d+)+_[0-9a-f]+$", "", lower[:-4])
        return (stem + ".dwg", lower[:-4] + ".dwg")
    if lower.endswith("_recover.dwg"):
        return (lower[:-12] + ".dwg", lower[:-12] + ".bak")   # a .bak with no drawing is read as the drawing
    return None


def _starts_like_dwg(path: str) -> bool:
    """True when the file starts like a DWG (its version mark: 'AC' and a digit, as in 'AC1032'), so a leftover
    such as a .bak or .sv$ with no drawing beside it can be read as the drawing. False when it can't be opened."""
    try:
        with open(path, "rb") as f:
            head = f.read(6)
    except OSError:
        return False
    return head.startswith(b"AC") and head[2:3].isdigit()


def _reader_start(protected: list[str], temp: str) -> None:
    """Start of a reader process: the same write protection as the main process, and the same temporary folder."""
    if temp:
        os.environ["PROJECT_ANALYZER_TEMP"] = temp
    readonly.protect(*protected)
    # A file that needs more memory than the PC has fails here, in this reader, instead of running Windows out of
    # memory for everything (the run, its database, other programs).
    memory.limit_process(memory.reader_limit())
    logging.getLogger("ezdxf").setLevel(logging.ERROR)


def _read_elsewhere(state: dict) -> dict:
    """In a reader process: run the handler for one file and return what it found, as plain data (exceptions are
    returned as ("password" | "skip" | "tool" | "other", message), since not all of them travel between processes)."""
    job = Job(id=state["id"], path=state["path"], name=state["name"], ext=state["ext"], kind=state["kind"],
              local=Path(state["local"]), tmp=Path(state["tmp"]), depth=state["depth"], doc_date=state["doc_date"],
              author=state["author"])
    error = None
    try:
        HANDLERS[job.kind](job)
    except PasswordProtected as exc:
        error = ("password", str(exc))
    except Skip as exc:
        error = ("skip", str(exc))
    except ToolError as exc:
        error = ("tool", str(exc))
    except MemoryError:
        error = ("other", f"out of memory: reading it takes more than the {memory.reader_limit() / 1024**3:.1f} GB a "
                          "reader may use on this PC. Read it in Civil 3D (Civil 3D MCP), or on a PC with more memory.")
    except readonly.SourceWriteRefused:
        raise
    except Exception as exc:  # noqa: BLE001 - becomes `failed` in the main process, as in a thread
        error = ("other", f"{type(exc).__name__}: {exc}")
    found = {"sections": job.sections, "facts": job.facts, "summary": job.summary, "warnings": job.warnings,
             "refs": job.refs, "doc_date": job.doc_date, "author": job.author, "reader": job.reader, "error": error}
    # What this reader still holds once the file is done, for the run to start fresh readers when it's too much
    # (Runner._fresh_readers_if).
    del job
    gc.collect()
    found["kept"] = memory.process_private_bytes()
    return found


# The environment variable in which `analyze.py run` and `update` tell the run they start, and start again when it ends
# unexpectedly (analyze.supervise), who they are: "PID CREATIONTIME".
SUPERVISOR_VARIABLE = "PROJECT_ANALYZER_SUPERVISOR"


def stop_request_file(db: Path) -> Path:
    """The file `analyze.py stop` creates next to a database to ask the run using it to stop: <slug>.db.stop."""
    return db.with_name(db.name + ".stop")


class RunLocked(Exception):
    """Another run is reading this job right now (its process id is the message)."""


def run_lock_file(db: Path) -> Path:
    """The file a run holds while it reads a job, next to its database: <slug>.db.run, holding the run's process id
    and when that process started (take_run_lock)."""
    return db.with_name(db.name + ".run")


def process_started(pid: int) -> int:
    """When a running process started, as Windows' FILETIME in one number ((high << 32) | low: 100 ns steps since
    1601), or 0 when it can't be asked (no such process, it has ended, not Windows). With its process id it names one
    process for good: Windows
    gives a gone process's id to a new one, after a reboot say, but never with the same start."""
    if os.name != "nt":
        return 0
    from ctypes import wintypes

    # Its own handle on kernel32, so the types set here don't change other modules' calls.
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return 0
    try:
        # An ended process can still be opened (and its times read) while any program holds a handle to it, the one
        # that started it for one: only a running one (259, STILL_ACTIVE) counts.
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
            return 0
        times = [wintypes.FILETIME() for _ in range(4)]   # creation, exit, kernel, user
        if not kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return 0
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel32.CloseHandle(handle)


def _lock_holder(text: str) -> str | None:
    """The process id holding a run lock whose file says `text`, when that process is still running; else None.

    A lock names its process as "PID CREATIONTIME" (take_run_lock). It is held only while a process with that id AND
    that start (process_started) is running: a lock left by a killed run is free once Windows gives its id to another
    process. A lock written by an older version holds the id alone, and is held while any process has it. analyzer/
    actions.py (job_running) reads the file by the same rule.
    """
    words = text.split()
    if not words or not words[0].isdigit():
        return None
    pid = int(words[0])
    if not readonly._alive(pid):
        return None   # ended, though a program may still hold a handle to it (and so its start time)
    if len(words) > 1 and words[1].isdigit() and process_started(pid) != int(words[1]):
        return None
    return words[0]


def take_run_lock(db: Path) -> Path:
    """Claim the job for this process so a second run (a sign-in update while a big run goes on, a run started twice)
    doesn't read the same files at once. A lock whose process is gone (a crash, a power cut, its id given to another
    process since) is taken over; one this process holds already is fine. Raises RunLocked with the other run's process
    id. Released by release_run_lock, and in any case harmless once its process has ended.

    The lock file (run_lock_file) is one line of ASCII, "PID CREATIONTIME": the process id, a space, and when the
    process started as one integer, Windows' FILETIME (dwHighDateTime << 32) | dwLowDateTime from GetProcessTimes
    (process_started), e.g. "14212 134061234567890123". A supervised run adds the same two of the process that would
    start it again (SUPERVISOR_VARIABLE), for "Stop now" (actions.end_run). Who reads it: _lock_holder, and
    analyzer/actions.py for the window, by the same rule.
    """
    lock = run_lock_file(db)
    lock.parent.mkdir(parents=True, exist_ok=True)  # a new job: its database's folder isn't there yet
    me = os.getpid()
    mine = f"{me} {process_started(me)} {os.environ.get(SUPERVISOR_VARIABLE, '')}".strip()
    for _ in range(3):
        try:
            with open(lock, "x", encoding="ascii") as f:
                f.write(mine)
            return lock
        except FileExistsError:
            held = _read_lock(lock)
            if held is None:
                continue   # gone meanwhile: try to make it again
            if held.split()[:1] == [str(me)]:
                return lock
            other = _lock_holder(held)
            if other:
                raise RunLocked(other) from None
            try:
                # Left by a run that ended without removing it. Read once more just before: another process may have
                # taken it over in between, and its fresh lock mustn't go.
                if _read_lock(lock) == held:
                    lock.unlink()
            except OSError:
                pass   # in use by whoever is taking it over: the next round sees theirs
    raise RunLocked("?")


def _read_lock(lock: Path) -> str | None:
    """What a run lock file says; None when it is gone. A file just made by another process is empty for a moment
    before its line is written (or can't be opened while it is made), so that is waited for, about a second; a lock
    still empty after that was left by a process killed in between, and is read as "" (free)."""
    for _ in range(20):
        try:
            text = lock.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError):
            text = ""
        if text:
            return text
        time.sleep(0.05)
    return ""


def release_run_lock(db: Path) -> None:
    """Remove this process's run lock on the job (not another run's)."""
    lock = run_lock_file(db)
    try:
        if lock.read_text(encoding="ascii").split()[:1] == [str(os.getpid())]:
            lock.unlink()
    except (OSError, UnicodeDecodeError):
        pass


def stop_requested(db: Path) -> bool:
    """True when someone asked the run on this database to stop (stop_request_file exists)."""
    return stop_request_file(db).exists()


def _folder_bytes(path: Path) -> int:
    """Total size of the files under `path` (0 when it's gone); files that vanish meanwhile are skipped."""
    total = 0
    for dirpath, _dirs, files in os.walk(long_path(path)):
        for name in files:
            try:
                total += os.stat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


class _DatabaseLog(logging.Handler):
    """Copies log lines (INFO and up) into the project database's `log` table, which replaces the old log.txt."""

    def __init__(self, store: Store):
        """Copy INFO lines and up into `store`'s log table."""
        super().__init__(logging.INFO)
        self.store = store

    def emit(self, record: logging.LogRecord) -> None:
        """Write one log line to the database; dropped quietly when that fails (the database may be closed already,
        and the console still has the line)."""
        try:
            self.store.log(record.levelname.lower(), record.getMessage())
        except Exception:  # noqa: BLE001 - the database may be closed already; the console still has the line
            pass


def setup_logging(store: Store | None = None, verbose: bool = False) -> None:
    """Send the "analyzer" log to the console, with timestamps, and (when `store` is given) into its `log` table.

    `verbose` adds DEBUG messages (e.g. the traceback of each handler failure). Replaces any handlers set by an
    earlier call, so calling it again doesn't duplicate lines.
    """
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    handler_console = logging.StreamHandler(sys.stdout)
    handler_console.setFormatter(fmt)
    log.handlers[:] = [handler_console] + ([_DatabaseLog(store)] if store is not None else [])
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
