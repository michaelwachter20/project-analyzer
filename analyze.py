"""Project Analyzer: read every file in a job folder (or drive) and learn what it says, into the project database.

    python analyze.py survey  E:\\Job                                count what's there and estimate the run time
    python analyze.py run     E:\\Job --project "Elm Street"          read everything (Ctrl+C stops; rerun to resume)
    python analyze.py update  --project "Elm Street"                 read only what changed since the last run
    python analyze.py schedule --project "Elm Street" --at 02:00     run `update` every day (Windows Task Scheduler)
    python analyze.py knowledge --project "Elm Street"              read only the job's User Knowledge folder
    python analyze.py outlook --project "Elm Street" --folder "Inbox/Elm St" DROP   emails saved from an Outlook folder
    python analyze.py pdfs    --project "Elm Street" [--minutes 60]  read scanned PDF pages thoroughly (PDF Crosscheck)
    python analyze.py status  --project "Elm Street"                 progress, database size, latest log lines
    python analyze.py stop    --project "Elm Street"                 ask a running `run` to stop (as Ctrl+C)
    python analyze.py backup  --project "Elm Street" [--backup-to E:\\Backups]   a checked backup now
    python analyze.py restore --project "Elm Street"                 list the backups, put one back
    python analyze.py report  --project "Elm Street" --to D:\\Reports  write every report into a folder (on request)
    python analyze.py intel   --project "Elm Street"                 rebuild the automatic connections (also after run)
    python analyze.py find    --project "Elm Street" "J. Smith"      everything known about a person, place, RFI, sheet...
    python analyze.py references --project "Elm Street" [--original P:\\Jobs\\1234]   re-check references between files
    python analyze.py verify-source --project "Elm Street"           prove the job folder is unchanged (full re-hash)
    python analyze.py show    --project "Elm Street" FILE [--page N] render a drawing, PDF page or photo to look at
    python analyze.py check                                         check that every reader is installed
    python analyze.py install                                       install what's missing, asking before each one
    python analyze.py claude                                        add Project Analyzer to Claude (its connector)
    python analyze.py plugins list | install FOLDER | setup NAME ...  the plug-ins (analyzer/plugins.py)

Project Analyzer only READS the job folder: it never changes, creates or deletes anything there (analyzer/readonly.py
enforces it), and keeps no copies of the job's files. It writes nothing on a network drive either (readonly.py refuses
it from import on): the database, backups and reports stay on this computer. Everything it learns goes into one
database per job, <shared>\\projects\\<slug>.db (<shared> = PROJECT_KNOWLEDGE_DIR, else Documents\\Project
Knowledge), which Civil 3D MCP and TBC MCP read to do their work (docs/suite-knowledge.md). Step 2, reading and recording what was
learned, is kb.py.

Choosing the job: --project NAME (the database in the shared folder), or --db PATH (any database file).

User knowledge: the user's own documents for a job (proposal guidelines, requirements for a building type, standards,
code books) go in <shared>\\projects\\<slug>\\User Knowledge\\ (next to <slug>.db; created when missing). Every `run`
reads it after the job folder, and `knowledge` reads it alone, also for a job without a job folder. It is only read,
like the job folder; its documents are searchable like job files (paths starting with "<user knowledge>\\") but kept out
of the job's people, timeline, checks and references.

Commands and options
--------------------
check
    Lists every reader (ArtCraft CLIs, 7-Zip, LibreOffice, pandoc, Tesseract; paths in analyzer/tools.py) and the
    Python modules as OK or MISSING; for a missing program, what it reads, what happens without it and how to
    install it. Exit code 1 if anything is missing.
install
    For everything `check` finds missing, asks y/N and installs it: the Python packages with pip (requirements.txt),
    each program with winget, opening its own installer so you choose the folder (no licence is accepted for you:
    the installer and winget ask). WordCraft isn't in winget: a link is printed. A program installed somewhere else
    is found by the folder you type (remembered in %LOCALAPPDATA%\\Project Analyzer\\programs.json). Without a
    terminal it installs nothing and prints the commands. Whatever is still missing gets a warning (also at the start
    of every `run`): those files won't be read. Ends with `check`.
survey SOURCE [--workers N]
    Walks SOURCE reading only names and sizes, and prints counts and sizes per kind, the most common extensions and a
    rough run time for N workers (default 4).
run SOURCE (--project NAME | --db PATH) [--workers N] [--max-depth D] [--verbose] [--no-intel] [--original DIR ...]
    [--not-a-copy] [--retry-failed] [--reread KIND ...] [--no-limits] [--backup-to DIR] [--max-copy-gb GB]
    [--later KIND ...]
    Reads every file of SOURCE into the job's database. Refused when the database would be inside SOURCE (or SOURCE
    inside the database's folder) or either is inside this repository. Asks once whether the files are a copy and
    where the original was (--original / --not-a-copy answer without asking). Ctrl+C stops after the files in
    progress; the same command resumes; on a rerun only new or changed files are read. After a complete run:
    references are resolved and (unless --no-intel) the automatic connections built. Always: the job folder is checked
    to be unchanged ("Source unchanged" in status and reports) and missing referenced files are listed. Then the
    job's User Knowledge folder is read (as `knowledge`).
    A mailbox or archive that was stopped half way goes on from where it stopped. --retry-failed reads the failed and
    partial files again (after installing a missing program, say). At most --workers files are read at once (default:
    from the PC, half its cores, 4 to 12; memory.default_workers), and at most --max-copy-gb (default 10) of them
    copied into the temporary folder at once (an archive counts three times, for what it unpacks); a bigger file
    waits, and one bigger than that alone is read on its own.
    --later KIND (e.g. --later cad) leaves the files of that kind pending: the same command without it reads them.
    --reread KIND (e.g. --reread sheet) reads every file of that kind again, unchanged ones too, after its reader got
    better; "cad:section view" only the drawings holding that Civil 3D object type; files inside other files are read
    again only when the file they are in is. Remembered until a run
    finishes, so a resumed or restarted run goes on with the ones it hasn't read again yet.
    --also FOLDER adds another folder of the same job (on any drive; repeat for several; remembered): it is walked with
    the job folder, its files' paths start with "<job folder: NAME>\\" (NAME = the folder's own name), and an update
    reads all of them. --also with a folder of a name the job already has moves that one when it is no longer there
    (or with --moved); while it is still there the new one is added as "NAME 2".
    --remove-folder NAME stops reading one (its files are marked removed, their knowledge kept). Reading a different
    folder as the job folder while the old one is still there needs --moved (else the old one's files would all be
    taken as removed); the message says how to add it with --also instead.
    Files kept only online (OneDrive's "online-only" files) aren't opened, since that downloads them: they get status
    `online` (one read before keeps its knowledge) and the run says how many and how big. --download-online-files
    reads them too.
    --skip FOLDER (relative to the job folder, repeat for several) leaves a folder out entirely: not read, not
    listed (files already read from it stay in the database). Remembered for later runs of the job. Every 3 hours and at the end a checked backup is
    made (see backup). The run stops by itself, logging why, on: under 20 GB free on the database's or the temporary
    folder's drive, a temporary folder over 100 GB, backups far bigger than 3 copies, a database far bigger than its
    text, or most of the last 300 files failing; --no-limits switches that off. Exit code 1 when it stopped by itself
    or the backup failed.
    A crashed run starts again by itself a minute later (up to 5 times) and goes on where it stopped; --no-restart
    turns that off. A new file waits while the PC is short of memory. Every run first checks the database's integrity
    and refuses to write to a damaged one (restore a backup).
update (--project NAME | --db PATH) [the options of run]
    The same as `run` on the job folder read last time (meta source_root), for keeping a job up to date day by day.
    Any run on a job read before is an update: the walk lists every file but reads only names, sizes and modified
    times (minutes, not hours), and only new and changed files are read. What changed is recorded (analyzer/updates.py,
    table file_changes; `kb.py whats-new` lists it, and the timeline gets 'file change' events): added files;
    changed files with what changed in their text (lines added and removed, which pages or sheets), format (drawing
    setup and Civil 3D objects, Word and Excel formats) and title block; a mailbox exported again, with how many new
    messages (only those are read); files no longer in the folder (removed: their knowledge is kept), and moved or
    renamed ones. When fewer than half of the known files are found (drive not connected?), nothing is marked removed.
schedule (--project NAME | --db PATH) [--at HH:MM | --at-logon [--delay MINUTES]] [--remove]
    Creates (or with --remove deletes) a Windows Task Scheduler task "Project Analyzer update - <slug>" that runs
    `update` for the job every day at --at (default 02:00) while you are signed in, without opening a window; or with
    --at-logon each time you sign in to Windows, --delay minutes after (default 5), at below-normal priority so the
    PC stays quick, never two at once and with no time limit. Its log is in the database (`status`). If the job
    folder's drive isn't connected then, nothing is marked removed and the next update catches up.
stop (--project NAME | --db PATH)
    Asks the run on that job, in another window or in the background, to stop as Ctrl+C does: it notices within 30 s,
    finishes the files in progress (a mailbox or archive stops at its next message or member) and ends; the same
    `run` command goes on from there. (It creates <slug>.db.stop, which the run removes.)
backup (--project NAME | --db PATH) [--backup-to DIR]
    Copies the database into <shared>\\projects\\<slug>.backups\\ (and DIR\\<slug>.backups\\, remembered for every later
    run and backup), checks the copy, and keeps the newest 3 in each place. A copy that fails its check is thrown
    away (the database is damaged) and the older ones are kept.
compact (--project NAME | --db PATH)
    Gives back the space of text that was replaced or removed (files read again with a better reader, say): a
    checked backup first, then SQLite's VACUUM. Refused while a run on the job is going. So are `restore` (putting one
    back, not listing) and `intel`: each holds the job's run lock, so a run can't start under them either.
restore (--project NAME | --db PATH) [--backup N] [--yes] [--no-check]
    Lists the backups, newest first, each checked (--no-check lists them at once: checking takes minutes per backup on
    a big job); puts back the one chosen, always checked first (asking first, unless --yes or nobody is there to
    answer). The database it replaces is kept beside it as <slug>.db.before-restore-<time>.
knowledge (--project NAME | --db PATH) [--workers N] [--verbose]
    Reads the job's User Knowledge folder into its database (creating both when missing): new and changed documents
    are read, documents removed from the folder are removed from the database. Prints the folder and what is in it.
outlook (--project NAME | --db PATH) --link FOLDER [--only-this-folder] [--link-only]
outlook (--project NAME | --db PATH) --sync [--no-intel] [--verbose]      outlook --sync --all-jobs
outlook (--project NAME | --db PATH) --list | --unlink FOLDER             outlook --list --all-jobs
outlook (--project NAME | --db PATH) [--folder "Inbox/Projects/1234 Elm St"] DROP [--no-intel] [--verbose]
    Outlook folders matched to jobs (analyzer/outlook.py). Each Outlook folder belongs to one job (meta
    outlook_folders): --link links one with its subfolders and reads it at once (--link-only: later;
    --only-this-folder: without its subfolders); a folder another job has, or one inside or holding it, is refused.
    Each subfolder is a part of the job ("Crew data", "Survey requests"), and one made later is read too. --list shows
    the folders and the parts: emails, dates, who writes most, the documents each is about; --unlink drops one
    (its emails stay). --sync reads what's new in the job's linked folders from the Outlook Classic that is open, through
    the Outlook Classic Reader plug-in (read-only; exit code 1 when Outlook isn't open); with --all-jobs, every job's,
    each under its own run lock. `update` does the same at its end, and with Outlook closed still ends well.
    DROP is the bulk first import: the messages saved out of ONE Outlook folder (.msg, .eml) into a temporary folder
    outside the job folder; the import links the folder (--folder may be left out when the job has only one), and
    each message's file is deleted from DROP once it is stored; one that can't be read stays there and is listed
    (exit code 1). Either way the messages become emails of the job inside the folder's own row
    "<outlook>\\Inbox\\Projects\\1234 Elm St". Attachments are read from temporary copies and not kept; signature
    pictures aren't read; a message already in the job (same Message-ID) is skipped. Then the connections are rebuilt
    (--no-intel: on the next run). Nothing in Outlook is ever changed.
pdfs (--project NAME | --db PATH) [--minutes 60] [--max-pages 40] [--list] [--again NAME] [--no-intel]
    Reads the job's scanned PDF pages again with every reader and OCR engine the computer has, through a PDF reader
    plug-in (PDF Crosscheck; analyzer/thorough.py): each page's text becomes the cross-checked reading, and every
    number the readers didn't agree on becomes a check worth a look. About a minute a page, so it reads the PDFs with
    the fewest scanned pages first until --minutes are spent, and the next time goes on; one with more than
    --max-pages scanned pages (0: no limit) waits until asked for. --list only sorts the pages and shows what's
    waiting. --again NAME reads a file (a part of its name or path) again. It holds the job's run lock; `update
    --thorough-pdfs MINUTES` runs it at the update's end. The job folder is only read.
status (--project NAME | --db PATH)
    The job folder, last run, files per status, database size and how well the text compressed, latest log lines.
report (--project NAME | --db PATH) --to DIR
    Writes every report into DIR: REPORT.md, inventory.csv, REFERENCES.md, the automatic connections (ENTITIES.md,
    TIMELINE.md, CHECKS.md, STORIES.md, graph.html, timeline.html ...) and the knowledge views. Nothing is kept
    otherwise; links in them open the job's own files.
intel / find / references
    As before: rebuild the connections; look up a name; re-resolve references (with --original / --not-a-copy to
    change the stored answer).
verify-source (--project NAME | --db PATH)
    Re-reads every file of the job folder and compares its SHA-256 with the one recorded: proof that nothing changed.
show (--project NAME | --db PATH) FILE [--page N] [--layout NAME]
    Renders a drawing, a PDF page or a photo as PNG in the temporary folder and prints the paths, for a person or an
    AI to look at. A drawing gives one picture per layout, as plotted, with its xrefs (found next to it in the job
    folder) and its Civil 3D objects, when ODA File Converter is installed (else CADCraft: model space only, no
    Civil 3D objects). The pictures are temporary (replaced by the next `show`).

Exit codes: 0 on success, 1 for a problem the message explains.
"""

from __future__ import annotations

import argparse
import functools
import json
import logging
import ntpath
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

from analyzer import __version__, memory, readonly, tools

