"""Who worked on the job and when (`kb.py people`), from what the automatic connections already found.

For every person the connections know (intel_entities of type "person", with their names and email addresses as
aliases), from the database as it is, without reading any file again:

    worked     the days they did something themselves: sent an email (intel_thread_messages.sender) or last saved
               a document (an Office file's last_modified_by property; not its creator, who for a document made
               from a template is whoever made that, and not a PDF's author field)
    named      the days of the files that name them (intel_entities.first_date / last_date: mentions in dated files,
               email headers, title blocks, signatures)

A person's "worked" range is the earliest and latest of those days; someone only ever named (a client, a copied
colleague) has none. The dates are each file's own date (an email's sent date, a document's date from its
properties; a document without one doesn't count), so a folder of copies made on one day doesn't make everyone
appear that day.

What it can't see: work recorded only in forms the analyzer has no reader for (a crew sheet listing names in a table
is "named", not "worked"), and time sheets or invoices whose rows aren't tied to the person's name.
"""

from __future__ import annotations

import json
import re

from .intel import iso_day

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


def people(store, name: str | None = None) -> list[dict]:
    """One row per person: {"name", "aliases", "worked_from", "worked_until", "emails_sent", "documents",
    "named_from", "named_until", "files"}, those who worked on the job first (by when they started), then those
    only named. `name`: only people whose name or an alias contains it (any case)."""
    persons = store.query("SELECT id, name, aliases, files, first_date, last_date FROM intel_entities "
                          "WHERE type = 'person'")
    owner: dict[str, str] = {}
    rows: dict[str, dict] = {}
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
            if pid in rows and day:
                rows[pid]["days"].add(day)
                rows[pid]["emails_sent"] += 1
        # A document counts for the one who last saved it (an Office file's last_modified_by), on its own dates
        # (from its properties): a file's saved date can be the day a folder was copied or a mailbox exported. Not
        # its creator, who for a document made from a template or someone else's is whoever made that, and not a
        # PDF's author field, which is usually carried over from the document it was printed from.
        for f in store.query("SELECT p.value AS saver, f.doc_date, m.value AS modified FROM props p "
                             "JOIN files f ON f.id = p.file_id "
                             "LEFT JOIN props m ON m.file_id = p.file_id AND m.key = 'doc.modified' "
                             "WHERE p.key = 'doc.last_modified_by' AND f.kind <> 'email' AND f.doc_date IS NOT NULL"):
            pid = next((owner[k] for k in _keys(f["saver"]) if owner.get(k)), None)
            days = {d for d in (iso_day(f["doc_date"]), iso_day(f["modified"])) if d}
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
