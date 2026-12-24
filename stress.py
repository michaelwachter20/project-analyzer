"""Resilience tests on a temporary copy of real job folders (the job folder and its database are never touched).

    python stress.py FOLDER [FOLDER ...] [--seed N] [--keep]

FOLDER: two or three folders of a real job (a few hundred files of mixed kinds; a few hundred MB is plenty). They are
copied, read only, into %TEMP%\\pa-stress\\live\\..., a few folders deep as a live job folder is, so paths past 260
characters are tested too. Everything runs with its own shared folder and temporary folder, so no real job's database
is opened. In order:

  1. a clean reference run, while other programs read the database and add notes (as Civil 3D MCP and TBC MCP do):
     no "database is locked";
  2. runs killed at random moments (like a power cut) until one finishes: the database passes SQLite's check after
     every kill; a file cut off in 3 runs is left out (so the rest gets read) and `--retry-failed` reads it; the result
     is the same as the clean run's; nothing is left running; the temporary folder ends empty;
  3. a supervised run whose worker is killed from outside: it starts again by itself and finishes;
  4. a day's work, then `update`: a text file edited, a PDF renamed, a folder moved, a file deleted, a new file, a
     file edited, renamed and moved, a file whose date alone changed; each recorded as it should be;
  5. the whole job folder moved deeper: nothing read again, the new folder remembered;
  6. the database damaged as a failing disk would: a run refuses it, `restore --yes` puts a backup back, runs work;
  7. kb.py search, status, latest, whats-new, report and verify-source on the result.

Prints PASS / FAIL lines and a summary; exit 1 on a failure. --seed changes the random kill moments; --keep leaves the
copy and the test databases in %TEMP%\\pa-stress (they are deleted after a run with no failure). Windows only (it
kills processes with taskkill). Takes about 10 minutes for 350 files.
"""
import argparse
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent
T = Path(tempfile.gettempdir()) / "pa-stress"
SHARED = T / "shared"
LIVE = T / "live" / "Clients" / "2026" / "Job under test"   # a few folders deep, like a live job folder
ENV = dict(os.environ, PROJECT_KNOWLEDGE_DIR=str(SHARED), PROJECT_ANALYZER_TEMP=str(T / "temp"), PYTHONUTF8="1")
ENV.pop("CIVIL3D_KNOWLEDGE_DIR", None)
ENV.pop("PROJECT_ANALYZER_SUPERVISED", None)
PARTS: list[str] = []   # the copied folders' names, inside LIVE

results: list[tuple[bool, str]] = []


def lp(path) -> Path:
    """The path with Windows' long-path prefix: a job's deepest paths pass 260 characters once it sits a few folders
    down, which plain paths can't reach."""
    return Path("\\\\?\\" + str(path))


def expect(ok, label):
    """Record one check (PASS / FAIL) in `results` and print it at once."""
    results.append((bool(ok), label))
    print(f"{'PASS' if ok else 'FAIL'}  {label}", flush=True)


def log(msg):
    """A progress line with the time, flushed so it shows while a long run goes on."""
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def db_of(project):
    """The test database of a project name, in the test's own shared folder (never a real job's database)."""
    return SHARED / "projects" / (project.lower().replace(" ", "-") + ".db")


def analyze(*args, timeout=7200):
    """Run analyze.py to the end; (exit code, output)."""
    p = subprocess.run([sys.executable, "analyze.py", *args], cwd=REPO, env=ENV, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout + p.stderr


def kb(*args):
    """Run kb.py to the end with the test's environment; (exit code, output)."""
    p = subprocess.run([sys.executable, "kb.py", *args], cwd=REPO, env=ENV, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=600, stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout + p.stderr


def start(*args, out: Path):
    """Start analyze.py with its output going to the file `out` (a pipe nobody reads would fill and block it)."""
    return subprocess.Popen([sys.executable, "analyze.py", *args], cwd=REPO, env=ENV, stdout=open(out, "a"),
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)


def kill_tree(pid):
    """Kill a process and every process it started, at once (taskkill /F /T), as a power cut would."""
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)


def ro(db):
    """Open a test database read-only, as the MCPs read it while a run writes."""
    return sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=60)


def quick_check(db):
    """SQLite's own integrity check of the database ("ok" when it is sound)."""
    con = ro(db)
    try:
        return con.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        con.close()