# On a new computer the Python packages aren't there yet, and `check` and `install` are how they get there: those two
# need only `tools`, so a missing package must not stop this file from loading. main() tells the other commands.
try:
    from analyzer import backups, projectdb
    from analyzer.intel import Intel
    from analyzer.intel import find as find_entities
    from analyzer.kinds import IGNORED_DIRS, kind_of
    from analyzer.pipeline import (RunLocked, Runner, long_path, online_only, release_run_lock, setup_logging,
                                   stop_request_file, take_run_lock)
    from analyzer.references import missing_targets, resolve_all
    from analyzer.report import size_text, write_all
    from analyzer.store import Store
    NOT_INSTALLED = None
except ImportError as missing_package:
    NOT_INSTALLED = missing_package

REPO = Path(__file__).resolve().parent
# Rough seconds per file, for the survey's estimate only. Kinds not listed: 0.5 s.
SECONDS_PER_FILE = {"word": 1.0, "pdf": 2.5, "sheet": 1.5, "cad": 4.0, "slides": 1.0, "visio": 3.0, "publisher": 3.0,
                    "email": 0.3, "mailbox": 30.0, "archive": 1.0, "image": 1.5, "text": 0.05, "landxml": 0.5,
                    "jobxml": 0.5, "pointcloud": 0.2, "plotstyle": 0.05, "gis": 0.1,
                    "sqlite": 0.5, "rinex": 0.5, "media": 0.05, "noreader": 0.05, "unknown": 0.1, "ignored": 0}
READ_MB_PER_SECOND = 80  # a typical USB 3 hard drive
MODULES = tools.MODULES


def protect_job(store: Store) -> None:
    """Refuse every write, for the rest of the process, under the job's folders: the job folder, the folders it was
    copied from and the job's extra folders (readonly.protect)."""
    readonly.protect(store.get_meta("source_root"), *json.loads(store.get_meta("original_roots", "[]") or "[]"),
                     *(f["path"] for f in projectdb.job_folders(store.get_meta("job_folders"))))


def job_folders_for_run(store: Store, source: Path, also: list[str], remove: list[str],
                        moved_ok: bool = False) -> list[dict] | str:
    """The job's extra folders after this run's --also and --remove-folder (meta job_folders, saved), or a message
    saying why not. --also FOLDER adds a folder under its own name ("Survey", then "Survey 2"...). One with the name of
    a folder the job already has, when that folder is no longer there (or with --moved), replaces it: that folder
    moved. One already there changes nothing. A folder inside another one of the job (or holding one) is refused: its
    files would be read twice."""
    from analyzer import updates

    folders = projectdb.job_folders(store.get_meta("job_folders"))
    for name in remove or ():
        kept = [f for f in folders if f["name"].lower() != name.strip().lower()]
        if len(kept) == len(folders):
            return f"--remove-folder: the job has no folder named {name} (it has: " + \
                ("; ".join(f["name"] for f in folders) or "none") + ")."
        gone = next(f for f in folders if f not in kept)
        count = updates.mark_folder_removed(store, projectdb.folder_prefix(gone["name"]), gone["path"])
        print(f"No longer reading the job's folder {gone['name']} ({gone['path']}): its {count} files are marked "
              "removed, what is known about them stays.")
        folders = kept
    for raw in also or ():
        folder = Path(os.path.abspath(raw))   # not resolve(): a mapped drive stays the drive Civil 3D shows
        if not folder.is_dir():
            return f"--also: not a folder: {raw}"
        if readonly.inside(Path(store.path), folder):
            return "--also: the database must not be inside a folder of the job: Project Analyzer only reads those."
        same = [f for f in folders if Path(f["path"]).resolve() == folder]
        if same:
            continue
        moved = [f for f in folders if f["name"].lower() == folder.name.lower()
                 and (moved_ok or not Path(f["path"]).exists())]
        others = [Path(f["path"]) for f in folders if f not in moved] + [source]
        if any(readonly.inside(folder, o) or readonly.inside(o, folder) for o in others):
            return (f"--also: {folder} is inside one of the job's folders, or holds one ({'; '.join(map(str, others))})"
                    ", so its files would be read twice.")
        if moved:
            print(f"The job's folder {moved[0]['name']} was {moved[0]['path']}; it is {folder} now.")
            moved[0]["path"] = str(folder)
        else:
            taken = {f["name"].lower() for f in folders}
            name, n = folder.name, 1
            while name.lower() in taken:
                n += 1
                name = f"{folder.name} {n}"
            folders.append({"name": name, "path": str(folder)})
            print(f"Added {folder} to the job: its files are read with the job folder's, under "
                  f"\"{projectdb.folder_prefix(name)}\".")
    store.set_meta("job_folders", json.dumps(folders))
    return folders


def _db_path(args, must_exist: bool = True) -> Path | None:
    """The project database --project or --db picks (`must_exist`: it must already be there), or None after
    printing why not (no such job, neither option given, a database inside the job's folder...)."""
    try:
        path = projectdb.locate(getattr(args, "project", None), getattr(args, "db", None), must_exist)
    except ValueError as error:
        print(error)
        return None
    # Opening it writes beside it (SQLite's -wal and -shm), before the command guards the job's folders.
    folder = readonly.job_folder_holding(path)
    if folder:
        print(INSIDE_JOB_MESSAGE.format(folder=folder))
        return None
    return path


# What every command says about a damaged database (as `run` says before it starts).
DAMAGED_MESSAGE = ("The job's database is damaged ({problem}), so nothing more is done with it. Put back the latest good "
                   "backup with `analyze.py restore` (the damaged one is kept beside it).")


def damaged_error(error: BaseException) -> bool:
    """True for the SQLite errors a damaged database file gives."""
    text = str(error).lower()
    return isinstance(error, sqlite3.DatabaseError) and any(
        t in text for t in ("malformed", "not a database", "disk i/o error", "file is encrypted"))


def newer_version(db: Path) -> str | None:
    """The schema_version of the database at `db` when a newer suite tool wrote it (it must not be written), else None
    (also when it doesn't exist or can't be read: the caller's own checks report that)."""
    if not db.exists():
        return None
    try:
        con = projectdb.connect(db, read_newer=True)
    except Exception:  # noqa: BLE001 - damaged or locked: not this check's business
        return None
    try:
        return projectdb.newer_schema(con)
    finally:
        con.close()


def _open(args) -> Store | None:
    """Open the chosen job's database (it must exist), protecting its job folder against writes for this command."""
    path = _db_path(args)
    if not path:
        return None
    store = Store(path)
    protect_job(store)
    return store


def missing_setup() -> tuple[list[str], list[str]]:
    """What isn't installed: (names of TOOLS whose program is missing, Python modules that don't import)."""
    programs = [name for name, path in tools.TOOLS.items() if not path.exists()]
    modules = []
    for module, _purpose in MODULES:
        try:
            __import__(module)
        except ImportError:
            modules.append(module)
    return programs, modules


def install_command(name: str) -> str:
    """How to install one of TOOLS: the winget command (its installer opens, to choose the folder); for an ArtCraft
    app, the ArtCraft Launcher, which keeps it up to date (where it is, when it's installed); else where to get it."""
    program = tools.PROGRAMS[name]
    if program.launcher:
        launcher = tools.artcraft_launcher()
        return (f"with the ArtCraft Launcher ({launcher}), which keeps it up to date" if launcher else
                "with the ArtCraft Launcher, which keeps it up to date: get it from https://getartcraft.com")
    return (f"winget install --id {program.winget} -e --source winget --interactive" if program.winget
            else f"from {program.source}")


PIP_COMMAND = "python -m pip install --user -r requirements.txt"


def missing_warning(programs: list[str], modules: list[str]) -> str:
    """The warning for running without some readers: what won't be read, and that it isn't retried later."""
    lines = [f"  - {tools.PROGRAMS[name].title}: {tools.PROGRAMS[name].without}." for name in programs]
    if modules:
        lines.append(f"  - Python packages {', '.join(modules)}: the files they read aren't read, and the analyzer "
                     "may not run at all.")
    return ("WARNING: not everything the analyzer uses is installed. It will run, but it can't read some files and "
            "might not work correctly:\n" + "\n".join(lines) + "\n  Files it couldn't read are listed, not read, and "
            "a later run doesn't retry them. `python analyze.py install` installs what's missing.")


def cmd_check(_args) -> int:
    """`analyze.py check`: OK / MISSING for Python, each external program and each Python module, with what a missing
    one is needed for and how to install it, then where Claude has the connector and a NOTE for each scheduled update
    (`schedule`) whose Python or analyze.py is gone. 1 if anything is missing (a NOTE doesn't count)."""
    if tools.private_view():
        print(tools.PRIVATE_VIEW_NOTE + "\n")
    programs, modules = missing_setup()
    python_ok = sys.version_info >= (3, 12)
    print(f"{'OK     ' if python_ok else 'MISSING'} {'python':10} {sys.version.split()[0]}"
          + ("" if python_ok else " (3.12 or newer is needed: https://www.python.org/downloads/)"))
    for name, path in tools.TOOLS.items():
        if name in programs:
            program = tools.PROGRAMS[name]
            print(f"MISSING {name:10} {path}\n        reads {program.reads}; without it {program.without}."
                  f"\n        install: {install_command(name)}")
        else:
            print(f"OK      {name:10} {path}")
    for module, purpose in MODULES:
        print(f"{'MISSING' if module in modules else 'OK     '} {module:10} ({purpose})"
              + (f": {PIP_COMMAND}" if module in modules else ""))
    # Where Claude has the connector: it names this Python and this folder, so moving either breaks it unseen.
    from analyzer import connector

    for line in connector.claude_state():
        print(f"{'NOTE   ' if 'another' in line else 'OK     '} {'claude':10} {line}")
    # The daily and sign-in updates name a Python and this folder too, and fail unseen once either is gone.
    for line in schedule_notes():
        print(f"NOTE    {'schedule':10} {line}")
    if programs or modules or not python_ok:
        print("\n`python analyze.py install` installs what's missing, asking you before each one.")
        return 1
    return 0


def interactive() -> bool:
    """True when someone can answer a question: input comes from a real terminal. On Windows the NUL device (a run
    started with `< NUL`, a scheduled task) also says it is a terminal, so the console itself is asked too."""
    if sys.stdin is None or not sys.stdin.isatty():
        return False
    if os.name != "nt":
        return True
    import ctypes
    import msvcrt

    try:
        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
    except (AttributeError, OSError, ValueError):
        return True   # not a real file (a test's stand-in): its isatty() has answered
    mode = ctypes.c_ulong()
    return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))


def _yes(question: str) -> bool:
    """Ask a yes/no question on the console; True only for "y" or "yes". No input (a scheduled or piped run) is no."""
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _ask_folder(name: str) -> bool:
    """Ask where a program is installed (Enter skips); remember it when its executable is there. True when found."""
    program = tools.PROGRAMS[name]
    try:
        folder = input(f"  If {program.title} is installed in another folder, type that folder (Enter to skip): ").strip()
    except EOFError:
        return False
    if not folder:
        return False
    exe = tools.exe_in(name, folder)
    if not exe:
        print(f"  {program.exe} isn't in {folder}; skipped.")
        return False
    tools.save_location(name, exe)
    tools.TOOLS[name] = exe
    print(f"  Using {exe} (remembered in {tools.LOCATIONS_FILE}).")
    return True


def see_new_packages() -> None:
    """Let this Python see the packages pip has just installed. On a new computer the per-user package folder
    (`pip install --user`) doesn't exist when Python starts, so Python leaves it off its list, and the check after
    installing said MISSING for what was just installed. (The window does the same: actions.find_new_packages.)"""
    import importlib
    import site

    folder = site.getusersitepackages()
    if Path(folder).is_dir() and folder not in sys.path:
        site.addsitedir(folder)
    importlib.invalidate_caches()


def cmd_install(_args) -> int:
    """`analyze.py install`: offers to install what `check` finds missing, asking before each one: the Python packages
    (pip, from requirements.txt) and each program winget has, with the program's own installer, so the user picks
    the folder as usual. A program it then can't find, or one the user installs themselves, is found by its folder,
    which the user types. Without a terminal to ask in, nothing is installed and the commands are printed. Whatever
    is still missing gets a warning. Ends with `check`."""
    programs, modules = missing_setup()
    if not programs and not modules:
        print("Everything the analyzer uses is installed.")
        return cmd_check(_args)
    if tools.private_view():
        print(tools.PRIVATE_VIEW_NOTE + "\n")
    ask = interactive()
    winget = shutil.which("winget")
    if not ask:
        print("No terminal to ask in, so nothing is installed. Run these yourself:")
    if modules:
        print(f"\nPython packages missing: {', '.join(modules)} (from pypi.org, listed in requirements.txt)")
        if not ask:
            print(f"  {PIP_COMMAND}")
        elif _yes("Install the Python packages with pip?"):
            subprocess.run([sys.executable, "-m", "pip", "install", "--user", "-r", str(REPO / "requirements.txt")])
            see_new_packages()
    for name in programs:
        program = tools.PROGRAMS[name]
        print(f"\n{program.title} is missing. It reads {program.reads}; without it {program.without}.")
        if not ask:
            print(f"  {install_command(name)}")
            continue
        if program.launcher:
            print(f"  Install it {install_command(name)}, then run this again.")
        elif not program.winget or not winget:
            print(f"  {'winget is not available here: ' if program.winget else ''}get it from {program.source}, "
                  "then run this again.")
        elif _yes(f"Install {program.title} with winget (package {program.winget}, {program.source})? Its installer "
                  "opens, so you can choose where it goes."):
            # --interactive: the program's own installer, where the user picks the folder. No --accept-* flags:
            # winget shows the licence and asks the user itself.
            subprocess.run([winget, "install", "--id", program.winget, "-e", "--source", "winget", "--interactive"])
            tools.TOOLS[name] = tools.find(name)
            if tools.TOOLS[name].exists():
                print(f"  Installed: {tools.TOOLS[name]}")
                continue
            print(f"  {program.title} isn't in its usual folder.")
        _ask_folder(name)
    programs, modules = missing_setup()
    if programs or modules:
        print("\n" + missing_warning(programs, modules))
    print()
    return cmd_check(_args)


def cmd_claude(args) -> int:
    """`analyze.py claude [--remove]`: add Project Analyzer's connector (connector.py) to the Claude app and Claude
    Code, or take it away. While Claude is open the change waits until it has closed, since Claude rewrites its own
    settings while it runs (analyzer/connector.py)."""
    from analyzer import connector

    if connector.claude_open():
        started, said = connector.change_when_closed(args.remove)
        print(said)
        return 0 if started else 1
    connector.note_wish(args.remove)   # a waiter still waiting from earlier must make this same change, not undo it
    said = connector.change_claude(args.remove)
    for line in said:
        print(line)
    if not args.remove and not connector.changes_failed(said):
        print("Open Claude: Project Analyzer is in its chats' connectors, and in Claude Code.")
    return 1 if connector.changes_failed(said) else 0


