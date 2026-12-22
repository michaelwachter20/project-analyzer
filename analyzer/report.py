"""REPORT.md (what was found, what couldn't be read) and inventory.csv (one row per file).

Where this sits in the pipeline
-------------------------------
Nothing is kept on disk by a run: these two files are written only on request (`kb.py report --to DIR`, together
with the other reports), into the folder the user names. They describe the EXTRACTION (what was read, what failed),
not what the files say: the meaning of the files is in the intel_* tables (automatic, see intel.py / insights.py)
and the facts table (checked facts, see knowledge.py / views.py).

What it reads
-------------
Only the project database (`Store`), never the job's files themselves:

    files   one row per file, on the source (depth 0) or found inside another file (depth 1+): path, kind, ext, size,
            mtime, status, summary, doc_date, author, chars, error, sha256, duplicate_of, id, root_id ...
    refs    references between files (xrefs, links, paths written in text), with the status references.py gave them
            (found, found by name, ambiguous, missing, support, ignored)
    meta    run information: source_root, first_started, last_run_started, last_run_finished, copy_status,
            source_unchanged

What it writes
--------------
    inventory.csv   one row per file (UTF-8 with BOM so Excel opens it with the right characters), sorted so each
                    top-level file is followed by what was inside it, with the reader that read it.
    REPORT.md       a human summary in Markdown: totals, a table per status and per file type, email senders,
                          document authors, top-level folders, every file that couldn't be read (or was read with
                          warnings), file types with no reader, files worth a look (possible fake redactions, drawings
                          with unread custom objects), references to missing files, and the largest files.

Design choices
--------------
- Everything is computed with SQL aggregates (COUNT/SUM/GROUP BY), so the report stays fast on jobs with hundreds of
  thousands of files.
- Long lists are capped (500 unreadable files, 300 warnings, 200 "worth a look", 50 missing references, 25 senders and
  authors, 40 folders, 20 largest files) to keep REPORT.md readable; inventory.csv always has everything.
- Sizes are shown in binary units (1 KB = 1024 bytes), matching what Windows Explorer shows.
- "Tokens" is estimated as characters / 4, the usual rough rule for English text with AI models; it only gives a feel
  for how much reading the extracted text represents.
- A file no longer in the job folder (props `gone`, or `moved_to` for the old place of a moved one) keeps its row and
  its text, but REPORT.md counts and lists only what is still there, as `analyze.py status` does, with one line saying
  how many are gone. inventory.csv has every row.

How to extend
-------------
- A new status: add it to STATUSES (the order rows appear in) and to the `meaning` dict in write_report(): one missing
  from STATUSES is left out of the "By status" table. Also consider adding a column to the "By type" table.
- A new "worth a look" marker: have the extract handler append a recognisable phrase to the file's summary
  (job.summary.append(...) in extract.py) and add a matching `summary LIKE '%...%'` to the `special` query.
- A new inventory column: add the `files` column name to `cols` in write_inventory().
"""

from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

from .projectdb import OUTLOOK_PREFIX, job_files_only, job_folders, on_drive_only, user_files_only

from .projectdb import text_stats
from .store import Store

# Every status a row in `files` can have (set by pipeline.py / store.py), in the order the "By status" table lists
# them: finished outcomes first, then the two that mean the run hasn't finished with the file yet.
STATUSES = ("done", "partial", "failed", "password", "no_reader", "duplicate", "ignored", "online", "pending",
            "running")


# SQL: the file is still where it was read from, and so is the file it was found inside. Without this a job whose old
# folders were cleaned out showed thousands of removed files as "not processed yet".
STILL_THERE = ("COALESCE(root_id, id) NOT IN (SELECT file_id FROM props WHERE key IN ('gone', 'moved_to'))")


