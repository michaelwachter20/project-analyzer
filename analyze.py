"""Project analyzer: open every file in a folder (or drive) and extract what it says, so it can all be read.

    python analyze.py survey  E:\\Project                       count what's there and estimate the run time
    python analyze.py run     E:\\Project --out D:\\Analysis     extract everything (stop with Ctrl+C, rerun to resume)
    python analyze.py status  --out D:\\Analysis                 progress so far
    python analyze.py report  --out D:\\Analysis                 rewrite REPORT.md and inventory.csv
    python analyze.py intel   --out D:\\Analysis                 rebuild the automatic connections (also runs after `run`)
    python analyze.py find    --out D:\\Analysis "J. Smith"      everything known about a person, place, RFI, sheet...
    python analyze.py references --out D:\\Analysis [--original P:\\Jobs\\1234]   re-check xrefs/links/paths, list missing
    python analyze.py check                                     check that every tool is installed

This is step 1 of the project analysis (step 2, reading and recording what was learned, is kb.py). It is the command
line only: the work is done in the analyzer package (pipeline.py extracts, references.py resolves references between
files, intel.py / insights.py build the automatic connections, report.py writes the reports, store.py keeps the state).

Commands and options
--------------------
check
    Lists each external program (WordCraft, PdfCraft, GridCraft, CADCraft, 7-Zip; paths in analyzer/tools.py) and the
    optional Python modules (extract_msg for .msg, pypff for .pst/.ost, PIL for image details) as OK or MISSING.
    Exit code 1 if anything is missing.
survey SOURCE [--workers N]
    Walks SOURCE reading only file names and sizes (nothing is opened or written) and prints counts and sizes per
    kind, the 25 most common extensions, a rough run time for N workers (default 4) and the output space needed.
run SOURCE --out OUT [--workers N] [--max-depth D] [--verbose] [--no-intel] [--original DIR ...] [--not-a-copy]
    Extracts every file of SOURCE into OUT (OUT\\files\\<xx>\\<id>\\content.txt, OUT\\analysis.db, OUT\\log.txt).
    The source is never written to. OUT must be outside SOURCE, and both must be outside this repository (so job data
    never lands in Git). Before extracting, asks once whether the files are a copy of a project folder from somewhere
    else and where the original was (see `ask_copy_status`); --original DIR (repeatable) or --not-a-copy answers
    without asking. Ctrl+C stops after the files in progress; running the same command again resumes, and on a
    rerun only new or changed files are processed. After a complete run: references between files are resolved
    (OUT\\intel\\REFERENCES.md, references.csv, relink_map.csv) and, unless --no-intel, the automatic connections are
    rebuilt (OUT\\intel\\). Always (even after Ctrl+C): OUT\\REPORT.md and OUT\\inventory.csv are rewritten and missing
    referenced files are listed on screen.
      --workers N    files processed at the same time (default 4)
      --max-depth D  how many levels of files inside files to open, e.g. a zip in an email in a mailbox (default 6)
      --verbose      more detail in the log (e.g. the traceback of each failure)
status --out OUT
    The analysed folder, last run start/finish, the number of top-level files per status, and how many files were
    found inside other files.
report --out OUT
    Rewrites OUT\\REPORT.md and OUT\\inventory.csv from the database (no files are read).
intel --out OUT
    Re-resolves references (so the latest answer about the original folder is used), then rebuilds the automatic
    connections (people, places, document references, timeline, threads, versions, stories, checks) and prints counts.
find --out OUT QUERY... [--limit N]
    Everything the automatic connections know about a person, organization, place, RFI, sheet, structure...: the
    names it is also written as, the files that mention it with dates, and email threads. Needs `intel` first.
    Shows at most N matches (default 5), 40 files and 10 threads each. Exit code 1 if nothing is found.
references --out OUT [--original DIR ...] [--not-a-copy]
    Re-resolves every reference between files and rewrites the reference reports, without extracting anything.
    With --original / --not-a-copy, first replaces the stored answer about where the files came from. Never asks.

Exit codes: 0 on success, 1 for a problem the message explains (folder not found, no analysis, missing tools...).

How to extend
-------------
Add a `cmd_<name>(args) -> int` function (open the database with `_open_store`, close it in a `finally`), and register
it in `main()` with `sub.add_parser(...)`, its arguments, and `p.set_defaults(fn=cmd_<name>)`. Describe it in the
command list at the top of this docstring.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

from analyzer import __version__, tools
from analyzer.intel import Intel
from analyzer.intel import find as find_entities
from analyzer.kinds import IGNORED_DIRS, kind_of
from analyzer.pipeline import Runner, long_path, setup_logging
from analyzer.references import missing_targets, resolve_all
from analyzer.references import write_reports as write_reference_reports
from analyzer.report import size_text, write_inventory, write_report
from analyzer.store import Store

# Rough seconds per file, for the survey's estimate only.
# (Mailboxes are slow because every message and attachment inside is extracted; 'cad' runs several CADCraft steps
# per drawing; plain text is quick to read, and media and unreadable files are only hashed.) Kinds not listed: 0.5 s.
SECONDS_PER_FILE = {"word": 1.5, "pdf": 2.5, "sheet": 2.0, "cad": 4.0, "slides": 0.3, "visio": 0.3, "email": 0.3,
                    "mailbox": 30.0, "archive": 1.0, "image": 1.5, "text": 0.05, "media": 0.05, "noreader": 0.05,
                    "unknown": 0.1, "ignored": 0}
READ_MB_PER_SECOND = 80  # a typical USB 3 hard drive


def cmd_check(_args) -> int:
    """`analyze.py check`: print OK / MISSING for each external program and optional Python module.

    Programs are checked by their expected path only (tools.TOOLS), not run. Returns 0 if everything is present,
    1 otherwise (the run still works without them, but those file types fail or are skipped).
    """
    ok = True
    for name, path in tools.TOOLS.items():
        found = path.exists()
        ok &= found
        print(f"{'OK     ' if found else 'MISSING'} {name:10} {path}")
    # Imported by name only to see whether they're installed; nothing from them is used here.
    for module, purpose in (("extract_msg", ".msg emails"), ("pypff", ".pst/.ost mailboxes"), ("PIL", "image details")):
        try:
            __import__(module)
            print(f"OK      {module:10} ({purpose})")
        except ImportError:
            ok = False
            print(f"MISSING {module:10} ({purpose}): python -m pip install --user -r requirements.txt")
    return 0 if ok else 1


def cmd_survey(args) -> int:
    """`analyze.py survey SOURCE`: count files by kind and size and estimate how long `run` would take.

    Reads only names and sizes (os.walk + os.stat); nothing is opened or written. The same folders are skipped as in
    a run (IGNORED_DIRS: recycle bin, System Volume Information...). Prints progress every 10,000 files.
    The estimate: sum of SECONDS_PER_FILE per file, divided by the number of workers, plus a 30% margin, plus the time
    to read every byte once at READ_MB_PER_SECOND. The output space estimate is 40% of the source size.
    Returns 1 if SOURCE doesn't exist, else 0.
    """
    source = Path(args.source)
    if not source.exists():
        print(f"Not found: {source}")
        return 1
    kinds, sizes, exts = Counter(), Counter(), Counter()
    files = 0
    start = time.time()
    # long_path: the \\?\ form, so folders deeper than Windows' 260-character limit are still listed.
    for dirpath, dirnames, filenames in os.walk(long_path(source), onerror=lambda e: print(f"  cannot read: {e}")):
        # Changing dirnames in place is how os.walk is told not to descend into those folders.
        dirnames[:] = [d for d in dirnames if d.lower() not in IGNORED_DIRS]
        for name in filenames:
            try:
                size = os.stat(os.path.join(dirpath, name)).st_size
            except OSError:
                continue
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
    # * 1.3: a 30% margin on top of the per-file times (the estimate is rough either way).
    seconds = sum(SECONDS_PER_FILE.get(k, 0.5) * n for k, n in kinds.items()) / max(args.workers, 1) * 1.3
    seconds += total / (READ_MB_PER_SECOND * 1024**2)
    print(f"\nRough time for `run` with {args.workers} workers: {seconds / 3600:.1f} hours "
          "(scanned PDFs, big mailboxes and a slow drive make it longer).")
    print(f"Output will need roughly {size_text(total * 0.4)} free (text, previews, and files unpacked from archives/emails).")
    return 0


def cmd_run(args) -> int:
    """`analyze.py run SOURCE --out OUT`: extract everything, then resolve references and build the connections.

    Refuses (returns 1) when SOURCE doesn't exist, OUT is inside SOURCE (the source is never written to), or either
    folder is inside this repository. Otherwise: sets up logging to OUT\\log.txt, asks or records whether the files
    are a copy (`ask_copy_status`), extracts (pipeline.Runner.run; resumable), and, if the run wasn't stopped with
    Ctrl+C, resolves references and (unless --no-intel) builds the automatic connections. The inventory and report
    are written in any case (`finally`), so even a stopped or crashed run leaves an up-to-date REPORT.md.
    Returns 0.
    """
    source, out = Path(args.source), Path(args.out)
    if not source.exists():
        print(f"Not found: {source}")
        return 1
    if out.resolve().is_relative_to(source.resolve()):
        print("The output folder must not be inside the source (the source is never written to).")
        return 1
    repo = Path(__file__).resolve().parent
    if out.resolve().is_relative_to(repo) or source.resolve().is_relative_to(repo):
        print(f"Project files and analysis output must stay outside the analyzer's own folder ({repo}), so no "
              "project data ever ends up in its Git repository. Choose a folder elsewhere, e.g. C:\\ProjectAnalysis\\<job>.")
        return 1
    setup_logging(out, args.verbose)
    runner = Runner(source, out, workers=args.workers, max_depth=args.max_depth)
    # Asked before the (possibly hours-long) extraction, so nobody has to wait at the keyboard for the question.
    ask_copy_status(runner.store, args)
    try:
        runner.run()
        # After Ctrl+C the analysis is incomplete: references and connections would be built on half the files,
        # so they wait for the run to be resumed and finished.
        if not runner.interrupted:
            resolve_references(runner.store, out)
        if not args.no_intel and not runner.interrupted:
            Intel(runner.store, out).build()
    finally:
        write_inventory(runner.store, out)
        report = write_report(runner.store, out)
        # Collected before closing the database; printed below. Uses the last saved reference statuses.
        missing = missing_targets(runner.store)
        runner.store.close()
    print(f"\nReport: {report}")
    if (out / "intel").exists():
        print(f"Connections: {out / 'intel'}")
    tell_missing(missing, out)
    return 0


# --- copies of another folder, and references that point at it --------------------------------------------------------


def ask_copy_status(store: Store, args) -> None:
    """The files are usually copies of a project folder from somewhere else, so references inside them point there.
    Ask once (or take --original / --not-a-copy), and remember the answer for resumed runs.

    args: the parsed command line; uses `original` (list of folders or None) and `not_a_copy` (bool) if present
          (getattr, so callers like selftest.py can pass a minimal Namespace).
    Order of precedence:
      1. --not-a-copy                      -> "not a copy (the user said so)", no original folders;
      2. --original DIR [...]              -> "a copy of DIR (the user said so)";
      3. an answer saved by an earlier run -> kept as is, nothing asked (return without writing);
      4. an interactive console            -> ask "Are they copies? [Y/n]" (Enter = yes) and, if yes, "Where was the
                                              original folder?" (several separated by ';', Enter = unknown);
      5. nobody to ask (no console, e.g. a scheduled task or input redirected) -> "assumed to be a copy (not
                                              confirmed)", with a note on screen.
    Side effects: saves meta 'copy_status' (the text shown in the reports and shared with the other tools) and
    'original_roots' (JSON list of the folders as typed, read by `resolve_references`).
    Note: once any answer (including the assumed one) is saved, later runs never ask again; use --original or
    --not-a-copy to change it. "Not a copy" only drops the user's folders: references.py still works out original
    locations from the files themselves.
    """
    originals = [o.strip() for o in (getattr(args, "original", None) or []) if o.strip()]
    if getattr(args, "not_a_copy", False):
        status, originals = "not a copy (the user said so)", []
    elif originals:
        status = "a copy of " + "; ".join(originals) + " (the user said so)"
    elif store.get_meta("copy_status"):
        return  # answered on an earlier run
    else:
        answer = None
        # Only ask when someone is at a keyboard; otherwise input() would block or fail.
        if sys.stdin.isatty():
            print("\nThe files in this folder are treated as COPIES of a project folder from somewhere else, so")
            print("references inside them (xrefs, links, paths) may point to the original location.")
            answer = _ask("Are they copies? [Y/n] ")
        if answer is not None and answer.lower().startswith("n"):
            status, originals = "not a copy (the user said so)", []
        elif answer is not None:
            where = _ask("Where was the original folder? e.g. P:\\Jobs\\1234 Elm St (several: separate with ;) "
                         "[Enter = unknown, work it out]: ") or ""
            # Quotes are stripped because Windows' "Copy as path" puts them around the folder.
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
    """The user's answer, or None when nobody can answer (no keyboard, input closed).

    The answer is stripped of surrounding spaces; pressing Enter gives ''.
    """
    try:
        return input(prompt).strip()
    except (EOFError, OSError):
        return None


def resolve_references(store: Store, out: Path) -> dict:
    """Resolve every reference between files and write the reference reports to OUT\\intel\\.

    Uses meta 'source' (the analysed folder) and 'original_roots' (the user's original folders, from
    `ask_copy_status`). Returns references.Resolver.run's summary: {"references": n, "<status>": n..., "roots": [...]}.
    Also called by selftest.py.
    """
    originals = json.loads(store.get_meta("original_roots", "[]") or "[]")
    summary = resolve_all(store, store.get_meta("source", ""), originals)
    write_reference_reports(store, out)
    return summary


def tell_missing(missing: list[dict], out: Path, limit: int = 15) -> None:
    """Print the referenced files that couldn't be found (from references.missing_targets), at most `limit` of them,
    each with its expected place, how many files refer to it and one example; then where the full list is."""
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
    print(f"Details: {out / 'intel' / 'REFERENCES.md'} (and relink_map.csv next to it)")


def cmd_references(args) -> int:
    """`analyze.py references --out OUT`: re-resolve references and rewrite the reference reports.

    With --original / --not-a-copy the stored copy status is replaced first; without them the stored answer is used
    and nothing is asked. Prints the original locations used, the counts per status and the missing files.
    Returns 1 if OUT has no analysis, else 0. The automatic connections aren't rebuilt (run `intel` for that).
    """
    out = Path(args.out)
    store = _open_store(out)
    if not store:
        return 1
    try:
        if args.original or args.not_a_copy:
            ask_copy_status(store, args)
        summary = resolve_references(store, out)
        missing = missing_targets(store)
    finally:
        store.close()
    # "roots" is printed on its own line; the rest of the summary is the counts.
    roots = summary.pop("roots")
    print("Original location(s): " + ("; ".join(f"{o} -> {c or '(top folder)'}" for o, c in roots) or "none known"))
    print("References: " + ", ".join(f"{k} {v:,}" for k, v in summary.items()))
    tell_missing(missing, out)
    return 0


def _open_store(out: Path) -> Store | None:
    """Open OUT\\analysis.db, or print "No analysis found" and return None when it doesn't exist (checked first, so
    a mistyped folder doesn't get an empty database created in it). The caller must close the store."""
    db = out / "analysis.db"
    if not db.exists():
        print(f"No analysis found in {out}")
        return None
    return Store(db)