def cmd_plugins(args) -> int:
    """`analyze.py plugins list | install FOLDER [--link] | setup NAME [--yes] | on NAME | off NAME | remove NAME |
    claude NAME [--remove]`: the plug-ins (analyzer/plugins.py). Installing copies the plug-in's folder (or, with
    --link, uses it where it is); setting it up downloads its Python packages into a Python of its own, so it's asked
    first (--yes: the window has asked); removing sends its copy to the Recycle Bin and its connector out of Claude."""
    from analyzer import connector, plugins

    verb, target = args.verb, (args.target or "").strip()
    if verb != "list" and not target:
        print(f"`plugins {verb}` needs {'the folder' if verb == 'install' else 'the plug-in'}.")
        return 1
    try:
        if verb == "list":
            return _list_plugins(plugins, connector)
        if verb in ("install", "setup") and tools.private_view():
            # Inside another app (the Claude app), what's installed reaches only that app: a double-click wouldn't see it.
            print(tools.PRIVATE_VIEW_NOTE)
            return 1
        if verb == "install":
            plugin = plugins.install(Path(target), link=args.link)
            print(f"Installed {plugin.title} {plugin.version} ({plugin.folder}).")
            if plugin.problem:
                print(f"It can't be used yet: {plugin.problem}")
                return 1
            if not plugin.ready:
                print(f"Next, set it up (it downloads its Python packages): analyze.py plugins setup {plugin.name}")
            return 0
        plugin = plugins.find(target)
        if verb == "setup":
            return _setup_plugin(plugins, plugin, args.yes)
        if verb in ("on", "off"):
            plugin = plugins.set_enabled(plugin.name, verb == "on")
            print(f"{plugin.title} is {'on' if plugin.enabled else 'off'}.")
            return 0
        if verb == "remove":
            if plugin.mcp_server and plugin.python:
                _plugin_claude(connector, plugins, plugin, remove=True)
            plugins.remove(plugin.name)
            print(f"Removed {plugin.title}." + ("" if plugin.linked else " Its copy is in the Recycle Bin."))
            return 0
        if verb == "claude":
            return _plugin_claude(connector, plugins, plugin, remove=args.remove)
    except plugins.PluginError as error:
        print(error)
        return 1
    print(f"Unknown: plugins {verb}")
    return 1


def _list_plugins(plugins, connector) -> int:
    """`plugins list`: each installed plug-in, its state, pages, connector and what's still to be done."""
    found = plugins.installed()
    if not found:
        print("No plug-ins are installed. `analyze.py plugins install FOLDER` installs one.")
        return 0
    for plugin in found:
        state = "can't be used" if plugin.problem else "off" if not plugin.enabled else \
            "not set up" if not plugin.ready else "on"
        print(f"{plugin.name}  {plugin.title} {plugin.version}  [{state}]")
        print(f"    folder: {plugin.folder}{' (used where it is)' if plugin.linked else ''}")
        if plugin.problem:
            print(f"    problem: {plugin.problem}")
            continue
        if plugin.description:
            print(f"    {plugin.description}")
        for page in plugin.pages:
            print(f"    page: {page.title} ({page.key})")
        if plugin.mail_source:
            print("    reads Outlook folders linked to jobs")
        if plugin.pdf_reader:
            print("    reads a job's scanned PDF pages thoroughly (`analyze.py pdfs`)")
        if plugin.mcp_server:
            fix = f"`analyze.py plugins claude {plugin.name}`"
            states = connector.claude_state(plugin.mcp_server["name"], plugins.mcp_entry(plugin), fix) \
                if plugin.ready else []
            print(f"    connector for Claude: {plugin.mcp_server['name']}" + (f" ({'; '.join(states)})" if states else ""))
        if not plugin.ready:
            wanted = plugins.packages_wanted(plugin)
            print(f"    to set it up (from pypi.org{': ' + ', '.join(wanted) if wanted else ''}): "
                  f"analyze.py plugins setup {plugin.name}")
    return 0


def _setup_plugin(plugins, plugin, yes: bool) -> int:
    """`plugins setup NAME`: a Python of its own for the plug-in, with its packages from pypi.org, after a yes."""
    commands = plugins.setup_commands(plugin)
    wanted = plugins.packages_wanted(plugin)
    print(f"Setting up {plugin.title} downloads and installs from pypi.org: {', '.join(wanted) or 'what it lists'}, "
          f"and what they need, into {plugin.python.parent.parent if plugin.python else plugin.folder}.")
    if not commands:
        print("There's nothing to install: its manifest names no Python or packages.")
        return 0
    if not yes:
        if not interactive():
            print("Nobody is here to say yes, so nothing is installed. Run these yourself:")
            for command in commands:
                print("  " + subprocess.list2cmdline(command))
            return 1
        if not _yes("Install them?"):
            return 1
    for command in commands:
        print("> " + subprocess.list2cmdline(command), flush=True)
        if subprocess.run(command, cwd=plugin.folder).returncode != 0:
            print(f"That failed; {plugin.title} isn't set up. Nothing else was changed.")
            return 1
    print(f"{plugin.title} is set up." if plugins.find(plugin.name).ready else
          f"{plugin.title}'s Python still isn't where its manifest says ({plugin.python}).")
    return 0


def _plugin_claude(connector, plugins, plugin, remove: bool) -> int:
    """`plugins claude NAME [--remove]`: the plug-in's own connector into (or out of) Claude, as `claude` does for
    Project Analyzer's: with Claude open, the change waits until it has quit."""
    if not plugin.mcp_server:
        print(f"{plugin.title} has no connector for Claude.")
        return 1
    if not remove and not plugin.ready:
        print(f"{plugin.title} isn't set up yet: analyze.py plugins setup {plugin.name}")
        return 1
    name, wanted = plugin.mcp_server["name"], plugins.mcp_entry(plugin)
    if plugin.mcp_server.get("job_folders_env") and not remove:
        from analyzer import outlook

        linked = outlook.write_reader_list()   # so the list is there, and current, when Claude first starts it
        print("Claude may read only the Outlook folders you've linked to jobs"
              + (f" ({len(linked)} now)." if linked else " (none yet: link one with \"Match an Outlook folder to "
                                                         "this job\")."))
    if connector.claude_open():
        started, said = connector.change_when_closed(remove, name=name, wanted=wanted)
        print(said)
        return 0 if started else 1
    connector.note_wish(remove, name=name, wanted=wanted)
    said = connector.change_claude(remove, name=name, wanted=wanted)
    for line in said:
        print(line)
    return 1 if connector.changes_failed(said) else 0


def cmd_survey(args) -> int:
    """`analyze.py survey SOURCE`: count files by kind and size and estimate how long `run` would take. Reads only
    names and sizes. Returns 1 if SOURCE doesn't exist."""
    source = Path(args.source)
    if not source.exists():
        print(f"Not found: {source}")
        return 1
    kinds, sizes, exts = Counter(), Counter(), Counter()
    files = 0
    online = [0, 0]  # files kept only online (OneDrive), their bytes
    start = time.time()
    for dirpath, dirnames, filenames in os.walk(long_path(source), onerror=lambda e: print(f"  cannot read: {e}")):
        dirnames[:] = [d for d in dirnames if d.lower() not in IGNORED_DIRS]
        for name in filenames:
            try:
                st = os.stat(os.path.join(dirpath, name))
            except OSError:
                continue
            size = st.st_size
            if online_only(st):
                online[0] += 1
                online[1] += size
            kind = kind_of(name)
            kinds[kind] += 1
            sizes[kind] += size
            exts[os.path.splitext(name)[1].lower() or "(none)"] += 1
            files += 1
            if files % 10000 == 0:
                print(f"  {files:,} files so far...")
    total = sum(sizes.values())
    print(f"\n{files:,} files, {size_text(total)}, counted in {time.time() - start:.0f} s\n")
    print(f"{'Type':10} {'Files':>10} {'Size':>10}")
    for kind, n in kinds.most_common():
        print(f"{kind:10} {n:>10,} {size_text(sizes[kind]):>10}")
    print("\nMost common extensions: " + ", ".join(f"{e} {n:,}" for e, n in exts.most_common(25)))
    if online[0]:
        print(f"\n{online[0]:,} files ({size_text(online[1])}) are kept only online (OneDrive): `run` lists them without "
              "reading them, so nothing is downloaded. Add --download-online-files to read them (they are downloaded), "
              "or set the folder to 'Always keep on this device' in OneDrive first.")
    seconds = sum(SECONDS_PER_FILE.get(k, 0.5) * n for k, n in kinds.items()) / max(args.workers, 1) * 1.3
    seconds += total / (READ_MB_PER_SECOND * 1024**2)
    print(f"\nRough time for `run` with {args.workers} workers: {seconds / 3600:.1f} hours "
          "(scanned PDFs, big mailboxes and a slow drive make it longer).")
    print("The database keeps the text compressed and no copies of files: usually well under 5% of the job's size.")
    return 0


# A read started with nobody at the console (the sign-in update) waits this long for a missing job folder, looking
# this often.
FOLDER_WAIT_SECONDS = 180
FOLDER_LOOK_EVERY = 10


# Set by the window and the connector for every command they start (actions.WATCHED_VARIABLE, the same name).
WATCHED_VARIABLE = "PROJECT_ANALYZER_WATCHED"


def wait_for_folder(source: Path, wait: float | None = None, every: float | None = None) -> bool:
    """Wait for a job folder that isn't there yet, up to FOLDER_WAIT_SECONDS, looking every FOLDER_LOOK_EVERY. The job
    folder is kept as its mapped drive letter (L:\\Jobs\\1234 Elm St, on purpose: see pipeline.Runner.run), and an
    update started at sign-in can begin before Windows has connected that drive again: it failed "Not found" and the
    day was skipped. Says so once. True when the folder is there."""
    wait = FOLDER_WAIT_SECONDS if wait is None else wait
    every = FOLDER_LOOK_EVERY if every is None else every
    print(f"{source} isn't there yet (a network drive Windows hasn't connected again?); waiting up to "
          f"{round(wait / 60, 1):g} minutes for it.", flush=True)
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(min(every, max(0.0, deadline - time.time())))
        if source.exists():
            return True
    return source.exists()


# A read started with nobody at the console waits this long for the job's run lock, held by another command (compact,
# intel, merge, outlook...), trying again this often.
LOCK_WAIT_SECONDS = 1800
LOCK_LOOK_EVERY = 30


def wait_for_run_lock(db: Path, wait: float | None = None, every: float | None = None) -> None:
    """Take the job's run lock (take_run_lock), waiting for it up to LOCK_WAIT_SECONDS, trying every LOCK_LOOK_EVERY.
    compact, intel, merge, restore, outlook, knowledge and references hold it too, for minutes, and a daily or
    sign-in update that met one of them gave up, so the day was skipped. Says so once. Raises RunLocked, as
    take_run_lock does, when it is still held at the end."""
    wait = LOCK_WAIT_SECONDS if wait is None else wait
    every = LOCK_LOOK_EVERY if every is None else every
    deadline = time.time() + wait
    try:
        take_run_lock(db)
        return
    except RunLocked as other:
        print(f"Another program is working on this job right now (process {other}); waiting up to "
              f"{round(wait / 60, 1):g} minutes for it to finish.", flush=True)
    while True:
        time.sleep(min(every, max(0.0, deadline - time.time())))
        try:
            take_run_lock(db)
            return
        except RunLocked:
            if time.time() >= deadline:
                raise


def cmd_run(args) -> int:
    """`analyze.py run SOURCE --project NAME`: read everything, then resolve references and build the connections."""
    source = Path(args.source)
    # Only a read nobody is following waits (a sign-in update): one the window or a chat started has someone looking,
    # who should hear at once that the drive isn't there.
    if not source.exists() and not interactive() and not os.environ.get(WATCHED_VARIABLE):
        wait_for_folder(source)
    if not source.exists():
        print(f"Not found: {source}")
        return 1
    db = _db_path(args, must_exist=False)
    if not db:
        return 1
    # A folder an MCP already linked to a job (or analysed under another name): that job, not a second database.
    if not getattr(args, "db", None) and not db.exists():
        known = projectdb.job_for_folder(source)
        if known:
            print(f"This folder is already the job in {known.name}: reading it into that database. (Give --db to make "
                  "a separate one.)")
            db = known
    # Before anything opens it (SQLite may leave a -shm file beside it) or locks it: the job folder, an --also folder,
    # or a folder the database itself records as the job's.
    inside_job = readonly.job_folder_holding(db, [source, *(getattr(args, "also", None) or ())])
    if inside_job:
        print(INSIDE_JOB_MESSAGE.format(folder=inside_job))
        return 1
    damaged = integrity_problem(db)
    if damaged:
        print(f"The job's database failed its integrity check ({damaged}), so nothing is written to it. Put back the "
              "latest good backup with `analyze.py restore` (the damaged one is kept beside it), then run again.")
        return 3
    newer = newer_version(db)
    if newer:
        print(projectdb.newer_message(db, newer))
        return 1
    if readonly.inside(source, db.parent) or readonly.inside(source, readonly.temp_base()):
        print("The job folder must not be inside the database's folder or the temporary folder.")
        return 1
    # Project Analyzer never writes to a network drive (readonly.py refuses it anyway): say so before starting.
    for what, place in (("The job's database", db), ("The temporary folder", readonly.temp_base()),
                        ("--backup-to", Path(args.backup_to) if args.backup_to else None)):
        where = readonly.network_location(place) if place else None
        if where:
            print(f"{what} ({place}) is on a network drive ({where}); Project Analyzer never writes to one. Keep it on "
                  "this computer.")
            return 1
    programs, modules = missing_setup()
    if programs or modules:
        print(missing_warning(programs, modules) + "\n")
    if readonly.inside(db, REPO) or readonly.inside(source, REPO):
        print(f"Job files and databases must stay outside the analyzer's own folder ({REPO}), so no job data ever ends "
              "up in its Git repository.")
        return 1
    if args.backup_to:
        far = Path(args.backup_to)
        if readonly.inside(far, source) or readonly.inside(far, REPO) or readonly.inside(far, db.parent):
            print("--backup-to must be outside the job folder, the analyzer's folder and the database's folder "
                  "(another drive is best).")
            return 1
    # One run per job at a time, released when this run ends however it ends. A read nobody is following (a daily or
    # sign-in update) waits a while for another command to finish (wait_for_run_lock); a sign-in update while a big
    # run goes on still waits for the next sign-in.
    try:
        if not interactive() and not os.environ.get(WATCHED_VARIABLE):
            wait_for_run_lock(db)
        else:
            take_run_lock(db)
    except RunLocked as other:
        print(f"Another run is reading this job right now (process {other}); this one doesn't start. It goes on by "
              "itself; `analyze.py status` shows it.")
        return 3
    try:
        return _run_locked(args, source, db)
    finally:
        release_run_lock(db)


