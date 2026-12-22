"""Which file is the latest version of each document or drawing in the job folder: the table `intel_series`, rebuilt
by intel.Intel.build, read by `kb.py latest` and by the MCPs ("open C-101" opens the newest C-101).

A series is the files on the drive (depth 0, not removed) of one kind whose names are the same once dates, "rev N",
"v N", "current", "copy", "(2)", "final", "draft" and the like are taken out (drawing_history.series_key without the
title block, so a sheet whose title changed stays one series). Every file is in a series, alone if need be, so a
lookup by name always finds something.

In a series the latest is the one modified last (the date modified the job's people go by), and each member also
carries its title-block date and revision when it has them. When the highest revision marker in the names isn't the
newest file ("C-101 rev2" older than "C-101"), the series says so in `note`, so whoever opens it can tell the user instead of
guessing.

    build(store)               rebuild intel_series; returns how many series
    lookup(store, name)        the series matching a name or path (a file name, a series key, "C-101", "Drawings\\C-101.dwg"),
                               each member with its details, latest last
"""

from __future__ import annotations

import re
from collections import defaultdict

from . import projectdb
from .drawing_history import _date, series_key
from .intel import version_rank

SCHEMA = """
DROP TABLE IF EXISTS intel_series;
CREATE TABLE intel_series (series_id TEXT, key TEXT, kind TEXT, position INTEGER, file_id TEXT, path TEXT,
                           modified TEXT, title_date TEXT, revision TEXT, latest INTEGER, note TEXT);
CREATE INDEX intel_series_key ON intel_series(key);
CREATE INDEX intel_series_file ON intel_series(file_id);
"""


def build(store) -> int:
    """Rebuild intel_series from the files table and title-block details. Commits. Returns the number of series."""
    rows = store.query(f"SELECT id, path, name, kind, mtime FROM files WHERE depth = 0 AND status NOT IN "
                       f"('ignored', 'pending', 'running') AND {projectdb.on_drive_only()} AND id NOT IN "
                       f"(SELECT file_id FROM props WHERE key = 'gone')")
    blocks: dict[str, dict] = defaultdict(dict)
    for r in store.query("SELECT file_id, key, value FROM props WHERE key IN ('title_block.date', "
                         "'title_block.revision')"):
        blocks[r["file_id"]][r["key"].split(".", 1)[1]] = r["value"]
    groups: dict[tuple[str, str], list] = defaultdict(list)
    for r in rows:
        groups[(series_key(r["name"], None), r["kind"])].append(r)
    out = []
    for n, ((key, kind), members) in enumerate(sorted(groups.items()), 1):
        # The same modified date, as a copy tool leaves them: the title block's date, then the name's revision.
        members.sort(key=lambda r: (r["mtime"] or "", _date(blocks.get(r["id"], {}).get("date"), None)[0],
                                    version_rank(r["name"]), r["path"].lower()))
        latest = members[-1]
        ranked = max(members, key=lambda r: (version_rank(r["name"]), r["mtime"] or ""))
        note = None
        if ranked is not latest and version_rank(ranked["name"]) > version_rank(latest["name"]):
            note = (f"the highest revision in the names is {ranked['path']}, but {latest['path']} was modified "
                    "later")
        for position, r in enumerate(members, 1):
            tb = blocks.get(r["id"], {})
            day, dated_by = _date(tb.get("date"), None)
            out.append((f"s-{n}", key, kind, position, r["id"], r["path"], r["mtime"],
                        day if dated_by == "title block" else None, tb.get("revision"),
                        1 if r is latest else 0, note if r is latest else None))
    with store.lock:
        store.db.executescript(SCHEMA)
        projectdb.ensure_indexes(store.db)   # the contract's indexes on it (case-insensitive key, series id)
        store.db.executemany("INSERT INTO intel_series VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", out)
        store.db.commit()
    return len(groups)


def _words(text: str) -> list[str]:
    """The words of `text`, in lower case, anything but letters and digits splitting them ('C-101 Rev2' ->
    ['c', '101', 'rev2'])."""
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).split()


def lookup(store, name: str, near: str | None = None) -> list[list[dict]]:
    """The series a name or path points to, each as its members oldest first (the latest is last, with latest = 1).
    Tried in order: an exact path; a file name; the series key of the name ("C-101 rev2.dwg" -> "c 101"); a key starting
    with it. Drawings first when several kinds match.

    `near`: words about where it is ("phase 2 area b", "as-built", "2026 10 06"): only members whose path holds all
    of them are kept (the latest is then the newest of those). Needed when one file name is used in several folders
    for different drawings (the same sheet number in each phase's package); the reader of the result decides from
    the folders whether they are versions of one drawing or different drawings, and asks when unsure."""
    wanted = name.strip().strip('"').replace("/", "\\")
    # A name without its type: what follows its last dot has no letter, or a space ("C-3.1", "C-3.1 rev 2"). Taken for
    # a type, the ".1" was dropped and sheet C-3 answered.
    file_name = wanted.rsplit("\\", 1)[-1]
    if not re.search(r"\.(?=[^.]*[A-Za-z])[A-Za-z0-9]+$", file_name):
        file_name += ".dwg"
    key = series_key(file_name, None)
    tried = (("SELECT DISTINCT series_id FROM intel_series WHERE lower(path) = lower(?)", wanted),
             ("SELECT DISTINCT series_id FROM intel_series WHERE lower(path) LIKE lower(?) ESCAPE '!'",
              "%\\" + wanted.replace("!", "!!").replace("%", "!%").replace("_", "!_")),
             ("SELECT DISTINCT series_id FROM intel_series WHERE key = ?", key),
             ("SELECT DISTINCT series_id FROM intel_series WHERE key LIKE ? ESCAPE '!'",
              key.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"))
    for sql, value in tried:
        ids = [r["series_id"] for r in store.query(sql, (value,))]
        if ids:
            series = [[dict(r) for r in store.query("SELECT * FROM intel_series WHERE series_id = ? ORDER BY position",
                                                    (sid,))] for sid in ids[:20]]
            if near and _words(near):
                hints = _words(near)
                kept = []
                for members in series:
                    picked = [m for m in members if set(hints) <= set(_words(m["path"]))]   # whole words
                    if picked:
                        for m in picked:
                            m["latest"] = 1 if m is picked[-1] else 0
                        kept.append(picked)
                series = kept
            return sorted(series, key=lambda s: (s[0]["kind"] != "cad", s[0]["key"]))
    return []
