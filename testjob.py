"""A made-up job for live testing with Civil 3D MCP: everything an analyzer run and a Civil 3D session can trip over.

    python testjob.py build  "C:\\Test Jobs" --folder NAME     makes the job folder (and a survey folder, a second job)
    python testjob.py check  "C:\\Test Jobs" --folder NAME --project NAME     reads them, checks what was found
    python testjob.py update "C:\\Test Jobs" --folder NAME     makes a day's changes; then `analyze.py update`

Read into the real shared folder, give --folder and --project names written nowhere in this repository, and remove the
job's database afterwards: the self-test's check for job data looks for every job on the PC in the repository's files.

The job is Elm Street Drainage, entirely made up, so nothing here is job data and nothing here touches a real job.
docs/LIVE-TEST-PLAN.md in the Civil 3D MCP repository is what it's for: drawings with sheets, revisions and xrefs for
`civil3d_drawing action=open`, point files for `civil3d_point action=import_file`, and documents, emails and references
for `civil3d_project_notes`. Civil 3D objects can't be made without Civil 3D, so the live plan makes those in a blank
drawing.

What the job holds, and why:
  CAD\\            sheets with title blocks: C-101 in three revisions, C-109 in two phases (one name, different drawings),
                   an xref that's found and one that's missing, a binary DXF, a damaged DWG, a drawing's .bak beside it
  Survey\\         point files as PNEZD, PENZD, with duplicate numbers, a bad line, commas in descriptions, Unicode, and
                   an empty one; LandXML with a surface and an alignment
  Documents\\      RFIs (one answered, one not), a change order whose amount disagrees with an email's, specs in two
                   revisions, a requirement change, daily reports
  Email\\          a thread across files, a mailbox, an attachment that is also in the job folder, one naming a new person
  Photos\\         a photo dated before the date written in it
  Odd names\\      Unicode, spaces, a very long path, a zero-byte file, a file with no extension, a fake .pdf
Files that need another program (.docx, .xlsx, .pdf, .dwg) use what's installed and are skipped with a note otherwise.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent
# The names of the three folders, and of the job; --folder and --project change them.
JOB, SURVEY, OTHER, PROJECT = "1234 Elm St", "Elm St Survey", "5678 Oak Ave", "Elm Street Drainage"
NOTES: list[str] = []


def write(path: Path, text: str) -> None:
    """Write a made-up text file as UTF-8, making its folders first."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def sheet(path: Path, number: str, title: str, revision: str, day: str, *notes: str, layers=("C-TOPO", "C-ANNO"),
          xrefs=(), rev_layer: str | None = None) -> None:
    """A made-up plan sheet: layers, a manhole block, notes and a title block with its attributes."""
    import ezdxf

    doc = ezdxf.new("R2018", setup=True)
    for i, layer in enumerate((*layers, *((rev_layer,) if rev_layer else ()))):
        doc.layers.add(layer, color=i + 2)
    block = doc.blocks.new("MH")
    block.add_circle((0, 0), 2)
    title_block = doc.blocks.new("TITLE")
    title_block.add_lwpolyline([(0, 0), (40, 0), (40, 10), (0, 10)], close=True)
    for i, tag in enumerate(("SHEET", "TITLE", "DATE", "REV")):
        title_block.add_attdef(tag, (1, 1 + 2 * i), dxfattribs={"height": 1})
    model = doc.modelspace()
    model.add_lwpolyline([(0, 0), (100, 20), (200, 0)], dxfattribs={"layer": layers[0]})
    for x in (20, 60, 120):
        model.add_blockref("MH", (x, 10), dxfattribs={"layer": layers[1]})
    for i, note in enumerate(notes):
        model.add_text(note, dxfattribs={"layer": layers[1], "height": 2}).set_placement((10, 40 + 6 * i))
    model.add_blockref("TITLE", (220, 0)).add_auto_attribs({"SHEET": number, "TITLE": title, "DATE": day, "REV": revision})
    for name, target in xrefs:
        doc.add_xref_def(target, name)
        model.add_blockref(name, (0, 0))
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(path)