def snapshot(db):
    """{path: (status, text characters of its content)} for every file row. A file read in full and a duplicate of
    one read count the same ('read'): which of two identical copies is read first depends on timing (two workers can
    even both read them), and the knowledge is the same either way."""
    con = ro(db)
    try:
        rows = con.execute("SELECT path, status, sha256, coalesce(chars, 0) FROM files").fetchall()
    finally:
        con.close()
    text = {}
    for _p, s, h, c in rows:
        if h and s in ("done", "partial"):
            text[h] = max(text.get(h, 0), c)
    return {p: ("read" if s in ("done", "duplicate") else s, text.get(h, c)) for p, s, h, c in rows}


def same_as(ref, got, label):
    """Check that a run's snapshot matches the clean reference run's: the same files, statuses and text."""
    missing = sorted(set(ref) - set(got))
    extra = sorted(set(got) - set(ref))
    differ = sorted(p for p in set(ref) & set(got) if ref[p] != got[p])
    first = (missing + extra + differ)[:1]
    expect(not first, f"{label}: the same {len(ref)} files, statuses and text as the clean run (missing {len(missing)}, "
                      f"extra {len(extra)}, different {len(differ)}"
                      + (f"; e.g. {first[0]} {ref.get(first[0])} -> {got.get(first[0])}" if first else "") + ")")


def setup(folders: list[Path]):
    """Copy the given job folders (only read) a few folders deep under %TEMP%\\pa-stress\\live, after clearing what an
    earlier stress run left there."""
    shutil.rmtree(lp(T), ignore_errors=True)
    for folder in folders:
        name = folder.name if folder.name not in PARTS else f"{folder.name} {len(PARTS) + 1}"
        log(f"copying {folder}")
        shutil.copytree(lp(folder), lp(LIVE / name))   # copy2 keeps the modified times
        PARTS.append(name)
    files = [f for f in lp(LIVE).rglob("*") if f.is_file()]
    log(f"test job: {len(files)} files, {sum(f.stat().st_size for f in files) / 1e6:.0f} MB at {LIVE}")


def test_reference():
    """1. Guards concurrent use: a clean run while other programs read the database and add notes raises no "database
    is locked" and keeps every note. Returns (snapshot of the result, seconds the run took) for the later tests."""
    log("1. clean reference run, with readers and a note writer working on the database meanwhile")
    db = db_of("Stress Ref")
    stop = threading.Event()
    errors, reads, notes = [], [0], [0]

    def reader():
        """Read the database (counts and a text search) every 0.3 s, as an MCP would, noting any error."""
        while not stop.is_set():
            if db.exists():
                try:
                    con = ro(db)
                    con.execute("SELECT count(*) FROM files").fetchone()
                    try:
                        con.execute("SELECT count(*) FROM text_search WHERE text_search MATCH 'survey'").fetchone()
                    except sqlite3.OperationalError as error:
                        if "no such table" not in str(error):
                            raise
                    con.close()
                    reads[0] += 1
                except sqlite3.Error as error:
                    errors.append(f"read: {error}")
            time.sleep(0.3)

    def writer():
        """Add a fact row of its own every 2 s while the run writes, noting any error."""
        # As an MCP adds a note: its own row in facts, a short transaction, 30 s busy timeout.
        while not stop.is_set():
            if db.exists():
                try:
                    con = sqlite3.connect(db, timeout=30)
                    cols = {r[1] for r in con.execute("PRAGMA table_info(facts)")}
                    if {"id", "fact", "tool", "added"} <= cols:
                        with con:
                            con.execute("INSERT INTO facts(id, fact, sources, tool, added) VALUES (?, ?, '[]', "
                                        "'stress-test', ?)", (f"stress-{notes[0]}", "A note added during the run.",
                                                              time.strftime("%Y-%m-%dT%H:%M:%SZ")))
                        notes[0] += 1
                    con.close()
                except sqlite3.Error as error:
                    errors.append(f"write: {error}")
            time.sleep(2)

    threads = [threading.Thread(target=reader, daemon=True), threading.Thread(target=writer, daemon=True)]
    for t in threads:
        t.start()
    t0 = time.time()
    code, out = analyze("run", str(LIVE), "--project", "Stress Ref", "--not-a-copy", "--workers", "4")
    stop.set()
    for t in threads:
        t.join()
    log(f"reference run: exit {code} in {time.time() - t0:.0f} s")
    (T / "ref-run.log").write_text(out, encoding="utf-8")
    expect(code == 0 and "Job folder unchanged: yes" in out, f"the clean run finishes and leaves the folder unchanged ({code})")
    expect(not errors and reads[0] > 10 and notes[0] > 2,
           f"{reads[0]} reads and {notes[0]} notes by other programs during the run, no lock errors ({errors[:2]})")
    con = ro(db)
    kept = con.execute("SELECT count(*) FROM facts WHERE tool = 'stress-test'").fetchone()[0]
    con.close()
    expect(kept == notes[0], f"every note written during the run is kept ({kept} of {notes[0]})")
    return snapshot(db), time.time() - t0


