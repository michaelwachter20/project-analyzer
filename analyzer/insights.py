"""Phase 2 of the project intelligence, built on phase 1's tables (intel.py): how things connect, the story of each
issue, and things that look wrong.

    edges    who emails whom; which people, organizations, places and references keep appearing together; which
             documents are attachments, replies or versions of others
    stories  each RFI, change order, submittal... followed from first mention to last, with the references that travel
             with it merged into one story (RFI 12 -> CO 4), the people involved and the amounts mentioned
    checks   an RFI with no reply, a reference mentioned everywhere but with no document of its own, two different
             amounts for the same reference, a photo showing a date after it was taken, a version saved after the
             "final", long silences in the timeline

Written to <out>\\intel\\: STORIES.md, CHECKS.md, graph.html and timeline.html (interactive, self-contained, work
offline), and CSV files; data in analysis.db (intel_edges, intel_stories, intel_story_steps, intel_checks).
"""

from __future__ import annotations

import csv
import json
import logging
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path, PurePosixPath

from . import signals
from .intel import UnionFind, iso_day, version_rank
from .store import Store, now

log = logging.getLogger("analyzer")

SCHEMA = """
DROP TABLE IF EXISTS intel_edges;
DROP TABLE IF EXISTS intel_stories;
DROP TABLE IF EXISTS intel_story_steps;
DROP TABLE IF EXISTS intel_checks;
CREATE TABLE intel_edges (src TEXT, dst TEXT, kind TEXT, weight INTEGER, first_date TEXT, last_date TEXT, evidence TEXT);
CREATE TABLE intel_stories (id TEXT PRIMARY KEY, title TEXT, subject TEXT, refs TEXT, first_date TEXT, last_date TEXT,
                            files INTEGER, people TEXT, amounts TEXT);
CREATE TABLE intel_story_steps (story_id TEXT, position INTEGER, date TEXT, file_id TEXT, kind TEXT, who TEXT, what TEXT);
CREATE TABLE intel_checks (id TEXT PRIMARY KEY, severity TEXT, kind TEXT, title TEXT, detail TEXT, refs TEXT, files TEXT);
"""

# References that normally have a document of their own (an RFI form, a change order...).
DOCUMENT_REFS = ("RFI", "CO", "PCO", "Submittal", "ASI", "Addendum", "Bulletin", "Field Order", "Work Directive",
                 "Pay App", "Transmittal", "Invoice", "PO", "Permit")
GAP_DAYS = 60
SEVERITY_ORDER = {"high": 0, "medium": 1, "info": 2}
TYPE_COLORS = {"person": "#2563eb", "org": "#7c3aed", "place": "#059669", "docref": "#dc2626", "structure": "#d97706",
               "station": "#0891b2", "sheet": "#db2777"}