def to_dwg(folder: Path) -> None:
    """Turn every .dxf in a folder tree into a .dwg beside it, with ODA File Converter (no Autodesk license is used)."""
    from analyzer import tools

    if not tools.available("oda"):
        NOTES.append("ODA File Converter isn't installed: the sheets stay .dxf")
        return
    for source in sorted({p.parent for p in folder.rglob("*.dxf") if not p.name.startswith("keep ")}):
        out = source / "_dwg"
        tools.run("oda", [str(source), str(out), "ACAD2018", "DWG", "0", "0", "*.DXF"], timeout=300, cwd=str(source))
        for made in out.glob("*.dwg"):
            (source / made.stem).with_suffix(".dwg").write_bytes(made.read_bytes())
            (source / made.name).with_suffix(".dxf").unlink(missing_ok=True)
        shutil.rmtree(out, ignore_errors=True)


def drawings(job: Path) -> None:
    """CAD\\: guards sheet series, revisions and the latest one (C-101 in three revisions, dated in order), one name
    for two drawings (C-109), found and missing xrefs, and drawings that must not stop a run (binary DXF, damaged,
    empty, a text file named .dwg, a .bak)."""
    cad = job / "CAD"
    sheet(cad / "C-101 GRADING.dxf", "C-101", "GRADING PLAN", "A", "2026-02-10", "SEE RFI 12 AT MH-3", "MATCH LINE STA 12+50")
    sheet(cad / "C-101 GRADING rev 1.dxf", "C-101", "GRADING PLAN", "B", "2026-03-02", "REVISED PER RFI 12 AT MH-3",
          rev_layer="C-REV-1")
    sheet(cad / "C-101 GRADING current.dxf", "C-101", "GRADING PLAN", "C", "2026-04-14", "REVISED PER CO 4", rev_layer="C-REV-2")
    sheet(cad / "Phase 1" / "C-109.dxf", "C-109", "STORM PROFILE PHASE 1", "0", "2026-02-20", "STA 10+00 TO 14+00")
    sheet(cad / "Phase 2" / "Area B" / "C-109.dxf", "C-109", "STORM PROFILE PHASE 2 AREA B", "0", "2026-03-20", "STA 20+00 TO 24+00")
    sheet(cad / "Base.dxf", "X-1", "BASE", "0", "2026-01-15", "EXISTING CONDITIONS")
    sheet(cad / "C-104 SITE.dxf", "C-104", "SITE PLAN", "0", "2026-03-05", "SEE C-101", xrefs=(
        ("BASE", "Base.dwg"), ("TOPO", r"P:\Jobs\1234 Elm St\CAD\Topo.dwg"), ("GONE", r"G:\Aerials\2020\Missing Sheet.dwg")))
    keep = cad / "Odd"
    sheet(keep / "keep binary.dxf", "C-200", "BINARY DXF", "0", "2026-03-06", "THIS DXF IS BINARY")
    import ezdxf

    doc = ezdxf.readfile(keep / "keep binary.dxf")
    doc.saveas(keep / "keep binary.dxf", fmt="bin")
    (keep / "damaged.dwg").write_bytes(b"AC1032" + b"\0" * 2000)
    (keep / "not really a drawing.dwg").write_text("this is a text file with the wrong name\n", encoding="utf-8")
    (keep / "empty.dwg").write_bytes(b"")
    to_dwg(cad)
    if (cad / "C-101 GRADING.dwg").exists():
        shutil.copy(cad / "C-101 GRADING.dwg", cad / "C-101 GRADING.bak")
    # Dates as the revisions were saved, so the latest is the one modified last.
    for stem, day in (("C-101 GRADING", 10), ("C-101 GRADING rev 1", 20), ("C-101 GRADING current", 30)):
        for path in cad.glob(stem + ".dwg"):
            when = time.mktime((2026, 3, day, 12, 0, 0, 0, 0, -1))
            os.utime(path, (when, when))


