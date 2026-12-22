"""Project knowledge base (step 2): record what's learned from reading the job's files, in the project database.

    python kb.py init          --project "Elm Street Drainage"                 name the job (first time only)
    python kb.py next          --project NAME [--count 20] [--budget 80000]   what to read next
    python kb.py read          --project NAME FILE [--part p.3]               print a file's text (Markdown)
    python kb.py add-summary   --project NAME --file <id> --summary "..." [--point ...] [--person ...] [--date ...]
    python kb.py add-fact      --project NAME --fact "..." --source <id>[@p.3] [--topic person:J. Smith] [--date 2026-10-03]
                               [--confidence high|medium|low] [--key] [--supersedes fact-N] [--conflicts-with fact-N]
    python kb.py add-question  --project NAME --question "..." [--topic ...] [--source ...]
    python kb.py answer        --project NAME --id q-3 --answer "..."
    python kb.py preference    --project NAME add "The 2019 folder holds superseded drafts" | list | remove rule-2
    python kb.py practices     list | add "Storm pipe minimum slope is 0.5%." [--topic storm] | remove practice-3
    python kb.py import        --project NAME batch.jsonl                    many summaries/facts/questions at once
    python kb.py search        --project NAME culvert size                    facts, summaries and every file's text
    python kb.py changes       --project NAME [coding] [--since 2026-01-01]  requirement changes, newest first
    python kb.py latest        --project NAME C-101                              the latest version of a file, and the others
    python kb.py people        --project NAME [--name Lee] [--csv people.csv]  who worked on the job and when
    python kb.py sections      --project NAME [--name C-2] [--station 12+50]    how its section views are annotated
    python kb.py whats-new     --project NAME [--since 2026-10-01] [--full]   files added, changed, removed by updates
    python kb.py status       --project NAME
    python kb.py report        --project NAME --to D:\\Reports                 every report and view, written on request
    python kb.py export        --project NAME --to E:\\Job.db [--no-text] [--by NAME] [--note TEXT]   a snapshot
    python kb.py import-package E:\\Job.db [--source F:\\Job] [--project NAME]   set up a package on this computer
    python kb.py merge         --project NAME E:\\Job.db [--by NAME]           add someone's knowledge

The knowledge lives in the job's project database (<shared>\\projects\\<slug>.db, shared with Civil 3D MCP and TBC
MCP; see docs/suite-knowledge.md), next to every file's text that `analyze.py run` stored. --project NAME picks the
job; --db PATH picks a database file directly. The intended workflow: init once; then repeat `next` -> `read` each
listed file -> add-summary for each, add-fact / add-question for what they say; `report --to DIR` whenever a set of
readable pages is wanted. See docs/knowledge-base-design.md, and docs/TRANSFER-AND-MERGE.md for moving and combining
knowledge.

Like analyze.py it only reads the job: a command that opens a job's database first protects the job's folders against
writes (readonly.protect), and nothing it writes (reports, packages) may go into the job folder or onto a network
drive. The logic lives in analyzer/knowledge.py, practices.py, views.py, transfer.py and people.py.

Commands and options
--------------------
init --project NAME
    Names the job in its database (renames it on a later call).
status
    Files read of readable (and characters), facts (current, key, superseded, per tool), questions, rules, merges.
next [--count N] [--budget CHARS] [--order folder|important]
    The next unread files, each with its id, kind, size in characters and path. Read each with `kb.py read <id>`.
read FILE [--part LABEL]
    A file's text, as Markdown, part by part ('## p.3', '## Sheet Budget', '## Layout C-104' ...); --part prints one.
add-summary / add-fact / add-question / answer / preference / import
    As described above; sources are a file id, '<id>@p.3', an exact path, or 'user'.
practices list | add TEXT... [--topic T]... | remove practice-N
    The suite's good practices (<shared>\\practices.json): engineering and company practice for every job. add only
    when the user says so; remove only the analyzer's own.
search WORDS... [--limit N]
    Facts and summaries containing the words, then the best matching passages in the files' own text.
changes [WORDS...] [--since DATE] [--limit N]
    The requirement changes `analyze.py intel` found ("going forward", "no longer", "revised spec", "please use" in an
    email's own words or a document), newest first, with who said it and the file. Found by wording, not understood:
    read each, then record the current standard with add-fact (--supersedes fact-N when it replaces an earlier one).
whats-new [--since DATE] [--change added|changed|removed|moved|restored] [--full] [--limit N]
    What `analyze.py update` (any run after the first) found in the job folder, newest first: files added; files
    changed, with what changed (title block, lines added and removed, format); files removed (their knowledge is
    kept), moved or back. --full also prints the lines added and removed and every format change.
report --to DIR
    REPORT.md, inventory.csv, the reference reports, the automatic connections and the knowledge views (OVERVIEW,
    FACTS-TIMELINE, PEOPLE, ISSUES, INDEX) written into DIR. Nothing is kept otherwise.
export --to FILE [--no-text] [--by NAME] [--note TEXT]
    A snapshot of the job's database to carry to another computer or give to someone (transfer.py).
import-package FILE [--source DIR] [--project NAME]
    Puts a package in place as this computer's database of the job; refused when one exists (merge instead).
merge FROM [--by NAME]
    Adds the knowledge in FROM (a package or another database of the same job) to this one.

Exit codes: 0 on success; 1 when a problem was reported ("error: ...") or an import line failed.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    from analyzer import __version__, practices, projectdb, readonly, transfer
    from analyzer.knowledge import TOOL_LABELS, Knowledge, KnowledgeError
    from analyzer.report import write_all
    from analyzer.store import Store
except ImportError as missing_package:   # a new computer: say what to do, not where Python stopped
    sys.exit(f"Project Analyzer isn't fully installed yet ({missing_package}). `python analyze.py install` installs "
             "what's missing.")


def cmd_init(kb: Knowledge, a) -> None:
    """`kb.py init --project NAME [--name NEW]`: names the job in its database (renames it on a later call) and
    prints where the knowledge base is."""
    project = kb.init(a.name or a.project)
    print(f"Knowledge base for '{project['name']}' in {kb.store.path}")


def cmd_status(kb: Knowledge, a) -> None:
    """`kb.py status --project NAME`: the reading progress (files and characters read of those readable), the facts
    (current, key, superseded, and how many each suite tool recorded), the questions, the rules, and every merge and
    package import the job has had."""
    project = kb.require_project()
    p = kb.progress()
    pct = 100 * p["files_read"] / max(p["readable_files"], 1)
    print(f"{project['name']}  ({kb.store.path})")
    print(f"  files read     {p['files_read']:,} of {p['readable_files']:,} ({pct:.0f}%), "
          f"{p['chars_read']:,} of {p['readable_chars']:,} characters")
    print(f"  facts          {p['facts_current']:,} current, {p['key_facts']:,} key, "
          f"{p['facts'] - p['facts_current']:,} superseded"
          + ("; by " + ", ".join(f"{TOOL_LABELS.get(t, t)} {n}" for t, n in sorted(p["facts_by_tool"].items()))
             if p["facts_by_tool"] else ""))
    print(f"  questions      {p['questions_open']:,} open, {p['questions_answered']:,} answered")
    print(f"  rules          {p['preferences']:,}")
    for m in project.get("merges", []):
        print(f"  merged         {m['source']} from {m['by']} on {m['at'][:10]}")
    if project.get("imported"):
        i = project["imported"]
        print(f"  imported       {i['package']} from {i.get('exported_by')} on {i['at'][:10]}")


def cmd_next(kb: Knowledge, a) -> None:
    """`kb.py next [--count N] [--budget CHARS] [--order folder|important]`: the next unread files, one line each
    (id, kind, size in characters, path, and its importance with --order important), then how many are left.

    It stops at --count files, or before the file that would take the total past --budget characters; the first file
    is always listed, however big, so a budget smaller than one file still gets somewhere."""
    kb.require_project()
    queue = kb.reading_queue(a.order)
    picked, total = [], 0
    for item in queue:
        if len(picked) >= a.count or (picked and a.budget and total + (item["chars"] or 0) > a.budget):
            break
        picked.append(item)
        total += item["chars"] or 0
    for item in picked:
        weight = f"  [importance {item['importance']:g}]" if "importance" in item else ""
        print(f"{item['id']}  {item['kind']:7} {item['chars']:>9,} chars  {item['path']}{weight}")
    print(f"\n{len(picked)} files, {total:,} characters; {len(queue) - len(picked):,} more unread after these. "
          "Read each with `kb.py read <id>`.")


def cmd_read(kb: Knowledge, a) -> None:
    """`kb.py read FILE [--part LABEL]`: a file's stored text as Markdown, a '## label' heading per part ('## p.3',
    '## Sheet Budget'); --part prints that one part only, and is an error when the file has no part of that name."""
    path, parts = kb.read(a.file)
    if a.part:
        parts = [(label, text) for label, text in parts if label == a.part]
        if not parts:
            raise KnowledgeError(f"{path} has no part '{a.part}'.")
    print(f"# {path}\n")
    for label, text in parts:
        print(f"## {label}\n\n{text}\n" if label else f"{text}\n")


def cmd_add_summary(kb: Knowledge, a) -> None:
    """`kb.py add-summary --file ID --summary TEXT [--point ...] [--person ...] [--date ...]`: records that a file
    was read, with its summary and any key points, people and dates (each option may repeat)."""
    entry = kb.add_summary(a.file, a.summary, a.point or (), a.person or (), a.date or ())
    print(f"summary recorded for {entry['path']}")


def cmd_add_fact(kb: Knowledge, a) -> None:
    """`kb.py add-fact --fact TEXT --source ID[@where] [--topic ...] [--date ...] [--confidence ...] [--key]
    [--supersedes fact-N] [--conflicts-with fact-N]`: records one fact with its sources, and prints what was done with
    it (the action Knowledge.add_fact reports) and the fact's id."""
    action, fact = kb.add_fact(a.fact, a.source or [], a.topic or (), a.date, a.confidence, a.key, a.supersedes,
                               a.conflicts_with or ())
    print(f"{action}: {fact['id']}  {fact['fact']}")


