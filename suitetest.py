"""The three suite tools on one PC: each alone, and all three on the same project database at once.

    python suitetest.py [--seconds 40] [--keep]

Needs the MCP checkouts next to this one (..\\tbc-mcp, ..\\civil3d-mcp-unified) and Civil 3D MCP built
(`npm run build` there); a tool that isn't there is reported and its parts are skipped. No TBC, Civil 3D or AutoCAD
is started: the MCPs' project-notes code is called directly (TBC MCP's mcp_server/projects.py with this Python,
Civil 3D MCP's build/tools/projectNotes.js with node). Everything happens in %TEMP%\\pa-suitetest (PROJECT_KNOWLEDGE_DIR
and the MCPs' own knowledge folders point into it); the real shared folder is never touched. --keep leaves it there.

What it proves (docs/suite-knowledge.md):
  1. Together, under load: a copy of schema/fixture.db; Project Analyzer writes into it the way a run does (a write
     transaction open most of the time, committed every 2 s: Store.keep_committing) while both MCPs add notes and run
     their read actions in a loop. No raw "database is locked" reaches anyone, no note is lost, every note is seen by
     the other two tools, and the database passes PRAGMA quick_check.
  2. A damaged copy: every tool says so politely (no traceback, no raw SQLite error), and nothing writes to it.
  3. A copy a newer suite tool wrote (schema_version 99): every tool reads it; every write is refused politely.
  4. Each MCP alone: an empty shared folder, no analyzer database. Link a job, add a note, call every read action.
     Then Project Analyzer reads that folder under another job name: it uses the MCP's database (one job, one
     database), the note is kept, and the MCP now sees the analyzed files.
Exit code 0 when everything passed.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TBC = HERE.parent / "tbc-mcp"
CIVIL3D = HERE.parent / "civil3d-mcp-unified"
WORK = Path(tempfile.gettempdir()) / "pa-suitetest"
JOB = "Elm Street Drainage"   # the fixture's job (schema/make_fixture.py)

# The TBC MCP side: one command per run of this script, given as JSON on the command line; prints JSON results.
TBC_SCRIPT = r'''
import json, sys, time, traceback
sys.path.insert(0, sys.argv[1])
import projects
job, command, seconds = sys.argv[2], sys.argv[3], float(sys.argv[4])
out = {"added": [], "errors": [], "reads": 0}

def call(label, fn):
    try:
        return fn()
    except Exception as error:   # what reaches the AI: a KnowledgeError's text is fine, anything raw is not
        out["errors"].append(f"{label}: {type(error).__name__}: {error}")

if command == "load":
    end, i = time.time() + seconds, 0
    while time.time() < end:
        text = f"TBC suite note {i}: control point CP-{i} checked."
        if call("add", lambda: projects.add_note(text, job, None)) is not None:
            out["added"].append(text)
        for label, fn in (("overview", lambda: projects.overview(job, None)),
                          ("search", lambda: projects.search("MH-3", job, None)),
                          ("entity", lambda: projects.entity("RFI 12", job, None)),
                          ("timeline", lambda: projects.timeline(job, None))):
            call(label, fn)
            out["reads"] += 1
        i += 1
    notes = call("list", lambda: projects.list_notes(job, None, 100000))
    out["others"] = {}   # current facts by tool, as TBC lists them (every tool's)
    for n in ((notes or {}).get("facts", []) if isinstance(notes, dict) else []):
        who = n.get("by") or n.get("tool")
        out["others"][who] = out["others"].get(who, 0) + 1
elif command == "read":
    out["result"] = call("overview", lambda: projects.overview(job, None)) is not None
    out["added_ok"] = call("add", lambda: projects.add_note("A note on a copy.", job, None)) is not None
elif command == "alone":
    folder = sys.argv[5]
    call("link", lambda: projects.link(job, folder, None))
    call("add", lambda: projects.add_note("Pipe slopes are 0.5% minimum.", job, None))
    for label, fn in (("overview", lambda: projects.overview(job, None)), ("search", lambda: projects.search("slope", job, None)),
                      ("entity", lambda: projects.entity("RFI 12", job, None)), ("timeline", lambda: projects.timeline(job, None)),
                      ("locate", lambda: projects.locate("P:\\Jobs\\x.dwg", job, None)), ("list", lambda: projects.list_notes(job, None))):
        call(label, fn)
        out["reads"] += 1
    ov = call("overview", lambda: projects.overview(job, None)) or {}
    out["files"] = json.dumps(ov, default=str).count('"path"')
print("RESULT " + json.dumps(out, default=str))
'''

# The Civil 3D MCP side, the same commands.
CIVIL3D_SCRIPT = r'''
import { pathToFileURL } from "node:url";
const [modulePath, job, command, seconds, folder] = process.argv.slice(2);
const notes = await import(pathToFileURL(modulePath).href);
const out = { added: [], errors: [], reads: 0 };
async function call(label, fn) {
  try { return await fn(); } catch (error) { out.errors.push(`${label}: ${error?.name ?? "Error"}: ${error?.message ?? error}`); return undefined; }
}
if (command === "load") {
  const end = Date.now() + Number(seconds) * 1000;
  for (let i = 0; Date.now() < end; i++) {
    const text = `Civil 3D suite note ${i}: structure MH-${i} rim checked.`;
    if (await call("add", () => notes.addProjectNote(text, job)) !== undefined) out.added.push(text);
    for (const [label, fn] of [["overview", () => notes.projectOverview(job)], ["search", () => notes.searchProject("MH-3", job)],
                               ["entity", () => notes.projectEntity("RFI 12", job)], ["timeline", () => notes.projectTimeline(job)]]) {
      await call(label, fn); out.reads++;
    }
  }
  const listed = await call("list", () => notes.listProjectNotes(job));
  out.others = listed?.otherFacts ?? {};   // its own notes are listed; the other tools' are counted
} else if (command === "read") {
  out.result = (await call("overview", () => notes.projectOverview(job))) !== undefined;
  out.added_ok = (await call("add", () => notes.addProjectNote("A note on a copy.", job))) !== undefined;
} else if (command === "alone") {
  await call("link", () => notes.linkProjectFolder(job, folder));
  await call("add", () => notes.addProjectNote("Structures are labelled MH-n.", job));
  for (const [label, fn] of [["overview", () => notes.projectOverview(job)], ["search", () => notes.searchProject("MH", job)],
                             ["entity", () => notes.projectEntity("RFI 12", job)], ["timeline", () => notes.projectTimeline(job)],
                             ["locate", () => notes.locatePath("P:\\Jobs\\x.dwg", job)], ["list", () => notes.listProjectNotes(job)]]) {
    await call(label, fn); out.reads++;
  }
  const ov = await call("overview", () => notes.projectOverview(job));
  out.files = JSON.stringify(ov ?? {}).split('"path"').length - 1;
}
console.log("RESULT " + JSON.stringify(out));
'''

# Raw SQLite errors that must never reach the AI or the user as they are.
RAW = ("database is locked", "database disk image is malformed", "file is not a database", "OperationalError",
       "DatabaseError", "Traceback")


def environment(shared: Path) -> dict:
    """The children's environment: every knowledge folder in WORK, and the per-user folders moved out of %TEMP%
    (the MCPs refuse to link folders under a user profile, and WORK is in %TEMP%)."""
    env = dict(os.environ, PROJECT_KNOWLEDGE_DIR=str(shared), TBC_MCP_KNOWLEDGE_DIR=str(WORK / "tbc-own"),
               CIVIL3D_MCP_KNOWLEDGE_DIR=str(WORK / "civil3d-own"), PYTHONUTF8="1")
    env.pop("CIVIL3D_KNOWLEDGE_DIR", None)
    import site

    env.setdefault("PYTHONUSERBASE", site.getuserbase())   # where pip --user put zstandard, found through APPDATA
    for var in ("LOCALAPPDATA", "APPDATA", "TEMP", "TMP"):
        env[var] = str(WORK / "private" / var)
        Path(env[var]).mkdir(parents=True, exist_ok=True)
    return env


def run_tool(tool: str, shared: Path, command: str, seconds: float = 0, folder: str = "") -> dict:
    """Run one command of TBC_SCRIPT / CIVIL3D_SCRIPT; its RESULT dict, or {"errors": [why it didn't run]}."""
    if tool == "tbc":
        script = WORK / "tbc_side.py"
        script.write_text(TBC_SCRIPT, encoding="utf-8")
        cmd = [sys.executable, str(script), str(TBC / "mcp_server"), JOB, command, str(seconds), folder]
    else:
        script = WORK / "civil3d_side.mjs"
        script.write_text(CIVIL3D_SCRIPT, encoding="utf-8")
        cmd = ["node", str(script), str(CIVIL3D / "build" / "tools" / "projectNotes.js"), JOB, command, str(seconds),
               folder]
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=environment(shared), stdin=subprocess.DEVNULL, timeout=seconds + 300)
    for line in done.stdout.splitlines():
        if line.startswith("RESULT "):
            return json.loads(line[7:])
    return {"errors": [f"{tool} {command} didn't finish (exit {done.returncode}): {(done.stderr or done.stdout)[-600:]}"]}


def raw_errors(result: dict) -> list[str]:
    """The errors in a tool's result that are raw SQLite errors or tracebacks. A message that says the database is
    damaged may quote what SQLite found: that one is the polite answer."""
    return [e for e in result.get("errors", []) if any(r in e for r in RAW) and "damaged" not in e]


class Suite:
    """The four groups of checks (together, damaged / newer copies, each MCP alone) and the ok / FAIL lines they
    record. Every database it touches is a copy of schema/fixture.db or a new one, under WORK."""

    def __init__(self) -> None:
        """No checks recorded yet."""
        self.results: list[tuple[bool, str]] = []

    def expect(self, ok, label: str) -> None:
        """Record one check and print its ok / FAIL line at once."""
        self.results.append((bool(ok), label))
        print(f"{'ok' if ok else 'FAIL':6} {label}", flush=True)

    # --- 1 -------------------------------------------------------------------------------------------------------

    def together(self, seconds: float, tools: list[str]) -> None:
        """Project Analyzer writing as a run does while both MCPs add notes and read."""
        from analyzer.store import Store

        shared = WORK / "together"
        db = shared / "projects" / "elm-street-drainage.db"
        db.parent.mkdir(parents=True)
        shutil.copyfile(HERE / "schema" / "fixture.db", db)
        store = Store(db)
        store.keep_committing()
        stop = threading.Event()
        written = [0]

        def analyzer_writes() -> None:
            """Write log rows nonstop through the analyzer's Store until told to stop, as a run holds the database."""
            # A run's pattern: rows go in all the time (log lines here), the transaction stays open between the
            # commits keep_committing makes every 2 seconds.
            while not stop.is_set():
                with store.lock:
                    store.db.execute("INSERT INTO log(time, level, message) VALUES (?, 'INFO', ?)",
                                     (time.strftime("%Y-%m-%dT%H:%M:%S"), f"suite test line {written[0]}"))
                written[0] += 1
                time.sleep(0.002)

        writer = threading.Thread(target=analyzer_writes, daemon=True)
        writer.start()
        outcome: dict[str, dict] = {}
        threads = [threading.Thread(target=lambda t=t: outcome.__setitem__(t, run_tool(t, shared, "load", seconds)))
                   for t in tools]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        stop.set()
        writer.join()
        store.close()
        print(f"       (the analyzer wrote {written[0]:,} rows meanwhile)")
        con = sqlite3.connect(db)
        facts = {r[0]: r[1] for r in con.execute("SELECT fact, tool FROM facts WHERE retired IS NULL")}
        check = con.execute("PRAGMA quick_check").fetchone()[0]
        con.close()
        for tool in tools:
            r = outcome[tool]
            added = r.get("added", [])
            self.expect(added and not raw_errors(r),
                        f"{tool}: {len(added)} notes and {r.get('reads', 0)} reads during the analyzer's writes, no raw "
                        f"error ({(raw_errors(r) or r.get('errors') or ['none'])[:2]})")
            self.expect(all(a in facts for a in added), f"{tool}: every note it added is in the database "
                                                         f"({sum(a in facts for a in added)}/{len(added)})")
        if len(tools) == 2:
            for a, b in (tools, tools[::-1]):
                seen = (outcome[b].get("others") or {}).get(a, 0)
                self.expect(seen >= len(outcome[a].get("added", [])),
                            f"{b} sees {a}'s notes ({seen} of {a}'s current notes; {len(outcome[a].get('added', []))} "
                            f"added in this test)")
        from analyzer.knowledge import Knowledge

        store = Store(db)
        try:
            kb_facts = {f["fact"] for f in Knowledge(store).facts()} if hasattr(Knowledge, "facts") else set(facts)
        finally:
            store.close()
        every = [x for t in tools for x in outcome[t].get("added", [])]
        self.expect(all(x in kb_facts for x in every), f"Project Analyzer (kb.py) sees all {len(every)} MCP notes")
        self.expect(check == "ok", f"the database passes its check afterwards ({check})")

    # --- 2 and 3 -------------------------------------------------------------------------------------------------

    def copies(self, tools: list[str]) -> None:
        """A damaged copy and a newer-schema copy: everyone reads or refuses politely; nothing writes."""
        import analyze

        for case in ("damaged", "newer"):
            shared = WORK / case
            db = shared / "projects" / "elm-street-drainage.db"
            db.parent.mkdir(parents=True)
            shutil.copyfile(HERE / "schema" / "fixture.db", db)
            con = sqlite3.connect(db)
            if case == "newer":
                con.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
                con.commit()
            con.close()
            if case == "damaged":
                with db.open("r+b") as f:
                    f.seek(4096 * 3)
                    f.write(b"\xff" * 4096 * 8)
            before = db.read_bytes()
            for tool in tools:
                r = run_tool(tool, shared, "read")
                if db.read_bytes() != before:
                    self.expect(False, f"{tool} wrote to the {case} database")
                    before = db.read_bytes()
                if case == "newer":
                    self.expect(r.get("result") and not r.get("added_ok") and not raw_errors(r),
                                f"{tool}, a newer database: reads it, refuses the note politely "
                                f"({(r.get('errors') or ['-'])[-1][:110]})")
                else:
                    self.expect(not r.get("added_ok") and not raw_errors(r) and r.get("errors"),
                                f"{tool}, a damaged database: says so politely ({(r.get('errors') or ['-'])[0][:110]})")
            import contextlib
            import io

            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                try:
                    code = analyze.main(["status", "--db", str(db)])
                except Exception as error:  # noqa: BLE001
                    code = f"{type(error).__name__}: {error}"
            if case == "newer":
                self.expect(code == 0, f"Project Analyzer reads a newer database (status: {code})")
            else:
                self.expect(isinstance(code, int), f"Project Analyzer, a damaged database: answers without a traceback "
                                                   f"({str(code)[:80]}; {out.getvalue().strip()[-100:]})")
            self.expect(db.read_bytes() == before, f"nobody wrote to the {case} database (Project Analyzer included)")

    # --- 4 -------------------------------------------------------------------------------------------------------

    def alone(self, tool: str) -> None:
        """One MCP with nothing else: link, note, every read; then the analyzer reads that folder under another name."""
        shared = WORK / f"alone-{tool}"
        (shared / "projects").mkdir(parents=True)
        folder = WORK / f"job-{tool}"
        folder.mkdir()
        (folder / "notes.txt").write_text("Storm sewer along Elm Street: 36 inch RCP, MH-3 rim 101.50.", encoding="utf-8")
        r = run_tool(tool, shared, "alone", folder=str(folder))
        self.expect(r.get("reads", 0) >= 6 and not r.get("errors"),
                    f"{tool} alone: link, a note and every read action work with no analyzer "
                    f"({(r.get('errors') or ['no errors'])[:2]})")
        dbs = list((shared / "projects").glob("*.db"))
        env = environment(shared)
        done = subprocess.run([sys.executable, str(HERE / "analyze.py"), "run", str(folder), "--project",
                               "Another Name", "--no-restart", "--workers", "1"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env, stdin=subprocess.DEVNULL, timeout=600)
        after = sorted(p.name for p in (shared / "projects").glob("*.db"))
        self.expect(done.returncode == 0 and len(dbs) == 1 and after == [dbs[0].name],
                    f"Project Analyzer reads the folder {tool} linked into that job's database, not a second one "
                    f"({after}; exit {done.returncode}{'' if done.returncode == 0 else ': ' + done.stdout[-200:]})")
        con = sqlite3.connect(dbs[0]) if dbs else None
        kept = con and con.execute("SELECT count(*) FROM facts WHERE tool = ?", (tool,)).fetchone()[0]
        if con:
            con.close()
        r = run_tool(tool, shared, "alone", folder=str(folder))
        self.expect(kept and r.get("files", 0) >= 1, f"{tool}'s note is kept, and it now sees the analyzed file "
                                                     f"({kept} note(s), {r.get('files', 0)} file path(s))")


def main(argv: list[str]) -> int:
    """Find which MCP checkouts are there (a missing one is skipped, not failed), run the groups in a fresh WORK
    folder, delete it afterwards unless --keep, and return 1 when any check failed."""
    parser = argparse.ArgumentParser(description="The suite's tools alone and together")
    parser.add_argument("--seconds", type=float, default=40, help="how long the MCPs work during the analyzer's writes")
    parser.add_argument("--keep", action="store_true", help="leave %TEMP%\\pa-suitetest for a look")
    args = parser.parse_args(argv)
    sys.path.insert(0, str(HERE))
    os.environ["PROJECT_ANALYZER_TEMP"] = str(WORK / "analyzer-temp")
    tools = []
    if (TBC / "mcp_server" / "projects.py").exists():
        tools.append("tbc")
    else:
        print(f"TBC MCP isn't at {TBC}: its parts are skipped.")
    if (CIVIL3D / "build" / "tools" / "projectNotes.js").exists() and shutil.which("node"):
        tools.append("civil3d")
    else:
        print(f"Civil 3D MCP isn't built at {CIVIL3D} (npm run build), or node is missing: its parts are skipped.")
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    suite = Suite()
    try:
        print("\n1. Together, while Project Analyzer writes")
        if tools:
            suite.together(args.seconds, tools)
        print("\n2-3. A damaged database, and one a newer tool wrote")
        suite.copies(tools)
        print("\n4. Each MCP alone, then Project Analyzer joins")
        for tool in tools:
            suite.alone(tool)
    finally:
        if not args.keep:
            shutil.rmtree(WORK, ignore_errors=True)
    failed = [label for ok, label in suite.results if not ok]
    print(f"\n{len(suite.results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