def test_kills(ref, ref_seconds):
    """2. Guards resuming after a crash: runs killed at random moments leave a sound database, finish in the end with
    the same result as the clean run, and leave nothing running and an empty temporary folder."""
    log("2. runs killed at random moments (like a power cut) until one finishes")
    # --db: reading the same folder under --project would join the job that already has it (Stress Ref), not make this one.
    project, db = "Stress Kill", db_of("Stress Kill")
    kills, checks_ok, finished = 0, True, False
    for attempt in range(25):
        p = start("run", str(LIVE), "--db", str(db), "--not-a-copy", "--workers", "4", "--no-restart",
                  out=T / "kill-runs.log")
        # Later attempts may run longer. Reading goes on where it stopped, but the connections are built in one go, and
        # kills that always land inside them would fail this check with every file already read.
        wait = random.uniform(3, max(6, ref_seconds / 4)) + attempt * 3
        try:
            p.wait(timeout=wait)
            finished = p.returncode == 0
            log(f"  attempt {attempt + 1}: finished by itself (exit {p.returncode})")
            break
        except subprocess.TimeoutExpired:
            kill_tree(p.pid)
            p.wait()
            kills += 1
            state = quick_check(db) if db.exists() else "ok"
            checks_ok &= state == "ok"
            log(f"  attempt {attempt + 1}: killed after {wait:.0f} s, database check: {state}")
    expect(finished, f"after {kills} kills a run finishes by itself")
    expect(checks_ok, f"the database passed its integrity check after every one of the {kills} kills")
    # A file cut off in 3 runs is left out as failed (so the rest gets read); --retry-failed reads it, as a user would.
    con = ro(db)
    left_out = con.execute("SELECT count(*) FROM files WHERE error LIKE 'the run was cut off%'").fetchone()[0]
    con.close()
    if left_out:
        log(f"  {left_out} files left out after being cut off 3 times; reading them with --retry-failed")
        code, _out = analyze("run", str(LIVE), "--db", str(db), "--not-a-copy", "--retry-failed", "--no-restart")
        expect(code == 0, f"--retry-failed reads the {left_out} files left out ({code})")
    got = snapshot(db)
    same_as(ref, got, f"killed {kills} times")
    expect(not any(s in ("running", "pending") for s, _ in got.values()), "nothing is left running or pending")
    left = [p for p in (T / "temp").glob("*")] if (T / "temp").exists() else []
    expect(not left, f"the temporary folder is empty afterwards ({[p.name for p in left][:3]})")


def test_supervisor(ref, ref_seconds):
    """3. Guards the supervisor: a run whose worker process is killed from outside starts it again and finishes with
    the clean run's result."""
    log("3. a supervised run whose worker process is killed: it restarts by itself")
    project, db = "Stress Super", db_of("Stress Super")
    p = start("run", str(LIVE), "--db", str(db), "--not-a-copy", "--workers", "4", out=T / "super.log")
    time.sleep(min(25, max(5, ref_seconds / 3)))    # in the middle of the reading, on a quick PC too
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          f"Get-CimInstance Win32_Process -Filter \"ParentProcessId={p.pid}\" | "
                          "Where-Object { $_.Name -eq 'python.exe' } | Select-Object -ExpandProperty ProcessId"],
                         capture_output=True, text=True).stdout.split()
    if out:
        kill_tree(int(out[0]))
        log(f"  killed the worker {out[0]} (and its readers)")
    try:
        p.wait(timeout=7200)
    except subprocess.TimeoutExpired:
        kill_tree(p.pid)
    text = (T / "super.log").read_text(encoding="utf-8", errors="replace")
    expect(out and p.returncode == 0 and "stopped unexpectedly" in text,
           f"the supervisor starts the killed worker again and the run finishes (exit {p.returncode})")
    same_as(ref, snapshot(db), "after the worker was killed")