def _run_locked(args, source: Path, db: Path) -> int:
    """The rest of cmd_run, once the job's run lock is held: open the database, check the job folder (moved, other
    folders), read, then references, connections, the source check, backups and the job's User Knowledge."""
    store = Store(db, args.project)
    setup_logging(store, args.verbose)
    previous = store.get_meta("source_root")
    if previous and Path(previous).resolve() != source.resolve() and Path(previous).exists() and not args.moved:
        # Both folders are there: reading the new one as the job folder would take every file of the old one as
        # removed. Say which it is.
        print(f"This job's folder is {previous}, which is still there. If the job moved to {source.resolve()} (the "
              "live project folder, another drive...), add --moved. To read it as another folder of the same job, "
              f"keep the job folder and add it: run \"{previous}\" --project \"{store.get_meta('project_name') or ''}\" "
              f"--also \"{source.resolve()}\".")
        store.close()
        return 1
    folders = job_folders_for_run(store, source, args.also, args.remove_folder, args.moved)
    if isinstance(folders, str):
        print(folders)
        store.close()
        return 1
    if previous and Path(previous).resolve() != source.resolve():
        # The job folder is somewhere else now (another drive, the live project folder a few folders deep): files are
        # matched by their path inside it, so what didn't change isn't read again. The old place is remembered.
        roots = json.loads(store.get_meta("previous_roots", "[]") or "[]")
        if previous not in roots:
            store.set_meta("previous_roots", json.dumps(roots + [previous]))
        print(f"The job folder was {previous}; it is {source.resolve()} now. Files are matched by their path inside it, "
              "so only what changed is read." + ("" if args.not_a_copy or args.original else
                                                 " If this is the live project folder (not a copy), add --not-a-copy."))
    if args.backup_to:
        store.set_meta("backup_to", str(Path(args.backup_to).resolve()))
    backup_to = Path(store.get_meta("backup_to")) if store.get_meta("backup_to") else None
    # --skip folders are remembered (meta skip_folders), so a resumed or later run leaves them out too.
    skipped = sorted(set(json.loads(store.get_meta("skip_folders", "[]") or "[]")) | set(args.skip or ()))
    if args.skip:
        store.set_meta("skip_folders", json.dumps(skipped))
        print("Left out of this job (remembered): " + "; ".join(skipped))
    # --reread KIND: remembered with when it was asked (meta reread) until a run finishes, so a resumed or restarted
    # run reads again only the files of that kind it hasn't yet.
    reread = json.loads(store.get_meta("reread", "{}") or "{}")
    if getattr(args, "reread", None):
        known = {r[0] for r in store.query("SELECT DISTINCT kind FROM files")}
        unknown = [k for k in args.reread if k.partition(":")[0] not in known]
        if unknown:
            print(f"No files of kind {', '.join(unknown)} in this job. Its kinds: {', '.join(sorted(known))}.")
            store.close()
            return 1
        for kind in args.reread:
            reread.setdefault(kind, projectdb.js_now())
        store.set_meta("reread", json.dumps(reread))
        print("Reading again: every " + ", ".join(sorted(reread)) + " file (unchanged ones too).")
    runner = Runner(source, store, workers=args.workers, max_depth=args.max_depth, retry=args.retry_failed,
                    limits=not args.no_limits, backup_to=backup_to, max_copy_gb=args.max_copy_gb,
                    later=tuple(args.later or ()), skip=tuple(skipped),
                    download_online=args.download_online_files,
                    extra=tuple((f["name"], Path(f["path"])) for f in folders), reread=reread)
    # Asked before the (possibly hours-long) run, so nobody has to wait at the keyboard for the question.
    ask_copy_status(store, args)
    readonly.protect(*json.loads(store.get_meta("original_roots", "[]") or "[]"))
    user = None
    try:
        runner.run()
        dropped = 0
        if not runner.interrupted:
            if reread:
                store.set_meta("reread", "")
            resolve_references(store)
            dropped = store.drop_layout_pictures()
            if dropped:
                print(f"Forgot {dropped:,} signature pictures (logos, social icons) read from emails before.")
            redated = store.redate_documents()
            if redated:
                print(f"Re-dated {redated:,} documents made from someone else's or a template (dated by their last save "
                      "now, not the template's creation).")
                dropped += redated  # the connections are rebuilt below
        if not args.no_intel and not runner.interrupted:
            from analyzer import intel as intel_module

            if runner.progress["done"] == 0 and not dropped and intel_module.up_to_date(store):
                print("The connections, story lines and checks are up to date (nothing changed): not rebuilt.")
            else:
                Intel(store).build()
        if not runner.interrupted:
            user = read_user_knowledge(store, db, args.workers, args.max_depth)
    finally:
        # With the job folder out of reach (a drive lost during the run) every file would look gone: not checked
        # this time, and the last answer stays.
        reachable = os.path.isdir(long_path(source))
        changed = readonly.changed_files(store, source, checking_progress()) if reachable else []
        if reachable:
            store.set_meta("source_unchanged", "yes" if not changed else f"{len(changed)} files changed: "
                           + "; ".join(changed[:20]))
        stats = projectdb.text_stats(store.db)
        missing = missing_targets(store)
        store.close()
    if runner.stop_reason:
        print(f"\nSTOPPED BY ITSELF: {runner.stop_reason}\nNothing is lost: fix that, then run the same command again "
              "to go on (--no-limits switches the limits off).")
    backed_up = tell_backup(db, backup_to)
    print(f"\nProject database: {db} ({size_text(db.stat().st_size)})")
    print(f"Text stored: {size_text(stats['raw_bytes'])}, compressed to {size_text(stats['stored_bytes'])} "
          f"({stats['ratio']}x)")
    print("Job folder unchanged: not checked (it can't be reached)" if not reachable else
          "Job folder unchanged: yes" if not changed else
          f"WARNING: {len(changed)} files in the job folder changed during the run (not by the analyzer): {changed[:5]}")
    tell_missing(missing)
    if runner.incremental:
        print("Since the last run: " + (", ".join(f"{n:,} {k}" for k, n in runner.changes.items()) or "nothing changed")
              + (" (`kb.py whats-new` shows what)" if runner.changes else ""))
    if user:
        tell_user_knowledge(user)
    return 0 if backed_up and not runner.stop_reason else 1


def integrity_problem(db: Path) -> str | None:
    """None when the database passes SQLite's quick_check (or doesn't exist yet), else what the check said. Every run
    checks before writing, so a database damaged by something outside SQLite's control (a failing disk) is never
    added to: committed work is never half-written by a crash or a power cut (write-ahead log), so this is the only
    way it can be damaged."""
    if not db.exists():
        return None
    import sqlite3

    try:
        con = sqlite3.connect(projectdb.readonly_uri(db), uri=True, timeout=60)
        try:
            found = con.execute("PRAGMA quick_check").fetchone()[0]
        finally:
            con.close()
    except sqlite3.DatabaseError as error:
        return str(error)
    return None if found == "ok" else str(found)[:300]


def cmd_update(args) -> int:
    """`analyze.py update --project NAME`: `run` on the job folder read last time; only what changed is read."""
    db = _db_path(args)
    if not db:
        return 1
    con = projectdb.connect(db, read_newer=True)
    try:
        source = con.execute("SELECT value FROM meta WHERE key = 'source_root'").fetchone()
    finally:
        con.close()
    if not source or not source[0]:
        print("This job has never been read: use `run <job folder>` first.")
        return 1
    args.source = source[0]
    print(f"Updating from {args.source}")
    code = cmd_run(args)
    if code != 0:
        return code
    # Then the scanned PDF pages, when asked for: a missing plug-in or job folder is said, and the update still ends
    # well.
    if getattr(args, "thorough_pdfs", 0):
        try:
            take_run_lock(db)
        except RunLocked as other:
            print(BUSY_MESSAGE.format(process=other))
        else:
            try:
                _read_pdfs(db, argparse.Namespace(project=getattr(args, "project", None), minutes=args.thorough_pdfs,
                                                  max_pages=40, list=False, again=None, ai=False,
                                                  no_intel=getattr(args, "no_intel", False),
                                                  verbose=getattr(args, "verbose", False)), from_update=True)
            finally:
                release_run_lock(db)
    # Then what's new in the job's linked Outlook folders, when Outlook is open; when it isn't, the mail waits for
    # the next update and this one still ends well. A reading that failed otherwise is the update's failure too, so a
    # scheduled update shows it.
    from analyzer import outlook

    _write_reader_list(outlook)
    if outlook.links_of(db):
        print("Reading the job's linked Outlook folders...", flush=True)
        try:
            take_run_lock(db)
        except RunLocked as other:
            print(BUSY_MESSAGE.format(process=other))
            return 0
        try:
            return _sync_outlook(db, args, outlook, closed_ok=True)
        finally:
            release_run_lock(db)
    return 0


SCHEDULE_PREFIX = "Project Analyzer update - "


def schedule_command(db: Path) -> str:
    """The command the daily task runs: `update` for the database, with pythonw so no window opens (the run's log is
    in the database)."""
    exe = Path(sys.executable)
    quiet = exe.with_name("pythonw.exe")
    return f'"{quiet if quiet.exists() else exe}" "{REPO / "analyze.py"}" update --db "{db}"'


def logon_task_xml(command: str, arguments: str, user: str, delay_minutes: int) -> str:
    """The Task Scheduler definition for `schedule --at-logon`: run `command arguments` when `user` signs in, after
    `delay_minutes`, at below-normal priority (7: the process and its disk reads both yield to what the user does),
    never a second copy while one runs, on battery too, with no time limit (a big day's update may take an hour). Only
    while signed in (an interactive token), with the user's own rights."""
    from xml.sax.saxutils import escape

    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Project Analyzer: read the job's new and changed files after signing in.</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>{escape(user)}</UserId><Delay>PT{int(delay_minutes)}M</Delay></LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><UserId>{escape(user)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{escape(command)}</Command><Arguments>{escape(arguments)}</Arguments></Exec>
  </Actions>
</Task>
"""


def cmd_schedule(args) -> int:
    """`analyze.py schedule --project NAME [--at HH:MM | --at-logon [--delay M]] [--remove]`: a Windows Task Scheduler
    task running `update` for the job daily or at each sign-in (schtasks; logon_task_xml), or with --remove its
    removal."""
    db = _db_path(args)
    if not db:
        return 1
    name = SCHEDULE_PREFIX + db.stem
    if args.remove:
        done = subprocess.run(["schtasks", "/Delete", "/F", "/TN", name], capture_output=True, text=True)
        print(f"Removed the daily update {name!r}." if done.returncode == 0 else
              f"Could not remove {name!r}: {(done.stderr or done.stdout).strip()}")
        return done.returncode
    if args.at_logon:
        exe = Path(sys.executable)
        quiet = exe.with_name("pythonw.exe")
        user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip("\\")
        xml = logon_task_xml(str(quiet if quiet.exists() else exe), f'"{REPO / "analyze.py"}" update --db "{db}"', user,
                             args.delay)
        definition = Path(readonly.temp_root()) / "logon-task.xml"
        definition.write_text(xml, encoding="utf-16")
        try:
            done = subprocess.run(["schtasks", "/Create", "/F", "/TN", name, "/XML", str(definition)],
                                  capture_output=True, text=True)
        finally:
            definition.unlink(missing_ok=True)
        if done.returncode != 0:
            print(f"Could not create the task: {(done.stderr or done.stdout).strip()}")
            return done.returncode
        print(f"Each time you sign in to Windows, {args.delay} minutes after, {name!r} reads the job's new and changed "
              "files at below-normal priority. Remove it with `analyze.py schedule --remove`, or in Task Scheduler.")
        return 0
    at = args.at
    if not (len(at) == 5 and at[2] == ":" and at[:2].isdigit() and at[3:].isdigit() and int(at[:2]) < 24
            and int(at[3:]) < 60):
        print("--at takes a time of day like 02:00.")
        return 1
    command = schedule_command(db)
    done = subprocess.run(["schtasks", "/Create", "/F", "/SC", "DAILY", "/TN", name, "/TR", command, "/ST", at],
                          capture_output=True, text=True)
    if done.returncode != 0:
        print(f"Could not create the task: {(done.stderr or done.stdout).strip()}")
        return done.returncode
    print(f"Every day at {at}, {name!r} runs: {command}\nIt runs while you are signed in to Windows. Remove it with "
          "`analyze.py schedule --remove`, or in Task Scheduler.")
    return 0


def stale_schedules(listing: str, exists=os.path.exists) -> list[str]:
    """One line for each Project Analyzer task (named SCHEDULE_PREFIX...) in `listing` whose Python or analyze.py
    isn't there any more (`exists` says), with the `schedule` command that makes it again.

    `listing` is what `schtasks /Query /XML ONE` prints: every task of the user's Task Scheduler in one <Tasks>
    document, each <Task> after a comment with its name (<!-- \\Project Analyzer update - elm-street-drainage -->). A
    task holds the Python and the analyze.py it was made with, so a Python upgraded into a new folder, or Project
    Analyzer moved, leaves it failing at every start without a word."""
    import re
    import xml.etree.ElementTree as ET

    space = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
    lines = []
    for name, body in re.findall(r"<!--\s*\\?(.*?)\s*-->\s*(<Task\b.*?</Task>)", listing, re.S):
        if not name.startswith(SCHEDULE_PREFIX):
            continue
        try:
            task = ET.fromstring(body)
        except ET.ParseError:
            continue
        # The program is one path, quoted (a daily task, schtasks /TR) or not (a sign-in task, logon_task_xml).
        program = (task.findtext(f".//{space}Exec/{space}Command") or "").strip().strip('"')
        arguments = task.findtext(f".//{space}Exec/{space}Arguments") or ""
        # Words as Windows splits them: "C:\Tools\project analyzer\analyze.py" is one.
        words = [quoted or plain for quoted, plain in re.findall(r'"([^"]*)"|(\S+)', arguments)]
        if not program:
            continue
        script = next((w for w in words if w.lower().endswith("analyze.py")), None)
        missing = [w for w in (program, script) if w and not exists(w)]
        if not missing:
            continue
        db = words[words.index("--db") + 1] if "--db" in words[:-1] else None
        start = task.findtext(f".//{space}CalendarTrigger/{space}StartBoundary") or ""
        when = ("--at-logon" if task.find(f".//{space}LogonTrigger") is not None else
                f"--at {start[11:16]}" if len(start) >= 16 else "--at HH:MM")
        target = f'--db "{db}"' if db else "--project NAME"
        again = f"python analyze.py schedule {target} {when}"
        lines.append(f"{name!r} runs {' and '.join(missing)}, which isn't there any more (Python upgraded, or Project "
                     f"Analyzer moved?), so it fails each time. Make it again: {again}")
    return lines


def schedule_notes() -> list[str]:
    """stale_schedules for this user's Task Scheduler ([] when it can't be asked, or not on Windows). One quick call
    to schtasks, which only reads."""
    if os.name != "nt":
        return []
    try:
        done = subprocess.run(["schtasks", "/Query", "/XML", "ONE"], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    # Anything but a real answer (a test's stand-in for subprocess.run, say) is no reason for `check` to fail.
    output = getattr(done, "stdout", None)
    if getattr(done, "returncode", 1) != 0 or not isinstance(output, bytes) \
            or SCHEDULE_PREFIX.encode("ascii") not in output:
        return []
    try:
        listing = done.stdout.decode("utf-8")
    except UnicodeDecodeError:
        listing = done.stdout.decode("oem", "replace")   # the console's code page, for a path with accents
    return stale_schedules(listing)


def checking_progress():
    """The closing check that the job folder is unchanged (readonly.changed_files), said as it goes: a line when it
    starts and "job folder check: N of M files (P%)" at most every 15 seconds, which the window's bar follows
    (actions.progress_text). On a network drive each file is a round trip, so the check takes minutes."""
    said = {"at": 0.0}
    log = logging.getLogger("analyzer")
    log.info("Checking that the job folder is unchanged (sizes and dates only; nothing is opened)...")

    def progress(done: int, total: int) -> None:
        """readonly.changed_files' callback: a progress line, at most every 15 seconds."""
        if time.monotonic() - said["at"] >= 15:
            said["at"] = time.monotonic()
            log.info("job folder check: %d of %d files (%.0f%%)", done, total, 100 * done / max(total, 1))
    return progress