def size_text(n: int | None) -> str:
    """A byte count as short human text, in binary units (1 KB = 1024 bytes).

    Args:
        n: size in bytes; None (size unknown, e.g. a file whose size wasn't recorded) counts as 0.

    Returns:
        Whole bytes below 1 KB, one decimal above: size_text(512) -> "512 B", size_text(1536) -> "1.5 KB",
        size_text(None) -> "0 B", size_text(3 * 1024**4) -> "3.0 TB". TB is the largest unit, so bigger sizes stay in
        TB ("2048.0 TB").

    Also used by analyze.py for its console messages.
    """
    n = n or 0
    for unit in ("B", "KB", "MB", "GB", "TB"):
        # Stop at the first unit where the number is below 1024, or at TB whatever the size.
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    # Never reached (the TB step always returns); kept as a safe fallback.
    return f"{n} B"


def _table(headers: list[str], rows: list[list]) -> str:
    """A Markdown (GitHub-flavoured) table as one string.

    Args:
        headers: the column titles.
        rows: one list of cell values per row; any value is converted with str().

    Returns:
        The table's lines joined with newlines, e.g. _table(["A", "B"], [[1, "x"]]) ->
        "| A | B |\\n|---|---|\\n| 1 | x |".

    A "|" inside a cell is escaped ("\\|") and a line break becomes a space, because either would break the table
    (file names, error messages and email subjects can contain both).
    """
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(str(c).replace("|", "\\|").replace("\n", " ") for c in row) + " |" for row in rows]
    return "\n".join(out)


def write_inventory(store: Store, out: Path) -> Path:
    """Write inventory.csv into `out`: one row per file in the database.

    Args:
        store: the open project database.
        out: the folder to write into.

    Returns:
        The path of the CSV written.

    Rows are ordered by root_id, depth, path: all files from the same top-level file stay together (the top-level
    file itself first, as it is the only depth-0 row of its root, then what was inside it, level by level). Note that
    root_id is a hash, so the top-level files themselves are not in alphabetical order.

    The file is written as UTF-8 with a BOM ("utf-8-sig") so Excel recognises the encoding and shows accented names
    correctly; newline="" lets the csv module write its own line endings, as the csv docs require. The file is
    overwritten every time (it is a snapshot of the database, never edited by hand).
    """
    path = out / "inventory.csv"
    rows = store.query("SELECT * FROM files ORDER BY root_id, depth, path")
    # The columns of `files` worth showing, most useful first; started/finished/root_id/parent_id/ctime are left out.
    cols = ["path", "depth", "kind", "ext", "size", "mtime", "status", "reader", "summary", "doc_date", "author",
            "chars", "error", "sha256", "duplicate_of", "id"]
    out.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(cols)
        for r in rows:
            writer.writerow([r[c] for c in cols])
    return path


def _outlook_parts(store: Store, folders: int) -> list[str]:
    """REPORT.md's lines for the job's Outlook mail part by part (each subfolder of a linked folder: outlook.job_parts),
    when there is more than one part."""
    if not folders:
        return []
    from .outlook import job_parts

    parts = job_parts(store)
    if len(parts) < 2:
        return []
    lines = []
    for part in parts:
        when = f", {part['first']} to {part['last']}" if part["first"] else ""
        about = f"; about {', '.join(name for name, _n in part['about'][:4])}" if part["about"] else ""
        lines.append(f"  - {part['linked']} > {part['part']}: {part['emails']:,} emails{when}{about}")
    return lines