def test_update():
    """4. Guards `update` (updates.py): edits, renames, moves, deletions, new files and date-only changes in the test
    copy are each recorded as the right kind of change in file_changes, and kb.py whats-new lists them."""
    log("4. a day's work: edits, a rename, a moved folder, a deletion, a new file, edited-and-moved, a date-only touch")
    db = db_of("Stress Ref")
    files = [f for f in lp(LIVE).rglob("*") if f.is_file()]
    texts = [f for f in files if f.suffix.lower() in (".txt", ".csv")]
    pdfs = [f for f in files if f.suffix.lower() == ".pdf"]
    others = [f for f in files if f.suffix.lower() in (".jpg", ".png", ".docx", ".xlsx")]
    folders = [d for d in (lp(LIVE) / PARTS[0]).iterdir() if d.is_dir() and any(d.iterdir())]
    if len(texts) < 2 or len(pdfs) < 2 or not others or not folders:
        expect(False, f"the sample has what a day's work needs: 2 text or CSV files ({len(texts)}), 2 PDFs "
                      f"({len(pdfs)}), a photo or Office file ({len(others)}), a subfolder in {PARTS[0]} "
                      f"({len(folders)}); pick other folders")
        return
    elsewhere, last = PARTS[1 % len(PARTS)], PARTS[-1]
    expected = {}
    rel = lambda f: str(f.relative_to(lp(LIVE)))  # noqa: E731
    later = time.time() + 3600

    edited = texts[0]
    with open(edited, "a", encoding="utf-8") as f:
        f.write("\nStress test: fill placed at 290+50.\n")
    os.utime(edited, (later, later))
    expected[("changed", rel(edited))] = None

    renamed = pdfs[0]
    new_name = renamed.with_name("RENAMED " + renamed.name)
    renamed.rename(new_name)
    expected[("moved", rel(new_name))] = rel(renamed)

    folder = folders[0]
    moved_to = lp(LIVE) / elsewhere / ("moved " + folder.name)
    moved_files = [f for f in folder.rglob("*") if f.is_file()]
    shutil.move(str(folder), str(moved_to))
    for f in moved_files[:3]:
        expected[("moved", rel(moved_to / f.relative_to(folder)))] = rel(f)

    deleted = next((f for f in others if f.exists() and f not in moved_files), None)
    if deleted:
        deleted.unlink()
        expected[("removed", rel(deleted))] = None

    added = lp(LIVE) / last / "new field note.txt"
    added.write_text("New today: top cover placed 291+00 to 292+00.\n", encoding="utf-8")
    expected[("added", rel(added))] = None

    em = next((f for f in texts[1:] if f.exists() and f not in moved_files), None)
    if em:
        with open(em, "a", encoding="utf-8") as f:
            f.write("\nEdited before it was moved.\n")
        em_to = lp(LIVE) / last / ("edited and moved " + em.name)
        shutil.move(str(em), str(em_to))
        os.utime(em_to, (later, later))
        expected[("moved", rel(em_to))] = rel(em)

    touched = next((f for f in pdfs[1:] if f.exists()), None)
    if touched:
        os.utime(touched, (later, later))

    code, out = analyze("update", "--project", "Stress Ref", "--not-a-copy")
    (T / "update.log").write_text(out, encoding="utf-8")
    expect(code == 0, f"update finishes ({code})")
    con = ro(db)
    rows = {(r[0], r[1]): r[2] for r in con.execute("SELECT change, path, old_path FROM file_changes")}
    con.close()
    for (change, path), old in expected.items():
        ok = (change, path) in rows and (old is None or rows[(change, path)] == old)
        expect(ok, f"recorded: {change} {path[-60:]}" + (f" (from {old[-40:]})" if old else ""))
    expect(("removed", rel(renamed)) not in rows and not (em and ("removed", rel(em)) in rows),
           "a renamed or moved file isn't also recorded as removed")
    if touched:
        expect(not any(p == rel(touched) for _c, p in rows), "a file with only a new date isn't recorded as changed")
    code, out = kb("whats-new", "--project", "Stress Ref")
    expect(code == 0 and "RENAMED" in out, "kb.py whats-new lists the changes")


def test_root_move():
    """5. Guards a moved job folder: after moving the whole test copy deeper, a run reads nothing again, records no
    changes and remembers the new folder."""
    log("5. the whole job folder moved deeper (as when the live folder is reorganised)")
    global LIVE
    new_root = T / "live" / "Archive" / "2026 jobs" / "Closed" / "Job under test"
    new_root.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(lp(LIVE)), str(lp(new_root)))
    LIVE = new_root
    con = ro(db_of("Stress Ref"))
    before = con.execute("SELECT count(*) FROM files").fetchone()[0]
    con.close()
    t0 = time.time()
    code, out = analyze("run", str(LIVE), "--project", "Stress Ref", "--not-a-copy")
    (T / "root-move.log").write_text(out, encoding="utf-8")
    con = ro(db_of("Stress Ref"))
    after = con.execute("SELECT count(*) FROM files").fetchone()[0]
    source = con.execute("SELECT value FROM meta WHERE key = 'source_root'").fetchone()
    con.close()
    expect(code == 0 and before == after, f"nothing is read again or lost after the move ({before} -> {after} rows, "
                                          f"{time.time() - t0:.0f} s)")
    expect(source and source[0].rstrip("\\").lower().endswith(str(LIVE).lower()[3:]),
           f"the job remembers its new folder ({source})")
    expect("Since the last run: nothing changed" in out, "the move itself isn't recorded as files added and removed")