def cmd_status(args) -> int:
    """`analyze.py status --out OUT`: the analysed folder, last run times, top-level files per status and the number
    of files found inside other files. Can be run while a `run` is in progress (the database allows a reader).
    Returns 1 if OUT has no analysis, else 0."""
    store = _open_store(Path(args.out))
    if not store:
        return 1
    rows = store.query("SELECT status, COUNT(*) n FROM files WHERE depth = 0 GROUP BY status")
    inner = store.query("SELECT COUNT(*) n FROM files WHERE depth > 0")[0]["n"]
    print(f"Source: {store.get_meta('source')}")
    print(f"Last run: {store.get_meta('last_started')} -> {store.get_meta('last_finished', 'running or stopped')}")
    for r in rows:
        print(f"  {r['status']:10} {r['n']:>10,}")
    print(f"  files found inside other files: {inner:,}")
    store.close()
    return 0


def cmd_report(args) -> int:
    """`analyze.py report --out OUT`: rewrite OUT\\inventory.csv and OUT\\REPORT.md from the database and print the
    report's path. Returns 1 if OUT has no analysis, else 0."""
    out = Path(args.out)
    store = _open_store(out)
    if not store:
        return 1
    write_inventory(store, out)
    print(write_report(store, out))
    store.close()
    return 0