def tell_backup(db: Path, backup_to: Path | None) -> bool:
    """Make a backup of the database (backups.make), print where it went; False when it failed."""
    # Said first: a big database takes a minute or more to copy and check, and nothing else shows meanwhile.
    print(f"\nBacking up the database ({size_text(db.stat().st_size)})...", flush=True)
    try:
        made = backups.make(db, backup_to)
    except backups.BackupError as error:
        print(f"\nWARNING: no backup made: {error}")
        return False
    print(f"\nBackup: {made['path']} ({size_text(made['bytes'])}; the last {backups.KEEP} are kept)")
    if made["other"]:
        print(f"        also {made['other']}")
    if made["other_error"]:
        print(f"WARNING: the copy to {backup_to} failed: {made['other_error']}")
    con = projectdb.connect(db)
    try:
        con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('last_backup', ?)",
                    (f"{projectdb.js_now()} {made['path']}",))
        con.commit()
    finally:
        con.close()
    return True


def cmd_stop(args) -> int:
    """`analyze.py stop --project NAME`: ask the run on this job to stop, as Ctrl+C does (it notices within 30 s)."""
    db = _db_path(args)
    if not db:
        return 1
    stop_request_file(db).write_text("stop\n", encoding="utf-8")
    print(f"Asked the run on {db.name} to stop: it finishes the files in progress (a mailbox or archive stops at its "
          "next message or member) within about a minute. Run the same `run` command again to go on.")
    return 0


def cmd_backup(args) -> int:
    """`analyze.py backup --project NAME [--backup-to DIR]`: make a checked backup now."""
    db = _db_path(args)
    if not db:
        return 1
    store = Store(db)
    try:
        if args.backup_to:
            store.set_meta("backup_to", str(Path(args.backup_to).resolve()))
        backup_to = Path(store.get_meta("backup_to")) if store.get_meta("backup_to") else None
    finally:
        store.close()
    return 0 if tell_backup(db, backup_to) else 1


def alone(command):
    """A command that mustn't run beside a run on the same job, nor beside another of these: it holds the job's run lock
    too, so each waits its turn and the window can see it. A new job's or a missing job's database is left to the
    command, which says why."""
    @functools.wraps(command)
    def guarded(args) -> int:
        """The command, run while holding the job's run lock: exit code 1 for a database inside the job's folder, 3
        when another command holds the lock."""
        if getattr(args, "all_jobs", False):
            return command(args)   # it goes through many jobs, and holds each one's lock in turn
        try:
            db = projectdb.locate(getattr(args, "project", None), getattr(args, "db", None), must_exist=False)
            # The lock goes next to the database, before the command guards the job's folders (protect_job).
            folder = readonly.job_folder_holding(db)
            if folder:
                print(INSIDE_JOB_MESSAGE.format(folder=folder))
                return 1
            take_run_lock(db)
        except ValueError:
            return command(args)
        except RunLocked as other:
            print(BUSY_MESSAGE.format(process=other))
            return 3
        try:
            return command(args)
        finally:
            release_run_lock(db)
    return guarded


# Said by every command given a database inside one of the job's folders (readonly.job_folder_holding).
INSIDE_JOB_MESSAGE = ("The database must not be inside the job's folder {folder}: Project Analyzer only reads that "
                      "folder, and a database there gets files written next to it. Move the database out of it and "
                      "give its new place with --db.")

# Said by every command that won't work on a job while something else does.
BUSY_MESSAGE = ("Another program is working on this job right now (process {process}), so this doesn't start. Try again "
                "when it has finished; `analyze.py status` shows it.")


def compact_room(db: Path, backup_to: Path | None = None) -> str | None:
    """Why there isn't room to compact `db`, in plain words, or None when there is. Compacting takes the database's
    size more than once over: the backup made first (in its backups folder, and `backup_to`), and VACUUM's copy of the
    whole database (built in the temporary folder, then written back through the database's -wal file, which SQLite
    says can take twice the database's size). Each drive must have its share free, plus a little to spare; a drive
    that can't be asked is left out. Running out halfway would leave the drive full, the job's included."""
    size = sum(p.stat().st_size for p in (db, db.with_name(db.name + "-wal")) if p.exists())
    import tempfile

    places = [backups.folder(db), Path(tempfile.gettempdir()), db.parent]
    if backup_to:
        places.append(backups.folder(db, backup_to))
    needed: dict[str, tuple[int, Path]] = {}
    for place in places:
        drive = (os.path.splitdrive(os.path.abspath(place))[0] or str(place)).lower()
        needed[drive] = (needed.get(drive, (0, place))[0] + size, needed.get(drive, (0, place))[1])
    for _drive, (bytes_needed, place) in needed.items():
        probe = place
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent   # a backups folder not made yet: its drive is asked through a folder that is there
        try:
            free = shutil.disk_usage(probe).free
        except OSError:
            continue
        if free < bytes_needed + 256 * 1024**2:
            return (f"Not compacted: compacting {db.name} ({size_text(size)}) needs about {size_text(bytes_needed)} free "
                    f"on the drive of {place} (for the backup made first and the copies compacting makes), and it has "
                    f"{size_text(free)}. Make room there, then try again.")
    return None


@alone
def cmd_compact(args) -> int:
    """`analyze.py compact --project NAME`: give back the space of text that was replaced or removed (a checked
    backup first, then SQLite's VACUUM). Refused while a run on the job is going."""
    db = _db_path(args)
    if not db:
        return 1
    store = Store(db)
    try:
        backup_to = Path(store.get_meta("backup_to")) if store.get_meta("backup_to") else None
    finally:
        store.close()
    # No run can be going: compact holds the job's run lock (@alone). (It used to guess from the database's dates,
    # and refused after a killed run whenever an MCP had written a note in the last 10 minutes.)
    short = compact_room(db, backup_to)
    if short:
        print(short)
        return 1
    if not tell_backup(db, backup_to):
        return 1
    before = db.stat().st_size
    con = projectdb.connect(db)
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("VACUUM")
    except Exception as error:  # noqa: BLE001 - another program has the database open for writing
        print(f"Could not compact now: {error}. Close the programs using the job (MCPs, kb.py) and try again.")
        return 1
    finally:
        con.close()
    after = db.stat().st_size
    print(f"Compacted {db.name}: {size_text(before)} -> {size_text(after)}.")
    return 0


def cmd_restore(args) -> int:
    """`analyze.py restore --project NAME [--backup N]`: list the backups, and put one back (asking first)."""
    db = _db_path(args, must_exist=False)
    if not db:
        return 1
    backup_to = None
    if db.exists():
        # A damaged database (the usual reason to restore) may not open: its second backup place is then unknown,
        # and the backups beside it are listed.
        try:
            store = Store(db)
            try:
                backup_to = Path(store.get_meta("backup_to")) if store.get_meta("backup_to") else None
            finally:
                store.close()
        except Exception as error:  # noqa: BLE001 - sqlite3.DatabaseError and the like: restoring is the cure
            print(f"{db.name} can't be opened ({error}); listing the backups next to it.")
    found = backups.copies(db)[::-1] + (backups.copies(db, backup_to)[::-1] if backup_to else [])
    if not found:
        print(f"No backups of {db.name} in {backups.folder(db)}" + (f" or {backups.folder(db, backup_to)}"
                                                                     if backup_to else ""))
        return 1
    print(f"Backups of {db.name}, newest first:")
    for n, path in enumerate(found, 1):
        check = "" if args.no_check else f", check: {backups.check(path)}"
        print(f"  {n}. {path}  ({size_text(path.stat().st_size)}{check})", flush=True)
    choice = args.backup
    if choice is None:
        if not interactive():
            print("Give --backup N to restore one.")
            return 0
        try:
            answer = input("Number to restore (Enter to cancel): ").strip()
        except EOFError:
            answer = ""
        if not answer.isdigit():
            return 0
        choice = int(answer)
    if not 1 <= choice <= len(found):
        print(f"There is no backup {choice}.")
        return 1
    if not args.yes and interactive() and not _yes(f"Replace {db.name} with backup {choice}? The current one is "
                                                     "kept beside it. Close the analyzer, Civil 3D MCP and TBC MCP "
                                                     "first."):
        return 0
    # Only here, not for the list: checking the backups of a big job takes minutes, and a run needn't wait for that.
    try:
        take_run_lock(db)
    except RunLocked as other:
        print(BUSY_MESSAGE.format(process=other))
        return 3
    try:
        kept = backups.restore(db, found[choice - 1])
    except backups.BackupError as error:
        print(f"Not restored: {error}")
        return 1
    finally:
        release_run_lock(db)
    print(f"Restored {found[choice - 1].name}. The database it replaced is kept as {kept.name}.")
    return 0


def read_user_knowledge(store: Store, db: Path, workers: int = 4, max_depth: int = 6) -> dict:
    """Read the job's User Knowledge folder (projectdb.user_knowledge_dir; created when missing) into `store`.

    The folder is protected against writes like the job folder, read with a Runner in user-knowledge mode (new and
    changed documents read, removed ones removed from the database), and its contents counted. Returns {"folder",
    "documents", "read", "not_read", "interrupted"}; "not_read" lists (path, status) of documents without text.
    """
    folder = projectdb.user_knowledge_dir(db)
    folder.mkdir(parents=True, exist_ok=True)
    runner = Runner(folder, store, workers=workers, max_depth=max_depth, user_knowledge=True)
    runner.run()
    rows = store.query(f"SELECT path, status, chars FROM files WHERE depth = 0 AND {projectdb.user_files_only()} "
                       "ORDER BY path")
    not_read = [(r["path"][len(projectdb.USER_PREFIX):], r["status"]) for r in rows
                if r["status"] not in ("done", "partial", "duplicate") or (r["status"] != "duplicate" and not r["chars"])]
    return {"folder": str(folder), "documents": len(rows), "read": len(rows) - len(not_read), "not_read": not_read,
            "interrupted": runner.interrupted}


def tell_user_knowledge(summary: dict) -> None:
    """Print what read_user_knowledge found."""
    print(f"\nUser knowledge: {summary['documents']} document{'s' if summary['documents'] != 1 else ''} in "
          f"{summary['folder']}" + (f", {summary['read']} read" if summary["documents"] else
                                    " (empty: put guidelines, requirements and standards for this job here)"))
    for path, status in summary["not_read"][:15]:
        print(f"  - not read: {path} ({status})")


@alone
def cmd_outlook(args) -> int:
    """`analyze.py outlook --project NAME [--folder "Inbox/..."] DROP`: read the messages saved from one Outlook folder
    into the job's database, then delete them from DROP (analyzer/outlook.py). `--list` shows the job's Outlook
    folders, `--unlink FOLDER` drops one. Holds the job's run lock (@alone): it writes the emails and rebuilds the
    connections, so it never runs beside a run on the job. Afterwards the Outlook reader's job list is brought up to
    date (outlook.write_reader_list), so Claude can read a folder as soon as it's linked, and no longer once unlinked."""
    from analyzer import outlook

    try:
        return _cmd_outlook(args, outlook)
    finally:
        _write_reader_list(outlook)


def _write_reader_list(outlook) -> None:
    """Bring the Outlook reader's job list up to date; a failure is said, and the reading goes on."""
    try:
        outlook.write_reader_list()
    except OSError as error:
        print(f"Note: the list of job folders the Outlook reader may read for Claude couldn't be written ({error}). "
              "Until it is, Claude reads the list as it was.")