def cmd_add_question(kb: Knowledge, a) -> None:
    """`kb.py add-question --question TEXT [--topic ...] [--source ...]`: records something the files don't settle
    ("Which pipe size did the county approve for culvert 3?"), and prints what was done with it and its id."""
    action, q = kb.add_question(a.question, a.topic or (), a.source or ())
    print(f"{action}: {q['id']}  {q['question']}")


def cmd_answer(kb: Knowledge, a) -> None:
    """`kb.py answer --id q-N --answer TEXT`: answers an open question and prints the answer recorded."""
    q = kb.answer_question(a.id, a.answer)
    print(f"answered {q['id']}: {q['answer']}")


def cmd_preference(kb: Knowledge, a) -> None:
    """`kb.py preference add TEXT... | list | remove rule-N`: the job's standing rules for whoever reads it ("The
    2019 folder holds superseded drafts"). add joins its words into one rule; list prints every rule with its id."""
    if a.action == "add":
        action, pref = kb.add_preference(" ".join(a.text))
        print(f"{action}: {pref['id']}  {pref['rule']}")
    elif a.action == "remove":
        pref = kb.remove_preference(a.text[0] if a.text else "")
        print(f"removed {pref['id']}: {pref['rule']}")
    else:
        for pref in kb.preferences():
            print(f"{pref['id']}  {pref['rule']}")