def survey(job: Path) -> None:
    """Survey\\: point files in PNEZD and PENZD with the awkward cases (duplicate numbers, a bad line, commas and
    Unicode in descriptions, a header, an empty file), and a LandXML surface and alignment."""
    s = job / "Survey"
    write(s / "topo PNEZD.csv", "".join(f"{100 + i},{5000 + i * 10:.2f},{2000 + i * 5:.2f},{700 + i * 0.25:.2f},TOPO\n"
                                         for i in range(40)))
    write(s / "topo PENZD.txt", "".join(f"{200 + i} {2000 + i * 5:.3f} {5000 + i * 10:.3f} {700 + i * 0.25:.3f} EP\n"
                                         for i in range(20)))
    write(s / "duplicate numbers.csv", "100,5001.00,2001.00,701.00,CP\n100,5002.00,2002.00,702.00,CP\n101,5003.00,2003.00,703.00,CP\n")
    write(s / "bad line.csv", "300,5000.00,2000.00,700.00,TOE\nnot,a,point,line,at all,really\n301,5010.00,2005.00,701.00,TOE\n")
    write(s / "commas in description.csv", '400,5000.00,2000.00,700.00,"EP, EDGE OF PAVEMENT"\n401,5010.00,2005.00,701.00,"MH-3, RIM"\n')
    write(s / "unicode description.csv", "500,5000.00,2000.00,700.00,TOE ±0.1' Ø12\n501,5010.00,2005.00,701.00,PIPE 30° BEND\n")
    write(s / "negative and huge.csv", "600,-5000.00,-2000.00,-10.50,DEEP\n601,99999999.99,99999999.99,12345.67,FAR\n")
    write(s / "no descriptions.csv", "700,5000.00,2000.00,700.00,\n701,5010.00,2005.00,701.00,\n")
    write(s / "with header.csv", "P,N,E,Z,D\n800,5000.00,2000.00,700.00,CP\n")
    write(s / "empty.csv", "")
    faces = "".join(f'<F>{i} {i + 1} {i + 2}</F>' for i in range(1, 8))
    pnts = "".join(f'<P id="{i}">{5000 + i * 50:.1f} {2000 + (i % 2) * 40:.1f} {700 + i * 0.5:.1f}</P>' for i in range(1, 11))
    write(s / "EG surface.xml", '<?xml version="1.0"?>\n<LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" version="1.2">\n'
          '<Units><Imperial linearUnit="foot" areaUnit="squareFoot" volumeUnit="cubicYard"/></Units>\n'
          '<Surfaces><Surface name="EG"><Definition surfType="TIN"><Pnts>' + pnts + '</Pnts><Faces>' + faces +
          '</Faces></Definition></Surface></Surfaces>\n'
          '<Alignments><Alignment name="ELM ST CL" length="500.0" staStart="1000.0"><CoordGeom><Line>'
          '<Start>5000.0 2000.0</Start><End>5000.0 2500.0</End></Line></CoordGeom></Alignment></Alignments>\n</LandXML>\n')