def write_report(store: Store, out: Path) -> Path:
    """Write REPORT.md into `out`, the human summary of the run.

    Args:
        store: the open analysis database (files, refs and meta tables are read; nothing is written to it).
        out: the output folder of the analysis.

    Returns:
        The path of REPORT.md (overwritten every time, UTF-8; written in text mode, so the "\\n" line breaks
        become CRLF on Windows).

    Sections, in order (a section with nothing to show is left out, except "By status", "By type", "Largest files" and
    "Where things are"):
        header lines    source folder, run times, counts and sizes of top-level and inner files, characters extracted
        By status       files per status with a plain-English meaning
        By type         files per kind (pdf, word, cad, email ...) with their size and outcome counts
        Email           number of emails, date range, 25 most frequent senders
        Document authors  25 most frequent authors from file properties (emails excluded)
        Top-level folders  files and size per first-level folder on the source (40 biggest by count)
        Could not be read  failed and password-protected files with the reason (first 500 by path)
        Read with warnings partial files with the warning (first 300 by path)
        Types with no reader  extensions no installed tool reads (the files are still listed and hashed)
        Worth a look    possible fake redactions in PDFs, drawings with unread custom objects
        References between files  totals from references.py and up to 50 missing files
        Largest files   the 20 biggest top-level files
        Where things are  a short guide to the output folder

    Raises:
        KeyError if a status of STATUSES is missing from the `meaning` dict below.
    """
    q = store.query
    lines: list[str] = ["# Project analysis report", ""]
    lines.append(f"- Job folder: `{store.get_meta('source_root', '?')}` (only read, never changed)")
    for folder in job_folders(store.get_meta("job_folders")):
        lines.append(f"- Also the job's folder **{folder['name']}**: `{folder['path']}` (its files' paths start with "
                     f"`<job folder: {folder['name']}>\\`)")
    # These meta values are set by pipeline.py: first_started once, last_run_started on every run, last_run_finished
    # only by a run that read to its end. One that was stopped, or interrupted before it could record its end, leaves
    # the previous run's finish, earlier than its own start: that says it was stopped, not when an earlier one ended.
    started, finished = store.get_meta("last_run_started", "?"), store.get_meta("last_run_finished", "")
    if not finished:
        ended = "not finished"
    elif started != "?" and finished < started:
        ended = f"stopped before the end (the last read to finish ended {finished})"
    else:
        ended = finished
    lines.append(f"- First started: {store.get_meta('first_started', '?')}; last run: {started} to {ended}")
    # Written by analyze.py after the end-of-run check (readonly.changed_files).
    lines.append(f"- Source unchanged: {store.get_meta('source_unchanged', 'not checked yet')}")

    # depth 0 = files that are really on the source drive; depth > 0 = files found inside archives, emails and
    # mailboxes (their sizes are the unpacked sizes, so the two totals are reported separately, never added).
    top = q(f"SELECT COUNT(*) n, SUM(size) s, MIN(mtime) a, MAX(mtime) b FROM files WHERE depth = 0 AND {on_drive_only()} "
            f"AND {STILL_THERE}")[0]
    inner = q(f"SELECT COUNT(*) n, SUM(size) s FROM files WHERE depth > 0 AND {job_files_only()} AND {STILL_THERE}")[0]
    # Counted as `analyze.py status` counts them: the old place of a moved file isn't a removed file.
    removed = q(f"SELECT COUNT(*) n FROM files WHERE depth = 0 AND {job_files_only()} AND id IN "
                "(SELECT file_id FROM props WHERE key = 'gone') AND id NOT IN (SELECT file_id FROM props WHERE key = "
                "'moved_to')")[0]["n"]
    # The user's own reference documents for the job (guidelines, requirements), from its User Knowledge folder.
    user = q(f"SELECT COUNT(*) n, SUM(size) s FROM files WHERE depth = 0 AND {user_files_only()}")[0]
    # Emails read from Outlook folders (analyze.py outlook): one top-level row per folder, the messages inside it.
    outlook = q("SELECT COUNT(*) n, (SELECT COUNT(*) FROM files m JOIN files f ON f.id = m.parent_id WHERE f.depth = 0 "
                "AND substr(f.path, 1, ?) = ?) m FROM files WHERE depth = 0 AND substr(path, 1, ?) = ?",
                (len(OUTLOOK_PREFIX), OUTLOOK_PREFIX, len(OUTLOOK_PREFIX), OUTLOOK_PREFIX))[0]
    # SUM() of no rows (or all NULL) is NULL in SQL, hence "or 0".
    chars = q("SELECT SUM(chars) c FROM files")[0]["c"] or 0
    lines += [
        # mtime is an ISO timestamp; [:10] keeps the YYYY-MM-DD part.
        f"- Files on the source: **{top['n']:,}** ({size_text(top['s'])}), last modified between "
        f"{(top['a'] or '?')[:10]} and {(top['b'] or '?')[:10]}",
        f"- Files found inside other files (archives, emails, mailboxes): **{inner['n']:,}** ({size_text(inner['s'])})",
        *([f"- No longer in the job folder: **{removed:,}** (what was read from them is kept; not counted below)"]
          if removed else []),
        f"- User knowledge (the user's own documents for this job): **{user['n']:,}** ({size_text(user['s'])}) in "
        f"`{store.get_meta('user_knowledge_root', 'not read yet')}`",
        *([f"- Emails read from Outlook: **{outlook['m']:,}** in {outlook['n']} folder{'s' if outlook['n'] != 1 else ''}"]
          if outlook["n"] else []),
        *_outlook_parts(store, outlook["n"]),
        # About 4 characters per token is the usual rough estimate for English text read by AI models.
        f"- Text extracted: {chars:,} characters (about {chars // 4:,} tokens)",
        "",
        "## By status",
        "",
    ]
    by_status = {r["status"]: r["n"] for r in q(f"SELECT status, COUNT(*) n FROM files WHERE {STILL_THERE} GROUP BY status")}
    # One plain-English explanation per status; must cover every value in STATUSES.
    meaning = {
        "done": "read completely",
        "partial": "read, with warnings (see the error column)",
        "failed": "could not be read",
        "password": "password protected",
        "no_reader": "no installed tool reads this type",
        "duplicate": "same content as another file (read once)",
        "ignored": "system or lock files",
        "online": "kept only online (OneDrive): not opened",
        "pending": "not processed yet",
        "running": "interrupted; redone on the next run",
    }
    # Rows in STATUSES order, only for statuses that actually occur. A status not listed in STATUSES would be left
    # out of this table silently (it still appears in the totals).
    lines.append(_table(["Status", "Files", "Meaning"],
                        [[s, f"{by_status[s]:,}", meaning[s]] for s in STATUSES if by_status.get(s)]))

    lines += ["", "## By type", ""]
    # One row per kind. In SQLite a comparison is 0 or 1, so SUM(status = 'done') counts the files with that status;
    # the query builds one such column per outcome, named after the status (done, partial, failed ...).
    rows = q(
        "SELECT kind, COUNT(*) n, SUM(size) s, "
        + ", ".join(f"SUM(status = '{s}') {s}" for s in ("done", "partial", "failed", "password", "no_reader", "duplicate"))
        + f" FROM files WHERE {STILL_THERE} GROUP BY kind ORDER BY n DESC"
    )
    # "Read" is the done column. ignored/pending/running files are counted in "Files" but have no column of their own.
    lines.append(_table(
        ["Type", "Files", "Size", "Read", "Partial", "Failed", "Password", "No reader", "Duplicate"],
        [[r["kind"], f"{r['n']:,}", size_text(r["s"]), r["done"], r["partial"], r["failed"], r["password"],
          r["no_reader"], r["duplicate"]] for r in rows],
    ))

    # For an email, doc_date is when it was sent and author is the sender (set by mail.py).
    emails = q(f"SELECT COUNT(*) n, MIN(doc_date) a, MAX(doc_date) b FROM files WHERE kind = 'email' AND {STILL_THERE}")[0]
    if emails["n"]:
        lines += ["", "## Email", "",
                  f"{emails['n']:,} emails, dated {(emails['a'] or '?')[:10]} to {(emails['b'] or '?')[:10]}.", ""]
        # Senders are grouped by the exact author text, so "J. Smith" and "John Smith <js@x.com>" count separately;
        # intel.py is where the different spellings of one person are merged.
        senders = q(f"SELECT author, COUNT(*) n FROM files WHERE kind = 'email' AND author IS NOT NULL AND {STILL_THERE} "
                    "GROUP BY author ORDER BY n DESC LIMIT 25")
        lines.append(_table(["Most frequent senders", "Emails"], [[r["author"], r["n"]] for r in senders]))

    # The author property of documents (Word, PDF, drawings...); often a generic value like "User", shown as is.
    authors = q("SELECT author, COUNT(*) n FROM files WHERE kind != 'email' AND author IS NOT NULL AND author != '' "
                f"AND {STILL_THERE} GROUP BY author ORDER BY n DESC LIMIT 25")
    if authors:
        lines += ["", "## Document authors (from file properties)", ""]
        lines.append(_table(["Author", "Files"], [[r["author"], r["n"]] for r in authors]))

    # Files and bytes per first-level folder of the source (top-level files only, so archive contents don't count
    # twice). Paths are relative to the source; both separators are accepted. A file directly in the source folder
    # has no separator and is counted under "(top level)".
    folders = Counter()
    folder_sizes = Counter()
    for r in q(f"SELECT path, size FROM files WHERE depth = 0 AND {on_drive_only()} AND {STILL_THERE}"):
        first = r["path"].replace("/", "\\").split("\\")[0] if "\\" in r["path"] or "/" in r["path"] else "(top level)"
        folders[first] += 1
        folder_sizes[first] += r["size"] or 0
    if folders:
        lines += ["", "## Top-level folders", ""]
        # The 40 folders with the most files.
        lines.append(_table(["Folder", "Files", "Size"],
                            [[f, f"{n:,}", size_text(folder_sizes[f])] for f, n in folders.most_common(40)]))

    # Files that gave no text at all. The heading shows the full count; the table lists at most 500 (first by path)
    # and cuts each reason to 200 characters (tool error messages can be very long).
    problems = q(f"SELECT path, status, error FROM files WHERE status IN ('failed', 'password') AND {STILL_THERE} "
                 "ORDER BY path LIMIT 500")
    if problems:
        lines += ["", f"## Could not be read ({by_status.get('failed', 0) + by_status.get('password', 0):,})", ""]
        lines.append(_table(["File", "Status", "Reason"], [[r["path"], r["status"], (r["error"] or "")[:200]] for r in problems]))

    # Files read with warnings (e.g. some pages failed OCR, a sheet couldn't be read); the warning is in `error`.
    partial = q(f"SELECT path, error FROM files WHERE status = 'partial' AND {STILL_THERE} ORDER BY path LIMIT 300")
    if partial:
        lines += ["", f"## Read with warnings ({by_status.get('partial', 0):,})", ""]
        lines.append(_table(["File", "Warning"], [[r["path"], (r["error"] or "")[:200]] for r in partial]))

    # File types no installed tool can read, grouped by extension, most common first.
    no_reader = q(f"SELECT ext, COUNT(*) n, SUM(size) s FROM files WHERE status = 'no_reader' AND {STILL_THERE} "
                  "GROUP BY ext ORDER BY n DESC")
    if no_reader:
        lines += ["", "## Types with no reader (listed and fingerprinted, content not read)", ""]
        lines.append(_table(["Extension", "Files", "Size"], [[r["ext"] or "(none)", r["n"], size_text(r["s"])] for r in no_reader]))

    # Markers that extract.py appends to a file's one-line summary:
    #   "FAKE REDACTIONS?"           PdfCraft's audit found black boxes drawn over text that is still readable
    #   "has unread custom objects"  a drawing has objects CADCraft skipped (often Civil 3D objects)
    # Matching is by the summary text, so these strings must stay in step with extract.py.
    special = q("SELECT path, summary FROM files WHERE (summary LIKE '%FAKE REDACTIONS%' OR summary LIKE "
                f"'%unread custom objects%') AND {STILL_THERE} LIMIT 200")
    if special:
        lines += ["", "## Worth a look", ""]
        lines.append(_table(["File", "Note"], [[r["path"], r["summary"]] for r in special]))

    # References between files, counted by the status references.py gave them. status is NULL until references
    # have been resolved, so this section only appears after that step has run.
    refs = {r["status"]: r["n"] for r in q("SELECT status, COUNT(*) n FROM refs WHERE status IS NOT NULL GROUP BY status")}
    if refs:
        # Imported here rather than at the top of the module, as the other callers of references.missing_targets
        # do; it is only needed when there are references.
        from .references import missing_targets

        # One entry per missing target (all references to the same path grouped), most-referenced first:
        # {"original": path as written, "expected": where it should be in this folder or None,
        #  "kinds": Counter of reference kinds, "by": [{"file_id", "path", "kind", "where"}, ...]}.
        missing = missing_targets(store)
        # The total includes "support" (program and support files such as fonts, plot styles, files under
        # Program Files or AppData) and "ignored" references (nothing usable to look up),
        # which is why found + unclear + missing doesn't always add up to it. "files missing" counts distinct
        # targets, not references.
        lines += ["", "## References between files", "",
                  f"Folder: {store.get_meta('copy_status', 'assumed to be a copy')}. "
                  f"{sum(refs.values()):,} references (xrefs, linked files, paths written in files): "
                  f"{refs.get('found', 0) + refs.get('found by name', 0):,} found in the folder, "
                  f"{refs.get('ambiguous', 0):,} unclear, **{len(missing):,} files missing**. "
                  "Details and the relink map: `REFERENCES.md`, `relink_map.csv`.", ""]
        if missing:
            # The 50 most-referenced missing files, each with one example of a file that refers to it ("by" always
            # has at least one entry, since a group is only created from a reference).
            lines.append(_table(["Missing file (as written)", "Expected at", "Referenced by"],
                                [[g["original"], g["expected"] or "", f"{len(g['by'])} file(s), e.g. {g['by'][0]['path']}"]
                                 for g in missing[:50]]))

    # The 20 biggest files on the source (inner files excluded: an archive's contents are part of its own size).
    largest = q(f"SELECT path, size, kind, status FROM files WHERE depth = 0 AND {on_drive_only()} "
                f"AND {STILL_THERE} ORDER BY size DESC LIMIT 20")
    lines += ["", "## Largest files", ""]
    lines.append(_table(["File", "Size", "Type", "Status"], [[r["path"], size_text(r["size"]), r["kind"], r["status"]] for r in largest]))

    # Where everything is: the database holds it all; these files are a snapshot.
    stats = text_stats(store.db)
    lines += ["", "## Where things are", "",
              f"- The project database `{store.path}` holds everything: every file's text "
              f"({stats['raw_bytes'] / 1024**2:,.1f} MB, stored compressed in {stats['stored_bytes'] / 1024**2:,.1f} MB, "
              f"{stats['ratio']}x), details, references, connections and checked facts. No copies of the job's files "
              "are kept.",
              "- `kb.py read FILE` prints a file's text; `kb.py search WORDS` searches all of it.",
              "- `inventory.csv` (next to this report): one row per file.",
              "- The run log is in the database's `log` table (`analyze.py status` shows the latest lines).", ""]
    out.mkdir(parents=True, exist_ok=True)
    path = out / "REPORT.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def write_all(store: Store, to_dir: Path) -> list[Path]:
    """Every report, written on request into `to_dir` (`kb.py report` / `analyze.py report`): REPORT.md and
    inventory.csv, the reference reports, the automatic connections (when built) and the knowledge views (when the job
    has a name). Nothing in the database changes. Returns the files written."""
    from . import references
    from .insights import Insights
    from .intel import render_reports
    from .knowledge import Knowledge
    from .views import build_views

    to_dir.mkdir(parents=True, exist_ok=True)
    written = [write_inventory(store, to_dir), write_report(store, to_dir)]
    written.append(references.write_reports(store, to_dir))
    written += [to_dir / n for n in ("references.csv", "relink_map.csv")]
    if store.get_meta("intel_built"):
        written += render_reports(store, to_dir)
        written += Insights(store).render(to_dir)
    kb = Knowledge(store)
    if kb.project():
        written += build_views(kb, to_dir)
    return written