def cmd_intel(args) -> int:
    """`analyze.py intel --out OUT`: re-resolve references, rebuild the automatic connections (OUT\\intel\\ and the
    intel_* tables) and print their counts. Returns 1 if OUT has no analysis, else 0."""
    out = Path(args.out)
    store = _open_store(out)
    if not store:
        return 1
    setup_logging(out)
    try:
        resolve_references(store, out)  # so connections and checks use the latest answer about the original folder
        stats = Intel(store, out).build()
    finally:
        store.close()
    print(f"{stats['entities']:,} people/organizations/places/references, {stats['events']:,} timeline events, "
          f"{stats['threads']:,} email threads, {stats['version_groups']:,} documents with versions")
    print(f"{stats['stories']:,} story lines, {stats['edges']:,} connections, {stats['checks']:,} checks "
          f"({stats['checks_high']:,} need attention)")
    print(f"Reports: {out / 'intel'}")
    return 0


def cmd_find(args) -> int:
    """`analyze.py find --out OUT QUERY...`: print everything the automatic connections know about a name.

    The query words are joined with spaces ('J. Smith', 'RFI 12', 'MH-3') and looked up with intel.find, which also
    matches the other ways a name is written. For each of at most --limit matches: name, type, number of files,
    date range, other spellings (15), files with dates (40) and email threads (10).
    Returns 1 if OUT has no analysis, `intel` hasn't been run, or nothing matched; else 0.
    """
    out = Path(args.out)
    store = _open_store(out)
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
            # The date inside the file if known, else its modified time; only the YYYY-MM-DD part.
            when = (f["doc_date"] or f["mtime"] or "")[:10] or "?"
            print(f"  {when:10}  {f['path']}")
        if len(r["file_list"]) > 40:
            print(f"  ... {len(r['file_list']) - 40} more")
        for t in r["threads"][:10]:
            print(f"  thread: {t['title']} ({t['messages']} messages, {t['first_date']} to {t['last_date']})")
    return 0