def documents(job: Path) -> None:
    """Documents\\: RFIs (one never answered), a change order whose amount disagrees with the minutes', specs in
    several revisions, a requirement change in a daily report, and a workbook and memo when the programs are there."""
    d = job / "Documents"
    write(d / "RFI 12 pipe class.txt", "RFI 12\nDate: 2026-02-12\nFrom: John Smith, P.E.\nQuestion: which pipe class at MH-3, "
          "station 12+50? Sheet C-101 shows class III.\n")
    write(d / "RFI 13 headwall.txt", "RFI 13\nDate: 2026-02-20\nFrom: John Smith, P.E.\nQuestion: is a headwall needed at MH-7?\n")
    write(d / "CO 4 culvert.txt", "Change Order CO 4\nDate: 2026-03-30\nUpsize the culvert at MH-3 to 36 inch RCP.\nCO 4 amount: "
          "$12,500.00\nApproved by Robin Lee, P.E.\n")
    spec = ("Section 31 23 16: fill shall be placed in lifts of eight inches and compacted to ninety five percent of the maximum "
            "density before the next lift is placed on the prepared subgrade at the site. ")
    write(d / "Spec rev 1.txt", spec * 3)
    write(d / "Spec rev 2.txt", spec * 3 + "Going forward, lifts shall be six inches.\n")
    write(d / "Spec FINAL.txt", spec * 3 + "Going forward, lifts shall be six inches. Tested daily.\n")
    write(d / "Spec FINAL final.txt", spec * 3 + "Going forward, lifts shall be six inches. Tested twice daily.\n")
    for i, day in enumerate(("2026-03-02", "2026-03-03", "2026-03-04")):
        write(d / "Daily" / f"Daily report {day}.txt", f"Daily report {day}\nCrew placed pipe from {10 + i}+00 to {11 + i}+00.\n"
              "Please use 4000 psi concrete at the headwalls from now on.\n" if i == 2 else f"Daily report {day}\nCrew placed "
              f"pipe from {10 + i}+00 to {11 + i}+00.\n")
    write(d / "Minutes 2026-03-10.md", "# Meeting minutes\n\nAttendees: John Smith, Robin Lee, Pat Quinn\n\nRFI 12 answered: "
          "use class IV pipe at MH-3. The total for CO 4 is $13,500.00.\n")
    try:
        import openpyxl

        book = openpyxl.Workbook()
        book.active.title = "Budget"
        for row in (("Item", "Qty", "Cost"), ("Pipe 8in", 120, 45.5), ("Manhole", 3, 4200), ("Total", "", "=B2*C2+B3*C3")):
            book.active.append(row)
        book.create_sheet("Hidden notes").sheet_state = "hidden"
        book.save(d / "Budget.xlsx")
    except ImportError:
        NOTES.append("openpyxl isn't installed: no Budget.xlsx")
    from analyzer import tools

    if tools.available("wordcraft"):
        lines = ["Project memo for Elm Street Drainage.", "RFI 12 was answered on 2026-03-10.", "Prepared by Robin Lee, P.E."]
        commands: list = []
        for i, line in enumerate(lines):
            if i:
                commands.append("text.newParagraph")
            commands.append({"command": "text.insert", "params": {"text": line}})
        script = d / "memo.wordcraft.json"
        script.write_text(json.dumps({"commands": commands, "save": ["Memo.docx", "Memo.pdf"]}), encoding="utf-8")
        try:
            tools.run("wordcraft", ["run", "--script", str(script)])
        finally:
            script.unlink(missing_ok=True)
    else:
        NOTES.append("WordCraft isn't installed: no Memo.docx or Memo.pdf")


def eml(sender: str, to: str, day: str, subject: str, body: str, message_id: str, reply_to: str = "",
        attachment: tuple[str, bytes] | None = None) -> bytes:
    """One made-up email as .eml bytes, with a Message-ID (and In-Reply-To for a reply) so threads can be found."""
    from email.message import EmailMessage

    message = EmailMessage()
    message["From"], message["To"], message["Date"], message["Subject"] = sender, to, day, subject
    message["Message-ID"] = f"<{message_id}@example.com>"
    if reply_to:
        message["In-Reply-To"] = f"<{reply_to}@example.com>"
    message.set_content(body)
    if attachment:
        message.add_attachment(attachment[1], maintype="application", subtype="octet-stream", filename=attachment[0])
    return message.as_bytes()