class Insights:
    def __init__(self, store: Store, out: Path):
        self.store = store
        self.out = out
        self.dir = out / "intel"

    # --- loading phase 1 ------------------------------------------------------------------------------------------

    def _load(self) -> None:
        q = self.store.query
        self.files = {r["id"]: dict(r) for r in q(
            "SELECT id, path, name, ext, kind, depth, parent_id, doc_date, mtime, author, summary, status FROM files")}
        for f in self.files.values():
            f["date"] = iso_day(f["doc_date"]) or iso_day(f["mtime"])
        self.entities = {r["id"]: {**dict(r), "aliases": json.loads(r["aliases"])} for r in q("SELECT * FROM intel_entities")}
        self.entity_files: dict[str, set[str]] = defaultdict(set)
        self.file_entities: dict[str, set[str]] = defaultdict(set)
        for r in q("SELECT entity_id, file_id FROM intel_entity_files"):
            self.entity_files[r["entity_id"]].add(r["file_id"])
            self.file_entities[r["file_id"]].add(r["entity_id"])
        self.threads: dict[str, dict] = {r["id"]: {**dict(r), "messages": []} for r in q("SELECT * FROM intel_threads")}
        self.message_of: dict[str, dict] = {}
        for r in q("SELECT * FROM intel_thread_messages ORDER BY thread_id, position"):
            m = dict(r)
            self.threads[m["thread_id"]]["messages"].append(m)
            self.message_of[m["file_id"]] = m
        self.versions: dict[str, list[str]] = defaultdict(list)
        for r in q("SELECT group_id, file_id FROM intel_versions ORDER BY group_id, position"):
            self.versions[r["group_id"]].append(r["file_id"])
        self.mentions = [dict(r) for r in q(
            "SELECT file_id, type, value, found, location, context FROM intel_mentions WHERE type IN ('money', 'date', 'docref')")]
        self.events = [dict(r) for r in q("SELECT * FROM intel_events")]
        self.refs = [dict(r) for r in q("SELECT * FROM refs WHERE status IS NOT NULL")]
        self.person_by_name: dict[str, str] = {}
        for e in self.entities.values():
            if e["type"] == "person":
                for name in [e["name"], *e["aliases"]]:
                    self.person_by_name[name.lower()] = e["id"]

    def name(self, eid: str) -> str:
        return self.entities.get(eid, {}).get("name", eid)

    # --- build -------------------------------------------------------------------------------------------------------

    def build(self) -> dict:
        self._load()
        edges = self._edges()
        stories = self._stories()
        checks = self._checks(stories)
        self._save(edges, stories, checks)
        self.dir.mkdir(parents=True, exist_ok=True)
        Pages(self).write_all(edges, stories, checks)
        stats = {"edges": len(edges), "stories": len(stories), "checks": len(checks),
                 "checks_high": sum(1 for c in checks if c["severity"] == "high")}
        log.info("insights: %s", stats)
        return stats

    def _edges(self) -> list[dict]:
        edges: dict[tuple[str, str, str], dict] = {}

        def add(src: str, dst: str, kind: str, file_id: str | None, day: str | None) -> None:
            e = edges.setdefault((src, dst, kind), {"src": src, "dst": dst, "kind": kind, "weight": 0,
                                                    "first_date": None, "last_date": None, "evidence": []})
            e["weight"] += 1
            if day:
                e["first_date"] = min(filter(None, [e["first_date"], day]))
                e["last_date"] = max(filter(None, [e["last_date"], day]))
            if file_id and file_id not in e["evidence"] and len(e["evidence"]) < 20:
                e["evidence"].append(file_id)

        # Who emails whom.
        for t in self.threads.values():
            for m in t["messages"]:
                senders = [self.person_by_name.get(n.strip().lower()) for n in (m["sender"] or "").split(", ")]
                recipients = [self.person_by_name.get(n.strip().lower()) for n in (m["recipients"] or "").split(", ")]
                for s in filter(None, senders):
                    for r in filter(None, recipients):
                        if s != r:
                            add(s, r, "emailed", m["file_id"], m["date"])
        # What keeps appearing together.
        pairs: Counter = Counter()
        evidence: dict[tuple[str, str], list[str]] = defaultdict(list)
        for fid, eids in self.file_entities.items():
            ids = sorted(eids)[:60]
            for i, a in enumerate(ids):
                for b in ids[i + 1:]:
                    pairs[(a, b)] += 1
                    if len(evidence[(a, b)]) < 10:
                        evidence[(a, b)].append(fid)
        per_node: dict[str, list[tuple[int, tuple[str, str]]]] = defaultdict(list)
        files_of = lambda e: self.entities.get(e, {}).get("files", 0)  # noqa: E731
        for (a, b), n in pairs.items():
            both_refs = a.startswith("docref:") and b.startswith("docref:")
            # Two shared files show a real connection; for something mentioned once or twice, one is all there is.
            if n >= 2 or both_refs or min(files_of(a), files_of(b)) <= 2:
                per_node[a].append((n, (a, b)))
                per_node[b].append((n, (a, b)))
        kept: set[tuple[str, str]] = set()
        for node, items in per_node.items():
            for n, pair in sorted(items, reverse=True)[:20]:
                kept.add(pair)
        for a, b in kept:
            dates = sorted(d for f in evidence[(a, b)] if (d := self.files.get(f, {}).get("date")))
            edges[(a, b, "together")] = {"src": a, "dst": b, "kind": "together", "weight": pairs[(a, b)],
                                         "first_date": dates[0] if dates else None,
                                         "last_date": dates[-1] if dates else None, "evidence": evidence[(a, b)]}
        # Documents: attachments, replies, versions.
        for f in self.files.values():
            parent = self.files.get(f["parent_id"] or "")
            if parent and parent["kind"] in ("email", "archive", "mailbox") and f["kind"] not in ("email",):
                add("file:" + parent["id"], "file:" + f["id"], "attached", f["id"], parent["date"])
        for t in self.threads.values():
            for prev, cur in zip(t["messages"], t["messages"][1:]):
                add("file:" + prev["file_id"], "file:" + cur["file_id"], "reply", cur["file_id"], cur["date"])
        for members in self.versions.values():
            for prev, cur in zip(members, members[1:]):
                add("file:" + prev, "file:" + cur, "version", cur, self.files.get(cur, {}).get("date"))
        # A drawing's xrefs, a workbook's links, a path in an email: once found in the folder, they connect files.
        for r in self.refs:
            if r["target_id"] and r["target_id"] != r["file_id"] and r["status"] in ("found", "found by name"):
                add("file:" + r["file_id"], "file:" + r["target_id"], "references", r["file_id"],
                    self.files.get(r["file_id"], {}).get("date"))
        return list(edges.values())

    def _stories(self) -> list[dict]:
        refs = [eid for eid, e in self.entities.items() if e["type"] == "docref"]
        uf = UnionFind()
        for r in refs:
            uf.find(r)
        for fid, eids in self.file_entities.items():
            here = [e for e in eids if e.startswith("docref:")]
            for a, b in zip(here, here[1:]):
                uf.union(a, b)
        for t in self.threads.values():
            here = sorted({e for m in t["messages"] for e in self.file_entities.get(m["file_id"], ()) if e.startswith("docref:")})
            for a, b in zip(here, here[1:]):
                uf.union(a, b)
        groups: dict[str, list[str]] = defaultdict(list)
        for r in refs:
            groups[uf.find(r)].append(r)

        mention_ctx: dict[tuple[str, str], str] = {}
        for m in self.mentions:
            if m["type"] == "docref":
                key = (m["file_id"], "docref:" + _slug(m["value"]))
                mention_ctx.setdefault(key, m["context"])
        amounts_by_file: dict[str, list[dict]] = defaultdict(list)
        for m in self.mentions:
            if m["type"] == "money":
                amounts_by_file[m["file_id"]].append(m)

        stories = []
        for members in groups.values():
            files: set[str] = set()
            for r in members:
                files |= self.entity_files.get(r, set())
            for fid in list(files):
                if fid in self.message_of:
                    t = self.threads[self.message_of[fid]["thread_id"]]
                    files |= {m["file_id"] for m in t["messages"]}
            files = {f for f in files if f in self.files}
            if not files:
                continue
            steps = []
            for fid in sorted(files, key=lambda f: (self.files[f]["date"] or "9999", self.files[f]["path"])):
                f = self.files[fid]
                msg = self.message_of.get(fid)
                author = f["author"] if (f["author"] or "").lower() not in signals.NOT_PEOPLE else ""
                who = (msg["sender"] if msg else None) or author or ""
                # Emails: their first real line. Documents: the passage that mentions the reference.
                what = (msg["snippet"] if msg and msg["snippet"] else None) or next(
                    (mention_ctx[(fid, r)] for r in members if (fid, r) in mention_ctx), None) or f["summary"] or f["name"]
                steps.append({"date": f["date"], "file_id": fid, "kind": f["kind"], "who": who, "what": what})
            first_seen = {r: min((self.files[f]["date"] or "9999") for f in self.entity_files.get(r, {"": None}) if f in self.files)
                          for r in members if self.entity_files.get(r)}
            ordered = sorted(members, key=lambda r: (first_seen.get(r, "9999"), self.name(r)))
            people = Counter(e for f in files for e in self.file_entities.get(f, ()) if e.startswith("person:"))
            subjects = Counter(self.threads[self.message_of[f]["thread_id"]]["title"] for f in files if f in self.message_of)
            aliases = {a.lower() for r in members for a in [self.name(r), *self.entities[r]["aliases"]]}
            amounts = []
            for fid in files:
                for m in amounts_by_file.get(fid, []):
                    if any(a in m["context"].lower() for a in aliases):
                        amounts.append({"value": m["value"], "file_id": fid, "context": m["context"]})
            dates = [s["date"] for s in steps if s["date"]]
            stories.append({
                "title": " → ".join(self.name(r) for r in ordered), "refs": ordered,
                "subject": subjects.most_common(1)[0][0] if subjects else None,
                "first_date": min(dates) if dates else None, "last_date": max(dates) if dates else None,
                "people": [self.name(p) for p, _ in people.most_common(8)], "amounts": amounts, "steps": steps,
            })
        stories.sort(key=lambda s: (-len(s["steps"]), s["first_date"] or "9999"))
        for i, s in enumerate(stories, start=1):
            s["id"] = f"s-{i}"
        return stories

    # --- checks ------------------------------------------------------------------------------------------------------

    def _checks(self, stories: list[dict]) -> list[dict]:
        checks: list[dict] = []

        def flag(severity: str, kind: str, title: str, detail: str, refs=(), files=()) -> None:
            checks.append({"severity": severity, "kind": kind, "title": title, "detail": detail,
                           "refs": list(refs), "files": list(dict.fromkeys(files))[:30]})

        # Two different amounts for the same reference (the amount nearest the reference, in the same passage).
        amounts: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        for m in self.mentions:
            if m["type"] != "money":
                continue
            ctx = m["context"]
            at = ctx.find(m["found"])
            refs = signals.find_docrefs(ctx)
            if at < 0 or not refs:
                continue
            nearest = min(refs, key=lambda r: min(abs(r[2] - at), abs(r[3] - at)))
            if min(abs(nearest[2] - at), abs(nearest[3] - at)) <= 80:
                amounts[nearest[1]][m["value"]].append(m["file_id"])
        for ref, values in amounts.items():
            if len(values) > 1:
                parts = [f"${float(v):,.2f} in {', '.join(self.files[f]['path'] for f in fs[:3] if f in self.files)}"
                         for v, fs in sorted(values.items(), key=lambda kv: float(kv[0]))]
                flag("high", "conflicting amounts", f"{ref} has {len(values)} different amounts",
                     "; ".join(parts), ["docref:" + _slug(ref)], [f for fs in values.values() for f in fs])

        # An RFI that was asked by email but never answered by anyone else.
        for eid, e in self.entities.items():
            if e["type"] != "docref" or not e["name"].startswith("RFI "):
                continue
            files = self.entity_files.get(eid, set())
            thread_ids = {self.message_of[f]["thread_id"] for f in files if f in self.message_of}
            if not thread_ids:
                continue
            answered = any(len({m["sender"] for m in self.threads[t]["messages"] if m["sender"]}) > 1 for t in thread_ids)
            if not answered:
                msgs = [m for t in thread_ids for m in self.threads[t]["messages"]]
                asker = ", ".join(sorted({m["sender"] for m in msgs if m["sender"]})) or "?"
                last = max((m["date"] for m in msgs if m["date"]), default="?")
                flag("medium", "no reply", f"{e['name']}: no reply found",
                     f"Asked by {asker} (last message {last}); no email from anyone else in its thread.",
                     [eid], [m["file_id"] for m in msgs])

        # A reference mentioned in files but with no document named for it.
        named: set[str] = set()
        for f in self.files.values():
            if f["kind"] == "email" and not f["ext"]:
                continue  # a message from a mailbox: its "name" is just its subject line
            for found, value, s, e in signals.find_docrefs(re.sub(r"[_]+", " ", f["name"].rsplit(".", 1)[0])):
                named.add(value)
        for eid, e in self.entities.items():
            if e["type"] != "docref" or e["name"].split(" ")[0] not in DOCUMENT_REFS and not any(
                    e["name"].startswith(p + " ") for p in DOCUMENT_REFS):
                continue
            if e["name"] in named:
                continue
            files = self.entity_files.get(eid, set())
            flag("medium" if len(files) >= 2 else "info", "missing document",
                 f"{e['name']} is mentioned but has no document of its own",
                 f"Mentioned in {len(files)} file{'s' if len(files) != 1 else ''}; no file is named for it. "
                 "It may be on the drive under another name, or missing.", [eid], files)

        # A photo showing a date after it was taken.
        dates_by_file: dict[str, list[str]] = defaultdict(list)
        for m in self.mentions:
            if m["type"] == "date" and m["value"].endswith("|day"):
                dates_by_file[m["file_id"]].append(m["value"].split("|")[0])
        for fid, f in self.files.items():
            taken = iso_day(f["doc_date"])
            if f["kind"] != "image" or not taken:
                continue
            later = sorted(d for d in dates_by_file.get(fid, []) if _days(taken, d) > 1)
            if later:
                flag("medium", "date conflict", f"{f['name']} shows a date after the photo was taken",
                     f"Taken {taken} (camera date) but shows {', '.join(later[:3])}: the camera clock may be wrong, "
                     "or the document was photographed before its date.", [], [fid])

        # A version dated after the one marked final.
        for members in self.versions.values():
            finals = [m for m in members if version_rank(self.files.get(m, {}).get("name", ""))[0] == 3]
            for fin in finals:
                fin_date = self.files[fin]["date"]
                newer = [m for m in members if m != fin and fin_date and (self.files[m]["date"] or "") > fin_date]
                for m in newer:
                    flag("medium", "after final", f"{self.files[m]['name']} is newer than {self.files[fin]['name']}",
                         f"{self.files[m]['name']} is dated {self.files[m]['date']}, after the final version "
                         f"({fin_date}). Check which one was issued.", [], [fin, m])

        # Files that other files need (xrefs, linked images and workbooks) or mention, but that aren't in the folder.
        from .references import missing_targets

        structural = {"xref", "linked image", "PDF underlay", "DWF underlay", "DGN underlay", "underlay",
                      "linked workbook", "linked object"}
        for g in missing_targets(self.store):
            name = g["original"].replace("/", "\\").rsplit("\\", 1)[-1]
            kinds = ", ".join(f"{k} ×{n}" if n > 1 else k for k, n in g["kinds"].items())
            needed = bool(set(g["kinds"]) & structural)
            flag("high" if needed else "medium", "missing file", f"Referenced file not found: {name}",
                 f"Referenced as {g['original']} ({kinds}) by {len(g['by'])} file{'s' if len(g['by']) != 1 else ''}"
                 + (f"; expected in this folder at {g['expected']}" if g["expected"] else "")
                 + (". Files that use it are incomplete without it." if needed else ".")
                 + " It may still be at the original location, or under another name.",
                 [], [b["file_id"] for b in g["by"]])
        for r in self.refs:
            if r["status"] == "ambiguous":
                candidates = json.loads(r["candidates"] or "[]")
                flag("info", "unclear reference", f"{r['normalized'].rsplit(chr(92), 1)[-1]} matches {len(candidates)} files",
                     f"{r['kind']} {r['normalized']} could be any of: {', '.join(candidates[:5])}.", [], [r["file_id"]])

        # Long silences: no dated emails, photos or documents for a while.
        days = sorted({e["date"] for e in self.events if e["kind"] in ("email", "photo", "document") and len(e["date"]) == 10})
        for a, b in zip(days, days[1:]):
            gap = _days(a, b)
            if gap > GAP_DAYS:
                flag("info", "quiet period", f"Nothing dated between {a} and {b} ({gap} days)",
                     "No emails, photos or dated documents in this period. Files from it may be missing from the drive, "
                     "or the work paused.")

        checks.sort(key=lambda c: (SEVERITY_ORDER[c["severity"]], c["kind"], c["title"]))
        for i, c in enumerate(checks, start=1):
            c["id"] = f"c-{i}"
        for s in stories:
            s["checks"] = [c["id"] for c in checks if set(c["refs"]) & set(s["refs"])]
        return checks

    def _save(self, edges, stories, checks) -> None:
        db = self.store.db
        with self.store.lock:
            db.executescript(SCHEMA)
            db.executemany("INSERT INTO intel_edges VALUES (?, ?, ?, ?, ?, ?, ?)", [
                (e["src"], e["dst"], e["kind"], e["weight"], e["first_date"], e["last_date"], json.dumps(e["evidence"]))
                for e in edges])
            for s in stories:
                db.execute("INSERT INTO intel_stories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (s["id"], s["title"], s["subject"], json.dumps(s["refs"]), s["first_date"], s["last_date"],
                            len(s["steps"]), json.dumps(s["people"]), json.dumps(s["amounts"])))
                db.executemany("INSERT INTO intel_story_steps VALUES (?, ?, ?, ?, ?, ?, ?)", [
                    (s["id"], i, st["date"], st["file_id"], st["kind"], st["who"], st["what"])
                    for i, st in enumerate(s["steps"], start=1)])
            db.executemany("INSERT INTO intel_checks VALUES (?, ?, ?, ?, ?, ?, ?)", [
                (c["id"], c["severity"], c["kind"], c["title"], c["detail"], json.dumps(c["refs"]), json.dumps(c["files"]))
                for c in checks])
            db.commit()
        self.store.set_meta("insights_built", now())


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:80] or "x"