def cmd_practices(a) -> int:
    """`kb.py practices list | add TEXT... [--topic T]... | remove practice-N`: the suite's good practices, shared by
    every job (no --project needed). list prints each with the tool that recorded it.

    Returns:
        The exit code: 0, or 1 after printing "error: ..." when practices.py refuses (an unknown id, a practice
        the analyzer doesn't own).
    """
    try:
        if a.action == "add":
            action, p = practices.add(" ".join(a.text), a.topic or ())
            print(f"{action}: {p['id']}  {p['practice']}")
        elif a.action == "remove":
            p = practices.retire(a.text[0] if a.text else "")
            print(f"removed {p['id']}: {p['practice']}")
        else:
            for p in practices.current():
                print(f"{p['id']}  {p['practice']}  ({TOOL_LABELS.get(p.get('source'), p.get('source'))})")
    except practices.PracticeError as error:
        print(f"error: {error}")
        return 1
    return 0


def cmd_import(kb: Knowledge, a) -> None:
    """`kb.py import FILE.jsonl`: adds many summaries, facts and questions at once, one JSON object per line, then
    prints how many of each action were taken and every line that failed. Exits with 1 when any line failed (the
    good lines are kept)."""
    kb.require_project()
    result = kb.import_jsonl(Path(a.file))
    for action, n in sorted(result["counts"].items()):
        print(f"  {action:22} {n:,}")
    for error in result["errors"]:
        print(f"  ERROR {error}")
    if result["errors"]:
        sys.exit(1)