def emails(job: Path) -> None:
    """Email\\: an RFI thread across two files, an unanswered RFI, an attachment that is also a file in the job
    folder, and a small mailbox."""
    m = job / "Email"
    m.mkdir(parents=True, exist_ok=True)
    john, robin = "John Smith <jsmith@example.com>", "Robin Lee <rlee@acme-engineering.example.com>"
    (m / "RFI 12 question.eml").write_bytes(eml(john, robin, "Thu, 12 Feb 2026 09:00:00 -0500", "RFI 12 - pipe class",
                                                "Which pipe class at MH-3?\n\nJohn Smith, P.E.", "rfi12-1"))
    (m / "RFI 12 answer.eml").write_bytes(eml(robin, john, "Tue, 10 Mar 2026 15:30:00 -0500", "RE: RFI 12 - pipe class",
                                              "Use class IV.\n\n> Which pipe class at MH-3?", "rfi12-2", "rfi12-1"))
    (m / "RFI 13 question.eml").write_bytes(eml(john, robin, "Fri, 20 Feb 2026 10:00:00 -0500", "RFI 13 - headwall",
                                                "Is a headwall needed at MH-7?", "rfi13-1"))
    spec = (job / "Documents" / "CO 4 culvert.txt").read_bytes()
    (m / "CO 4 with attachment.eml").write_bytes(eml(robin, john, "Mon, 30 Mar 2026 11:00:00 -0400", "CO 4 approved",
                                                     "Attached. Going forward, use 36 inch RCP at MH-3.", "co4-1",
                                                     attachment=("CO 4 culvert.txt", spec)))
    blocks = [f"From field@example.com Mon Mar  2 08:00:00 2026\nMessage-ID: <box{i}@example.com>\nFrom: Field Crew <field@example.com>"
              f"\nTo: office@example.com\nDate: Mon, {2 + i} Mar 2026 08:00:00 +0000\nSubject: {subject}\n\n{body}\n"
              for i, (subject, body) in enumerate((("Staking request", "Please stake the toe at 12+50."),
                                                   ("Grade check", "Grade at 12+50 is good."),
                                                   ("MH-3 rim", "Rim at MH-3 is 702.15.")))]
    write(m / "field mail.mbox", "\n".join(blocks))


def photos(job: Path) -> None:
    """Photos\\: a phone photo of a page (camera details, a taken date before the date written in it) and a tiny icon."""
    from PIL import Image, ImageDraw

    p = job / "Photos"
    p.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (900, 300), "white")
    ImageDraw.Draw(image).text((30, 120), "MINUTES OCTOBER 3 2026 MH-3", fill="black", font_size=48)
    exif = Image.Exif()
    exif[271], exif[272] = "Apple", "iPhone 15"
    exif.get_ifd(0x8769)[36867] = "2026:03:14 10:22:00"
    image.save(p / "IMG_1234.jpg", exif=exif)
    Image.new("RGB", (64, 64), "red").save(p / "tiny.png")


def odd_names(job: Path) -> None:
    """Odd names\\: Unicode, hyphenated and apostrophe names, no extension, a fake .pdf, zero bytes, a path past 260
    characters and an archive inside an archive."""
    o = job / "Odd names"
    write(o / "Résumé – Müller Ø12 ±0.1.txt", "Unicode name. Prepared by Inés Muñoz, P.E. for RFI 12.\n")
    write(o / "Names.txt", "Reviewed by Mary-Jane Smith-Lee, P.E.\nChecked by Liam O'Brien, P.E.\n")
    write(o / "no extension", "RFI 12 mentioned in a file with no extension.\n")
    write(o / "UPPER CASE.TXT", "UPPER CASE EXTENSION, SEE C-101.\n")
    write(o / "fake.pdf", "this is not a PDF\n")
    write(o / "two.dots.in.the.name.csv", "1,5000.00,2000.00,700.00,CP\n")
    (o / "zero bytes.txt").write_bytes(b"")
    write(o / "only spaces.txt", "   \n\n   \n")
    deep = o
    for i in range(14):
        deep = deep / f"folder number {i} with a long name for the path"
    os.makedirs(r"\\?" + "\\" + str(deep), exist_ok=True)
    with open(r"\\?" + "\\" + str(deep / "past 260 characters RFI 12.txt"), "w", encoding="utf-8") as f:
        f.write("A file past the old path limit about RFI 12.\n")
    with zipfile.ZipFile(o / "archive.zip", "w") as outer:
        outer.writestr("inside/note.txt", "Inside the archive: CO 4 and MH-3.\n")
        outer.writestr("inside/nested.zip", _inner_zip())


