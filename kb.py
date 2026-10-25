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

See docs/knowledge-base-design.md.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from analyzer import shared
from analyzer.knowledge import Knowledge, KnowledgeError
from analyzer.views import build_views


def cmd_init(kb: Knowledge, a) -> None:
    project = kb.init(a.project)
    print(f"Knowledge base for '{project['name']}' in {kb.dir}")


def cmd_status(kb: Knowledge, a) -> None:
    project = kb.require_project()
    p = kb.progress()
    pct = 100 * p["files_read"] / max(p["readable_files"], 1)
    print(f"{project['name']}  ({kb.dir})")
    print(f"  files read     {p['files_read']:,} of {p['readable_files']:,} ({pct:.0f}%), "
          f"{p['chars_read']:,} of {p['readable_chars']:,} characters")
    print(f"  facts          {p['facts_current']:,} current, {p['key_facts']:,} key, "
          f"{p['facts'] - p['facts_current']:,} superseded")
    print(f"  questions      {p['questions_open']:,} open, {p['questions_answered']:,} answered")
    print(f"  preferences    {p['preferences']:,}")


def cmd_next(kb: Knowledge, a) -> None:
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
        print(f"      {kb.content_path(item['id'])}")
    print(f"\n{len(picked)} files, {total:,} characters; {len(queue) - len(picked):,} more unread after these.")


def cmd_add_summary(kb: Knowledge, a) -> None:
    entry = kb.add_summary(a.file, a.summary, a.point or (), a.person or (), a.date or ())
    print(f"summary recorded for {entry['path']}")


def cmd_add_fact(kb: Knowledge, a) -> None:
    action, fact = kb.add_fact(a.fact, a.source or [], a.topic or (), a.date, a.confidence, a.key, a.supersedes,
                               a.conflicts_with or ())
    print(f"{action}: {fact['id']}  {fact['fact']}")


def cmd_add_question(kb: Knowledge, a) -> None:
    action, q = kb.add_question(a.question, a.topic or (), a.source or ())
    print(f"{action}: {q['id']}  {q['question']}")


def cmd_answer(kb: Knowledge, a) -> None:
    q = kb.answer_question(a.id, a.answer)
    print(f"answered {q['id']}: {q['answer']}")


def cmd_preference(kb: Knowledge, a) -> None:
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
    kb.require_project()
    result = kb.import_jsonl(Path(a.file))
    for action, n in sorted(result["counts"].items()):
        print(f"  {action:22} {n:,}")
    for error in result["errors"]:
        print(f"  ERROR {error}")
    if result["errors"]:
        sys.exit(1)


def cmd_search(kb: Knowledge, a) -> None:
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
    for path in build_views(kb):
        print(path)


def cmd_link_shared(kb: Knowledge, a) -> None:
    config = shared.link(kb, a.project, a.kb_dir)
    print(f"Linked to the shared project '{config['project']}': {shared.project_file(config)}")
    print("Run `kb.py sync-shared` to share knowledge with Civil 3D MCP and TBC MCP.")


def cmd_sync_shared(kb: Knowledge, a) -> None:
    r = shared.sync(kb, a.folder or (), not a.no_drawing_folders)
    print(f"Shared project file: {r['project_file']}{' (created)' if r['created'] else ''}")
    print(f"  out: {r['notes_added']} notes added, {r['notes_updated']} updated ({r['notes_total']} total), "
          f"{r['folders_linked']} drawing folders linked; reports in {r['analysis_folder']}")
    by_tool = ", ".join(f"{n} from {t}" for t, n in r["facts_pulled_by_tool"].items())
    print(f"  in:  {r['facts_pulled']} new facts{' (' + by_tool + ')' if by_tool else ''}, "
          f"{r['facts_updated_by_others']} updated")


def main() -> int:
    parser = argparse.ArgumentParser(description="Project knowledge base")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name, fn, help_text):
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
    p.add_argument("--point", action="append")
    p.add_argument("--person", action="append")
    p.add_argument("--date", action="append")
    p = command("add-fact", cmd_add_fact, "record one fact, with its source(s)")
    p.add_argument("--fact", required=True)
    p.add_argument("--source", action="append", required=True, help="file id or path, optionally @where (p.3, Sheet2)")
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
    p = command("preference", cmd_preference, "standing rules for this analysis")
    p.add_argument("action", choices=("add", "list", "remove"))
    p.add_argument("text", nargs="*")
    p = command("import", cmd_import, "add many entries from a JSONL file")
    p.add_argument("file")
    p = command("search", cmd_search, "search facts and summaries")
    p.add_argument("query", nargs="+")
    p.add_argument("--limit", type=int, default=30)
    command("build-views", cmd_build_views, "regenerate OVERVIEW, TIMELINE, PEOPLE, ISSUES and INDEX")
    for name in ("link-shared", "link-civil3d"):  # link-civil3d: the earlier name
        p = command(name, cmd_link_shared, "join the shared project knowledge (Civil 3D MCP, TBC MCP)")
        p.add_argument("--project", help="the shared project's name (default: this knowledge base's name)")
        p.add_argument("--kb-dir", help="shared knowledge folder (default: CIVIL3D_KNOWLEDGE_DIR or "
                                        "Documents\\Civil3DMcp-KnowledgeBase)")
    for name in ("sync-shared", "sync-civil3d"):
        p = command(name, cmd_sync_shared, "send key facts and reports to the shared project; bring other tools' notes in")
        p.add_argument("--folder", action="append", help="another folder to link to the shared project")
        p.add_argument("--no-drawing-folders", action="store_true", help="don't link the drive's drawing folders")

    a = parser.parse_args()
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
        kb.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
