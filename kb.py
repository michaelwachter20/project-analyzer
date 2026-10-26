"""Project knowledge base (step 2): record what's learned from reading the files that analyze.py extracted.

    python kb.py init          --out D:\\Analysis --project "Elm Street Drainage"
    python kb.py next          --out D:\\Analysis [--count 20] [--budget 80000]   what to read next
    python kb.py add-summary   --out D:\\Analysis --file <id> --summary "..." [--point ...] [--person ...] [--date ...]
    python kb.py add-fact      --out D:\\Analysis --fact "..." --source <id>[@p.3] [--topic person:J. Smith] [--date 2026-10-03]
                               [--confidence high|medium|low] [--key] [--supersedes fact-N] [--conflicts-with fact-N]
    python kb.py add-question  --out D:\\Analysis --question "..." [--topic ...] [--source ...]
    python kb.py answer        --out D:\\Analysis --id q-3 --answer "..."
    python kb.py preference    --out D:\\Analysis add "The 2019 folder holds superseded drafts" | list | remove pref-2
    python kb.py import        --out D:\\Analysis batch.jsonl       many summaries/facts/questions at once
    python kb.py search        --out D:\\Analysis culvert size
    python kb.py status        --out D:\\Analysis
    python kb.py build-views   --out D:\\Analysis                    OVERVIEW, TIMELINE, PEOPLE, ISSUES, INDEX
    python kb.py link-shared   --out D:\\Analysis [--project NAME] [--kb-dir DIR]   join the suite's shared project
    python kb.py sync-shared   --out D:\\Analysis                    key facts + reports out, Civil 3D / TBC notes in
    python kb.py export        --out D:\\Analysis --to E:\\Job.zip [--full] [--by NAME] [--note TEXT]   pack it up
    python kb.py import-package E:\\Job.zip --out D:\\NewAnalysis [--source F:\\Job] [--kb-dir DIR]   full package
    python kb.py merge         --out D:\\Analysis E:\\Job.zip [--by NAME] [--no-shared]   add someone's knowledge

See docs/knowledge-base-design.md, and docs/TRANSFER-AND-MERGE.md for moving and combining knowledge.

This is a thin command line over analyzer/knowledge.py (storage and checks), analyzer/views.py (the Markdown views)
and analyzer/shared.py (the suite's shared project). Every command needs --out, the output folder of
`analyze.py run`; files are written to <out>\\knowledge\\. The intended workflow: init once; then repeat `next` ->
read the listed content.txt files -> add-summary for each, add-fact / add-question for what they say; then
build-views (and optionally link-shared once and sync-shared).

Commands and options
--------------------
init --project NAME
    Creates knowledge\\project.json (or renames the project). Run first; status, next, import, build-views and the
    shared commands refuse to run without it.
status
    Files read of readable (and characters), facts (current, key, superseded), questions (open, answered),
    preferences.
next [--count N] [--budget CHARS] [--order folder|important]
    The next unread files, each with its id, kind, size in characters, path and the content.txt to read.
      --count N        at most N files (default 20)
      --budget CHARS   stop before the total characters would pass CHARS (default 0 = no limit); at least one file
                       is always listed, even if it alone is bigger
      --order          folder (default): folder by folder, each file followed by what was inside it;
                       important: files behind the automatic checks and story lines first (needs `analyze.py intel`)
add-summary --file REF --summary TEXT [--point TEXT]... [--person NAME]... [--date TEXT]...
    Records that a file was read (it leaves the `next` list). REF: a file id or exact path from inventory.csv.
add-fact --fact TEXT --source REF... [--topic T]... [--date D] [--confidence C] [--key] [--supersedes ID]
         [--conflicts-with ID]...
    Records one fact. REF: '<file id>', '<file id>@p.3', an exact path (optionally '@where'), or
    'shared:<tool>:note-N'. Topics: 'person:J. Smith', 'org:Acme Paving', 'place:Pond 2', 'doc:RFI 12' or a subject.
    D: YYYY, YYYY-MM or YYYY-MM-DD, the date the fact is about. C: high (default), medium, low. --key marks the
    facts that matter most (they lead the overview and go to the shared project). --supersedes fact-N corrects an
    earlier fact (which is kept, struck out); --conflicts-with fact-N records a contradiction. Prints "added",
    "source added" (same statement already known: the source was added to it) or "unchanged".
add-question --question TEXT [--topic T]... [--source REF]...
    Something the files don't settle, for the user to answer.
answer --id q-N --answer TEXT
    Marks a question answered.
preference add TEXT... | list | remove pref-N
    The user's standing rules for this analysis ("The 2019 folder holds superseded drafts"); add joins the words.
import FILE
    Adds many entries from a JSON-lines file, one per line: {"type": "summary"|"fact"|"question"|"preference", ...}
    with the same fields as the commands (see Knowledge.import_jsonl). Prints counts per action and each failed line;
    exit code 1 if any line failed (the others are kept).
search WORDS... [--limit N]
    Facts and summaries containing the words (topic matches rank highest), at most N (default 30).
build-views
    Regenerates knowledge\\OVERVIEW.md, TIMELINE.md, PEOPLE.md, ISSUES.md and INDEX.md and prints their paths.
link-shared [--project NAME] [--kb-dir DIR]      (old name: link-civil3d)
    Links this analysis to the suite's shared project <DIR>\\projects\\<slug of NAME>.json (defaults: this knowledge
    base's name; CIVIL3D_KNOWLEDGE_DIR or Documents\\Civil3DMcp-KnowledgeBase). Writes only project.json.
sync-shared [--folder DIR]... [--no-drawing-folders]      (old name: sync-civil3d)
    Sends key facts (as notes), drawing folders, the views and the intel reports to the shared project, and brings
    the other tools' notes in as facts. --folder links another folder; --no-drawing-folders doesn't link the
    analysed folder's drawing folders. (The 200-note limit of shared.sync isn't exposed as an option.)
export --to FILE.zip [--full] [--by NAME] [--note TEXT]
    Packs this analysis's knowledge into one file to carry to another computer or give to someone (transfer.py).
    Default: a knowledge package (knowledge base, file list with fingerprints, reports, the job's shared notes).
    --full: everything (database, every extracted file); big. --by: who it's from (default: the Windows user name).
import-package PACKAGE --out NEW_FOLDER [--source DIR] [--kb-dir DIR] [--no-shared]
    Unpacks a full package into a new, empty folder as a working analysis. --source: where the project's files are
    on this computer. The job's shared notes go to this computer's shared folder (--kb-dir, else the default).
merge FROM [--by NAME] [--no-shared]
    Adds the knowledge in FROM (a package, or another analysis folder of the same project) to this one: facts,
    summaries, answers, preferences and (when linked) shared notes. Nothing is duplicated; merging again adds
    nothing. Starts the knowledge base with their project name when this analysis has none yet.

Exit codes: 0 on success; 1 when a KnowledgeError was reported ("error: ...") or an import line failed.
Other errors (a damaged JSON file, for example) end with a Python traceback.

How to extend
-------------
Add the logic as a method on Knowledge (raising KnowledgeError for user mistakes), then a `cmd_<name>(kb, a)` here
that calls it and prints the result, and register it in `main()` with `command("<name>", cmd_<name>, "help")` plus its
arguments. `command` already adds --out. Describe it in this docstring.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from analyzer import __version__, shared, transfer
from analyzer.knowledge import Knowledge, KnowledgeError
from analyzer.views import build_views

# Every cmd_* function takes the open Knowledge object and the parsed arguments (`a`), prints its result, and lets
# KnowledgeError propagate to main(), which prints it and returns exit code 1.


def cmd_init(kb: Knowledge, a) -> None:
    """`kb.py init --project NAME`: create (or rename) the knowledge base and say where it is."""
    project = kb.init(a.project)
    print(f"Knowledge base for '{project['name']}' in {kb.dir}")


def cmd_status(kb: Knowledge, a) -> None:
    """`kb.py status`: print reading progress and counts (Knowledge.progress)."""
    project = kb.require_project()
    p = kb.progress()
    # max(..., 1) avoids dividing by zero when nothing readable was extracted.
    pct = 100 * p["files_read"] / max(p["readable_files"], 1)
    print(f"{project['name']}  ({kb.dir})")
    print(f"  files read     {p['files_read']:,} of {p['readable_files']:,} ({pct:.0f}%), "
          f"{p['chars_read']:,} of {p['readable_chars']:,} characters")
    print(f"  facts          {p['facts_current']:,} current, {p['key_facts']:,} key, "
          f"{p['facts'] - p['facts_current']:,} superseded")
    print(f"  questions      {p['questions_open']:,} open, {p['questions_answered']:,} answered")
    print(f"  preferences    {p['preferences']:,}")
    for m in project.get("merges", []):
        print(f"  merged         {m['from']} from {m['by']} on {m['at'][:10]}")
    if project.get("imported"):
        i = project["imported"]
        print(f"  imported       {i['package']} from {i['exported_by']} on {i['at'][:10]}")


def cmd_next(kb: Knowledge, a) -> None:
    """`kb.py next`: list the next unread files to read, within --count and --budget.

    Prints, per file: id, kind, characters, path (and importance with --order important), then on the next line the
    content.txt to open; finally totals and how many unread files remain.
    """
    kb.require_project()
    queue = kb.reading_queue(a.order)
    picked, total = [], 0
    for item in queue:
        # Stop at --count; stop when the next file would pass --budget, but never before the first file
        # (`picked and ...`), so one big file can still be read on its own. A budget of 0 means no limit.
        if len(picked) >= a.count or (picked and a.budget and total + (item["chars"] or 0) > a.budget):
            break
        picked.append(item)
        total += item["chars"] or 0
    for item in picked:
        # "importance" is only present with --order important; :g prints 105.0 as 105.
        weight = f"  [importance {item['importance']:g}]" if "importance" in item else ""
        print(f"{item['id']}  {item['kind']:7} {item['chars']:>9,} chars  {item['path']}{weight}")
        print(f"      {kb.content_path(item['id'])}")
    print(f"\n{len(picked)} files, {total:,} characters; {len(queue) - len(picked):,} more unread after these.")


def cmd_add_summary(kb: Knowledge, a) -> None:
    """`kb.py add-summary`: record that a file was read. Repeated --point/--person/--date options become lists
    (argparse gives None when an option wasn't used, hence `or ()`)."""
    entry = kb.add_summary(a.file, a.summary, a.point or (), a.person or (), a.date or ())
    print(f"summary recorded for {entry['path']}")


def cmd_add_fact(kb: Knowledge, a) -> None:
    """`kb.py add-fact`: record one fact (Knowledge.add_fact) and print the action ("added", "source added",
    "unchanged"), its id and text."""
    action, fact = kb.add_fact(a.fact, a.source or [], a.topic or (), a.date, a.confidence, a.key, a.supersedes,
                               a.conflicts_with or ())
    print(f"{action}: {fact['id']}  {fact['fact']}")


def cmd_add_question(kb: Knowledge, a) -> None:
    """`kb.py add-question`: record an open question and print "added" or "unchanged" (already asked), id, text."""
    action, q = kb.add_question(a.question, a.topic or (), a.source or ())
    print(f"{action}: {q['id']}  {q['question']}")


def cmd_answer(kb: Knowledge, a) -> None:
    """`kb.py answer --id q-N --answer TEXT`: mark a question answered and print the answer."""
    q = kb.answer_question(a.id, a.answer)
    print(f"answered {q['id']}: {q['answer']}")


def cmd_preference(kb: Knowledge, a) -> None:
    """`kb.py preference add TEXT... | list | remove pref-N`.

    add: all the words after "add" form the rule (quotes optional). remove: the first word is the id (no word gives
    '' and so a "No preference ''" error). list: one line per rule.
    """
    if a.action == "add":
        action, pref = kb.add_preference(" ".join(a.text))
        print(f"{action}: {pref['id']}  {pref['rule']}")
    elif a.action == "remove":
        pref = kb.remove_preference(a.text[0] if a.text else "")
        print(f"removed {pref['id']}: {pref['rule']}")
    else:
        for pref in kb.preferences():
            print(f"{pref['id']}  {pref['rule']}")


def cmd_import(kb: Knowledge, a) -> None:
    """`kb.py import FILE`: add every entry of a JSON-lines file; print counts per action, then each failed line.
    Exits with code 1 (sys.exit, after the database is closed by main's `finally`) if any line failed."""
    kb.require_project()
    result = kb.import_jsonl(Path(a.file))
    for action, n in sorted(result["counts"].items()):
        print(f"  {action:22} {n:,}")
    for error in result["errors"]:
        print(f"  ERROR {error}")
    if result["errors"]:
        sys.exit(1)


def cmd_search(kb: Knowledge, a) -> None:
    """`kb.py search WORDS...`: print matching facts (id, superseded mark, date, text, then topics and sources) and
    summaries (path: summary), best first; "nothing found" when there are none."""
    results = kb.search(" ".join(a.query), a.limit)
    superseded = kb.superseded_ids()
    for score, kind, item in results:
        if kind == "fact":
            mark = " (superseded)" if item["id"] in superseded else ""
            print(f"[{item['id']}]{mark} {item.get('date') or ''} {item['fact']}")
            print(f"      topics: {', '.join(item.get('topics', []))} | sources: "
                  f"{'; '.join(s['path'] + (' @' + s['where'] if s.get('where') else '') for s in item['sources'])}")
        else:
            print(f"[summary] {item['path']}: {item['summary']}")
    if not results:
        print("nothing found")


def cmd_build_views(kb: Knowledge, a) -> None:
    """`kb.py build-views`: regenerate the five Markdown views and print their paths."""
    for path in build_views(kb):
        print(path)


def cmd_link_shared(kb: Knowledge, a) -> None:
    """`kb.py link-shared` (or link-civil3d): link this analysis to a shared project (shared.link) and say which
    file it will use. Nothing is sent until sync-shared."""
    config = shared.link(kb, a.project, a.kb_dir)
    print(f"Linked to the shared project '{config['project']}': {shared.project_file(config)}")
    print("Run `kb.py sync-shared` to share knowledge with Civil 3D MCP and TBC MCP.")


def cmd_sync_shared(kb: Knowledge, a) -> None:
    """`kb.py sync-shared` (or sync-civil3d): exchange knowledge with the shared project (shared.sync) and print
    what went out (notes, folders, reports folder) and what came in (new and updated facts, per tool)."""
    r = shared.sync(kb, a.folder or (), not a.no_drawing_folders)
    print(f"Shared project file: {r['project_file']}{' (created)' if r['created'] else ''}")
    print(f"  out: {r['notes_added']} notes added, {r['notes_updated']} updated ({r['notes_total']} total), "
          f"{r['folders_linked']} drawing folders linked; reports in {r['analysis_folder']}")
    by_tool = ", ".join(f"{n} from {t}" for t, n in r["facts_pulled_by_tool"].items())
    print(f"  in:  {r['facts_pulled']} new facts{' (' + by_tool + ')' if by_tool else ''}, "
          f"{r['facts_updated_by_others']} updated")


def cmd_export(kb: Knowledge, a) -> None:
    """`kb.py export --to FILE.zip`: write a knowledge (or --full) package and say what's in it."""
    m = transfer.export_package(kb, Path(a.to), a.full, a.by, a.note)
    c = m["counts"]
    print(f"{m['kind'].capitalize()} package of '{m['project'] or 'this analysis'}' by {m['exported_by']}: "
          f"{m['package']} ({m['size'] / 1e6:,.1f} MB)")
    print(f"  {c['files']:,} files listed, {c['facts']:,} facts, {c['summaries']:,} summaries, "
          f"{c['questions']:,} questions, {c['preferences']:,} preferences, {m['shared_notes']:,} shared notes")
    print("  It holds project data: keep it with the job's files and share it only with people on the job.")


def cmd_import_package(a) -> None:
    """`kb.py import-package PACKAGE --out NEW_FOLDER`: unpack a full package (no existing analysis needed)."""
    r = transfer.import_package(Path(a.package), Path(a.out), a.source, a.kb_dir, include_shared=not a.no_shared)
    print(f"Analysis of '{r['project']}' set up in {r['folder']} ({r['files'] or 0:,} files)")
    print(f"  project files expected at: {r['source']}")
    if r["shared"]:
        s = r["shared"]
        print(f"  shared notes: {s['notes added']} added, {s['notes already here']} already here; "
              f"{s['reference files copied']} reference files copied")
    print("Carry on with `kb.py next` / `kb.py status`. Everything already extracted is in the folder, so the project "
          "files are only needed to analyse new ones (docs/TRANSFER-AND-MERGE.md).")


def cmd_merge(kb: Knowledge, a) -> None:
    """`kb.py merge FROM`: add someone else's knowledge and print what happened, per kind of entry."""
    counts = transfer.merge(kb, Path(a.source), a.by, include_shared=not a.no_shared)
    for what, n in sorted(counts.items()):
        print(f"  {what:45} {n:,}")
    if not counts:
        print("  nothing to merge")
    print(f"Views rebuilt in {kb.dir}")


def main() -> int:
    """Parse the command line, open the knowledge base of --out, run the command, close it.

    Returns 0, or 1 after printing "error: ..." for a KnowledgeError (including "No analysis in <out>" when --out has
    no analysis.db). The help texts below are what `kb.py <command> --help` shows.
    """
    parser = argparse.ArgumentParser(description="Project knowledge base")
    parser.add_argument("--version", action="version", version=f"Project Analyzer {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name, fn, help_text):
        """Add a sub-command `name` that runs `fn`, with the --out option every command needs; returns its parser."""
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--out", required=True, help="the analysis output folder (from analyze.py run)")
        p.set_defaults(fn=fn)
        return p

    p = command("init", cmd_init, "start the knowledge base for an analysis")
    p.add_argument("--project", required=True)
    command("status", cmd_status, "reading progress and counts")
    p = command("next", cmd_next, "the next files to read")
    p.add_argument("--count", type=int, default=20)
    p.add_argument("--budget", type=int, default=0, help="stop once this many characters are picked")
    p.add_argument("--order", choices=("folder", "important"), default="folder",
                   help="folder: folder by folder; important: files behind checks and story lines first")
    p = command("add-summary", cmd_add_summary, "record that a file was read, with its summary")
    p.add_argument("--file", required=True)
    p.add_argument("--summary", required=True)
    # action="append": the option may be repeated; the values arrive as a list (None if never given).
    p.add_argument("--point", action="append")
    p.add_argument("--person", action="append")
    p.add_argument("--date", action="append")
    p = command("add-fact", cmd_add_fact, "record one fact, with its source(s)")
    p.add_argument("--fact", required=True)
    p.add_argument("--source", action="append", required=True, help="file id or path, optionally @where (p.3, Sheet2)")
    p.add_argument("--topic", action="append", help="person:Name, org:Name, place:Name, doc:Number, or a subject")
    p.add_argument("--date", help="the date the fact is about: YYYY, YYYY-MM or YYYY-MM-DD")
    # Same values as knowledge.CONFIDENCE.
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
    p = command("preference", cmd_preference, "standing rules for this analysis")
    p.add_argument("action", choices=("add", "list", "remove"))
    # Everything after the action: the rule's words for add, the id for remove.
    p.add_argument("text", nargs="*")
    p = command("import", cmd_import, "add many entries from a JSONL file")
    p.add_argument("file")
    p = command("search", cmd_search, "search facts and summaries")
    p.add_argument("query", nargs="+")
    p.add_argument("--limit", type=int, default=30)
    command("build-views", cmd_build_views, "regenerate OVERVIEW, TIMELINE, PEOPLE, ISSUES and INDEX")
    # The old names keep working for scripts and notes written before the commands were renamed.
    for name in ("link-shared", "link-civil3d"):  # link-civil3d: the earlier name
        p = command(name, cmd_link_shared, "join the shared project knowledge (Civil 3D MCP, TBC MCP)")
        p.add_argument("--project", help="the shared project's name (default: this knowledge base's name)")
        p.add_argument("--kb-dir", help="shared knowledge folder (default: CIVIL3D_KNOWLEDGE_DIR or "
                                        "Documents\\Civil3DMcp-KnowledgeBase)")
    for name in ("sync-shared", "sync-civil3d"):
        p = command(name, cmd_sync_shared, "send key facts and reports to the shared project; bring other tools' notes in")
        p.add_argument("--folder", action="append", help="another folder to link to the shared project")
        p.add_argument("--no-drawing-folders", action="store_true", help="don't link the drive's drawing folders")
    p = command("export", cmd_export, "pack this analysis's knowledge into one file (for another PC or person)")
    p.add_argument("--to", required=True, help="the package file to write (.zip), outside the analysis folder")
    p.add_argument("--full", action="store_true", help="everything, including the database and extracted files")
    p.add_argument("--by", help="who the package is from (default: the Windows user name)")
    p.add_argument("--note", help="a note stored in the package")
    p = command("import-package", cmd_import_package, "set up a full package as a new analysis (--out: new folder)")
    p.add_argument("package")
    p.add_argument("--source", help="where the project's files are on this computer")
    p.add_argument("--kb-dir", help="this computer's shared knowledge folder (default as for link-shared)")
    p.add_argument("--no-shared", action="store_true", help="don't add the package's shared notes")
    p = command("merge", cmd_merge, "add someone else's knowledge of the project (a package or analysis folder)")
    p.add_argument("source", help="a package (.zip) or another analysis folder")
    p.add_argument("--by", help="whose knowledge it is (default: who exported the package)")
    p.add_argument("--no-shared", action="store_true", help="don't merge their shared notes")

    a = parser.parse_args()
    if a.fn is cmd_import_package:
        # The only command whose --out isn't an existing analysis (it creates one).
        try:
            cmd_import_package(a)
        except KnowledgeError as error:
            print(f"error: {error}")
            return 1
        return 0
    # Opening fails with a KnowledgeError when --out has no analysis.db.
    try:
        kb = Knowledge(Path(a.out))
    except KnowledgeError as error:
        print(f"error: {error}")
        return 1
    try:
        a.fn(kb, a)
    except KnowledgeError as error:
        print(f"error: {error}")
        return 1
    finally:
        # Runs on success, on a KnowledgeError, and on sys.exit from cmd_import.
        kb.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