def _inner_zip() -> bytes:
    """The bytes of a small zip to put inside another one."""
    import io

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as inner:
        inner.writestr("deep note.txt", "Two archives down: RFI 13.\n")
    return buffer.getvalue()


def build(root: Path) -> None:
    """Make the job folder, the survey folder and the other job (with its own C-101 and RFI 12) under `root`. Refuses
    when the job folder is already there: nothing here overwrites a job folder."""
    job = root / JOB
    if job.exists():
        sys.exit(f"{job} is already there: remove it first (nothing here overwrites a job folder).")
    drawings(job)
    survey(job)
    documents(job)
    emails(job)
    photos(job)
    odd_names(job)
    write(root / SURVEY / "Crew 1" / "day one.csv", "900,5000.00,2000.00,700.00,CP\n901,5010.00,2005.00,701.00,EP\n")
    write(root / SURVEY / "Crew 1" / "field notes.txt", "Survey crew notes. MH-3 rim shot. Prepared by Pat Quinn, P.E.\n")
    sheet(root / OTHER / "CAD" / "C-101.dxf", "C-101", "OTHER JOB GRADING", "0", "2026-02-02", "A DIFFERENT JOB'S C-101")
    write(root / OTHER / "Notes.txt", "Oak Avenue job. RFI 12 here is a different RFI 12.\n")
    print(f"Built {sum(1 for p in job.rglob('*') if p.is_file())} files in {job}")
    for note in NOTES:
        print("Note:", note)


def update(root: Path) -> None:
    """A day's changes: edits, a new revision, a new person, a removal, a move."""
    job = root / JOB
    later = time.time() + 120
    write(job / "Documents" / "RFI 14 outfall.txt", "RFI 14\nDate: 2026-04-20\nFrom: Dana Reyes, P.E.\nQuestion: outfall at MH-9?\n")
    write(job / "Documents" / "Daily" / "Daily report 2026-03-03.txt", "Daily report 2026-03-03\nEdited: crew placed pipe to 13+50.\n")
    os.utime(job / "Documents" / "Daily" / "Daily report 2026-03-03.txt", (later, later))
    write(job / "Odd names" / "names Dana.txt", "Dana Reyes visited the site.\n")
    (job / "Documents" / "Minutes moved").mkdir()
    (job / "Documents" / "Minutes 2026-03-10.md").rename(job / "Documents" / "Minutes moved" / "Minutes 2026-03-10.md")
    (job / "Documents" / "RFI 13 headwall.txt").unlink()
    print(f"Changed: 2 new files, 1 edited, 1 moved, 1 removed. Now: python analyze.py update --project \"{PROJECT}\"")