def main() -> int:
    """Parse the command line and run the chosen command; returns its exit code. See the module docstring for every
    command and option (the help texts below are what `analyze.py <command> --help` shows)."""
    parser = argparse.ArgumentParser(description=f"Project analyzer {__version__}")
    parser.add_argument("--version", action="version", version=f"Project Analyzer {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check", help="check that the tools are installed")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("survey", help="count the files and estimate the run time (reads nothing but names and sizes)")
    p.add_argument("source")
    # Only used for the time estimate here.
    p.add_argument("--workers", type=int, default=4)
    p.set_defaults(fn=cmd_survey)

    p = sub.add_parser("run", help="extract everything; rerun the same command to resume")
    p.add_argument("source")
    p.add_argument("--out", required=True, help="output folder, on a different drive or folder than the source")
    p.add_argument("--workers", type=int, default=4, help="files processed at once (default 4)")
    p.add_argument("--max-depth", type=int, default=6, help="how deep to open files inside files (default 6)")
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--no-intel", action="store_true", help="don't rebuild the automatic connections at the end")
    # action="append": --original can be given several times; args.original is then a list (None when not given).
    p.add_argument("--original", action="append",
                   help="where the files were copied from, e.g. P:\\Jobs\\1234 (repeat for several); skips the question")
    p.add_argument("--not-a-copy", action="store_true", help="the files aren't copies; skips the question")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("references", help="re-check references between files (xrefs, links, paths) and list missing files")
    p.add_argument("--out", required=True)
    p.add_argument("--original", action="append", help="where the files were copied from (repeat for several)")
    p.add_argument("--not-a-copy", action="store_true")
    p.set_defaults(fn=cmd_references)

    p = sub.add_parser("intel", help="rebuild the automatic connections: people, places, references, timeline, "
                                     "threads, versions")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_intel)

    p = sub.add_parser("find", help="everything found about a person, organization, place, RFI, sheet, structure...")
    p.add_argument("--out", required=True)
    # nargs="+": the query may be typed without quotes (find --out D:\A J. Smith).
    p.add_argument("query", nargs="+")
    p.add_argument("--limit", type=int, default=5)
    p.set_defaults(fn=cmd_find)

    p = sub.add_parser("status", help="show progress")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("report", help="rewrite REPORT.md and inventory.csv")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_report)

    args = parser.parse_args()
    # Each sub-parser stored its command function as `fn` (set_defaults above).
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