def _cmd_outlook(args, outlook) -> int:
    """cmd_outlook's work."""
    if args.all_jobs:
        return _outlook_all_jobs(args, outlook)
    if args.sync:
        db = _db_path(args)
        if not db:
            return 1
        return 1 if _sync_outlook(db, args, outlook) else 0
    if args.link:
        db = _db_path(args)
        if not db:
            return 1
        store = Store(db, args.project)
        try:
            shown = outlook.link_folder(store, args.link, subfolders=False if args.only_this_folder else True)
        except outlook.OutlookError as error:
            print(error)
            return 1
        finally:
            store.close()
        if outlook.folder_key(shown) != outlook.folder_key(args.link):
            print(f"{args.link} is already part of this job: it is inside {shown}, whose subfolders are read with it.")
        else:
            print(f"Linked the Outlook folder {shown} to this job"
                  + (" (without its subfolders)." if args.only_this_folder else
                     ", with its subfolders: each is a part of the job, and one made later is read too.")
                  + " Its new mail is read whenever this job's Outlook folders are read, and by each update while "
                    "Outlook is open.")
        if args.link_only:
            _warn_unknown_folder(outlook, shown)
            return 0
        print("Reading it now...", flush=True)
        return _sync_outlook(db, args, outlook, closed_ok=True)
    if args.list or args.unlink:
        db = _db_path(args)
        if not db:
            return 1
        store = Store(db, args.project)
        try:
            if args.unlink:
                found = outlook.unlink_folder(store, args.unlink)
                print(f"Unlinked {args.unlink} from this job (its emails stay in the database)." if found else
                      f"{args.unlink} isn't linked to this job.")
            links = outlook.linked_folders(store)
            single = outlook.alone(store)
            parts = outlook.job_parts(store) if args.list else []
        finally:
            store.close()
        print("Outlook folders of this job: " + ("; ".join(
            f"{link}{' (without its subfolders)' if outlook.folder_key(link) in single else ''}" for link in links)
            if links else "none yet"))
        _print_parts(parts)
        return 0
    if not args.drop:
        print("Name the drop folder: the folder the messages were saved in.")
        return 1
    db = _db_path(args, must_exist=False)
    if not db:
        return 1
    drop = Path(args.drop).resolve()
    if readonly.inside(db, REPO) or readonly.inside(drop, REPO):
        print(f"The database and the drop folder must stay outside the analyzer's own folder ({REPO}), so no job data "
              "ever ends up in its Git repository.")
        return 1
    problem = integrity_problem(db)
    if problem:
        print(f"The job's database is damaged ({problem}); nothing was added. `analyze.py restore` puts a backup back.")
        return 1
    store = Store(db, args.project)
    setup_logging(store, args.verbose)
    protect_job(store)
    try:
        try:
            result = outlook.import_folder(store, args.folder, drop, args.max_depth)
        except outlook.OutlookError as error:
            print(error)
            return 1
        dropped = store.drop_layout_pictures()
        if (result["added"] or dropped) and not args.no_intel:
            print("Rebuilding the automatic connections so the new emails join their threads and story lines "
                  "(about as long as after a run; --no-intel leaves it to the next run)...")
            Intel(store).build()
    finally:
        store.close()
    shown = result["folder"][len(projectdb.OUTLOOK_PREFIX):]
    print(f"Outlook folder {shown}: {result['added']} emails added, {result['already']} already in the database"
          + (f", {result['attachments']} attachments read" if result["attachments"] else "")
          + (f", {result['signature_pictures']} signature pictures not read" if result["signature_pictures"] else "")
          + (f"; {dropped} old signature pictures forgotten" if dropped else "") + ".")
    for name, why in result["failed"]:
        print(f"  - not read, left in the drop folder: {name} ({why})")
    if result["added"] and args.no_intel:
        print("The connections (threads, story lines, checks) take them in on the next run or `analyze.py intel`.")
    return 1 if result["failed"] else 0


# _sync_outlook's answer when Outlook isn't open (or can't be read): `outlook --sync` exits 1 with it all the same.
OUTLOOK_CLOSED = 2


def _print_parts(parts: list[dict]) -> None:
    """The job's Outlook mail part by part (outlook.job_parts): how much, when, who writes, what it's about."""
    linked = None
    for part in parts:
        if part["linked"] != linked:
            linked = part["linked"]
            print(f"\n{linked}")
        when = (f", {part['first']} to {part['last']}" if part["first"] and part["first"] != part["last"]
                else f", {part['first']}" if part["first"] else "")
        print(f"  {part['part']}: {part['emails']:,} email{'s' if part['emails'] != 1 else ''}{when}")
        if part["senders"]:
            print("      mostly from " + ", ".join(f"{name} ({n})" for name, n in part["senders"]))
        if part["about"]:
            print("      about " + ", ".join(f"{name} ({n})" for name, n in part["about"]))


def _warn_unknown_folder(outlook, folder: str) -> None:
    """Say so when Outlook is open and has no folder by that name (a typing slip); say nothing when it can't be asked."""
    try:
        known = {outlook.folder_key(f["path"]) for f in outlook.outlook_folders()}
    except outlook.OutlookError:
        return
    if outlook.folder_key(folder) not in known:
        print(f"Note: Outlook has no folder {folder} just now. Check the name on the Outlook reader's \"Outlook's "
              "folders\" page; until it's there, nothing is read from it.")


def _sync_outlook(db: Path, args, outlook, closed_ok: bool = False) -> int:
    """Read what's new in the job's linked Outlook folders (outlook.sync_job), then rebuild the connections when mail
    came. Outlook not open, or the reader plug-in not set up, is said plainly: with `closed_ok` (an update) it's no
    failure, the mail waits. Anything else that goes wrong is said too and returns 1, also from an update, so a
    scheduled update that couldn't read the mail shows as failed."""
    problem = integrity_problem(db)
    if problem:
        print(f"The job's database is damaged ({problem}); nothing was read. `analyze.py restore` puts a backup back.")
        return 1
    newer = newer_version(db)
    if newer:
        print(projectdb.newer_message(db, newer))
        return 1
    store = Store(db, getattr(args, "project", None))
    setup_logging(store, getattr(args, "verbose", False))
    protect_job(store)
    try:
        if not outlook.linked_folders(store):
            print("No Outlook folder is linked to this job yet: match one to it first.")
            return 0 if closed_ok else 1
        try:
            results = outlook.sync_job(store, max_depth=getattr(args, "max_depth", 6))
        except outlook.OutlookClosed as error:
            print(f"Outlook mail not read: {error}")
            return 0 if closed_ok else OUTLOOK_CLOSED
        except outlook.OutlookError as error:
            print(f"Outlook mail not read: {error}")
            return 0 if closed_ok and str(error) == outlook.NO_READER else 1
        except Exception as error:  # noqa: BLE001 - said plainly; the run before it stays done
            logging.getLogger("analyzer").exception("reading the Outlook folders failed")
            print(f"Outlook mail not read: {type(error).__name__}: {str(error)[:300]}")
            return 1
        added = sum(r["added"] for r in results)
        moved = sum(r.get("moved", 0) for r in results)
        for result in results:
            # As linked ("//Shared Projects/Inbox/Elm St" keeps its mailbox), not as the row's path; a subfolder
            # by its part ("... > Crew data").
            shown = result.get("linked") or result["folder"][len(projectdb.OUTLOOK_PREFIX):].replace("\\", "/")
            shown += f" > {result['part']}" if result.get("part") else ""
            if result.get("missing"):
                print(f"Note: Outlook has no folder {shown} just now. Check the name on the Outlook reader's "
                      "\"Outlook's folders\" page; until it's there, nothing is read from it.")
                continue
            print(f"Outlook folder {shown}: {result['added']} new emails, {result['already']} already in the job"
                  + (f", {result['attachments']} attachments read" if result["attachments"] else "")
                  + (f"; {len(result['failed'])} couldn't be read" if result["failed"] else "") + ".")
            for name, why in result["failed"]:
                print(f"  - not read: {name} ({why})")
            if result.get("moved"):
                print(f"  {result['moved']} filed here from another part of the job since the last reading: they "
                      "count in this part now.")
            if result.get("older"):
                print(f"  {result['older']:,} older messages in it weren't read: the reader reads back only as far "
                      "as its day limit (the bulk first import takes older mail).")
        if added and not getattr(args, "no_intel", False):
            store.drop_layout_pictures()
            print("Rebuilding the automatic connections so the new emails join their threads and story lines...")
            Intel(store).build()
        if (added or moved) and len(results) > 1:
            print("\nThe job's Outlook mail, part by part:")
            _print_parts(outlook.job_parts(store))
    finally:
        store.close()
    return 0


def cmd_pdfs(args) -> int:
    """`analyze.py pdfs`: read the job's scanned PDF pages thoroughly, through the PDF reader plug-in
    (analyzer/thorough.py), under the job's run lock."""
    db = _db_path(args)
    if not db:
        return 1
    try:
        take_run_lock(db)
    except RunLocked as other:
        print(BUSY_MESSAGE.format(process=other))
        return 1
    try:
        return _read_pdfs(db, args)
    finally:
        release_run_lock(db)


def _read_pdfs(db: Path, args, from_update: bool = False) -> int:
    """The work of `pdfs` (and of `update --thorough-pdfs`), the run lock held. A missing plug-in or job folder is said
    plainly; from an update that's no failure."""
    from analyzer import thorough
    from analyzer.pipeline import stop_requested

    problem = integrity_problem(db)
    if problem:
        print(f"The job's database is damaged ({problem}); nothing was read. `analyze.py restore` puts a backup back.")
        return 1
    newer = newer_version(db)
    if newer:
        print(projectdb.newer_message(db, newer))
        return 1
    store = Store(db, getattr(args, "project", None))
    setup_logging(store, getattr(args, "verbose", False))
    protect_job(store)
    stop_request_file(db).unlink(missing_ok=True)   # an old request isn't meant for this
    try:
        source = store.get_meta("source_root")
        if not source or not Path(long_path(source)).is_dir():
            print(f"The job folder {source or '(none yet)'} isn't on this computer just now, so its PDFs can't be read."
                  + ("" if source else " Read the job first (`analyze.py run`)."))
            return 0 if from_update else 1
        if args.again:
            wanted = args.again.lower()
            found = [r for r in thorough.job_pdfs(store) if wanted in r["path"].lower()]
            if not found:
                print(f"No PDF of the job has {args.again!r} in its name or path.")
                return 1
            for row in found:
                store.query("DELETE FROM props WHERE file_id = ? AND key LIKE ?", (row["id"], thorough.DONE_KEY + ".%"))
            store.commit()
            print(f"{len(found)} PDF{'s' if len(found) != 1 else ''} will be read again: "
                  + ", ".join(r["name"] for r in found[:5]) + ("..." if len(found) > 5 else ""))
        try:
            command = thorough.reader_command()
        except thorough.ThoroughError as error:
            print(error)
            return 0 if from_update else 1
        result = thorough.run(store, args.minutes, args.max_pages, command, say=lambda line: print(line, flush=True),
                              stop=lambda: stop_requested(db), read=not args.list, ai=getattr(args, "ai", False))
        if result["sorted"]:
            print(f"Sorted the pages of {result['sorted']:,} PDFs.")
        if args.list:
            ready, waiting = thorough.queue(store, args.max_pages)
            print(f"{len(ready):,} PDFs with scanned pages to read ({sum(len(r['pages']) for r in ready):,} pages), "
                  "fewest pages first:")
            for row in ready[:40]:
                print(f"  {len(row['pages']):>4}  {row['path']}")
            if len(ready) > 40:
                print(f"  ... and {len(ready) - 40:,} more")
            if waiting:
                print(f"{len(waiting):,} wait for --max-pages 0 (more than {args.max_pages} scanned pages each, "
                      f"{sum(len(r['pages']) for r in waiting):,} pages in all).")
            return 0
        print(f"Read {result['read']:,} PDF{'s' if result['read'] != 1 else ''} thoroughly ({result['pages']:,} "
              f"pages); {result['doubts']:,} place{'s' if result['doubts'] != 1 else ''} with a number the readers "
              "didn't agree on, in a check worth a look for each PDF.")
        for name, why in result["skipped"]:
            print(f"  not read: {name}: {why}")
        if result["left"] or result["waiting"]:
            print(f"Still to read: {result['left']:,} PDFs ({result['left_pages']:,} scanned pages)"
                  + (f", and {result['waiting']:,} longer ones ({result['waiting_pages']:,} pages) that wait for "
                     "--max-pages 0" if result["waiting"] else "") + ". Run `pdfs` again to go on.")
        if result["read"] and not getattr(args, "no_intel", False):
            print("Rebuilding the automatic connections with the new text...", flush=True)
            Intel(store).build()
    finally:
        store.close()
    return 0


def _outlook_all_jobs(args, outlook) -> int:
    """`outlook --all-jobs --list` (every job's linked folders) or `--all-jobs --sync` (read them all, each job in
    turn under its own run lock; one being read by something else waits for next time)."""
    jobs = outlook.jobs_with_links()
    if args.list:
        if not jobs:
            print("No Outlook folder is linked to any job yet: match one to a job first.")
        for db, links in jobs:
            print(f"{db.stem}: {'; '.join(links)}")
        return 0
    if not args.sync:
        print("For every job, say what to do: read their linked Outlook folders, or list them.")
        return 1
    if not jobs:
        print("No Outlook folder is linked to any job yet: match one to a job first.")
        return 0
    try:
        outlook.mail_source()
    except outlook.OutlookError as error:
        print(error)
        return 1
    failed = 0
    for db, _links in jobs:
        print(f"--- {db.stem}", flush=True)
        try:
            take_run_lock(db)
        except RunLocked as other:
            print(BUSY_MESSAGE.format(process=other))
            failed += 1
            continue
        try:
            code = _sync_outlook(db, args, outlook)
        finally:
            release_run_lock(db)
        if code == OUTLOOK_CLOSED:
            return 1   # the next jobs would say the same
        failed += bool(code)
    return 1 if failed else 0


@alone
def cmd_knowledge(args) -> int:
    """`analyze.py knowledge --project NAME`: read only the job's User Knowledge folder (also without a job folder).
    Holds the job's run lock (@alone), as a run does: both write the same files rows."""
    db = _db_path(args, must_exist=False)
    if not db:
        return 1
    if readonly.inside(db, REPO):
        print(f"Databases must stay outside the analyzer's own folder ({REPO}), so no job data ever ends up in its Git "
              "repository.")
        return 1
    store = Store(db, args.project)
    setup_logging(store, args.verbose)
    protect_job(store)
    try:
        summary = read_user_knowledge(store, db, args.workers, args.max_depth)
    finally:
        store.close()
    tell_user_knowledge(summary)
    return 0


# --- copies of another folder, and references that point at it --------------------------------------------------------


def ask_copy_status(store: Store, args) -> None:
    """The files are usually copies of a project folder from somewhere else, so references inside them point there.
    Ask once (or take --original / --not-a-copy), and remember the answer for resumed runs.

    Order of precedence: --not-a-copy; --original DIR [...]; an answer saved by an earlier run; asking at the console
    ("Are they copies? [Y/n]", then "Where was the original folder?"); with nobody to ask, "assumed to be a copy".
    Saves meta 'copy_status' and 'original_roots' (JSON list of folders, also protected against writes).
    """
    originals = [o.strip() for o in (getattr(args, "original", None) or []) if o.strip()]
    if getattr(args, "not_a_copy", False):
        status, originals = "not a copy (the user said so)", []
    elif originals:
        status = "a copy of " + "; ".join(originals) + " (the user said so)"
    elif store.get_meta("copy_status"):
        return
    else:
        answer = None
        if interactive():
            print("\nThe files in this folder are treated as COPIES of a project folder from somewhere else, so")
            print("references inside them (xrefs, links, paths) may point to the original location.")
            answer = _ask("Are they copies? [Y/n] ")
        if answer is not None and answer.lower().startswith("n"):
            status, originals = "not a copy (the user said so)", []
        elif answer is not None:
            where = _ask("Where was the original folder? e.g. P:\\Jobs\\1234 Elm St (several: separate with ;) "
                         "[Enter = unknown, work it out]: ") or ""
            originals = [w.strip().strip('"') for w in where.split(";") if w.strip()]
            status = ("a copy of " + "; ".join(originals) if originals else
                      "a copy (the user confirmed); original location worked out from the files")
        else:
            status = "assumed to be a copy (not confirmed); original location worked out from the files"
            print("Note: treating these files as copies. Use --original <folder> to say where they came from, "
                  "or --not-a-copy.")
    store.set_meta("copy_status", status)
    store.set_meta("original_roots", json.dumps(originals))


