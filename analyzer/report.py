"""REPORT.md (what was found, what couldn't be read) and inventory.csv (one row per file)."""

from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

from .store import Store

STATUSES = ("done", "partial", "failed", "password", "no_reader", "duplicate", "ignored", "pending", "running")


def size_text(n: int | None) -> str:
    n = n or 0
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def _table(headers: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(str(c).replace("|", "\\|").replace("\n", " ") for c in row) + " |" for row in rows]
    return "\n".join(out)


def write_inventory(store: Store, out: Path) -> Path:
    path = out / "inventory.csv"
    rows = store.query("SELECT * FROM files ORDER BY root_id, depth, path")
    cols = ["path", "depth", "kind", "ext", "size", "mtime", "status", "summary", "doc_date", "author", "chars",
            "error", "sha256", "duplicate_of", "id"]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(cols + ["output_folder"])
        for r in rows:
            writer.writerow([r[c] for c in cols] + [f"files\\{r['id'][:2]}\\{r['id']}"])
    return path


def write_report(store: Store, out: Path) -> Path:
    q = store.query
    lines: list[str] = ["# Project analysis report", ""]
    lines.append(f"- Source: `{store.get_meta('source', '?')}`")
    lines.append(f"- First started: {store.get_meta('first_started', '?')}; last run: "
                 f"{store.get_meta('last_started', '?')} to {store.get_meta('last_finished', 'not finished')}")

    top = q("SELECT COUNT(*) n, SUM(size) s, MIN(mtime) a, MAX(mtime) b FROM files WHERE depth = 0")[0]
    inner = q("SELECT COUNT(*) n, SUM(size) s FROM files WHERE depth > 0")[0]
    chars = q("SELECT SUM(chars) c FROM files")[0]["c"] or 0
    lines += [
        f"- Files on the source: **{top['n']:,}** ({size_text(top['s'])}), last modified between "
        f"{(top['a'] or '?')[:10]} and {(top['b'] or '?')[:10]}",
        f"- Files found inside other files (archives, emails, mailboxes): **{inner['n']:,}** ({size_text(inner['s'])})",
        f"- Text extracted: {chars:,} characters (about {chars // 4:,} tokens)",
        "",
        "## By status",
        "",
    ]
    by_status = {r["status"]: r["n"] for r in q("SELECT status, COUNT(*) n FROM files GROUP BY status")}
    meaning = {
        "done": "read completely",
        "partial": "read, with warnings (see the error column)",
        "failed": "could not be read",
        "password": "password protected",
        "no_reader": "no installed tool reads this type",
        "duplicate": "same content as another file (read once)",
        "ignored": "system or lock files",
        "pending": "not processed yet",
        "running": "interrupted; redone on the next run",
    }
    lines.append(_table(["Status", "Files", "Meaning"],
                        [[s, f"{by_status[s]:,}", meaning[s]] for s in STATUSES if by_status.get(s)]))

    lines += ["", "## By type", ""]
    rows = q(
        "SELECT kind, COUNT(*) n, SUM(size) s, "
        + ", ".join(f"SUM(status = '{s}') {s}" for s in ("done", "partial", "failed", "password", "no_reader", "duplicate"))
        + " FROM files GROUP BY kind ORDER BY n DESC"
    )
    lines.append(_table(
        ["Type", "Files", "Size", "Read", "Partial", "Failed", "Password", "No reader", "Duplicate"],
        [[r["kind"], f"{r['n']:,}", size_text(r["s"]), r["done"], r["partial"], r["failed"], r["password"],
          r["no_reader"], r["duplicate"]] for r in rows],
    ))

    emails = q("SELECT COUNT(*) n, MIN(doc_date) a, MAX(doc_date) b FROM files WHERE kind = 'email'")[0]
    if emails["n"]:
        lines += ["", "## Email", "",
                  f"{emails['n']:,} emails, dated {(emails['a'] or '?')[:10]} to {(emails['b'] or '?')[:10]}.", ""]
        senders = q("SELECT author, COUNT(*) n FROM files WHERE kind = 'email' AND author IS NOT NULL "
                    "GROUP BY author ORDER BY n DESC LIMIT 25")
        lines.append(_table(["Most frequent senders", "Emails"], [[r["author"], r["n"]] for r in senders]))

    authors = q("SELECT author, COUNT(*) n FROM files WHERE kind != 'email' AND author IS NOT NULL AND author != '' "
                "GROUP BY author ORDER BY n DESC LIMIT 25")
    if authors:
        lines += ["", "## Document authors (from file properties)", ""]
        lines.append(_table(["Author", "Files"], [[r["author"], r["n"]] for r in authors]))

    folders = Counter()
    folder_sizes = Counter()
    for r in q("SELECT path, size FROM files WHERE depth = 0"):
        first = r["path"].replace("/", "\\").split("\\")[0] if "\\" in r["path"] or "/" in r["path"] else "(top level)"
        folders[first] += 1
        folder_sizes[first] += r["size"] or 0
    if folders:
        lines += ["", "## Top-level folders", ""]
        lines.append(_table(["Folder", "Files", "Size"],
                            [[f, f"{n:,}", size_text(folder_sizes[f])] for f, n in folders.most_common(40)]))

    problems = q("SELECT path, status, error FROM files WHERE status IN ('failed', 'password') ORDER BY path LIMIT 500")
    if problems:
        lines += ["", f"## Could not be read ({by_status.get('failed', 0) + by_status.get('password', 0):,})", ""]
        lines.append(_table(["File", "Status", "Reason"], [[r["path"], r["status"], (r["error"] or "")[:200]] for r in problems]))

    partial = q("SELECT path, error FROM files WHERE status = 'partial' ORDER BY path LIMIT 300")
    if partial:
        lines += ["", f"## Read with warnings ({by_status.get('partial', 0):,})", ""]
        lines.append(_table(["File", "Warning"], [[r["path"], (r["error"] or "")[:200]] for r in partial]))

    no_reader = q("SELECT ext, COUNT(*) n, SUM(size) s FROM files WHERE status = 'no_reader' GROUP BY ext ORDER BY n DESC")
    if no_reader:
        lines += ["", "## Types with no reader (listed and fingerprinted, content not read)", ""]
        lines.append(_table(["Extension", "Files", "Size"], [[r["ext"] or "(none)", r["n"], size_text(r["s"])] for r in no_reader]))

    special = q("SELECT path, summary FROM files WHERE summary LIKE '%FAKE REDACTIONS%' OR summary LIKE '%unread custom objects%' LIMIT 200")
    if special:
        lines += ["", "## Worth a look", ""]
        lines.append(_table(["File", "Note"], [[r["path"], r["summary"]] for r in special]))

    refs = {r["status"]: r["n"] for r in q("SELECT status, COUNT(*) n FROM refs WHERE status IS NOT NULL GROUP BY status")}
    if refs:
        from .references import missing_targets

        missing = missing_targets(store)
        lines += ["", "## References between files", "",
                  f"Folder: {store.get_meta('copy_status', 'assumed to be a copy')}. "
                  f"{sum(refs.values()):,} references (xrefs, linked files, paths written in files): "
                  f"{refs.get('found', 0) + refs.get('found by name', 0):,} found in the folder, "
                  f"{refs.get('ambiguous', 0):,} unclear, **{len(missing):,} files missing**. "
                  "Details and the relink map: `intel\\REFERENCES.md`, `intel\\relink_map.csv`.", ""]
        if missing:
            lines.append(_table(["Missing file (as written)", "Expected at", "Referenced by"],
                                [[g["original"], g["expected"] or "", f"{len(g['by'])} file(s), e.g. {g['by'][0]['path']}"]
                                 for g in missing[:50]]))

    largest = q("SELECT path, size, kind, status FROM files WHERE depth = 0 ORDER BY size DESC LIMIT 20")
    lines += ["", "## Largest files", ""]
    lines.append(_table(["File", "Size", "Type", "Status"], [[r["path"], size_text(r["size"]), r["kind"], r["status"]] for r in largest]))

    lines += ["", "## Where things are", "",
              "- `inventory.csv`: one row per file, with its output folder.",
              "- `files\\<xx>\\<id>\\content.txt`: the extracted text of each file, with a header saying what it is.",
              "- `facts.json`, `preview.png` / `preview.jpg`, `sheets\\*.csv`, `original_*` (files found inside "
              "archives and emails) sit next to it.",
              "- `log.txt`: everything that happened during the runs.", ""]
    path = out / "REPORT.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