def test_corruption():
    """6. Guards a damaged database: a run refuses it, `restore --yes` puts a checked backup back, and runs work again."""
    log("6. a damaged database is refused, then restored from a backup")
    db = db_of("Stress Ref")
    code, out = analyze("backup", "--project", "Stress Ref")
    expect(code == 0, f"a checked backup is made ({code})")
    con = sqlite3.connect(db)   # everything into the main file first, so the damage isn't hidden by the log
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    # As a failing disk would: garbage over pages 2-60 (the tables' first pages; page 1, the header, is kept so the
    # file still opens as a database).
    with open(db, "r+b") as f:
        f.seek(4096)
        f.write(os.urandom(4096 * 59))
    try:
        problem = quick_check(db)
    except sqlite3.DatabaseError as error:
        problem = str(error)
    expect(problem != "ok", f"the damage is real: SQLite's own check finds it ({str(problem)[:80]})")
    code, out = analyze("run", str(LIVE), "--project", "Stress Ref", "--not-a-copy", "--no-restart")
    (T / "corrupt.log").write_text(out, encoding="utf-8")
    expect(code != 0 and ("damaged" in out.lower() or "integrity" in out.lower() or "malformed" in out.lower()),
           f"a run refuses the damaged database (exit {code}; check said {str(problem)[:60]})")
    code, out = analyze("restore", "--project", "Stress Ref", "--backup", "1", "--yes")
    expect(code == 0 and "Restored" in out, f"restore puts the backup back ({out.strip()[-120:]})")
    expect(quick_check(db) == "ok", "the restored database passes its check")
    code, out = analyze("run", str(LIVE), "--project", "Stress Ref", "--not-a-copy", "--no-restart")
    expect(code == 0, f"runs work again on the restored database ({code})")


def test_kb():
    """7. Guards the read commands on the result: kb.py search, status, latest, whats-new and report, and verify-source."""
    log("7. kb.py and the other read commands on the result")
    con = ro(db_of("Stress Ref"))
    name = con.execute("SELECT name FROM files WHERE depth = 0 AND status = 'done' ORDER BY path LIMIT 1").fetchone()[0]
    con.close()
    for args in (("search", "--project", "Stress Ref", "survey"), ("status", "--project", "Stress Ref"),
                 ("latest", "--project", "Stress Ref", name), ("whats-new", "--project", "Stress Ref")):
        code, out = kb(*args)
        expect(code == 0 and out.strip(), f"kb.py {args[0]} works ({code})")
    code, out = analyze("verify-source", "--project", "Stress Ref")
    expect(code == 0, f"verify-source re-hashes the job folder ({out.strip()[-100:]})")
    rep = T / "report"
    code, out = kb("report", "--project", "Stress Ref", "--to", str(rep))
    expect(code == 0 and (rep / "CHECKS.md").exists(), f"kb.py report writes the reports ({code})")


def main() -> int:
    """Copy the folders, run the seven tests in order (a crash in one is a FAIL and the rest still run), print the
    summary, and delete the copy after a clean pass unless --keep. Exit code 1 on any failure."""
    parser = argparse.ArgumentParser(description="Resilience tests on a temporary copy of real job folders.")
    parser.add_argument("folders", nargs="+", type=Path, help="two or three folders of a real job (copied, read only)")
    parser.add_argument("--seed", type=int, default=20261028, help="for the random kill moments")
    parser.add_argument("--keep", action="store_true", help="keep the copy and the test databases afterwards")
    args = parser.parse_args()
    if missing := [f for f in args.folders if not f.is_dir()]:
        parser.error(f"not a folder: {missing[0]}")
    random.seed(args.seed)
    t0 = time.time()
    setup(args.folders)
    ref, secs = test_reference()
    for test in (lambda: test_kills(ref, secs), lambda: test_supervisor(ref, secs), test_update, test_root_move,
                 test_corruption, test_kb):
        try:
            test()
        except Exception as error:  # noqa: BLE001 - report and go on with the next test
            import traceback

            traceback.print_exc()
            expect(False, f"test crashed: {type(error).__name__}: {error}")
    failed = [label for ok, label in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed, {(time.time() - t0) / 60:.0f} min")
    for label in failed:
        print("  FAILED:", label)
    if not args.keep and not failed:
        shutil.rmtree(lp(T), ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