def _ask(prompt: str) -> str | None:
    """The user's answer, or None when nobody can answer (no keyboard, input closed)."""
    try:
        return input(prompt).strip()
    except (EOFError, OSError):
        return None


def resolve_references(store: Store) -> dict:
    """Resolve every reference between files (meta 'source_root' and 'original_roots'). Returns the summary of
    references.Resolver.run. Also called by selftest.py."""
    originals = json.loads(store.get_meta("original_roots", "[]") or "[]")
    return resolve_all(store, store.get_meta("source_root", ""), originals)


def tell_missing(missing: list[dict], limit: int = 15) -> None:
    """Print the referenced files that couldn't be found (references.missing_targets), at most `limit`."""
    if not missing:
        print("References between files: every referenced file was found in the folder.")
        return
    print(f"\n{len(missing)} referenced file{'s' if len(missing) != 1 else ''} could not be found in the folder:")
    for g in missing[:limit]:
        where = f"  (expected at {g['expected']})" if g["expected"] else ""
        print(f"  - {g['original']}{where}, referenced by {len(g['by'])} file{'s' if len(g['by']) != 1 else ''}, "
              f"e.g. {g['by'][0]['path']}")
    if len(missing) > limit:
        print(f"  ... {len(missing) - limit} more")
    print("Details: `analyze.py report --to <folder>` writes REFERENCES.md and relink_map.csv.")


@alone
def cmd_references(args) -> int:
    """`analyze.py references`: re-resolve references (optionally with a new answer about the original folder).
    Holds the job's run lock (@alone): a run resolves them too, and rewrites the rows this changes."""
    store = _open(args)
    if not store:
        return 1
    try:
        if args.original or args.not_a_copy:
            ask_copy_status(store, args)
        summary = resolve_references(store)
        missing = missing_targets(store)
    finally:
        store.close()
    roots = summary.pop("roots")
    print("Original location(s): " + ("; ".join(f"{o} -> {c or '(top folder)'}" for o, c in roots) or "none known"))
    print("References: " + ", ".join(f"{k} {v:,}" for k, v in summary.items()))
    tell_missing(missing)
    return 0


def cmd_status(args) -> int:
    """`analyze.py status`: job folder, last run, files per status, database size and compression, latest log."""
    store = _open(args)
    if not store:
        return 1
    try:
        # A file no longer in the job folder (props `gone`) keeps its status and what was read, but it isn't waiting,
        # failed or anything else any more: it is counted on its own line, as removed.
        gone = "id IN (SELECT file_id FROM props WHERE key = 'gone')"
        rows = store.query(f"SELECT status, COUNT(*) n FROM files WHERE depth = 0 AND {projectdb.job_files_only()} "
                           f"AND NOT {gone} GROUP BY status")
        removed = store.query(f"SELECT COUNT(*) n FROM files WHERE depth = 0 AND {projectdb.job_files_only()} "
                              f"AND {gone}")[0]["n"]
        inner = store.query(f"SELECT COUNT(*) n FROM files WHERE depth > 0 AND {projectdb.job_files_only()}")[0]["n"]
        stats = projectdb.text_stats(store.db)
        print(f"Project: {store.get_meta('project_name', '?')}  ({store.path}, {size_text(store.path.stat().st_size)})")
        if store.get_meta("source_root"):
            unchanged = store.get_meta("source_unchanged", "")
            print(f"Job folder: {store.get_meta('source_root')}  (" + (
                "unchanged during the last run" if unchanged == "yes" else
                "not checked yet" if not unchanged else
                f"during the last run, {unchanged[0].lower()}{unchanged[1:]}, not by Project Analyzer") + ")")
            for folder in projectdb.job_folders(store.get_meta("job_folders")):
                print(f"Also the job's folder {folder['name']}: {folder['path']}")
            # last_run_finished moves only when a run finishes, so an earlier one means the last run was stopped.
            started, finished = store.get_meta("last_run_started") or "", store.get_meta("last_run_finished") or ""
            print(f"Last run: {started} -> {finished if finished >= started else 'running or stopped'}"
                  + (f" (the last one that finished: {finished})" if finished and finished < started else ""))
        else:
            print("Job folder: not analysed yet (analyze.py run <job folder> --project NAME)")
        user = store.query(f"SELECT COUNT(*) n FROM files WHERE depth = 0 AND {projectdb.user_files_only()}")[0]["n"]
        print(f"User knowledge: {user:,} documents in {projectdb.user_knowledge_dir(store.path)} "
              f"(read {store.get_meta('user_knowledge_read', 'never')})")
        for r in rows:
            print(f"  {r['status']:10} {r['n']:>10,}")
        if removed:
            print(f"  {'gone':10} {removed:>10,}")
        print(f"  files found inside other files: {inner:,}")
        print(f"Text: {stats['files']:,} files, {size_text(stats['raw_bytes'])} stored as "
              f"{size_text(stats['stored_bytes'])} ({stats['ratio']}x)")
        thorough_done = store.query("SELECT COUNT(*) n FROM props WHERE key = 'pdf_crosscheck.sha256'")[0]["n"]
        if thorough_done or store.query("SELECT 1 FROM props WHERE key = 'pdf_pages.sha256' LIMIT 1"):
            from analyzer import thorough

            ready, _waiting = thorough.queue(store, 0)
            print(f"Scanned PDF pages read thoroughly: {thorough_done:,} PDFs; "
                  f"{sum(len(r['pages']) for r in ready):,} pages in {len(ready):,} PDFs still to read (`pdfs`)")
        failed = store.query(f"SELECT kind, COUNT(*) n, MIN(error) error, MIN(path) path FROM files WHERE status = "
                             f"'failed' AND {projectdb.job_files_only()} AND NOT {gone} GROUP BY kind ORDER BY n DESC "
                             "LIMIT 6")
        if failed:
            print("Failed, by kind (one file and its reason each):")
            for r in failed:
                print(f"  {r['kind'] or '?':10} {r['n']:>8,}  {r['path']}: {(r['error'] or '')[:300]}")
        here = backups.copies(store.path)
        far = Path(store.get_meta("backup_to")) if store.get_meta("backup_to") else None
        print(f"Backups: {len(here)} in {backups.folder(store.path)} ({size_text(backups.size(here))})"
              + (f"; newest {here[-1].name}" if here else "")
              + (f"; also {len(backups.copies(store.path, far))} in {backups.folder(store.path, far)}" if far else ""))
        if store.get_meta("last_stop_reason"):
            print(f"Last stopped by itself: {store.get_meta('last_stop_reason')}")
        for r in reversed(store.query("SELECT time, level, message FROM log ORDER BY rowid DESC LIMIT 5")):
            print(f"  {r['time'][:19]} {r['level']}: {r['message'][:150]}")
    finally:
        store.close()
    return 0


def cmd_report(args) -> int:
    """`analyze.py report --to DIR`: write every report into DIR (nothing else is kept on disk)."""
    store = _open(args)
    if not store:
        return 1
    to = Path(args.to)
    if readonly.is_protected(to):
        print("Reports can't go inside the job folder: Project Analyzer only reads it.")
        store.close()
        return 1
    if readonly.network_location(to):
        print(f"Reports can't go on a network drive ({readonly.network_location(to)}): Project Analyzer never writes "
              "to one. Write them on this computer, then copy them there yourself.")
        store.close()
        return 1
    try:
        written = write_all(store, to)
    finally:
        store.close()
    print(f"{len(written)} files written to {to}; start with {to / 'REPORT.md'} and {to / 'OVERVIEW.md'}")
    return 0


@alone
def cmd_intel(args) -> int:
    """`analyze.py intel`: re-resolve references, rebuild the automatic connections and print their counts."""
    store = _open(args)
    if not store:
        return 1
    setup_logging(store)
    try:
        resolve_references(store)
        stats = Intel(store).build()
    finally:
        store.close()
    print(f"{stats['entities']:,} people/organizations/places/references, {stats['events']:,} timeline events, "
          f"{stats['threads']:,} email threads, {stats['version_groups']:,} documents with versions")
    print(f"{stats['stories']:,} story lines, {stats['edges']:,} connections, {stats['checks']:,} checks "
          f"({stats['checks_high']:,} need attention)")
    return 0


def cmd_find(args) -> int:
    """`analyze.py find QUERY...`: everything the automatic connections know about a name."""
    store = _open(args)
    if not store:
        return 1
    try:
        if not store.get_meta("intel_built"):
            print("Run `analyze.py intel` first.")
            return 1
        results = find_entities(store, " ".join(args.query))
    finally:
        store.close()
    if not results:
        print("Nothing found.")
        return 1
    for r in results[: args.limit]:
        print(f"\n{r['name']}  [{r['type']}]  {r['files']} files, {r['first_date'] or '?'} to {r['last_date'] or '?'}")
        others = [a for a in r["aliases"] if a != r["name"]]
        if others:
            print(f"  also written: {', '.join(others[:15])}")
        for f in r["file_list"][:40]:
            when = (f["doc_date"] or f["mtime"] or "")[:10] or "?"
            print(f"  {when:10}  {f['path']}")
        if len(r["file_list"]) > 40:
            print(f"  ... {len(r['file_list']) - 40} more")
        for t in r["threads"][:10]:
            print(f"  thread: {t['title']} ({t['messages']} messages, {t['first_date']} to {t['last_date']})")
    return 0


def cmd_verify_source(args) -> int:
    """`analyze.py verify-source`: re-hash every file of the job folder against the recorded SHA-256."""
    store = _open(args)
    if not store:
        return 1
    try:
        source = Path(store.get_meta("source_root") or "")
        if not source.exists():
            print(f"The job folder isn't reachable: {source}")
            return 1
        changed = readonly.rehash(store, source, lambda i, n: print(f"  {i:,} of {n:,} checked..."))
        store.set_meta("source_unchanged", "yes (verified by re-hash)" if not changed
                       else f"{len(changed)} files changed: " + "; ".join(changed[:20]))
    finally:
        store.close()
    if changed:
        print(f"{len(changed)} files differ from when they were read:")
        for c in changed[:50]:
            print(f"  - {c}")
        return 1
    print("Every file in the job folder is exactly as it was when it was read.")
    return 0


def show_place(path: str, source: str | None, folders: list[dict], user_root: str | None) -> str | None:
    r"""Where a top-level file (its stored path) is on this computer, for `show`: in the job folder, in one of the
    job's other folders, or in its User Knowledge folder; None for an email read from Outlook or a folder not known.

    >>> show_place("CAD\\Site.dwg", "D:\\Job", [], None)
    'D:\\Job\\CAD\\Site.dwg'
    >>> show_place("<job folder: Survey>\\CP.dwg", "D:\\Job", [{"name": "Survey", "path": "P:\\Survey"}], None)
    'P:\\Survey\\CP.dwg'
    >>> show_place("<user knowledge>\\Guide.pdf", "D:\\Job", [], "C:\\Knowledge\\elm\\User Knowledge")
    'C:\\Knowledge\\elm\\User Knowledge\\Guide.pdf'
    >>> show_place("<outlook>\\Inbox", "D:\\Job", [], None), show_place("<user knowledge>\\Guide.pdf", "D:\\Job", [], None)
    (None, None)
    """
    if path.startswith(projectdb.USER_PREFIX):
        return ntpath.join(user_root, path[len(projectdb.USER_PREFIX):]) if user_root else None
    return projectdb.on_disk(path, source, folders)