def _days(a: str, b: str) -> int:
    try:
        return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days
    except ValueError:
        return 0


# --- pages -------------------------------------------------------------------------------------------------------------


class Pages:
    def __init__(self, insights: Insights):
        self.i = insights
        self.stamp = (f"Found automatically on {now()} by `analyze.py intel`, from the extracted text; not checked by a "
                      "person. Rebuilt on every run.")

    def href(self, file_id: str) -> str:
        return str(PurePosixPath("..", "files", file_id[:2], file_id, "content.txt"))

    def link(self, file_id: str) -> str:
        f = self.i.files.get(file_id, {})
        label = (f.get("path") or file_id).replace("[", "(").replace("]", ")")
        return f"[{label}]({self.href(file_id)})"

    def write(self, name: str, text: str) -> None:
        (self.i.dir / name).write_text(text, encoding="utf-8")

    def write_all(self, edges, stories, checks) -> None:
        self.stories_md(stories, checks)
        self.checks_md(checks)
        self.csvs(edges, stories, checks)
        self.graph_html(edges)
        self.timeline_html(stories, checks)

    def stories_md(self, stories, checks) -> None:
        by_id = {c["id"]: c for c in checks}
        lines = ["# Story lines", "", f"*{self.stamp}*", "",
                 "Each RFI, change order, submittal and other reference, followed from first mention to last. References "
                 "that appear in the same files or email threads are told as one story.", ""]
        long = [s for s in stories if len(s["steps"]) > 1]
        for s in long:
            lines += [f"## {s['title']}" + (f": {s['subject']}" if s["subject"] else ""), "",
                      f"{len(s['steps'])} files, {s['first_date'] or '?'} to {s['last_date'] or '?'}"
                      + (f"; people: {', '.join(s['people'])}" if s["people"] else ""), ""]
            if s["amounts"]:
                values = sorted({float(a["value"]) for a in s["amounts"]})
                lines += ["Amounts mentioned: " + ", ".join(f"${v:,.2f}" for v in values), ""]
            for cid in s["checks"]:
                lines += [f"> **Check ({by_id[cid]['severity']}):** {by_id[cid]['title']}. {by_id[cid]['detail']}", ""]
            for n, st in enumerate(s["steps"], start=1):
                who = f" **{st['who']}**:" if st["who"] else ""
                lines.append(f"{n}. {st['date'] or '(no date)'} ({st['kind']}){who} \"{st['what'][:220]}\" — {self.link(st['file_id'])}")
            lines.append("")
        single = [s for s in stories if len(s["steps"]) == 1]
        if single:
            lines += ["## Mentioned in one file only", ""]
            lines += [f"- {s['title']}: {self.link(s['steps'][0]['file_id'])}" for s in single]
        if not stories:
            lines.append("(no document references found)")
        self.write("STORIES.md", "\n".join(lines).rstrip() + "\n")

    def checks_md(self, checks) -> None:
        titles = {"high": "Needs attention", "medium": "Worth checking", "info": "For information"}
        lines = ["# Checks", "", f"*{self.stamp}*", "",
                 "Things in the files that look inconsistent or incomplete. Each is a lead to check against the files, "
                 "not a conclusion.", ""]
        for severity in ("high", "medium", "info"):
            group = [c for c in checks if c["severity"] == severity]
            if not group:
                continue
            lines += [f"## {titles[severity]} ({len(group)})", ""]
            for c in group:
                lines += [f"### {c['title']}", "", f"*{c['kind']}* — {c['detail']}", ""]
                if c["files"]:
                    lines.append("Files: " + "; ".join(self.link(f) for f in c["files"][:10]))
                    lines.append("")
        if not checks:
            lines.append("(nothing found)")
        self.write("CHECKS.md", "\n".join(lines).rstrip() + "\n")

    def csvs(self, edges, stories, checks) -> None:
        def table(name, header, rows):
            with open(self.i.dir / name, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(header)
                w.writerows(rows)

        label = lambda n: self.i.files[n[5:]]["path"] if n.startswith("file:") and n[5:] in self.i.files else self.i.name(n)  # noqa: E731
        table("edges.csv", ["from", "to", "kind", "weight", "first_date", "last_date", "from_id", "to_id"],
              [(label(e["src"]), label(e["dst"]), e["kind"], e["weight"], e["first_date"], e["last_date"], e["src"], e["dst"])
               for e in edges])
        table("stories.csv", ["story", "title", "subject", "position", "date", "kind", "who", "what", "file", "file_id"],
              [(s["id"], s["title"], s["subject"], n, st["date"], st["kind"], st["who"], st["what"],
                self.i.files[st["file_id"]]["path"], st["file_id"]) for s in stories for n, st in enumerate(s["steps"], start=1)])
        table("checks.csv", ["check", "severity", "kind", "title", "detail", "files"],
              [(c["id"], c["severity"], c["kind"], c["title"], c["detail"],
                "; ".join(self.i.files[f]["path"] for f in c["files"] if f in self.i.files)) for c in checks])

    # Interactive pages: plain HTML + JavaScript with the data embedded, so they open from disk with no internet.

    def _page(self, title: str, data: dict, body: str, script: str) -> str:
        payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
        return (PAGE_TEMPLATE.replace("{{TITLE}}", title).replace("{{BODY}}", body)
                .replace("{{DATA}}", payload).replace("{{SCRIPT}}", script).replace("{{STAMP}}", self.stamp))

    def graph_html(self, edges) -> None:
        ents = sorted(self.i.entities.values(), key=lambda e: -e["files"])[:400]
        keep = {e["id"] for e in ents}
        nodes = []
        for e in ents:
            files = sorted(self.i.entity_files.get(e["id"], ()), key=lambda f: self.i.files.get(f, {}).get("date") or "")
            nodes.append({"id": e["id"], "label": e["name"], "type": e["type"], "files": e["files"],
                          "first": e["first_date"], "last": e["last_date"],
                          "aliases": [a for a in e["aliases"] if a != e["name"]][:12],
                          "links": [[self.i.files[f]["path"], self.href(f), self.i.files[f]["date"]]
                                    for f in files[:40] if f in self.i.files]})
        links = [{"s": e["src"], "t": e["dst"], "k": e["kind"], "w": e["weight"]}
                 for e in edges if e["src"] in keep and e["dst"] in keep and e["kind"] in ("emailed", "together")]
        data = {"nodes": nodes, "links": links, "colors": TYPE_COLORS}
        self.write("graph.html", self._page("Project connections", data, GRAPH_BODY, GRAPH_SCRIPT))

    def timeline_html(self, stories, checks) -> None:
        events = []
        mentioned = 0
        for e in self.i.events:
            if e["kind"] == "mentioned":
                mentioned += 1
                if mentioned > 20000:
                    continue
            f = self.i.files.get(e["file_id"], {})
            events.append({"d": e["date"], "k": e["kind"], "c": e["confidence"], "t": e["title"], "f": e["file_id"],
                           "p": f.get("path", ""), "h": self.href(e["file_id"]), "w": e["location"] or ""})
        files_of = lambda fids: sorted(fids)  # noqa: E731
        filters = [{"id": s["id"], "label": f"Story: {s['title']}", "files": files_of({st['file_id'] for st in s['steps']})}
                   for s in stories if len(s["steps"]) > 1]
        top = sorted(self.i.entities.values(), key=lambda e: -e["files"])[:300]
        filters += [{"id": e["id"], "label": f"{e['type'].title()}: {e['name']}",
                     "files": files_of(self.i.entity_files.get(e["id"], ()))} for e in top]
        data = {"events": events, "filters": filters,
                "checks": [{"s": c["severity"], "t": c["title"], "d": c["detail"]} for c in checks]}
        self.write("timeline.html", self._page("Project timeline", data, TIMELINE_BODY, TIMELINE_SCRIPT))


PAGE_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title>
<style>
:root { --bg:#f7f7f5; --panel:#ffffff; --text:#1f2328; --muted:#5b6370; --line:#d9dce1; --accent:#2563eb;
        --high:#b42318; --medium:#b54708; --info:#475467; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#16181d; --panel:#1f2229; --text:#e6e8eb; --muted:#9aa3ae; --line:#353a44; --accent:#6ea0ff;
          --high:#f97066; --medium:#fdb022; --info:#98a2b3; }
}
* { box-sizing: border-box; }
body { margin:0; font:14px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; background:var(--bg); color:var(--text); }
header { padding:12px 16px; border-bottom:1px solid var(--line); background:var(--panel); display:flex; gap:12px;
         flex-wrap:wrap; align-items:center; }
header h1 { font-size:16px; margin:0 12px 0 0; }
input[type=search], select { font:inherit; padding:5px 8px; border:1px solid var(--line); border-radius:6px;
         background:var(--bg); color:var(--text); min-width:200px; }
label.chk { display:inline-flex; gap:4px; align-items:center; color:var(--muted); cursor:pointer; }
.muted { color:var(--muted); }
a { color:var(--accent); }
footer { padding:8px 16px; color:var(--muted); font-size:12px; }
</style>
</head>
<body>
{{BODY}}
<footer>{{STAMP}}</footer>
<script id="data" type="application/json">{{DATA}}</script>
<script>
const DATA = JSON.parse(document.getElementById('data').textContent);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
{{SCRIPT}}
</script>
</body>
</html>
"""

GRAPH_BODY = """
<header>
  <h1>Project connections</h1>
  <input type="search" id="q" placeholder="Find a person, place, RFI, sheet...">
  <span id="types"></span>
  <label class="chk"><input type="checkbox" id="kEmailed" checked> emailed</label>
  <label class="chk"><input type="checkbox" id="kTogether" checked> appear together</label>
  <label class="chk">min shared files <input type="range" id="minw" min="1" max="10" value="1"><span id="minwv">1</span></label>
</header>
<style>
#wrap { display:grid; grid-template-columns: 1fr 340px; height: calc(100vh - 110px); min-height:420px; }
#c { width:100%; height:100%; display:block; cursor:grab; }
#side { border-left:1px solid var(--line); background:var(--panel); padding:12px 14px; overflow:auto; }
#side h2 { font-size:16px; margin:0 0 4px; }
#side ul { padding-left:18px; margin:6px 0 12px; }
.dot { display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:4px; vertical-align:middle; }
@media (max-width: 760px) { #wrap { grid-template-columns: 1fr; height:auto; } #c { height:60vh; } #side { border-left:0; border-top:1px solid var(--line); } }
</style>
<div id="wrap"><canvas id="c"></canvas><div id="side"><p class="muted">Click a dot to see who or what it is, its files and its
connections. Drag dots to rearrange, drag the background to move, scroll to zoom. Bigger dots appear in more files.</p></div></div>
"""

GRAPH_SCRIPT = r"""
const canvas = document.getElementById('c'), ctx = canvas.getContext('2d'), side = document.getElementById('side');
const kEmailed = document.getElementById('kEmailed'), kTogether = document.getElementById('kTogether');
const minw = document.getElementById('minw'), minwv = document.getElementById('minwv');
const nodes = DATA.nodes.map((n, i) => ({...n, x: Math.cos(i * 2.399) * (40 + 6 * Math.sqrt(i)) , y: Math.sin(i * 2.399) * (40 + 6 * Math.sqrt(i)), vx: 0, vy: 0,
  r: Math.min(24, 4 + 2.2 * Math.sqrt(n.files || 1))}));
const byId = Object.fromEntries(nodes.map(n => [n.id, n]));
const links = DATA.links.filter(l => byId[l.s] && byId[l.t]).map(l => ({...l, a: byId[l.s], b: byId[l.t]}));
const typeOn = {}; const typesEl = document.getElementById('types');
[...new Set(nodes.map(n => n.type))].forEach(t => { typeOn[t] = true;
  typesEl.insertAdjacentHTML('beforeend', `<label class="chk"><input type="checkbox" data-t="${t}" checked><span class="dot" style="background:${DATA.colors[t] || '#888'}"></span>${t}</label> `); });
typesEl.addEventListener('change', e => { typeOn[e.target.dataset.t] = e.target.checked; heat(); });
let view = {x: 0, y: 0, k: 1}, selected = null, query = '', alpha = 1, W = 0, H = 0;
const visibleNode = n => typeOn[n.type];
const visibleLink = l => visibleNode(l.a) && visibleNode(l.b) && (l.k === 'emailed' ? kEmailed.checked : kTogether.checked) && (l.k !== 'together' || l.w >= +minw.value);
function resize() { const r = canvas.getBoundingClientRect(), d = devicePixelRatio || 1; W = r.width; H = r.height; canvas.width = W * d; canvas.height = H * d; ctx.setTransform(d, 0, 0, d, 0, 0); }
function heat() { alpha = Math.max(alpha, 0.5); }
function step() {
  const vis = nodes.filter(visibleNode);
  for (let i = 0; i < vis.length; i++) for (let j = i + 1; j < vis.length; j++) {
    const a = vis[i], b = vis[j]; let dx = b.x - a.x, dy = b.y - a.y, d2 = dx * dx + dy * dy || 0.01;
    if (d2 > 160000) continue; const f = 2600 / d2 * alpha, d = Math.sqrt(d2); dx /= d; dy /= d;
    a.vx -= dx * f; a.vy -= dy * f; b.vx += dx * f; b.vy += dy * f; }
  for (const l of links) { if (!visibleLink(l)) continue; const a = l.a, b = l.b; const dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) || 1;
    const f = (d - 120) * 0.015 * alpha * Math.min(3, 1 + Math.log(l.w)); a.vx += dx / d * f; a.vy += dy / d * f; b.vx -= dx / d * f; b.vy -= dy / d * f; }
  for (const n of vis) { if (n === drag) continue; n.vx -= n.x * 0.003 * alpha; n.vy -= n.y * 0.003 * alpha; n.x += n.vx; n.y += n.vy; n.vx *= 0.6; n.vy *= 0.6; }
  alpha *= 0.985;
}
function neighbors(n) { return links.filter(l => visibleLink(l) && (l.a === n || l.b === n)); }
function draw() {
  ctx.clearRect(0, 0, W, H); ctx.save(); ctx.translate(W / 2 + view.x, H / 2 + view.y); ctx.scale(view.k, view.k);
  const css = getComputedStyle(document.documentElement), line = css.getPropertyValue('--line'), text = css.getPropertyValue('--text');
  const near = selected ? new Set(neighbors(selected).flatMap(l => [l.a, l.b])) : null;
  for (const l of links) { if (!visibleLink(l)) continue; const hot = selected && (l.a === selected || l.b === selected);
    ctx.strokeStyle = hot ? (DATA.colors[selected.type] || '#888') : line; ctx.globalAlpha = selected && !hot ? 0.25 : 0.9;
    ctx.lineWidth = Math.min(5, 0.6 + Math.log(1 + l.w)) / view.k * (hot ? 1.6 : 1); if (l.k === 'emailed') ctx.setLineDash([4 / view.k, 3 / view.k]); else ctx.setLineDash([]);
    ctx.beginPath(); ctx.moveTo(l.a.x, l.a.y); ctx.lineTo(l.b.x, l.b.y); ctx.stroke(); }
  ctx.setLineDash([]);
  for (const n of nodes) { if (!visibleNode(n)) continue; const match = query && (n.label.toLowerCase().includes(query) || n.aliases.some(a => a.toLowerCase().includes(query)));
    ctx.globalAlpha = (near && !near.has(n) && n !== selected) || (query && !match) ? 0.25 : 1;
    ctx.fillStyle = DATA.colors[n.type] || '#888'; ctx.beginPath(); ctx.arc(n.x, n.y, n.r, 0, 7); ctx.fill();
    if (n === selected || match) { ctx.lineWidth = 3 / view.k; ctx.strokeStyle = text; ctx.stroke(); }
    if (nodes.length <= 60 || n.r > 9 || n === selected || match || (near && near.has(n)) || view.k > 1.6) { ctx.fillStyle = text; ctx.font = `${12 / view.k}px system-ui, sans-serif`; ctx.fillText(n.label, n.x + n.r + 3 / view.k, n.y + 4 / view.k); } }
  ctx.restore(); ctx.globalAlpha = 1;
}
function loop() { if (alpha > 0.02) step(); draw(); requestAnimationFrame(loop); }
const toWorld = (px, py) => [(px - W / 2 - view.x) / view.k, (py - H / 2 - view.y) / view.k];
function hit(px, py) { const [x, y] = toWorld(px, py); let best = null; for (const n of nodes) { if (!visibleNode(n)) continue; const d = Math.hypot(n.x - x, n.y - y); if (d <= n.r + 3 / view.k && (!best || d < best.d)) best = {n, d}; } return best && best.n; }
let drag = null, pan = null, moved = false;
canvas.addEventListener('pointerdown', e => { const r = canvas.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top; drag = hit(px, py); moved = false;
  if (!drag) pan = {x: e.clientX - view.x, y: e.clientY - view.y}; canvas.setPointerCapture(e.pointerId); });
canvas.addEventListener('pointermove', e => { moved = true; if (drag) { const r = canvas.getBoundingClientRect(); [drag.x, drag.y] = toWorld(e.clientX - r.left, e.clientY - r.top); drag.vx = drag.vy = 0; heat(); }
  else if (pan) { view.x = e.clientX - pan.x; view.y = e.clientY - pan.y; } });
canvas.addEventListener('pointerup', e => { if (drag && !moved) select(drag); else if (!drag && !moved) select(null); drag = null; pan = null; });
canvas.addEventListener('wheel', e => { e.preventDefault(); const r = canvas.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top, [wx, wy] = toWorld(px, py);
  view.k = Math.min(6, Math.max(0.15, view.k * (e.deltaY < 0 ? 1.15 : 1 / 1.15))); view.x = px - W / 2 - wx * view.k; view.y = py - H / 2 - wy * view.k; }, {passive: false});
function select(n) { selected = n; if (!n) { side.innerHTML = '<p class="muted">Click a dot to see its files and connections.</p>'; return; }
  // One line per connected person or thing, with every way they're connected.
  const per = new Map();
  for (const l of neighbors(n)) { const o = l.a === n ? l.b : l.a, e = per.get(o) || {o, score: 0, parts: []};
    e.score += l.w; e.parts.push(l.k === 'together' ? `together in ${l.w} file${l.w === 1 ? '' : 's'}` : (l.a === n ? `emailed them ${l.w}×` : `emailed by them ${l.w}×`)); per.set(o, e); }
  const nb = [...per.values()].sort((a, b) => b.score - a.score);
  side.innerHTML = `<h2><span class="dot" style="background:${DATA.colors[n.type]}"></span>${esc(n.label)}</h2>
    <div class="muted">${esc(n.type)} · ${n.files} file${n.files === 1 ? '' : 's'} · ${esc(n.first || '?')} to ${esc(n.last || '?')}</div>
    ${n.aliases.length ? `<p>Also written: ${n.aliases.map(esc).join(', ')}</p>` : ''}
    <h3>Connections (${nb.length})</h3><ul>${nb.slice(0, 40).map(({o, parts}) =>
      `<li><a href="#" data-id="${esc(o.id)}">${esc(o.label)}</a> <span class="muted">${parts.join(' · ')}</span></li>`).join('')}</ul>
    <h3>Files</h3><ul>${n.links.map(([p, h, d]) => `<li><a href="${esc(h)}" target="_blank">${esc(p)}</a> <span class="muted">${esc(d || '')}</span></li>`).join('')}</ul>
    ${n.files > n.links.length ? `<p class="muted">… ${n.files - n.links.length} more: analyze.py find</p>` : ''}`; }
side.addEventListener('click', e => { const id = e.target.dataset && e.target.dataset.id; if (id) { e.preventDefault(); select(byId[id]); } });
const q = document.getElementById('q');
q.addEventListener('input', () => { query = q.value.trim().toLowerCase(); });
q.addEventListener('keydown', e => { if (e.key === 'Enter') { const m = nodes.find(n => visibleNode(n) && (n.label.toLowerCase().includes(query) || n.aliases.some(a => a.toLowerCase().includes(query)))); if (m) { select(m); view.x = -m.x * view.k; view.y = -m.y * view.k; } } });
[kEmailed, kTogether, minw].forEach(el => el.addEventListener('input', () => { minwv.textContent = minw.value; heat(); }));
function fit() { const vis = nodes.filter(visibleNode); if (!vis.length) return;
  const xs = vis.map(n => n.x), ys = vis.map(n => n.y), x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  view.k = Math.min(2.5, Math.max(0.15, Math.min(W / (x1 - x0 + 160), H / (y1 - y0 + 120))));
  view.x = -(x0 + x1) / 2 * view.k; view.y = -(y0 + y1) / 2 * view.k; }
addEventListener('resize', resize); resize(); for (let i = 0; i < 400; i++) step(); alpha = 0.2; fit(); loop();
"""

TIMELINE_BODY = """
<header>
  <h1>Project timeline</h1>
  <input type="search" id="q" placeholder="Filter text...">
  <select id="focus"><option value="">Everything</option></select>
  <span id="conf"></span>
  <span id="kinds"></span>
</header>
<style>
main { max-width: 1100px; margin: 0 auto; padding: 12px 16px; }
#hist { width:100%; height:90px; display:block; margin: 4px 0 8px; }
#hist rect { fill: var(--accent); opacity: .75; cursor: pointer; } #hist rect:hover { opacity: 1; }
#checks { margin: 8px 0 16px; }
.check { border-left: 3px solid var(--info); padding: 4px 10px; margin: 6px 0; background: var(--panel); }
.check.high { border-color: var(--high); } .check.medium { border-color: var(--medium); }
h2 { font-size: 15px; margin: 18px 0 6px; padding-top: 6px; border-top: 1px solid var(--line); }
h3 { font-size: 13px; margin: 10px 0 4px; color: var(--muted); }
.ev { display: grid; grid-template-columns: 88px 1fr; gap: 8px; padding: 3px 0; }
.badge { font-size: 11px; padding: 1px 6px; border-radius: 10px; border: 1px solid var(--line); color: var(--muted); text-align:center; height: fit-content; }
.badge.high { color: var(--text); border-color: var(--accent); }
.ev .src { color: var(--muted); font-size: 12px; }
#more { margin: 12px 0; font: inherit; padding: 6px 12px; border-radius: 6px; border: 1px solid var(--line); background: var(--panel); color: var(--text); cursor: pointer; }
</style>
<main>
  <div id="checks"></div>
  <svg id="hist" role="img" aria-label="Events per month"></svg>
  <div class="muted" id="count"></div>
  <div id="list"></div>
  <button id="more" hidden>Show more</button>
</main>
"""

TIMELINE_SCRIPT = r"""
const KINDS = ['email', 'photo', 'document', 'mentioned', 'modified'], CONF = ['high', 'medium', 'low'];
const on = {k: Object.fromEntries(KINDS.map(k => [k, k !== 'modified'])), c: Object.fromEntries(CONF.map(c => [c, true]))};
const box = (grp, v, label) => `<label class="chk"><input type="checkbox" data-g="${grp}" data-v="${v}" ${on[grp][v] ? 'checked' : ''}>${label}</label> `;
document.getElementById('conf').innerHTML = CONF.map(c => box('c', c, c)).join('');
document.getElementById('kinds').innerHTML = KINDS.map(k => box('k', k, k)).join('');
const focus = document.getElementById('focus');
DATA.filters.forEach((f, i) => focus.insertAdjacentHTML('beforeend', `<option value="${i}">${esc(f.label)} (${f.files.length})</option>`));
document.getElementById('checks').innerHTML = DATA.checks.filter(c => c.s !== 'info').map(c => `<div class="check ${c.s}"><b>${esc(c.t)}</b> <span class="muted">${esc(c.d)}</span></div>`).join('')
  + (DATA.checks.length ? '<div class="muted">All checks: CHECKS.md</div>' : '');
let limit = 1500;
function filtered() { const q = document.getElementById('q').value.trim().toLowerCase(); const f = focus.value === '' ? null : new Set(DATA.filters[+focus.value].files);
  return DATA.events.filter(e => on.k[e.k] && on.c[e.c] && (!f || f.has(e.f)) && (!q || (e.t + ' ' + e.p).toLowerCase().includes(q))); }
function render() {
  const evs = filtered(); document.getElementById('count').textContent = `${evs.length.toLocaleString()} events`;
  const months = {}; evs.forEach(e => { const m = e.d.slice(0, 7); months[m] = (months[m] || 0) + 1; });
  // Every month from first to last, empty ones included, so quiet periods show as gaps.
  const have = Object.keys(months).sort(), keys = [];
  if (have.length) { let [y, m] = have[0].split('-').map(Number); const [ly, lm] = have[have.length - 1].split('-').map(Number);
    while ((y < ly || (y === ly && m <= lm)) && keys.length < 600) { keys.push(`${y}-${String(m).padStart(2, '0')}`); m++; if (m > 12) { m = 1; y++; } } }
  const svg = document.getElementById('hist'), w = svg.clientWidth || 800, h = 90, max = Math.max(1, ...Object.values(months));
  const bw = keys.length ? w / keys.length : w;
  svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
  svg.innerHTML = keys.map((k, i) => { const n = months[k] || 0; if (!n) return ''; const bh = Math.max(2, (h - 16) * n / max); return `<rect x="${i * bw + 1}" y="${h - 14 - bh}" width="${Math.max(1, bw - 2)}" height="${bh}" data-m="${k}"><title>${k}: ${n}</title></rect>`; }).join('')
    + (keys.length ? `<text x="0" y="${h - 2}" font-size="11" fill="currentColor">${keys[0]}</text><text x="${w}" y="${h - 2}" font-size="11" text-anchor="end" fill="currentColor">${keys[keys.length - 1]}</text>` : '');
  let html = '', month = '', day = '';
  evs.slice(0, limit).forEach(e => { const m = e.d.slice(0, 7);
    if (m !== month) { month = m; html += `<h2 id="m-${m}">${m}</h2>`; day = ''; }
    if (e.d !== day) { day = e.d; html += `<h3>${esc(e.d)}${e.d.length === 7 ? ' (month only)' : ''}</h3>`; }
    html += `<div class="ev"><span class="badge ${e.c}">${esc(e.k)}</span><div>${e.k === 'mentioned' ? '“' + esc(e.t) + '”' : esc(e.t)}
      <div class="src"><a href="${esc(e.h)}" target="_blank">${esc(e.p)}</a>${e.w ? ' · ' + esc(e.w) : ''} · ${esc(e.c)} confidence</div></div></div>`; });
  document.getElementById('list').innerHTML = html || '<p class="muted">No events match.</p>';
  document.getElementById('more').hidden = evs.length <= limit;
}
document.querySelector('header').addEventListener('input', e => { if (e.target.dataset.g) on[e.target.dataset.g][e.target.dataset.v] = e.target.checked; limit = 1500; render(); });
document.getElementById('hist').addEventListener('click', e => { const m = e.target.dataset && e.target.dataset.m; if (m) { const el = document.getElementById('m-' + m); if (el) el.scrollIntoView({behavior: 'smooth'}); } });
document.getElementById('more').addEventListener('click', () => { limit += 1500; render(); });
addEventListener('resize', render); render();
"""