def cmd_search(kb: Knowledge, a) -> None:
    """`kb.py search WORDS... [--limit N]`: what the job's knowledge and files say about the words.

    Prints first the facts and summaries that match (best first; each fact with its date, topics and sources, and
    marked "(superseded)" when a later fact replaced it), then under "In the files' text:" the best matching passages
    of the files' own text, each with its path, part and file id. "nothing found" when neither has anything. --limit
    caps each of the two lists separately."""
    query = " ".join(a.query)
    results = kb.search(query, a.limit)
    superseded = kb.superseded_ids()
    for score, kind, item in results:
        if kind == "fact":
            mark = " (superseded)" if item["id"] in superseded else ""
            print(f"[{item['id']}]{mark} {item.get('date') or ''} {item['fact']}")
            print(f"      topics: {', '.join(item.get('topics', []))} | sources: "
                  f"{'; '.join(s['path'] + (' @' + s['where'] if s.get('where') else '') for s in item['sources'])}")
        else:
            print(f"[summary] {item['path']}: {item['summary']}")
    hits = kb.search_text(query, a.limit)
    if hits:
        print("\nIn the files' text:")
        for h in hits:
            print(f"  {h['path']}{' (' + h['label'] + ')' if h['label'] else ''}  [{h['file_id']}]")
            print(f"      {h['snippet']}")
    if not results and not hits:
        print("nothing found")


def cmd_sections(kb: Knowledge, a) -> None:
    """`kb.py sections`: how the job's section views are annotated (analyzer/sections.py), from the drawings read
    with section records (props "sections"): the annotations that repeat across all of them, most common first, then
    the drawings with the most views. `--name` keeps drawings whose path contains it; `--station` prints the views
    at that station (e.g. 12+50) with every annotation."""
    import json

    from analyzer import sections

    rows = kb.store.query("SELECT f.path, p.value FROM props p JOIN files f ON f.id = p.file_id "
                          "WHERE p.key = 'sections' AND f.status <> 'duplicate'")
    if a.name:
        rows = [r for r in rows if a.name.lower() in r["path"].lower()]
    if not rows:
        raise KnowledgeError("No section records yet. Drawings get them when read (Civil 3D section views, read with "
                             "ODA File Converter); drawings read before can be read again with "
                             "`analyze.py update --project NAME --reread \"cad:section view\"`.")
    found = [(r["path"], json.loads(r["value"])) for r in rows]
    total = sum(f["views"] for _, f in found)
    if a.station:
        wanted = sections.station_value(a.station)
        for path, f in found:
            for v in f["kept"]:
                if wanted is not None and sections.station_value(v.get("station") or "") == wanted:
                    one = {"views": 1, "kept": [v], "summary": sections.summarize([v])}
                    print(f"\n{path}")
                    print("\n".join(sections.text(one).splitlines()[3:]))
        return
    merged = sections.merge_summaries([(f["views"], f["summary"]) for _, f in found], top=a.limit)
    print(f"{total:,} section views in {len(found):,} drawings. Annotations that repeat (share of all views):")
    print(sections.summary_text(total, merged))
    print("\nDrawings with the most section views:")
    for path, f in sorted(found, key=lambda pf: -pf[1]["views"])[:10]:
        print(f"  {f['views']:5}  {path}")