def cmd_show(args) -> int:
    """`analyze.py show FILE`: render a drawing, PDF page or photo as a temporary PNG and print its path."""
    store = _open(args)
    if not store:
        return 1
    try:
        row = (store.query("SELECT * FROM files WHERE id = ?", (args.file,)) or
               store.query("SELECT * FROM files WHERE path = ?", (args.file,)))
        source = store.get_meta("source_root")
        folders = projectdb.job_folders(store.get_meta("job_folders"))
        user_root = store.get_meta("user_knowledge_root")
    finally:
        store.close()
    if not row:
        print(f"Unknown file: {args.file}")
        return 1
    row = row[0]
    if row["depth"]:
        print("That file is inside another file; open its container instead: " + row["path"].split("::")[0])
        return 1
    # Where the file is on this computer: the job folder, one of the job's other folders (--also) or its User
    # Knowledge folder. (source_root + path alone failed for the last two.) An email read from Outlook is on no drive.
    place = show_place(row["path"], source, folders, user_root)
    if not place:
        print("That file isn't on a drive of this computer (an email read from Outlook, or a folder of the job that "
              f"isn't known here): {row['path']}")
        return 1
    show_dir = readonly.temp_base() / "show"
    shutil.rmtree(show_dir, ignore_errors=True)
    show_dir.mkdir(parents=True)
    copy = show_dir / ("source" + row["ext"])
    shutil.copyfile(long_path(Path(place)), copy)
    picture = show_dir / f"{Path(row['name']).stem}.png"
    try:
        if row["kind"] == "cad" and tools.available("oda"):
            # Every layout, as plotted, with the xrefs and the Civil 3D objects (render.py, drawings.py).
            from analyzer import drawings, render

            dxf = copy if row["ext"] == ".dxf" else drawings.convert(copy, show_dir / "convert")[0]
            original = long_path(Path(place))
            made, missing = render.drawing_pngs(dxf, show_dir, Path(row["name"]).stem,
                                                [args.layout] if args.layout else None, Path(original).parent)
            shutil.rmtree(show_dir / "convert", ignore_errors=True)
            for path in made:
                print(path)
            for gone in missing:
                print(f"left out (xref): {gone}")
            if not made:
                print("Nothing to draw: this drawing's layouts are empty.")
            return 0 if made else 1
        if row["kind"] == "cad":
            tools.run("cadcraft", ["convert", str(copy), str(picture), "--view", "extents"], timeout=600, cwd=str(show_dir))
        elif row["kind"] == "pdf":
            import pdfplumber

            with pdfplumber.open(str(copy)) as pdf:
                pdf.pages[max(args.page, 1) - 1].to_image(resolution=150).save(str(picture))
        elif row["kind"] == "image":
            from PIL import Image

            with Image.open(copy) as img:
                img = img.convert("RGB")
                img.thumbnail((2000, 2000))
                img.save(picture)
        else:
            print(f"`show` renders drawings, PDFs and photos; this is a {row['kind']} file (`kb.py read` shows its text).")
            return 1
    finally:
        copy.unlink(missing_ok=True)
    print(picture)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Every command and option (the self-test checks each can be reached from the window, analyzer/actions.py)."""
    parser = argparse.ArgumentParser(description=f"Project Analyzer {__version__}")
    parser.add_argument("--version", action="version", version=f"Project Analyzer {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def job(p, help_db="the project database file (instead of --project)"):
        """Give the command `p` the options that pick the job's database: --project NAME, or --db PATH (with its own
        help text where the database means something else)."""
        p.add_argument("--project", help="the job's name (its database is in the shared folder)")
        p.add_argument("--db", help=help_db)

    p = sub.add_parser("check", help="check that every reader is installed")
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("install", help="install what check finds missing, asking you before each one")
    p.set_defaults(fn=cmd_install)
    p = sub.add_parser("claude", help="add Project Analyzer to the Claude app and Claude Code (its connector)")
    p.add_argument("--remove", action="store_true", help="take it away again")
    p.set_defaults(fn=cmd_claude)
    p = sub.add_parser("plugins", help="the plug-ins: list, install, setup, on, off, remove, claude")
    p.add_argument("verb", choices=("list", "install", "setup", "on", "off", "remove", "claude"))
    p.add_argument("target", nargs="?", help="install: the plug-in's folder; otherwise the plug-in's name")
    p.add_argument("--link", action="store_true", help="install: use the folder where it is (a developer's checkout)")
    p.add_argument("--yes", action="store_true", help="setup: install its packages without asking")
    p.add_argument("--remove", action="store_true", help="claude: take its connector away again")
    p.set_defaults(fn=cmd_plugins)
    p = sub.add_parser("survey", help="count the files and estimate the run time (reads nothing but names and sizes)")
    p.add_argument("source")
    p.add_argument("--workers", type=int, default=memory.default_workers())
    p.set_defaults(fn=cmd_survey)

    def run_options(p):
        """Give the command `p` the options of a run that reads the job folder (`run` and `update` share them)."""
        p.add_argument("--workers", type=int, default=memory.default_workers(),
                       help=f"files processed at once (default {memory.default_workers()} on this PC)")
        p.add_argument("--max-depth", type=int, default=6, help="how deep to open files inside files (default 6)")
        p.add_argument("--verbose", action="store_true")
        p.add_argument("--no-intel", action="store_true", help="don't rebuild the automatic connections at the end")
        p.add_argument("--original", action="append",
                       help="where the files were copied from, e.g. P:\\Jobs\\1234 (repeat for several); skips the "
                            "question")
        p.add_argument("--not-a-copy", action="store_true", help="the files aren't copies; skips the question")
        p.add_argument("--retry-failed", action="store_true", help="read failed and partial files again")
        p.add_argument("--reread", action="append", metavar="KIND",
                       help="read the files of this kind (e.g. sheet, cad, pdf) again though unchanged, after a reader "
                            "got better (repeat for several; an interrupted run goes on with the rest)")
        p.add_argument("--skip", action="append", metavar="FOLDER",
                       help="leave this folder of the job folder out (relative, e.g. \"Office\\Old projects\"); "
                            "remembered")
        p.add_argument("--later", action="append", metavar="KIND",
                       help="leave files of this kind (e.g. cad) pending for a later run (repeat for several)")
        p.add_argument("--max-copy-gb", type=float, default=10,
                       help="at most this many GB of files copied to the temporary folder at once (default 10)")
        p.add_argument("--no-limits", action="store_true", help="don't stop by itself on low disk space, failures...")
        p.add_argument("--backup-to", help="also keep the backups in this folder (another drive), remembered")
        p.add_argument("--no-restart", action="store_true", help="don't start the run again by itself after a crash")
        p.add_argument("--download-online-files", action="store_true",
                       help="also read files kept only online (OneDrive): they are downloaded")
        p.add_argument("--also", action="append", metavar="FOLDER",
                       help="another folder of the same job, read with the job folder (repeat for several); remembered")
        p.add_argument("--remove-folder", action="append", metavar="NAME",
                       help="stop reading one of the job's other folders (its files' knowledge stays, marked removed)")
        p.add_argument("--moved", action="store_true",
                       help="the job folder moved here (needed while the old one is still there)")

    p = sub.add_parser("run", help="read everything into the job's database; rerun the same command to resume")
    p.add_argument("source")
    job(p)
    run_options(p)
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("update", help="read only what changed since the last run (new, changed, removed files)")
    job(p)
    run_options(p)
    p.add_argument("--thorough-pdfs", type=float, default=0, metavar="MINUTES",
                   help="then read scanned PDF pages thoroughly for up to this many minutes (`pdfs`; default 0: no)")
    p.set_defaults(fn=cmd_update)
    p = sub.add_parser("schedule", help="run `update` for the job every day (Windows Task Scheduler)")
    job(p)
    p.add_argument("--at", default="02:00", help="time of day, HH:MM (default 02:00)")
    p.add_argument("--at-logon", action="store_true",
                   help="run each time you sign in to Windows instead, at below-normal priority")
    p.add_argument("--delay", type=int, default=5, help="with --at-logon: minutes after signing in (default 5)")
    p.add_argument("--remove", action="store_true", help="remove the daily update")
    p.set_defaults(fn=cmd_schedule)
    p = sub.add_parser("stop", help="ask the run on this job to stop (as Ctrl+C), from another window")
    job(p)
    p.set_defaults(fn=cmd_stop)
    p = sub.add_parser("backup", help="make a checked backup of the database now")
    job(p)
    p.add_argument("--backup-to", help="also keep the backups in this folder (another drive), remembered")
    p.set_defaults(fn=cmd_backup)
    p = sub.add_parser("compact", help="give back the space of replaced text (a backup first)")
    job(p)
    p.set_defaults(fn=cmd_compact)
    p = sub.add_parser("restore", help="list the backups and put one back")
    job(p)
    p.add_argument("--backup", type=int, help="the number of the backup to put back (from the list)")
    p.add_argument("--yes", action="store_true", help="don't ask before replacing the database")
    p.add_argument("--no-check", action="store_true",
                   help="list the backups without checking each one (it takes minutes per backup on a big job; the one "
                        "put back is always checked first)")
    p.set_defaults(fn=cmd_restore)
    p = sub.add_parser("outlook", help="Outlook folders matched to jobs: link one, read what's new in them, or read "
                                       "emails saved from one into the job")
    job(p)
    p.add_argument("drop", nargs="?", help="the folder messages were saved in (.eml, .msg): the bulk first import")
    p.add_argument("--link", metavar="FOLDER", help="link an Outlook folder to the job, e.g. \"Inbox/Projects/1234 Elm "
                                                    "St\", with its subfolders (one folder goes with one job), and read "
                                                    "it at once")
    p.add_argument("--link-only", action="store_true", help="with --link: link it, but read it later")
    p.add_argument("--only-this-folder", action="store_true", help="with --link: without its subfolders")
    p.add_argument("--sync", action="store_true", help="read what's new in the job's linked folders from Outlook (it must "
                                                       "be open; the Outlook Classic Reader plug-in reads it)")
    p.add_argument("--all-jobs", action="store_true", help="with --sync or --list: every job with a linked folder")
    p.add_argument("--folder", help="the Outlook folder they came from, e.g. \"Inbox/Projects/1234 Elm St\" (remembered "
                                    "for the job; may be left out when the job has only one)")
    p.add_argument("--list", action="store_true", help="list the job's Outlook folders")
    p.add_argument("--unlink", metavar="FOLDER", help="drop an Outlook folder from the job (its emails stay)")
    p.add_argument("--no-intel", action="store_true", help="don't rebuild the automatic connections at the end")
    p.add_argument("--max-depth", type=int, default=6, help="how deep to open files inside files (default 6)")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(fn=cmd_outlook)
    p = sub.add_parser("knowledge", help="read only the job's User Knowledge folder (the user's own documents)")
    job(p)
    p.add_argument("--workers", type=int, default=memory.default_workers(),
                   help=f"files processed at once (default {memory.default_workers()} on this PC)")
    p.add_argument("--max-depth", type=int, default=6, help="how deep to open files inside files (default 6)")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(fn=cmd_knowledge)
    p = sub.add_parser("references", help="re-check references between files (xrefs, links, paths)")
    job(p)
    p.add_argument("--original", action="append", help="where the files were copied from (repeat for several)")
    p.add_argument("--not-a-copy", action="store_true")
    p.set_defaults(fn=cmd_references)
    p = sub.add_parser("pdfs", help="read the job's scanned PDF pages thoroughly, with every OCR engine (PDF Crosscheck)")
    job(p)
    p.add_argument("--minutes", type=float, default=60, help="read for at most this long (default 60), then stop")
    p.add_argument("--max-pages", type=int, default=40,
                   help="leave PDFs with more scanned pages than this for later (default 40; 0: no limit)")
    p.add_argument("--list", action="store_true", help="only sort the pages and show what's waiting")
    p.add_argument("--ai", action="store_true",
                   help="use the plug-in's AI models too (EasyOCR, Docling, Florence-2): slower, they take every core")
    p.add_argument("--again", metavar="NAME", help="read this PDF again (a part of its name or path)")
    p.add_argument("--no-intel", action="store_true", help="don't rebuild the automatic connections at the end")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(fn=cmd_pdfs)
    p = sub.add_parser("intel", help="rebuild the automatic connections")
    job(p)
    p.set_defaults(fn=cmd_intel)
    p = sub.add_parser("find", help="everything found about a person, organization, place, RFI, sheet, structure...")
    job(p)
    p.add_argument("query", nargs="+")
    p.add_argument("--limit", type=int, default=5)
    p.set_defaults(fn=cmd_find)
    p = sub.add_parser("status", help="progress, database size, latest log lines")
    job(p)
    p.set_defaults(fn=cmd_status)
    p = sub.add_parser("report", help="write every report into a folder")
    job(p)
    p.add_argument("--to", required=True, help="the folder to write the reports into")
    p.set_defaults(fn=cmd_report)
    p = sub.add_parser("verify-source", help="prove the job folder is unchanged (re-hash every file)")
    job(p)
    p.set_defaults(fn=cmd_verify_source)
    p = sub.add_parser("show", help="render a drawing, PDF page or photo as a temporary picture")
    job(p)
    p.add_argument("file", help="a file id or path (kb.py next lists them)")
    p.add_argument("--page", type=int, default=1, help="PDF page (default 1)")
    p.add_argument("--layout", help="drawings: only this layout (default every layout, Model included)")
    p.set_defaults(fn=cmd_show)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse the command line (or `argv`) and run the chosen command; returns its exit code."""
    args = build_parser().parse_args(argv)
    if NOT_INSTALLED and args.fn not in (cmd_check, cmd_install, cmd_claude, cmd_plugins):
        print(f"Project Analyzer isn't fully installed yet ({NOT_INSTALLED}). `python analyze.py install` installs what's "
              "missing.")
        return 1
    if args.fn in (cmd_run, cmd_update) and not args.no_restart and os.environ.get(CHILD_VARIABLE) != "1":
        return supervise(list(sys.argv[1:] if argv is None else argv))
    if os.environ.get(CHILD_VARIABLE) == "1":
        try:
            code = args.fn(args)
        except Exception:  # noqa: BLE001 - reported, then the supervisor starts the run again
            import traceback

            traceback.print_exc()
            return CRASHED
        # Tell the supervisor this exit was meant (see supervise): any exit without it is a crash.
        if os.environ.get(EXIT_FILE_VARIABLE):
            Path(os.environ[EXIT_FILE_VARIABLE]).write_text(str(code), encoding="utf-8")
        return code
    try:
        return args.fn(args)
    except Exception as error:  # noqa: BLE001 - only a newer or a damaged database is answered here
        if "readonly" in str(error):
            print("This job's database was written by a newer suite tool: it can be read, but only an updated Project "
                  "Analyzer can change it. Update Project Analyzer.")
            return 1
        if damaged_error(error):
            print(DAMAGED_MESSAGE.format(problem=error))
            return 3
        raise


CHILD_VARIABLE = "PROJECT_ANALYZER_SUPERVISED"
# The file where a supervised run writes its exit code when it ends on purpose (done, stopped, a limit, a problem it
# explains). Exit codes alone can't tell: a run ended from outside (Task Manager, taskkill) exits 1, and a fatal error
# inside a library (abort) exits 3, the same as deliberate exits.
EXIT_FILE_VARIABLE = "PROJECT_ANALYZER_EXIT_FILE"
CRASHED = 70
MAX_RESTARTS = 5
RESTART_WAIT = 60


def supervise(argv: list[str]) -> int:
    """`run` and `update` go on by themselves after a crash: the run is started as a child process, and when it
    crashes (an error nothing caught, out of memory, a crash inside a converter, ended from outside), it is started
    again after RESTART_WAIT seconds, up to MAX_RESTARTS times. Nothing read is lost: a run resumes where it stopped. A
    run that ends on purpose (done, stopped with Ctrl+C or `analyze.py stop`, a safety limit, a problem it explains)
    says so in the file EXIT_FILE_VARIABLE names, and isn't started again; nor is one that couldn't start (argument
    errors, exit code 2). --no-restart runs it directly."""
    import tempfile

    exit_file = Path(tempfile.gettempdir()) / f"project-analyzer-exit-{os.getpid()}.txt"
    env = dict(os.environ, **{CHILD_VARIABLE: "1", EXIT_FILE_VARIABLE: str(exit_file)})
    command = [sys.executable, str(Path(__file__).resolve()), *argv]
    for attempt in range(MAX_RESTARTS + 1):
        exit_file.unlink(missing_ok=True)
        code = subprocess.call(command, env=env)
        meant = exit_file.is_file()
        exit_file.unlink(missing_ok=True)
        if meant or code == 2:
            return code
        if attempt == MAX_RESTARTS:
            print(f"\nThe run stopped unexpectedly {MAX_RESTARTS + 1} times (last exit code {code}); not starting it "
                  "again. Nothing read is lost: look at `analyze.py status`, then run the same command again.")
            return code
        print(f"\nThe run stopped unexpectedly (exit code {code}). Nothing read is lost; it goes on in {RESTART_WAIT} s "
              f"(restart {attempt + 1} of {MAX_RESTARTS}). Ctrl+C to cancel.", flush=True)
        time.sleep(RESTART_WAIT)
    return 1


if __name__ == "__main__":
    sys.exit(main())