def analyzer(shared: str | None, *args: str) -> subprocess.CompletedProcess:
    """Run one of this repo's scripts (analyze.py, kb.py) to the end, with `shared` as the shared folder when given
    (else the suite's real one)."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    if shared:
        env["PROJECT_KNOWLEDGE_DIR"] = shared
    return subprocess.run([sys.executable, *args], cwd=REPO, env=env, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")


def check(root: Path, shared: str | None) -> int:
    """Read the job with the real commands and check what was found. Returns how many checks failed."""
    done = analyzer(shared, "analyze.py", "run", str(root / JOB), "--project", PROJECT, "--original", r"P:\Jobs\1234 Elm St",
                    "--also", str(root / SURVEY), "--no-restart")
    print(done.stdout[-800:])
    from analyzer import projectdb

    db = projectdb.db_path(PROJECT, Path(shared) if shared else None)
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    q = lambda sql, *a: con.execute(sql, a).fetchall()  # noqa: E731
    status = lambda path: next((r["status"] for r in q("SELECT status FROM files WHERE path LIKE ?", "%" + path)), None)  # noqa: E731
    people = {r["name"] for r in q("SELECT name FROM intel_entities WHERE type = 'person'")}
    refs = {r["name"] for r in q("SELECT name FROM intel_entities WHERE type = 'docref'")}
    checks = [(r["kind"], r["title"]) for r in q("SELECT kind, title FROM intel_checks")]
    series = q("SELECT path FROM intel_series WHERE key = 'c 101 grading'")
    results = [
        (done.returncode == 0, f"the run finished (exit {done.returncode})"),
        (status("C-101 GRADING current.dwg") in ("done", "partial") or status("C-101 GRADING current.dxf") in ("done", "partial"),
         "a sheet is read"),
        (status("not really a drawing.dwg") == "failed" or status("not really a drawing.dwg") is not None,
         f"a text file named .dwg doesn't stop the run ({status('not really a drawing.dwg')})"),
        (status("keep binary.dxf") in ("done", "partial"), f"a binary DXF is read ({status('keep binary.dxf')})"),
        (status("zero bytes.txt") is not None, f"a zero-byte file is listed ({status('zero bytes.txt')})"),
        (status("past 260 characters RFI 12.txt") == "done", "a file past 260 characters is read"),
        (status("Résumé – Müller Ø12 ±0.1.txt") == "done", "a Unicode file name is read"),
        (bool(q("SELECT 1 FROM files WHERE path LIKE '%nested.zip::%deep note.txt'")), "an archive inside an archive is opened"),
        ({"John Smith", "Robin Lee"} <= people, f"people are found ({sorted(people)[:8]})"),
        (any("RFI 12" == r for r in refs) and any("CO 4" == r for r in refs), "document numbers are found"),
        (any("RFI 13" in title for _, title in checks), "RFI 13 has no answer: a check says so"),
        (any("Missing Sheet" in title or "Topo" in title for _, title in checks)
         or bool(q("SELECT 1 FROM refs WHERE status = 'missing'")), "a missing xref is reported"),
        (len(series) >= 3, f"C-101's revisions are one series ({len(series)})"),
        (bool(q("SELECT 1 FROM intel_series WHERE path LIKE '%C-101 GRADING current%' AND latest = 1")),
         "the sheet modified last is the latest"),
        (any(kind == "conflicting amounts" and "CO 4" in title for kind, title in checks), "CO 4's two amounts are flagged"),
        ("Inés Muñoz" in people and "Mary-Jane Smith-Lee" in people and "Liam O'Brien" in people,
         "names with accents, hyphens and apostrophes are people"),
        (bool(q("SELECT 1 FROM intel_threads WHERE messages >= 2")), "the RFI 12 emails are one thread"),
        (bool(q("SELECT 1 FROM intel_events WHERE kind = 'change'")), "a requirement change is on the timeline"),
        (bool(q("SELECT 1 FROM files WHERE path LIKE '<job folder:%'")), "the second folder's files are in the job"),
    ]
    bad = [r for r in results if not r[0]]
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':5} {label}")
    print(f"\n{len(results) - len(bad)} of {len(results)} passed")
    con.close()
    return len(bad)


def main() -> int:
    """build, check or update, with --folder and --project renaming the job; exit code 1 when a check failed."""
    parser = argparse.ArgumentParser(description="A made-up job for live testing")
    parser.add_argument("action", choices=("build", "check", "update"))
    parser.add_argument("root", type=Path, help="the folder to make the jobs in")
    parser.add_argument("--shared", help="a shared folder for the database (default: the suite's)")
    parser.add_argument("--folder", help="the job folder's name")
    parser.add_argument("--project", help="the job's name")
    args = parser.parse_args()
    global JOB, SURVEY, PROJECT
    if args.folder:
        JOB, SURVEY = args.folder, args.folder + " Survey"
    if args.project:
        PROJECT = args.project
    if args.action == "build":
        build(args.root)
        return 0
    if args.action == "update":
        update(args.root)
        return 0
    return 1 if check(args.root, args.shared) else 0


if __name__ == "__main__":
    sys.exit(main())
