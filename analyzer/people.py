"""Who worked on the job and when (`kb.py people`), from what the automatic connections already found.

For every person the connections know (intel_entities of type "person", with their names and email addresses as
aliases), from the database as it is, without reading any file again:

    worked     the days they did something themselves: sent an email (intel_thread_messages.sender) or last saved
               a document (an Office file's last_modified_by property; not its creator, who for a document made
               from a template is whoever made that, and not a PDF's author field)
    named      the days of the files that name them (intel_entities.first_date / last_date: mentions in dated files,
               email headers, title blocks, signatures)

A person's "worked" range is the earliest and latest of those days, counting only days from the job's start
(job_start: where its dated files begin without a long gap) to today; someone only ever named (a client, a copied
colleague) has none. So an old reference document brought into the job (a standard last saved in 2006) or an
impossible date doesn't make its author look as if they worked on the job then. The dates are each file's own date (an email's sent date, a document's date from its
properties; a document without one doesn't count), so a folder of copies made on one day doesn't make everyone
appear that day.

What it can't see: work recorded only in forms the analyzer has no reader for (a crew sheet listing names in a table
is "named", not "worked"), and time sheets or invoices whose rows aren't tied to the person's name.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

from . import projectdb
from .intel import iso_day

# The job starts where its dated files begin without a gap longer than this (a year): before it are only a few
# scattered documents (standards, old drawings brought in for reference). Shorter would cut off a job's kickoff
# before a quiet half year.
JOB_GAP_DAYS = 365

# "Robin Lee <rlee@example.com>", "rlee@example.com", "Lee, Robin": one sender or author line, split into parts.
_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _keys(value: str) -> set[str]:
    """The ways a name or sender line can be matched: each email address in it, and the name in lower case with
    spaces evened out ("Robin Lee <rlee@example.com>" -> {"rlee@example.com", "robin lee"}); a "Last, First" name is
    also taken as "first last"."""
    value = (value or "").strip()
    keys = {a.lower() for a in _ADDRESS.findall(value)}
    name = re.sub(r"\s+", " ", _ADDRESS.sub("", value).replace("<", "").replace(">", "").replace('"', "")).strip(" ,;")
    if name:
        keys.add(name.lower())
        if name.count(",") == 1:
            last, first = (p.strip() for p in name.split(","))
            if first and last:
                keys.add(f"{first} {last}".lower())
    return keys


def job_start(days: list[str], gap: int = JOB_GAP_DAYS) -> str | None:
    """The first day of the job: going back from the newest of `days` (ISO dates of its files), the earliest one
    reached without a gap of more than `gap` days. None for no days.

    >>> job_start(["2006-05-22", "2015-08-25", "2023-05-25", "2024-01-10", "2024-03-01", "2024-09-02"])
    '2023-05-25'
    """
    found = sorted(date.fromisoformat(d) for d in set(days))
    if not found:
        return None
    start = found[-1]
    for earlier in reversed(found[:-1]):
        if (start - earlier).days > gap:
            break
        start = earlier
    return start.isoformat()


def job_span(store) -> tuple[str | None, str]:
    """(first day, last day) a person can have worked on the job: job_start over the dates of its files (from inside
    them: a document's, an email's sent date), to tomorrow (a file can't be from the future: '3924-01-05' is a typing
    slip)."""
    last = (date.today() + timedelta(days=1)).isoformat()
    days = [d for (value,) in store.query("SELECT doc_date FROM files WHERE doc_date IS NOT NULL AND "
                                          + projectdb.job_files_only())   # not the user's own reference documents
            if (d := iso_day(value)) and "1990" <= d <= last]
    return job_start(days), last


def people(store, name: str | None = None) -> list[dict]:
    """One row per person: {"name", "aliases", "worked_from", "worked_until", "emails_sent", "documents",
    "named_from", "named_until", "files"}, those who worked on the job first (by when they started), then those
    only named. `name`: only people whose name or an alias contains it (any case)."""
    persons = store.query("SELECT id, name, aliases, files, first_date, last_date FROM intel_entities "
                          "WHERE type = 'person'")
    owner: dict[str, str] = {}
    rows: dict[str, dict] = {}
    first, last = job_span(store)

    def on_the_job(day: str | None) -> bool:
        """True for a day within the job's span (from its start to tomorrow); False for none."""
        return bool(day) and (first or "") <= day <= last
    for p in persons:
        aliases = [a for a in json.loads(p["aliases"] or "[]") if a]
        if name and not any(name.lower() in a.lower() for a in [p["name"], *aliases]):
            continue
        # A first name alone ("Mike" in a sign-off), with no address to tell which Mike, is many people at once.
        if " " not in p["name"].strip() and not any("@" in a for a in aliases) and "@" not in p["name"]:
            continue
        rows[p["id"]] = {"name": p["name"], "aliases": [a for a in aliases if a != p["name"]], "days": set(),
                         "emails_sent": 0, "documents": 0, "named_from": p["first_date"], "named_until": p["last_date"],
                         "files": p["files"]}
        for alias in [p["name"], *aliases]:
            for key in _keys(alias):
                # A key two people share ("j. smith") belongs to neither.
                owner[key] = p["id"] if owner.get(key, p["id"]) == p["id"] else ""
    if rows:
        for m in store.query("SELECT m.sender, m.date, f.doc_date, f.mtime FROM intel_thread_messages m "
                             "LEFT JOIN files f ON f.id = m.file_id"):
            pid = next((owner[k] for k in _keys(m["sender"]) if owner.get(k)), None)
            day = iso_day(m["date"]) or iso_day(m["doc_date"]) or iso_day(m["mtime"])
            if pid in rows and on_the_job(day):
                rows[pid]["days"].add(day)
                rows[pid]["emails_sent"] += 1
        # A document counts for the one who last saved it (an Office file's last_modified_by), on its own dates
        # (from its properties): a file's saved date can be the day a folder was copied or a mailbox exported. Not
        # its creator, who for a document made from a template or someone else's is whoever made that, and not a
        # PDF's author field, which is usually carried over from the document it was printed from.
        for f in store.query("SELECT p.value AS saver, f.doc_date, m.value AS modified FROM props p "
                             "JOIN files f ON f.id = p.file_id "
                             "LEFT JOIN props m ON m.file_id = p.file_id AND m.key = 'doc.modified' "
                             "WHERE p.key = 'doc.last_modified_by' AND f.kind <> 'email' AND f.doc_date IS NOT NULL AND "
                             + projectdb.job_files_only("f.path")):
            pid = next((owner[k] for k in _keys(f["saver"]) if owner.get(k)), None)
            days = {d for d in (iso_day(f["doc_date"]), iso_day(f["modified"])) if on_the_job(d)}
            if pid in rows and days:
                rows[pid]["days"] |= days
                rows[pid]["documents"] += 1
    out = []
    for r in rows.values():
        days = sorted(r.pop("days"))
        out.append({**r, "worked_from": days[0] if days else None, "worked_until": days[-1] if days else None,
                    "days_worked": len(days)})
    out.sort(key=lambda r: (r["worked_from"] is None, r["worked_from"] or r["named_from"] or "9", r["name"]))
    return out