def cmd_people(kb: Knowledge, a) -> None:
    """Who worked on the job and when (analyzer/people.py): one line per person, those who worked on it first."""
    import csv

    from analyzer.people import job_span, people

    rows = people(kb.store, a.name)
    if not rows:
        raise KnowledgeError("No people found (they are found by `analyze.py intel`, also at the end of a run).")
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=["name", "worked_from", "worked_until", "days_worked", "emails_sent",
                                              "documents", "named_from", "named_until", "files", "aliases"])
            w.writeheader()
            w.writerows({**r, "aliases": "; ".join(r["aliases"])} for r in rows)
        print(f"{len(rows)} people written to {a.csv}")
        return
    shown = rows[:a.limit]
    print(f"{'Person':28} {'Worked':23} {'Days':>5} {'Emails':>6} {'Docs':>5}  {'Named in files':23} {'Files':>6}")
    for r in shown:
        worked = f"{r['worked_from']} to {r['worked_until']}" if r["worked_from"] else "-"
        named = f"{r['named_from'] or '?'} to {r['named_until'] or '?'}"
        print(f"{r['name'][:28]:28} {worked:23} {r['days_worked']:>5} {r['emails_sent']:>6} {r['documents']:>5}  "
              f"{named:23} {r['files']:>6}")
    if len(rows) > len(shown):
        print(f"... {len(rows) - len(shown)} more (--limit, or --csv for all)")
    first, _ = job_span(kb.store)
    print("Worked: emails they sent and documents they last saved, from the job's start"
          + (f" ({first}, where its dated files begin)" if first else "") + ". Named: the files that name them.")


def cmd_latest(kb: Knowledge, a) -> None:
    """`kb.py latest NAME... [--near WORDS] [--limit N]`: the latest version of a file by name ("C-101",
    "Drawings\\C-101.dwg"), from the version series `analyze.py intel` built.

    For each matching series (at most --limit): its latest file with its modified date, where that file is on this
    computer when the job folder is here, the series' note if any, and up to 8 older versions, newest first, each with
    its title-block date and revision when known. --near keeps only files whose path has those words ("phase 2")."""
    from analyzer import series

    found = series.lookup(kb.store, " ".join(a.name), a.near)
    if not found:
        raise KnowledgeError("No file by that name (series are built by `analyze.py intel`, also at the end of a run).")
    root = kb.store.get_meta("source_root") or ""
    folders = projectdb.job_folders(kb.store.get_meta("job_folders"))
    for members in found[:a.limit]:
        latest = members[-1]
        print(f"{latest['key']} ({latest['kind']}, {len(members)} version{'s' if len(members) != 1 else ''}): latest is "
              f"{latest['path']} (modified {(latest['modified'] or '')[:10]})")
        place = projectdb.on_disk(latest["path"], root, folders)
        if place:
            print(f"    on this PC: {place}")
        if latest["note"]:
            print(f"    Note: {latest['note']}")
        for m in reversed(members[:-1][-8:]):
            extra = ", ".join(x for x in (f"title block {m['title_date']}" if m["title_date"] else "",
                                          f"rev {m['revision']}" if m["revision"] else "") if x)
            print(f"    older: {m['path']} (modified {(m['modified'] or '')[:10]}{', ' + extra if extra else ''})")


def cmd_whats_new(kb: Knowledge, a) -> None:
    """`kb.py whats-new [--since DATE] [--change KIND] [--full] [--limit N]`: what every run after the first noticed
    in the job folder, newest first: one line per file added, changed, removed, moved or restored, with its summary.

    --change keeps one kind; --full also prints the title-block and format changes and the lines added (+) and removed
    (-). Ends with the count of each kind (over all the rows, not only those shown)."""
    from analyzer import updates

    rows = [r for r in updates.whats_new(kb.store, a.since, limit=100_000) if not a.change or r["change"] == a.change]
    if not rows:
        print("Nothing recorded" + (f" since {a.since}" if a.since else "") + ". Changes are recorded by every run after "
              "the first (`analyze.py update`).")
        return
    for r in rows[:a.limit]:
        print(f"{r['seen'][:16].replace('T', ' ')}  {r['change']:8} {r['path']}  [{r['file_id']}]")
        print(f"                  {r['summary'] or ''}")
        details = r["details"] or {}
        if a.full and details:
            for line in details.get("title_block", []) + details.get("format", []):
                print(f"                  * {line}")
            text = details.get("text") or {}
            for line in text.get("lines_added", []):
                print(f"                  + {line}")
            for line in text.get("lines_removed", []):
                print(f"                  - {line}")
    counts = {}
    for r in rows:
        counts[r["change"]] = counts.get(r["change"], 0) + 1
    print(", ".join(f"{n} {k}" for k, n in counts.items()) + (f" (showing {a.limit})" if len(rows) > a.limit else ""))


