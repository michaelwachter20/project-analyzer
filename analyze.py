"""Project analyzer: open every file in a folder (or drive) and extract what it says, so it can all be read.

    python analyze.py survey  E:\\Project                       count what's there and estimate the run time
    python analyze.py run     E:\\Project --out D:\\Analysis     extract everything (stop with Ctrl+C, rerun to resume)
    python analyze.py status  --out D:\\Analysis                 progress so far
    python analyze.py report  --out D:\\Analysis                 rewrite REPORT.md and inventory.csv
    python analyze.py intel   --out D:\\Analysis                 rebuild the automatic connections (also runs after `run`)
    python analyze.py find    --out D:\\Analysis "J. Smith"      everything known about a person, place, RFI, sheet...
    python analyze.py check                                     check that every tool is installed
"""

from __future__ import annotations

import argparse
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
from analyzer.report import size_text, write_inventory, write_report
from analyzer.store import Store

# Rough seconds per file, for the survey's estimate only.
SECONDS_PER_FILE = {"word": 1.5, "pdf": 2.5, "sheet": 2.0, "cad": 4.0, "slides": 0.3, "visio": 0.3, "email": 0.3,
                    "mailbox": 30.0, "archive": 1.0, "image": 1.5, "text": 0.05, "media": 0.05, "noreader": 0.05,
                    "unknown": 0.1, "ignored": 0}
READ_MB_PER_SECOND = 80  # a typical USB 3 hard drive


def cmd_check(_args) -> int:
    ok = True
    for name, path in tools.TOOLS.items():
        found = path.exists()
        ok &= found
        print(f"{'OK     ' if found else 'MISSING'} {name:10} {path}")
    for module, purpose in (("extract_msg", ".msg emails"), ("pypff", ".pst/.ost mailboxes"), ("PIL", "image details")):
        try:
            __import__(module)
            print(f"OK      {module:10} ({purpose})")
        except ImportError:
            ok = False
            print(f"MISSING {module:10} ({purpose}): python -m pip install --user -r requirements.txt")
    return 0 if ok else 1


def cmd_survey(args) -> int:
    source = Path(args.source)
    if not source.exists():
        print(f"Not found: {source}")
        return 1
    kinds, sizes, exts = Counter(), Counter(), Counter()
    files = 0
    start = time.time()
    for dirpath, dirnames, filenames in os.walk(long_path(source), onerror=lambda e: print(f"  cannot read: {e}")):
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
    seconds = sum(SECONDS_PER_FILE.get(k, 0.5) * n for k, n in kinds.items()) / max(args.workers, 1) * 1.3
    seconds += total / (READ_MB_PER_SECOND * 1024**2)
    print(f"\nRough time for `run` with {args.workers} workers: {seconds / 3600:.1f} hours "
          "(scanned PDFs, big mailboxes and a slow drive make it longer).")
    print(f"Output will need roughly {size_text(total * 0.4)} free (text, previews, and files unpacked from archives/emails).")
    return 0


def cmd_run(args) -> int:
    source, out = Path(args.source), Path(args.out)
    if not source.exists():
        print(f"Not found: {source}")
        return 1
    if out.resolve().is_relative_to(source.resolve()):
        print("The output folder must not be inside the source (the source is never written to).")
        return 1
    setup_logging(out, args.verbose)
    runner = Runner(source, out, workers=args.workers, max_depth=args.max_depth)
    try:
        runner.run()
        if not args.no_intel and not runner.interrupted:
            Intel(runner.store, out).build()
    finally:
        write_inventory(runner.store, out)
        report = write_report(runner.store, out)
        runner.store.close()
    print(f"\nReport: {report}")
    if (out / "intel").exists():
        print(f"Connections: {out / 'intel'}")
    return 0


def _open_store(out: Path) -> Store | None:
    db = out / "analysis.db"
    if not db.exists():
        print(f"No analysis found in {out}")
        return None
    return Store(db)


def cmd_status(args) -> int:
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
    out = Path(args.out)
    store = _open_store(out)
    if not store:
        return 1
    write_inventory(store, out)
    print(write_report(store, out))
    store.close()
    return 0


def cmd_intel(args) -> int:
    out = Path(args.out)
    store = _open_store(out)
    if not store:
        return 1
    setup_logging(out)
    try:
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
            when = (f["doc_date"] or f["mtime"] or "")[:10] or "?"
            print(f"  {when:10}  {f['path']}")
        if len(r["file_list"]) > 40:
            print(f"  ... {len(r['file_list']) - 40} more")
        for t in r["threads"][:10]:
            print(f"  thread: {t['title']} ({t['messages']} messages, {t['first_date']} to {t['last_date']})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=f"Project analyzer {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check", help="check that the tools are installed")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("survey", help="count the files and estimate the run time (reads nothing but names and sizes)")
    p.add_argument("source")
    p.add_argument("--workers", type=int, default=4)
    p.set_defaults(fn=cmd_survey)

    p = sub.add_parser("run", help="extract everything; rerun the same command to resume")
    p.add_argument("source")
    p.add_argument("--out", required=True, help="output folder, on a different drive or folder than the source")
    p.add_argument("--workers", type=int, default=4, help="files processed at once (default 4)")
    p.add_argument("--max-depth", type=int, default=6, help="how deep to open files inside files (default 6)")
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--no-intel", action="store_true", help="don't rebuild the automatic connections at the end")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("intel", help="rebuild the automatic connections: people, places, references, timeline, "
                                     "threads, versions")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_intel)

    p = sub.add_parser("find", help="everything found about a person, organization, place, RFI, sheet, structure...")
    p.add_argument("--out", required=True)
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
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