def cmd_changes(kb: Knowledge, a) -> None:
    """`kb.py changes [WORDS...] [--since DATE] [--limit N]`: the requirement changes `analyze.py intel` found in
    emails and documents ("going forward use 18-inch pipe"), newest first, each with its date, sentence, file and
    where in it. WORDS keeps only changes whose sentence has all of them (any case). An error before intel has run."""
    if not kb.store.get_meta("intel_built"):
        raise KnowledgeError("No automatic connections yet: run `analyze.py intel` first.")
    rows = kb.store.query("SELECT e.date, e.title, e.file_id, e.location, f.path FROM intel_events e "
                          "LEFT JOIN files f ON f.id = e.file_id WHERE e.kind = 'change' AND e.date >= ? "
                          "ORDER BY e.date DESC", (a.since or "",))
    words = [w.lower() for w in a.words]
    rows = [r for r in rows if all(w in r["title"].lower() for w in words)]
    for r in rows[:a.limit]:
        print(f"{r['date']}  {r['title']}")
        print(f"            {r['path']}{' @' + r['location'] if r['location'] else ''}  [{r['file_id']}]")
    print(f"{len(rows)} change{'s' if len(rows) != 1 else ''}" + (f" (showing {a.limit})" if len(rows) > a.limit else "")
          + ". Read each, then record the current standard with add-fact (--supersedes fact-N when it replaces one).")


def cmd_report(kb: Knowledge, a) -> None:
    """`kb.py report --to DIR`: writes every report and view (REPORT.md, inventory.csv, OVERVIEW.md, FACTS-TIMELINE.md...)
    into DIR. Refused inside the job folder, which is only ever read."""
    to = Path(a.to)
    if readonly.is_protected(to):
        raise KnowledgeError("Reports can't go inside the job folder: Project Analyzer only reads it.")
    if readonly.network_location(to):
        raise KnowledgeError(f"Reports can't go on a network drive ({readonly.network_location(to)}): Project Analyzer "
                             "never writes to one. Write them on this computer, then copy them there yourself.")
    written = write_all(kb.store, to)
    print(f"{len(written)} files written to {to}; start with {to / 'OVERVIEW.md'}")


def cmd_export(kb: Knowledge, a) -> None:
    """`kb.py export --to FILE [--no-text] [--by NAME] [--note TEXT]`: a snapshot of the job's database to carry to
    another computer or give to someone (transfer.export_package), and prints its size and what it holds. --no-text
    leaves the files' text out, which makes it much smaller."""
    m = transfer.export_package(kb, Path(a.to), a.by, a.note, with_text=not a.no_text)
    c = m["counts"]
    print(f"Package of '{m['project']}' by {m['exported_by']}: {m['package']} ({m['size'] / 1e6:,.1f} MB"
          f"{', without the files text' if not m['with_text'] else ''})")
    print(f"  {c['files']:,} files, {c['facts']:,} facts, {c['summaries']:,} summaries, {c['questions']:,} questions, "
          f"{c['rules']:,} rules")
    print("  It holds the job's data: keep it with the job's files and share it only with people on the job.")


def cmd_import_package(a) -> int:
    """`kb.py import-package FILE [--source DIR] [--project NAME]`: sets up a package from `kb.py export` as this
    computer's database of the job (no --db: the package says which job it is). --source is where the job's files are
    here.

    Returns:
        The exit code: 0, or 1 after printing "error: ..." (for one, when this computer already has a database of
        the job: merge into it instead).
    """
    try:
        r = transfer.import_package(Path(a.package), a.source, a.project)
    except (KnowledgeError, ValueError) as error:
        print(f"error: {error}")
        return 1
    print(f"Database of '{r['project']}' set up at {r['db']} ({r['files'] or 0:,} files)")
    print(f"  job files expected at: {r['source']}")
    print("Carry on with `kb.py status` / `kb.py next`. Everything already read is in the database, so the job's "
          "files are only needed to read new ones.")
    return 0


def cmd_merge(kb: Knowledge, a) -> None:
    """`kb.py merge FROM [--by NAME]`: adds the knowledge in FROM (a package, or another database of the same job) to
    this job's database, and prints how many of each thing were added ("nothing to merge" when none)."""
    from analyzer.pipeline import RunLocked, release_run_lock, take_run_lock

    try:
        take_run_lock(kb.store.path)
    except RunLocked as other:
        raise KnowledgeError(f"Another program is working on this job right now (process {other}), so nothing was "
                             "merged. Try again when it has finished.") from None
    try:
        counts = transfer.merge(kb, Path(a.source), a.by)
    finally:
        release_run_lock(kb.store.path)
    for what, n in sorted(counts.items()):
        print(f"  {what:45} {n:,}")
    if not counts:
        print("  nothing to merge")


def build_parser() -> argparse.ArgumentParser:
    """Every command and option (the self-test checks each can be reached from the window, analyzer/actions.py)."""
    parser = argparse.ArgumentParser(description="Project knowledge base")
    parser.add_argument("--version", action="version", version=f"Project Analyzer {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name, fn, help_text):
        """Add the subcommand `name` running `fn`, with the --project and --db options every job command takes; returns
        its parser for the command's own options."""
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--project", help="the job's name (its database is in the shared folder)")
        p.add_argument("--db", help="the project database file (instead of --project)")
        p.set_defaults(fn=fn)
        return p

    p = command("init", cmd_init, "name the job in its database")
    p.add_argument("--name", help="a new name (default: --project)")
    command("status", cmd_status, "reading progress and counts")
    p = command("next", cmd_next, "the next files to read")
    p.add_argument("--count", type=int, default=20)
    p.add_argument("--budget", type=int, default=0, help="stop once this many characters are picked")
    p.add_argument("--order", choices=("folder", "important"), default="folder")
    p = command("read", cmd_read, "print a file's text")
    p.add_argument("file", help="a file id or path")
    p.add_argument("--part", help="only this part, e.g. p.3")
    p = command("add-summary", cmd_add_summary, "record that a file was read, with its summary")
    p.add_argument("--file", required=True)
    p.add_argument("--summary", required=True)
    p.add_argument("--point", action="append")
    p.add_argument("--person", action="append")
    p.add_argument("--date", action="append")
    p = command("add-fact", cmd_add_fact, "record one fact, with its source(s)")
    p.add_argument("--fact", required=True)
    p.add_argument("--source", action="append", required=True, help="file id or path, optionally @where; or 'user'")
    p.add_argument("--topic", action="append", help="person:Name, org:Name, place:Name, doc:Number, or a subject")
    p.add_argument("--date", help="the date the fact is about: YYYY, YYYY-MM or YYYY-MM-DD")
    p.add_argument("--confidence", default="high", choices=("high", "medium", "low"))
    p.add_argument("--key", action="store_true", help="one of the facts that matter most")
    p.add_argument("--supersedes", help="the fact this one corrects or replaces")
    p.add_argument("--conflicts-with", action="append", help="a fact another source contradicts")
    p = command("add-question", cmd_add_question, "something the files don't settle")
    p.add_argument("--question", required=True)
    p.add_argument("--topic", action="append")
    p.add_argument("--source", action="append")
    p = command("answer", cmd_answer, "answer an open question")
    p.add_argument("--id", required=True)
    p.add_argument("--answer", required=True)
    p = command("preference", cmd_preference, "standing rules for this job")
    p.add_argument("action", choices=("add", "list", "remove"))
    p.add_argument("text", nargs="*")
    p = command("import", cmd_import, "add many entries from a JSONL file")
    p.add_argument("file")
    p = command("search", cmd_search, "search facts, summaries and the files' text")
    p.add_argument("query", nargs="+")
    p.add_argument("--limit", type=int, default=20)
    p = command("changes", cmd_changes, "requirement changes found in emails and documents, newest first")
    p.add_argument("words", nargs="*", help="only changes whose sentence has all these words")
    p.add_argument("--since", help="only changes on or after this date (YYYY-MM-DD)")
    p.add_argument("--limit", type=int, default=50)
    p = command("people", cmd_people, "who worked on the job and when (emails sent, documents authored, named)")
    p.add_argument("--name", help="only people whose name or email address contains this")
    p.add_argument("--csv", help="write every person to this CSV file instead")
    p.add_argument("--limit", type=int, default=60)
    p = command("sections", cmd_sections, "how the job's section views are annotated: what repeats, where, on which layer")
    p.add_argument("--name", help="only drawings whose path contains this")
    p.add_argument("--station", help="the views at this station (e.g. 12+50), with every annotation")
    p.add_argument("--limit", type=int, default=40)
    p = command("latest", cmd_latest, "the latest version of a file (by name), and its older versions")
    p.add_argument("name", nargs="+", help="a file name or path, e.g. C-101 or Drawings\\C-101.dwg")
    p.add_argument("--near", help="words about where it is (\"phase 2 area b\"): only files whose path has them")
    p.add_argument("--limit", type=int, default=5)
    p = command("whats-new", cmd_whats_new, "files added, changed, removed or moved since earlier runs, newest first")
    p.add_argument("--since", help="only what was noticed on or after this date (YYYY-MM-DD)")
    p.add_argument("--change", choices=("added", "changed", "removed", "moved", "restored"))
    p.add_argument("--full", action="store_true", help="also the lines added and removed, and every format change")
    p.add_argument("--limit", type=int, default=100)
    p = command("report", cmd_report, "write every report and view into a folder")
    p.add_argument("--to", required=True)
    p = command("export", cmd_export, "a snapshot of the job's database (for another computer or person)")
    p.add_argument("--to", required=True, help="the package file to write")
    p.add_argument("--no-text", action="store_true", help="leave the files' text out (much smaller)")
    p.add_argument("--by", help="who the package is from (default: the Windows user name)")
    p.add_argument("--note", help="a note stored in the package")
    p = command("merge", cmd_merge, "add someone else's knowledge of the job (a package or database)")
    p.add_argument("source", help="a package or another project database")
    p.add_argument("--by", help="whose knowledge it is (default: who exported the package)")
    p = sub.add_parser("import-package", help="set up a package as this computer's database of the job")
    p.add_argument("package")
    p.add_argument("--source", help="where the job's files are on this computer")
    p.add_argument("--project", help="the job's name here (default: the package's)")
    p.set_defaults(fn=cmd_import_package)
    p = sub.add_parser("practices", help="the suite's good practices (all jobs)")
    p.add_argument("action", choices=("list", "add", "remove"))
    p.add_argument("text", nargs="*")
    p.add_argument("--topic", action="append")
    p.set_defaults(fn=cmd_practices)
    return parser


def main() -> int:
    """Parse the command line and run the chosen kb.py command (the module docstring lists them).

    Every command but import-package and practices works on one job's database, picked by --project NAME or
    --db PATH; init may create it. Before the command runs, the job folder (and its other folders) is guarded so
    nothing can write into it, and a database inside one of them is refused.

    Returns:
        The exit code: 0 on success; 1 for a problem the command reported ("error: ..."), including a change refused
        because a newer suite tool wrote the database; 3 when the database is damaged.
    """
    a = build_parser().parse_args()
    if a.fn in (cmd_import_package, cmd_practices):
        return a.fn(a)
    try:
        path = projectdb.locate(a.project, a.db, must_exist=a.fn is not cmd_init or bool(a.db))
    except ValueError as error:
        print(f"error: {error}")
        return 1
    # Opening the database writes beside it (SQLite's -wal and -shm, merge's run lock) before the job's folders are
    # guarded below: one inside them is refused first.
    inside_job = readonly.job_folder_holding(path)
    if inside_job:
        print(f"error: the database must not be inside the job's folder {inside_job}: Project Analyzer only reads "
              "that folder, and a database there gets files written next to it. Move it out and give its new place "
              "with --db.")
        return 1
    try:
        store = Store(path, a.project if a.fn is cmd_init else None)
    except Exception as error:  # noqa: BLE001 - a damaged database is answered, anything else raised
        import analyze

        if analyze.damaged_error(error):
            print("error: " + analyze.DAMAGED_MESSAGE.format(problem=error))
            return 3
        raise
    readonly.protect(store.get_meta("source_root"),
                     *(f["path"] for f in projectdb.job_folders(store.get_meta("job_folders"))))
    kb = Knowledge(store)
    try:
        a.fn(kb, a)
    except KnowledgeError as error:
        print(f"error: {error}")
        return 1
    except Exception as error:  # noqa: BLE001 - only a write to a newer database is answered here
        if store.read_only and "readonly" in str(error):
            print("error: this job's database was written by a newer suite tool: it can be read, but only an updated "
                  "Project Analyzer can change it. Update Project Analyzer.")
            return 1
        raise
    finally:
        kb.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
