"""Build a folder with one of every kind of file (and the awkward cases), run the analyzer on it, check the results.

    python selftest.py            builds the test job, reads it into a project database, prints a pass/fail table

What it proves
--------------
The whole pipeline, end to end, on files made fresh each time: reading every file type into the project database
(step 1, with the Markdown-first readers and the ArtCraft fallbacks), references between copied files
(references.py), the automatic connections (intel.py / insights.py), the knowledge base (knowledge.py, views.py),
moving and merging knowledge (transfer.py), the suite's good practices (practices.py) and, above all, that the job
folder is only ever READ: it is byte-for-byte unchanged afterwards, every attempt to write into it is refused, and
nothing but the database is kept. It needs the programs `analyze.py check` lists, because it uses them to MAKE the
test files too.

How to run
----------
    python selftest.py
Exit code 0 and "ALL PASSED" when every check passes, else 1 and "SOME CHECKS FAILED". Each group prints a table of
"ok" / "FAIL" lines. Folders (deleted and rebuilt at the start of every run):
    _work\\selftest\\source\\                the test job folder (built by `build`; git-ignored)
    %TEMP%\\project-analyzer-selftest\\      outside the repository, as for a real job:
        shared\\                            stands in for the suite's shared folder (PROJECT_KNOWLEDGE_DIR): the project
                                           database projects\\elm-street-drainage.db, practices.json
        reports\\                           where the reports are written on request (report.write_all)
        temp\\                              the runs' temporary folders (PROJECT_ANALYZER_TEMP); must end up empty
        settings\\                          stands in for Project Analyzer's settings (PROJECT_ANALYZER_SETTINGS), so a
                                           test window never touches the person's window.json, link files or plug-ins;
                                           check_real_settings proves it at the end
Only one self-test should run at a time. Optional: real Outlook files in _work\\samples\\outlook\\ (see README
"Testing") are read into a database of their own and checked against OUTLOOK_EXPECT.

The test folder (`build`)
-------------------------
    Documents\\  minutes in four formats, a spreadsheet with a formula, a CSV, a slide deck with notes, a scanned PDF
    Drawings\\   a DWG and a DXF (samples made by CADCraft)
    Email\\      an .eml with a PDF attachment, an mbox with two messages, an email with two same-named images
    Photos\\     a phone photo of a page (with camera details and date), a tiny icon
    Archives\\   a zip holding a docx, an email and a nested zip; a 7z; a password-protected 7z; a partly locked 7z
    Misc\\       text, HTML, JSON, an unknown extension that is text, binary junk, a fake video, OS litter (Thumbs.db,
                an Office lock file), a Unicode file name, a damaged docx, and a path longer than 260 characters
    Readers\\    `build_readers`: a drawing with a title block, an xref and an image (made with ezdxf), a Word file with
                tracked changes, an old .doc and .ppt (made by LibreOffice), LandXML, Trimble JobXML, a point file
    Project\\    `build_connected` (files that refer to each other, planted problems) and `build_copied` (a project
                copied from elsewhere whose references still point at the original location)

The checks (each returns True when all its lines pass; all groups run even if an earlier one fails)
--------------------------------------------------------------------------------------------------
    check             every file in EXPECT has the expected status, and its stored text contains the expected text;
                      each set of identical copies has at least one read copy
    check_readers     which reader read each kind, and what the new readers find (title blocks, tracked changes,
                      LandXML stations, JobXML points, old Office formats, point files)
    check_intel       people and their aliases, organizations, document numbers, structures, stations, sheets, places,
                      timeline events, email threads, document versions, amounts, reports written on request
    check_insights    connections, story lines, the planted problems found as checks, the interactive pages
    check_references  every planted reference in the copied project: found / missing / ambiguous / support
    check_knowledge   knowledge base rules (sources required, duplicates, corrections, conflicts, questions), views,
                      another tool's facts, practices, moving from the old JSON notes, text search
    check_transfer    export, import on "another computer", merging a manager's knowledge into an employee's
    check_window      the window: every command and option reachable, plain words, background commands, the window itself
    check_network_guard  nothing written to a network drive (\\\\server paths, mapped drives, file: URIs), whatever the
                      command, in reader processes too; writing on this computer still works
    check_program_finding  the programs found in any version and in each of their installers' folders
    check_readonly    the job folder unchanged byte for byte; writes, deletes, renames, databases and programs inside
                      it refused; bad ids refused; the temporary folder empty; nothing kept but the database
`main` runs them in that order after building and reading everything.

How to extend
-------------
- A new file type: create a sample in `build` (in the right folder) and add (path fragment, status, text) to EXPECT.
- A new planted situation: add files in `build_connected` or `build_copied` (say what it plants in the docstring), then
  an `expect(...)` line in the matching check_* group with a label saying what it proves.
- A new check group: write `check_<name>() -> bool` in the same style (collect (ok, label), print the table, return
  all ok) and add `passed &= check_<name>()` in `main`.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
from collections import Counter
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from email.message import EmailMessage
from pathlib import Path

# The suite's shared folder and the analyzer's temporary folder, for this test only (set before the analyzer reads them).
HOME = Path(tempfile.gettempdir()) / "project-analyzer-selftest"
SHARED, REPORTS, TEMP = HOME / "shared", HOME / "reports", HOME / "temp"
os.environ["PROJECT_KNOWLEDGE_DIR"] = str(SHARED)
os.environ.pop("CIVIL3D_KNOWLEDGE_DIR", None)
os.environ["PROJECT_ANALYZER_TEMP"] = str(TEMP)
# Project Analyzer's own settings too (window.json with the last job, the open windows' link files, the plug-ins list,
# the long-job notes): a test window or plug-in must never reach the person's. A group that forgets own_settings()
# still lands here, never in REAL_SETTINGS, which check_real_settings() looks at last.
REAL_SETTINGS = Path(os.environ.get("PROJECT_ANALYZER_SETTINGS") or
                     Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "Project Analyzer")
os.environ["PROJECT_ANALYZER_SETTINGS"] = str(HOME / "settings")

from analyzer import projectdb, tools  # noqa: E402
from analyzer.pipeline import Runner, long_path, setup_logging  # noqa: E402
from analyzer.store import Store  # noqa: E402

def own_settings(folder: Path) -> tuple:
    """Point all of Project Analyzer's settings paths at `folder` and return what they were, for put_settings_back.

    Moving SETTINGS_FOLDER alone isn't enough: window.json's path, the logs and the long-job notes are worked out from
    it once, at import. A window opened after only the folder had moved remembered its last job (the test's made-up
    one) in the person's real window.json."""
    from analyzer import actions

    saved = (actions.SETTINGS_FOLDER, actions.SETTINGS_FILE, actions.LOG_FOLDER, actions.LONG_FOLDER)
    actions.SETTINGS_FOLDER, actions.SETTINGS_FILE = folder, folder / "window.json"
    actions.LOG_FOLDER, actions.LONG_FOLDER = folder / "logs", folder / "long jobs"
    return saved


def put_settings_back(saved: tuple) -> None:
    """Undo own_settings."""
    from analyzer import actions

    actions.SETTINGS_FOLDER, actions.SETTINGS_FILE, actions.LOG_FOLDER, actions.LONG_FOLDER = saved


def mentions_home(path: Path) -> bool:
    """True when the JSON file at `path` holds a path inside the self-test's HOME in any of its values (a test job
    remembered as the last job, a test plug-in listed). False when the file isn't there or can't be read."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    home = str(HOME).lower()

    def strings(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for item in value.values():
                yield from strings(item)
        elif isinstance(value, list):
            for item in value:
                yield from strings(item)

    return any(text.lower().startswith(home) for text in strings(data))


# The person's own settings files the run must leave alone, and whether each already named the test's folder before
# this run (an older self-test's leak): check_real_settings fails only on what this run did.
REAL_FILES = (REAL_SETTINGS / "window.json", REAL_SETTINGS / "plug-ins" / "plugins.json")
REAL_BEFORE = {path: mentions_home(path) for path in REAL_FILES}


# Inside the repository's _work folder (git-ignored test data). ROOT is deleted and rebuilt by every run.
ROOT = Path(__file__).parent / "_work" / "selftest"
SRC = ROOT / "source"
PROJECT = "Elm Street Drainage"
DB = SHARED / "projects" / "elm-street-drainage.db"
# Every file of the job folder before the run: {relative path: (size, mtime_ns, sha256)} (check_readonly compares).
BEFORE: dict = {}

# The meeting minutes, saved as .docx, .pdf, .rtf and .odt (and copied and attached elsewhere). "Oct 3 2026" is the
# date a later check compares the photo's camera date (2026-09-14) with; "culvert" is the text each format must yield.
MINUTES = ["Meeting minutes: drainage design review, Oct 3 2026. Attendees: J. Smith (PE), R. Lee.",
           "Decision: upsize culvert to 36 inch RCP."]


def word_doc(folder: Path, stem: str, lines: list[str], formats: list[str]) -> None:
    """Make a document with WordCraft: one paragraph per line of `lines`, saved as <folder>\\<stem><ext> for each
    extension in `formats` (e.g. [".docx", ".pdf"]). A temporary WordCraft script file is written and deleted."""
    commands: list = []
    for i, line in enumerate(lines):
        if i:
            commands.append("text.newParagraph")
        commands.append({"command": "text.insert", "params": {"text": line}})
    script = folder / f"{stem}.wordcraft.json"
    script.write_text(json.dumps({"commands": commands, "save": [f"{stem}{ext}" for ext in formats]}), encoding="utf-8")
    tools.run("wordcraft", ["run", "--script", str(script)])
    script.unlink()


def set_pdf_dates(pdf: Path, day: str) -> None:
    """Give a WordCraft PDF the creation and modification date `day` ("2026-11-03") inside the file: its info
    dictionary and its XMP. WordCraft stamps the moment it ran, which the reader prefers to the file's date, so a
    fixture dated by os.utime alone moved with the calendar ("a version saved after FINAL" failed from 2026-11-21 on).
    Each date is replaced by one of the same length, so the PDF's byte offsets still hold."""
    compact = day.replace("-", "")
    data = pdf.read_bytes()
    data = re.sub(rb"/(CreationDate|ModDate)\(D:\d{14}", lambda m: b"/" + m.group(1) + b"(D:" + compact.encode() + b"000000",
                  data)
    data = re.sub(rb"<xmp:(CreateDate|ModifyDate)>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d",
                  lambda m: b"<xmp:" + m.group(1) + b">" + f"{day}T00:00:00".encode(), data)
    pdf.write_bytes(data)


def pptx_bytes() -> bytes:
    """A minimal PowerPoint file built by hand (no tool needed): one slide whose text is split across two runs
    ("Paving starts " + "May 4", which the reader must join), speaker notes ("Owner asked about weekend work", the text
    EXPECT looks for) and an author (Dana Okafor) in the document properties."""
    a = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    slide = f'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" {a}><p:cSld><p:spTree>' \
            '<p:sp><p:txBody><a:p><a:r><a:t>Phase 2 schedule</a:t></a:r></a:p>' \
            '<a:p><a:r><a:t>Paving starts </a:t></a:r><a:r><a:t>May 4</a:t></a:r></a:p></p:txBody></p:sp>' \
            '</p:spTree></p:cSld></p:sld>'
    notes = f'<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" {a}><p:cSld><p:spTree>' \
            '<p:sp><p:txBody><a:p><a:r><a:t>Owner asked about weekend work</a:t></a:r></a:p></p:txBody></p:sp>' \
            '</p:spTree></p:cSld></p:notes>'
    core = '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" ' \
           'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>Dana Okafor</dc:creator></cp:coreProperties>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("ppt/slides/slide1.xml", slide)
        z.writestr("ppt/notesSlides/notesSlide1.xml", notes)
        z.writestr("docProps/core.xml", core)
    return buf.getvalue()


def eml_bytes(subject: str, body: str, attachment: tuple[str, bytes] | None = None) -> bytes:
    """An email from J. Smith to R. Lee dated 2026-10-03, with `subject` and `body`, optionally with one attachment
    (name, bytes); a .pdf name is attached as application/pdf, anything else as application/octet-stream."""
    msg = EmailMessage()
    msg["From"] = "J. Smith <jsmith@example.com>"
    msg["To"] = "R. Lee <rlee@example.com>"
    msg["Date"] = "Fri, 03 Oct 2026 14:05:00 -0500"
    msg["Subject"] = subject
    msg.set_content(body)
    if attachment:
        name, data = attachment
        maintype, subtype = ("application", "pdf") if name.endswith(".pdf") else ("application", "octet-stream")
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return msg.as_bytes()


def eml_full(sender: str, to: str, when: str, subject: str, body: str, message_id: str = "", in_reply_to: str = "") -> bytes:
    """An email with every header given (sender and to as 'Name <address>' or a bare address, `when` in email date
    form). message_id / in_reply_to, when given, set the headers that thread a reply to its original."""
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Date"], msg["Subject"] = sender, to, when, subject
    if message_id:
        msg["Message-ID"] = message_id
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    msg.set_content(body)
    return msg.as_bytes()


# Three versions of one report, for the version checks: v1; v2 = v1 with line 5 changed (now "36 inch RCP") and a Change
# Order #4 line added ($12,500.00, what check_intel expects to see as "what changed"); FINAL = v2 plus an approval
# line dated November 3, 2026. The text also plants entities: City of Springfield, 123 Elm Street, Parcel 12-345-678,
# MH-3, Sta. 12+50, Sheets C-104 / C-105, $1.2M (normalized to 1,200,000.00), Acme Paving Inc.
REPORT_V1 = [
    "Drainage Report for the Elm Street storm sewer project, prepared for the City of Springfield.",
    "The site is at 123 Elm Street and covers Parcel 12-345-678 along the north side of the road.",
    "Existing runoff drains west to a 24 inch culvert that overtops during the ten year storm event.",
    "The proposed system collects runoff in three inlets and carries it to MH-3 at Sta. 12+50.",
    "From MH-3 a new culvert crosses under Elm Street and discharges to the existing pond outlet.",
    "Pipe slopes range from 0.5 percent to 1.2 percent and velocities stay between 3 and 8 feet per second.",
    "The hydraulic grade line stays at least one foot below every rim for the twenty five year storm.",
    "Construction details are shown on Sheet C-104 and the profile on Sheet C-105.",
    "Erosion control includes inlet protection, silt fence and a stabilized construction entrance.",
    "The estimated construction cost is $1.2M including a ten percent contingency.",
    "The contractor is Acme Paving Inc., working under the City's standard specifications.",
]
REPORT_V2 = REPORT_V1[:4] + [
    "From MH-3 a new 36 inch RCP culvert crosses under Elm Street and discharges to the existing pond outlet.",
] + REPORT_V1[5:] + ["Change Order #4 adds the upsized culvert for $12,500.00 as agreed with the contractor."]
REPORT_FINAL = REPORT_V2 + ["Approved by John Smith, P.E. on November 3, 2026."]


def build_connected(root: Path) -> None:
    """Files that refer to each other: an email thread, three versions of a report, a drawing with sheet and structure
    labels, and one person written several ways (J. Smith, John Smith, jsmith@example.com).

    root: the folder to build in (SRC\\Project). Planted, and what checks them:
      - RFI 12 thread (Email\\): the question (2026-10-05, Message-ID <rfi12@...>, writes the number as "RFI-012"), the
        reply (In-Reply-To <rfi12@...>, mentions MH-3) and a forward (no In-Reply-To; joined by its subject) that
        mentions Change Order #4 at $12,500.00. -> threads in order, aliases, RFI 12 + CO 4 told as one story.
      - People written several ways: John Smith / J. Smith / jsmith@example.com, Robin Lee / R. Lee /
        rlee@example.com, Dana Okafor at acmepaving.com (-> the organization Acme Paving).
      - Drainage Report v1.docx, v2.docx, FINAL.pdf (REPORT_V1 / V2 / FINAL) and v3.txt, a revision saved after the
        FINAL (file dates set to 2026-11-03 and 2026-11-20). -> versions ordered v1, v2, v3, FINAL; 'after final' check.
      - RFI 15, never answered -> 'no reply' check. "Pricing" email: CO 4 at $14,200.00 -> 'conflicting amounts'.
        Project kickoff on 2026-01-15, months before anything else -> 'quiet period' check.
      - CAD\\storm plan.dxf with the texts SHEET C-104, MH-3 RIM 101.50 STA 12+50 -> entities found in drawings.
    """
    mail_dir, reports, cad_dir = root / "Email", root / "Reports", root / "CAD"
    for d in (mail_dir, reports, cad_dir):
        d.mkdir(parents=True)
    (mail_dir / "RFI 12 pipe class.eml").write_bytes(eml_full(
        "John Smith <jsmith@example.com>", "Robin Lee <rlee@example.com>", "Mon, 05 Oct 2026 09:00:00 -0500",
        "RFI 12 - pipe class", "Robin,\n\nPer RFI-012, which pipe class do we use for the 36 inch RCP under Elm Street "
        "at Sta. 12+50?\n\nThanks,\nJohn Smith\n", message_id="<rfi12@example.com>"))
    (mail_dir / "RE RFI 12 pipe class.eml").write_bytes(eml_full(
        "R. Lee <rlee@example.com>", "J. Smith <jsmith@example.com>", "Tue, 06 Oct 2026 10:30:00 -0500",
        "RE: RFI 12 - pipe class", "Use Class III RCP. MH-3 rim stays at 101.50.\n\nRegards,\nRobin Lee\n",
        message_id="<rfi12-re@example.com>", in_reply_to="<rfi12@example.com>"))
    (mail_dir / "FW RFI 12 pipe class.eml").write_bytes(eml_full(
        "jsmith@example.com", "Dana Okafor <dokafor@acmepaving.com>", "Wed, 07 Oct 2026 08:15:00 -0500",
        "FW: RFI 12 - pipe class", "Dana, see below. Change Order #4 will cover the upgrade ($12,500.00).\n\nJohn\n"))
    word_doc(reports, "Drainage Report v1", REPORT_V1, [".docx"])
    word_doc(reports, "Drainage Report v2", REPORT_V2, [".docx"])
    word_doc(reports, "Drainage Report FINAL", REPORT_FINAL, [".pdf"])
    # Things the checks should catch: an RFI nobody answered, a second price for CO 4, a long quiet period before the
    # work, and a report revision saved after the FINAL.
    (mail_dir / "RFI 15 inlet grate.eml").write_bytes(eml_full(
        "John Smith <jsmith@example.com>", "Robin Lee <rlee@example.com>", "Mon, 12 Oct 2026 14:00:00 -0500",
        "RFI 15 - inlet grate", "Robin,\n\nWhich inlet grate type do we use at CB-2?\n\nThanks,\nJohn Smith\n",
        message_id="<rfi15@example.com>"))
    (mail_dir / "Pricing question.eml").write_bytes(eml_full(
        "Dana Okafor <dokafor@acmepaving.com>", "John Smith <jsmith@example.com>", "Thu, 08 Oct 2026 11:00:00 -0500",
        "Pricing", "John,\n\nOur number for Change Order #4 is $14,200.00, not the earlier figure.\n\nDana Okafor\n"))
    # An email that only cites an RFI already answered: not an unanswered question.
    (mail_dir / "Survey report.eml").write_bytes(eml_full(
        "Dana Okafor <dokafor@acmepaving.com>", "John Smith <jsmith@example.com>", "Tue, 13 Oct 2026 10:00:00 -0500",
        "Survey report for October", "John,\n\nThe baseline follows the alignment accepted under RFI-020.\n\n"
        "Dana Okafor\n"))
    (mail_dir / "Project kickoff.eml").write_bytes(eml_full(
        "Dana Okafor <dokafor@acmepaving.com>", "John Smith <jsmith@example.com>", "Thu, 15 Jan 2026 09:00:00 -0600",
        "Project kickoff", "John,\n\nKickoff meeting at the City offices next week.\n\nDana Okafor\n"))
    # A pay application's contract table (line breaks collapse in the passages): no CO here has two amounts.
    (mail_dir / "Pay application 9.eml").write_bytes(eml_full(
        "Dana Okafor <dokafor@acmepaving.com>", "John Smith <jsmith@example.com>", "Fri, 09 Oct 2026 16:00:00 -0500",
        "Pay application 9", "ORIGINAL CONTRACT AMOUNT $100,000.00\nAPPROVED CHANGE ORDER 007 $2,000.00\n"
        "APPROVED CHANGE ORDER 008 $3,000.00\nCONTRACT AMOUNT TO DATE TOTAL $105,000.00\n"))
    v3 = reports / "Drainage Report v3.txt"
    v3.write_text("\n\n".join(REPORT_FINAL + ["Revised after approval: the outlet riprap apron is extended 10 feet."]),
                  encoding="utf-8")
    import os
    from datetime import datetime as _dt
    # Date the FINAL inside the PDF too (WordCraft stamps today), then set the files' modified dates (access and
    # modified time, hence the pair): FINAL on 2026-11-03, v3 later.
    set_pdf_dates(reports / "Drainage Report FINAL.pdf", "2026-11-03")
    os.utime(reports / "Drainage Report FINAL.pdf", (_dt(2026, 11, 3).timestamp(),) * 2)
    os.utime(v3, (_dt(2026, 11, 20).timestamp(),) * 2)

    # One CADCraft "text" command per label, 10 drawing units apart, all saved into one DXF.
    commands = []
    for i, text in enumerate(("SHEET C-104", "MH-3 RIM 101.50 STA 12+50", "STORM SEWER PLAN - ELM STREET")):
        commands += ["--cmd", "text " + json.dumps({"at": [0, i * 10], "text": text, "height": 2.5})]
    tools.run("cadcraft", ["run", *commands, "--save", str(cad_dir / "storm plan.dxf")])


def build_copied(project: Path) -> None:
    """A project copied from somewhere else, whose files still point at the original locations: xrefs saved with the
    original folder's full path (that folder is then deleted, as on a copied drive), paths on a P: drive in an email,
    a Word link to file:///P:/..., a relative link, a server path in a data shortcut, paths inside a binary sheet set,
    a plot style (a program file, ignored), and a name that matches two files.

    project: the folder to build in (SRC\\Project). Must run after `build` made Documents\\minutes.pdf (copied here as
    the pipe spec). Planted references, and the result check_references expects:
      - CAD\\Site.dwg: xrefs saved with the full path of _work\\selftest\\original\\1234 Elm St\\CAD\\ (made first,
        then deleted): Base.dwg (copied -> found) and Topo.dwg (not copied -> missing, expected Project\\CAD\\Topo.dwg).
      - Email\\Survey files.eml, paths typed in text: P:\\Jobs\\1234 Elm St\\Survey\\Field Notes 1012.txt (found),
        ...\\Permits\\Permit Application.pdf (missing, expected Project\\Permits\\...), an AutoCAD plot style under
        Program Files (support), Q:\\Elsewhere\\notes.txt (ambiguous: Survey\\notes.txt and CAD\\notes.txt),
        Z:\\Archive\\Old\\Pipe Spec.pdf (found by name only: Specs\\Pipe Spec.pdf).
      - Reports\\Pipe memo.docx with two hyperlinks added to its relationships: file:///P:/Jobs/1234%20Elm%20St/Specs/
        Pipe%20Spec.pdf (found through the original location) and the relative ../Survey/Field%20Notes%201012.txt
        (found relative to the memo's folder).
      - _Shortcuts\\Surfaces\\EG.xml, a Civil 3D-style data shortcut naming
        \\\\fileserver\\jobs\\1234 Elm St\\CAD\\Base.dwg (found by the path's last 2 parts).
      - Sheets.dst, a fake binary sheet set with UTF-16 paths: ...\\CAD\\Site.dwg (found) and
        ...\\CAD\\Sheets\\C-104.dwg (missing, expected Project\\CAD\\Sheets\\C-104.dwg).
    Three found references agree that P:\\Jobs\\1234 Elm St is the Project folder (the Field Notes path, the memo's
    hyperlink, the sheet set's Site.dwg), so it is learned as an original location. The xref folder (...\\original\\
    1234 Elm St) is backed by one reference only (Base.dwg), so it's a weak original location: enough to say where
    the missing Topo.dwg belongs.
    """
    original = ROOT / "original" / "1234 Elm St"
    (original / "CAD").mkdir(parents=True)
    for name in ("Base.dwg", "Topo.dwg"):
        tools.run("cadcraft", ["sample", "floorplan", str(original / "CAD" / name)])
    tools.run("cadcraft", ["run",
                           "--cmd", "xattach " + json.dumps({"path": str(original / "CAD" / "Base.dwg"), "name": "BASE"}),
                           "--cmd", "xattach " + json.dumps({"path": str(original / "CAD" / "Topo.dwg"), "name": "TOPO"}),
                           "--save", str(original / "CAD" / "Site.dwg")])
    for sub in ("CAD", "Survey", "Specs", "Reports", "Email", "_Shortcuts\\Surfaces"):
        (project / sub).mkdir(parents=True, exist_ok=True)
    shutil.copy(original / "CAD" / "Site.dwg", project / "CAD" / "Site.dwg")
    shutil.copy(original / "CAD" / "Base.dwg", project / "CAD" / "Base.dwg")  # Topo.dwg wasn't copied
    # The original location disappears, as on a copied drive: the xrefs now only make sense inside the copy.
    shutil.rmtree(ROOT / "original")

    (project / "Survey" / "Field Notes 1012.txt").write_text("Shots 1-48, crew 2, BM 4 = 101.22\n", encoding="utf-8")
    (project / "Survey" / "notes.txt").write_text("Survey notes\n", encoding="utf-8")
    (project / "CAD" / "notes.txt").write_text("CAD notes\n", encoding="utf-8")
    shutil.copy(SRC / "Documents" / "minutes.pdf", project / "Specs" / "Pipe Spec.pdf")
    (project / "Email" / "Survey files.eml").write_bytes(eml_full(
        "Robin Lee <rlee@example.com>", "John Smith <jsmith@example.com>", "Fri, 09 Oct 2026 16:00:00 -0500",
        "Survey files", "John,\n\nField notes are in P:\\Jobs\\1234 Elm St\\Survey\\Field Notes 1012.txt and the permit "
        "is at P:\\Jobs\\1234 Elm St\\Permits\\Permit Application.pdf. Plot with C:\\Program Files\\Autodesk\\AutoCAD "
        "2027\\Plotters\\Plot Styles\\acad.ctb. Old notes: Q:\\Elsewhere\\notes.txt. The spec was also at "
        "Z:\\Archive\\Old\\Pipe Spec.pdf.\n\nRobin Lee\n"))
    word_doc(project / "Reports", "Pipe memo", ["Pipe memo: see the linked pipe specification and field notes."], [".docx"])
    memo = project / "Reports" / "Pipe memo.docx"
    links = ('<Relationship Id="rIdX1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
             'Target="file:///P:/Jobs/1234%20Elm%20St/Specs/Pipe%20Spec.pdf" TargetMode="External"/>'
             '<Relationship Id="rIdX2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
             'Target="../Survey/Field%20Notes%201012.txt" TargetMode="External"/>')
    # Rewrite the .docx (a zip) with the two relationships added before </Relationships> in the document's .rels;
    # every other part is copied unchanged. The original is read into memory first because it's overwritten.
    data = io.BytesIO(memo.read_bytes())
    with zipfile.ZipFile(data) as src, zipfile.ZipFile(memo, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            content = src.read(item.filename)
            if item.filename == "word/_rels/document.xml.rels":
                content = content.replace(b"</Relationships>", links.encode() + b"</Relationships>")
            dst.writestr(item, content)
    (project / "_Shortcuts" / "Surfaces" / "EG.xml").write_text(
        '<?xml version="1.0"?>\n<DataShortcut><Name>EG</Name>'
        '<SourceFile>\\\\fileserver\\jobs\\1234 Elm St\\CAD\\Base.dwg</SourceFile></DataShortcut>\n', encoding="utf-8")
    # Not a real sheet set: a marker, the two paths in UTF-16LE (as Windows programs store text) between control bytes,
    # and 256 bytes of every value as binary noise. .dst has no reader, so references.binary_paths scans it.
    sheet_set = b"AcSmSheetSet\x00\x01\x02" + "P:\\Jobs\\1234 Elm St\\CAD\\Site.dwg".encode("utf-16-le") + b"\x00\x00\x07" \
        + "P:\\Jobs\\1234 Elm St\\CAD\\Sheets\\C-104.dwg".encode("utf-16-le") + b"\x00\x00" + bytes(range(256))
    (project / "Sheets.dst").write_bytes(sheet_set)


def build() -> None:
    """Delete _work\\selftest\\ and build the test project in SRC (see the module docstring for the folder layout).

    Uses WordCraft, GridCraft, CADCraft, PdfCraft, 7-Zip and Pillow; a missing tool stops the self-test with its
    error. Ends with `build_connected` and `build_copied` in SRC\\Project.
    """
    # long_path: the folder contains a path over 260 characters, which plain rmtree can't delete on Windows.
    shutil.rmtree(long_path(ROOT), ignore_errors=True)
    shutil.rmtree(HOME, ignore_errors=True)
    for folder in ("Documents", "Drawings", "Email", "Photos", "Archives", "Misc"):
        (SRC / folder).mkdir(parents=True)
    docs, cad, mailf, photos, arch, misc = (SRC / f for f in ("Documents", "Drawings", "Email", "Photos", "Archives", "Misc"))

    word_doc(docs, "minutes", MINUTES, [".docx", ".pdf", ".rtf", ".odt"])
    shutil.copy(docs / "minutes.pdf", misc / "minutes copy.pdf")  # duplicate

    # A GridCraft script making budget.xlsx: a small table with a formula. The formula's result, 120 * 45.5 + 3 * 4200
    # = 18060, is what EXPECT looks for, proving computed values are extracted (not just the formula text).
    (docs / "budget.jsonl").write_text(
        'range.setValues={"range":"A1","values":[["Item","Qty","Cost"],["Pipe 8in",120,45.5],["Manhole",3,4200],'
        '["Total","","=B2*C2+B3*C3"]]}\n', encoding="utf-8")
    tools.run("gridcraft", ["run", "--script", str(docs / "budget.jsonl"), "--out", str(docs / "budget.xlsx"), "--quiet"])
    (docs / "budget.jsonl").unlink()
    (docs / "points.csv").write_text("PNT,N,E,Z,DESC\n1,5000.00,5000.00,100.25,CP\n2,5010.50,5003.20,100.80,EP\n")

    tools.run("cadcraft", ["sample", "floorplan", str(cad / "floorplan.dwg")])
    tools.run("cadcraft", ["sample", "bracket", str(cad / "bracket.dxf")])

    (docs / "presentation.pptx").write_bytes(pptx_bytes())

    # A photo of a page: render the PDF page, save as JPEG with camera details. Plus a tiny icon.
    from PIL import Image

    tools.run("pdfcraft", ["render", str(docs / "minutes.pdf"), "--page", "1", "--dpi", "150", "--out", str(ROOT / "page.png")])
    img = Image.open(ROOT / "page.png").convert("RGB")
    exif = Image.Exif()
    # EXIF tags: 271 = camera make, 272 = model; in the Exif sub-directory (0x8769), 36867 = date taken. The photo is
    # dated 2026-09-14 but shows minutes dated Oct 3 2026, which insights.py must flag as a date conflict.
    exif[271], exif[272] = "Apple", "iPhone 15"
    exif.get_ifd(0x8769)[36867] = "2026:09:14 10:22:00"
    img.save(photos / "IMG_0412.jpg", exif=exif)
    Image.new("RGB", (32, 32), "red").save(photos / "icon.png")

    # A scanned PDF: an image-only page. It has no text layer, so EXPECT's "culvert" can only come from OCR.
    tools.run("pdfcraft", ["batch", str(ROOT / "page.png"), "--steps", "convert", "--out-dir", str(ROOT / "scan")])
    shutil.move(str(ROOT / "scan" / "page.pdf"), docs / "scanned letter.pdf")

    # Email: an .eml with a PDF attachment, and an mbox with two messages.
    pdf_bytes = (docs / "minutes.pdf").read_bytes()
    (mailf / "RE culvert.eml").write_bytes(eml_bytes("RE: culvert size", "Agreed, 36 inch. See minutes attached.",
                                                     ("minutes.pdf", pdf_bytes)))
    # mbox format: each message starts with a "From <address> <date>" line.
    mbox = b""
    for subject in ("Survey schedule", "Change order 4"):
        mbox += b"From jsmith@example.com Fri Oct  3 14:05:00 2026\n" + eml_bytes(subject, f"About: {subject}") + b"\n"
    (mailf / "archive.mbox").write_bytes(mbox)

    # Archives: a zip holding a docx, an email and a nested zip; a 7z; a password-protected 7z.
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("deep/notes.txt", "Nested note: check pond outlet elevation 98.5")
    with zipfile.ZipFile(arch / "submittal.zip", "w") as z:
        z.write(docs / "minutes.docx", "Submittal 3/minutes.docx")
        z.writestr("Submittal 3/question.eml", eml_bytes("RFI 12", "Which pipe class?"))
        z.writestr("Submittal 3/inner.zip", inner.getvalue())
    tools.run("7z", ["a", str(arch / "drawings.7z"), str(cad / "bracket.dxf"), "-bd"])
    # -psecret sets the password; -mhe=on also encrypts the file names, so even listing needs it -> status "password".
    # -bd: no progress indicator.
    tools.run("7z", ["a", str(arch / "secret.7z"), str(docs / "points.csv"), "-psecret", "-mhe=on", "-bd"])
    # A partly locked archive: one encrypted file (added with a password, names not hidden) and one open file. The
    # open file must still be read; the archive ends "partial" with a warning naming the locked one.
    (ROOT / "locked note.txt").write_text("secret part", encoding="utf-8")
    (ROOT / "open note.txt").write_text("readable part of a partly locked archive", encoding="utf-8")
    tools.run("7z", ["a", str(arch / "mixed.7z"), str(ROOT / "locked note.txt"), "-psecret", "-bd"])
    tools.run("7z", ["a", str(arch / "mixed.7z"), str(ROOT / "open note.txt"), "-bd"])
    (ROOT / "locked note.txt").unlink()
    (ROOT / "open note.txt").unlink()
    # Two different attachments with the same name in one email (common: Outlook names pasted images image001.png).
    # Both must be kept: the second becomes "image001 (2).png".
    two = EmailMessage()
    two["From"], two["To"], two["Subject"] = "R. Lee <rlee@example.com>", "J. Smith <jsmith@example.com>", "Two photos"
    two["Date"] = "Sat, 10 Oct 2026 08:00:00 -0500"
    two.set_content("Two site photos attached.")
    for color in ("red", "blue"):
        buf = io.BytesIO()
        Image.new("RGB", (40, 40), color).save(buf, "PNG")
        two.add_attachment(buf.getvalue(), maintype="image", subtype="png", filename="image001.png")
    (mailf / "two images.eml").write_bytes(two.as_bytes())

    # Text and odd cases. Expected results (see EXPECT): an unknown extension that's really text is still read;
    # random bytes and a fake video get "no_reader"; Thumbs.db and the Office lock file "~$..." are "ignored"; a .docx
    # that isn't a zip "failed"; a Unicode name is read normally.
    (misc / "readme.txt").write_text("Project: Elm Street drainage. Owner: City of Springfield.\n", encoding="utf-8")
    (misc / "page.html").write_text("<html><body><h1>Bid results</h1><p>Low bid: $1.2M</p><script>x()</script></body></html>")
    (misc / "settings.json").write_text('{"units": "US survey feet"}')
    (misc / "field.notes").write_text("Unknown extension but plain text: BM 4 = 101.22\n")
    (misc / "blob.bin").write_bytes(bytes(range(256)) * 10)
    (misc / "walkthrough.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 100)
    (misc / "Thumbs.db").write_bytes(b"\x00" * 10)
    (misc / "~$minutes.docx").write_bytes(b"\x00" * 10)
    (misc / "Café Résumé ✓.txt").write_text("Unicode file name works.", encoding="utf-8")
    (misc / "broken.docx").write_bytes(b"this is not really a word file")

    # A path longer than Windows' old 260-character limit (made through long_path's \\?\ form, so it can be created
    # even where Windows' long-path support is switched off).
    deep = SRC / "Misc" / ("Very long folder name for testing paths " * 2).strip() / ("Another long nested folder name " * 3).strip()
    target = Path(long_path(deep))
    target.mkdir(parents=True)
    (target / "long path file with a long name too.txt").write_text("Found the file with the very long path.")
    # Remove the helper files made outside SRC (the rendered page and PdfCraft's output folder).
    shutil.rmtree(ROOT / "scan", ignore_errors=True)
    (ROOT / "page.png").unlink()
    # Last, because build_copied copies Documents\minutes.pdf made above.
    build_connected(SRC / "Project")
    build_copied(SRC / "Project")
    build_readers(SRC / "Readers")


def build_readers(folder: Path) -> None:
    """Files for the Markdown-first readers (check_readers).

        title sheet.dxf   paper-space layout "C-104" with a title block (attributes SHEET, TITLE, DATE, REV), MTEXT
                          "MH-3 RIM 712.40" in model space, an xref TOPO to P:\\Jobs\\1234 Elm St\\CAD\\Topo.dwg and a
                          linked image (made with ezdxf)
        tracked.docx      a Word file with a tracked insertion by R. Lee ("added by review") and a deletion
        old minutes.doc   minutes.docx saved as Word 97 by LibreOffice
        old deck.ppt      presentation.pptx saved as PowerPoint 97 by LibreOffice (a .pptx LibreOffice can open)
        EG surface.xml    LandXML: alignment ST-1 from 12+00 to 18+75, surface EG, structures MH-3 / CB-12, pipe P-1
        survey.jxl        Trimble JobXML: job, NAD83 Illinois East, an instrument, points 101-103
        stakeout.txt      a PNEZD point file with 6 points
    """
    import ezdxf

    folder.mkdir(parents=True)
    doc = ezdxf.new("R2018")
    tb = doc.blocks.new("TB")
    for i, tag in enumerate(("SHEET", "TITLE", "DATE", "REV")):
        tb.add_attdef(tag, (0, -i * 5))
    layout = doc.layouts.new("C-104")
    insert = layout.add_blockref("TB", (0, 0))
    insert.add_auto_attribs({"SHEET": "C-104", "TITLE": "STORM PLAN AND PROFILE", "DATE": "2026-10-10", "REV": "2"})
    msp = doc.modelspace()
    msp.add_mtext("MH-3 RIM 712.40\\PINV 704.15", dxfattribs={"layer": "C-STRM"})
    msp.add_text("STA 12+50 36 INCH RCP", dxfattribs={"layer": "C-STRM"})
    doc.add_xref_def("P:\\Jobs\\1234 Elm St\\CAD\\Topo.dwg", "TOPO")
    image_def = doc.add_image_def("P:\\Jobs\\1234 Elm St\\Images\\aerial.jpg", (1000, 800))
    msp.add_image(image_def, (0, 0), (100, 80))
    doc.saveas(folder / "title sheet.dxf")

    # A minimal .docx with one tracked insertion and one tracked deletion.
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = (f'<w:document xmlns:w="{w}"><w:body><w:p><w:r><w:t xml:space="preserve">The culvert is </w:t></w:r>'
            '<w:ins w:id="1" w:author="R. Lee" w:date="2026-10-08T00:00:00Z"><w:r><w:t>added by review </w:t></w:r></w:ins>'
            '<w:del w:id="2" w:author="R. Lee" w:date="2026-10-08T00:00:00Z"><w:r><w:delText>24 inch </w:delText></w:r></w:del>'
            '<w:r><w:t>36 inch RCP.</w:t></w:r></w:p></w:body></w:document>')
    with zipfile.ZipFile(folder / "tracked.docx", "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr("word/document.xml", body)

    # A real slide deck (python-pptx, which comes with markitdown) with speaker notes: read by markitdown, and the
    # source of the old .ppt below. (Documents\presentation.pptx is a bare-bones file that only the fallback reads.)
    from pptx import Presentation

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Phase 2 schedule"
    slide.placeholders[1].text = "Paving starts May 4"
    slide.notes_slide.notes_text_frame.text = "Owner asked about weekend work"
    deck.save(folder / "deck.pptx")

    # Old binary Office formats, made by LibreOffice from the modern files (in a scratch folder, then moved in).
    scratch = ROOT / "lo"
    scratch.mkdir()
    profile = (scratch / "profile").resolve().as_uri()
    for source, fmt, name in ((SRC / "Documents" / "minutes.docx", "doc", "old minutes.doc"),
                              (folder / "deck.pptx", "ppt", "old deck.ppt")):
        # Absolute paths: LibreOffice runs in the scratch folder.
        tools.run("soffice", ["--headless", "--norestore", f"-env:UserInstallation={profile}", "--convert-to", fmt,
                              "--outdir", str(scratch.resolve()), str(source.resolve())], timeout=300, cwd=str(scratch))
        shutil.move(str(scratch / f"{source.stem}.{fmt}"), folder / name)
    shutil.rmtree(scratch, ignore_errors=True)

    (folder / "EG surface.xml").write_text(
        '<?xml version="1.0"?>\n<LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" version="1.2">'
        '<Units><Imperial linearUnit="USSurveyFoot" areaUnit="squareFoot" volumeUnit="cubicYard"/></Units>'
        '<CoordinateSystem name="NAD83 Illinois East" epsgCode="3435"/>'
        '<Alignments><Alignment name="ST-1" length="675.0" staStart="1200.0"><CoordGeom/></Alignment></Alignments>'
        '<Surfaces><Surface name="EG"><Definition surfType="TIN"><Pnts><P id="1">5000 2000 698.2</P>'
        '<P id="2">5010 2025 715.9</P><P id="3">5020 2005 705.0</P><P id="4">5030 2030 701.1</P></Pnts>'
        '<Faces><F>1 2 3</F><F>2 3 4</F></Faces></Definition></Surface></Surfaces>'
        '<PipeNetworks><PipeNetwork name="Storm"><Structs><Struct name="MH-3" elevRim="712.40" elevSump="703.50">'
        '<Invert elev="704.15" flowDir="out"/></Struct><Struct name="CB-12" elevRim="711.90" elevSump="706.00"/></Structs>'
        '<Pipes><Pipe name="P-1" refStart="CB-12" refEnd="MH-3" slope="0.012" length="85.0"><CircPipe diameter="36"/></Pipe></Pipes>'
        '</PipeNetwork></PipeNetworks></LandXML>\n', encoding="utf-8")
    (folder / "survey.jxl").write_text(
        '<?xml version="1.0"?>\n<JOBFile jobName="Elm Street topo" TimeStamp="2026-08-20T09:00:00" version="6.0">'
        '<Environment><CoordinateSystem><SystemName>US State Plane 1983</SystemName><ZoneName>Illinois East 1201'
        '</ZoneName><DatumName>NAD 1983 (Conus)</DatumName></CoordinateSystem></Environment>'
        '<FieldBook><InstrumentRecord><Type>GNSS</Type><Model>R12i</Model><Serial>6123</Serial></InstrumentRecord>'
        '<PointRecord><Name>101</Name></PointRecord><PointRecord><Name>102</Name></PointRecord></FieldBook>'
        '<Reductions><Point><Name>101</Name><Code>MH</Code><Grid><North>5000.00</North><East>2000.00</East>'
        '<Elevation>712.40</Elevation></Grid></Point><Point><Name>102</Name><Code>CB</Code><Grid><North>5010.00</North>'
        '<East>2025.00</East><Elevation>711.90</Elevation></Grid></Point><Point><Name>103</Name><Code>EP</Code><Grid>'
        '<North>5020.00</North><East>2005.00</East><Elevation>705.00</Elevation></Grid></Point></Reductions></JOBFile>\n',
        encoding="utf-8")
    (folder / "stakeout.txt").write_text("".join(f"{200 + i},{5000 + i * 10:.2f},{2000 + i * 5:.2f},{700 + i:.2f},"
                                                 f"{'MH' if i % 2 else 'CB'}\n" for i in range(6)), encoding="utf-8")


# (path fragment, expected status, text that must appear in the file's stored text or None)
# The fragment matches a stored path exactly or as its ending ('::' separates a file inside another file; mailbox
# messages are named '<6-digit number> <subject>'). "done/duplicate" accepts either status: identical copies are
# extracted once, and with parallel workers it varies which copy that is (the copies are checked as a set in `check`).
# Text is compared case-insensitively and only when the status is "done".
EXPECT = [
    # minutes.docx and minutes.pdf have identical copies elsewhere (in the zip, attached to an email, Pipe Spec.pdf),
    # and parallel workers decide which copy is read first, so either status is right (checked as a set in `check`).
    ("Documents\\minutes.docx", "done/duplicate", "culvert"),
    ("Documents\\minutes.pdf", "done/duplicate", "culvert"),
    ("Documents\\minutes.rtf", "done", "culvert"),
    ("Documents\\minutes.odt", "done", "culvert"),
    ("Misc\\minutes copy.pdf", "done/duplicate", None),
    ("Documents\\budget.xlsx", "done", "18060"),
    ("Documents\\points.csv", "done", "5010.50"),
    ("Documents\\presentation.pptx", "done", "weekend work"),
    ("Documents\\scanned letter.pdf", "done", "culvert"),
    # Project\CAD\Base.dwg is the same sample: which of the two is read first depends on timing (check_same_every_run).
    ("Drawings\\floorplan.dwg", "done/duplicate", None),
    ("Drawings\\bracket.dxf", "done/duplicate", None),
    ("Photos\\IMG_0412.jpg", "done", "iPhone"),
    ("Photos\\icon.png", "done", None),
    ("Email\\RE culvert.eml", "done", "36 inch"),
    ("Email\\RE culvert.eml::minutes.pdf", "done/duplicate", None),
    ("Email\\archive.mbox", "done", None),
    ("Email\\archive.mbox::000002 Change order 4", "done", "Change order 4"),
    ("Archives\\submittal.zip", "done", None),
    ("Archives\\submittal.zip::Submittal 3/minutes.docx", "done/duplicate", None),
    ("Archives\\submittal.zip::Submittal 3/question.eml", "done", "pipe class"),
    ("Archives\\submittal.zip::Submittal 3/inner.zip::deep/notes.txt", "done", "pond outlet"),
    ("Archives\\drawings.7z", "done", None),
    ("Archives\\drawings.7z::bracket.dxf", "done/duplicate", None),
    ("Archives\\secret.7z", "password", None),
    ("Archives\\mixed.7z", "partial", None),
    ("Archives\\mixed.7z::open note.txt", "done", "readable part"),
    ("Email\\two images.eml::image001.png", "done", None),
    ("Email\\two images.eml::image001 (2).png", "done", None),
    ("Misc\\readme.txt", "done", "Springfield"),
    ("Misc\\page.html", "done", "Low bid"),
    ("Misc\\settings.json", "done", "survey feet"),
    ("Misc\\field.notes", "done", "BM 4"),
    ("Misc\\blob.bin", "no_reader", None),
    ("Misc\\walkthrough.mp4", "no_reader", None),
    ("Misc\\Thumbs.db", "ignored", None),
    ("Misc\\~$minutes.docx", "ignored", None),
    ("Misc\\Café Résumé ✓.txt", "done", "Unicode"),
    ("Misc\\broken.docx", "failed", None),
    ("long path file with a long name too.txt", "done", "very long path"),
    ("Readers\\title sheet.dxf", "done", "STORM PLAN AND PROFILE"),
    ("Readers\\tracked.docx", "done", "added by review"),
    ("Readers\\old minutes.doc", "done", "culvert"),
    ("Readers\\deck.pptx", "done", "weekend work"),
    ("Readers\\old deck.ppt", "done", "weekend work"),
    ("Readers\\EG surface.xml", "done", "12+00 to 18+75"),
    ("Readers\\survey.jxl", "done", "Illinois East"),
    ("Readers\\stakeout.txt", "done", "6 points"),
]


# Real Outlook files from open-source test suites (not committed; see README "Testing" for where they come from).
OUTLOOK_SRC = Path(__file__).parent / "_work" / "samples" / "outlook"
OUTLOOK_DB = HOME / "outlook.db"
# .msg files with attachments (including a .msg inside a .msg), an appointment, Unicode text, a fuzzer-made damaged
# file that must fail cleanly (not crash the run), and .pst / .ost mailboxes down to single messages; a
# password-protected .pst still opens ("done").
OUTLOOK_EXPECT = [
    ("attachment_msg_pdf.msg", "done", "Nick Booth"),
    ("attachment_msg_pdf.msg::smbprn.00009008.KdcPjl.pdf", "done", "Blah blah"),
    ("attachment_msg_pdf.msg::Test Attachment.msg", "done", "Test Attachment"),
    ("58214_with_attachment.msg::Untitled Attachment.msg", "done", "Test mail attachment"),
    ("msgClassAppointment.msg", "done", "under lazy dog"),
    ("example_received_unicode.msg", "done", "please ignore"),
    ("attachment_test_msg.msg::test-unicode.doc", "done", None),
    ("clusterfuzz-testcase-minimized-POIHSMFFuzzer-4735011465854976.msg", "failed", None),
    ("dist-list.pst", "done", None),
    ("dist-list.pst::Top of Personal Folders/Calendar/000001 Test appointment", "done", "complete test"),
    ("passworded.pst", "done", None),
    ("example-2013.ost::Root - Mailbox/IPM_SUBTREE/Sent Items/000001 Test 2", "done", "More Body"),
]


def check(db: Path = DB, expect: list = EXPECT, copies: bool = True) -> bool:
    """Step 1 results: each (fragment, status, text) in `expect` against the files table of `db`, printed as a table.

    db:     the project database to check (DB, or OUTLOOK_DB for the Outlook samples).
    expect: EXPECT or OUTLOOK_EXPECT.
    copies: also check the sets of identical copies (only meaningful for the built test folder).
    A line fails when the file is missing, has another status, or (status "done") its stored text lacks the text;
    the stored error is shown for failures. Returns True when every line passed.
    """
    store = Store(db)
    rows = {r["path"]: r for r in store.query("SELECT * FROM files")}
    ok_all = True
    print(f"\n{'Result':6} {'Status':10} {'Expected':10} File")
    for fragment, status, text in expect:
        match = next((r for p, r in rows.items() if p == fragment or p.endswith(fragment)), None)
        if match is None:
            print(f"{'FAIL':6} {'(missing)':10} {status:10} {fragment}")
            ok_all = False
            continue
        good = match["status"] in status.split("/")
        note = ""
        if good and text and match["status"] == "done":
            if text.lower() not in store.full_text(match["id"]).lower():
                good, note = False, f"(text '{text}' not found)"
        if not good and match["error"]:
            note += f" error: {match['error'][:150]}"
        ok_all &= good
        print(f"{'ok' if good else 'FAIL':6} {match['status']:10} {status:10} {fragment} {note}")

    # Copies of the same file run in parallel, so which copy is read first varies; one of each set must be read.
    for group in (("minutes.pdf",), ("bracket.dxf",), ("minutes.docx",)) if copies else ():
        statuses = [r["status"] for p, r in rows.items() if p.endswith(group[0]) and "~$" not in p and "old " not in p]
        good = "done" in statuses and set(statuses) <= {"done", "duplicate"}
        ok_all &= good
        print(f"{'ok' if good else 'FAIL':6} {'copies':10} {'1+ done':10} every copy of {group[0]}: {statuses}")
    store.close()
    return ok_all

def check_knowledge() -> bool:
    """Step 2 on the self-test's database: summaries, facts, corrections, contradictions, questions, views, another
    tool's facts, practices, moving from the old JSON notes, text search. Starts from an empty knowledge base (the
    read files stay). Returns True when every line passed."""
    from analyzer import practices
    from analyzer.knowledge import Knowledge, KnowledgeError
    from analyzer.views import build_views

    results: list[tuple[bool, str]] = []

    def expect(ok: bool, label: str) -> None:
        results.append((bool(ok), label))

    store = Store(DB)
    with store.lock:
        store.db.executescript("DELETE FROM facts; DELETE FROM summaries; DELETE FROM questions; DELETE FROM rules; "
                               "DELETE FROM merges;")
    kb = Knowledge(store)
    try:
        kb.init(PROJECT)
        queue = kb.reading_queue()
        expect(len(queue) > 15, f"reading queue lists the files read ({len(queue)})")
        expect(not any(q["kind"] in ("archive", "mailbox") for q in queue), "archives and mailboxes are read through their contents")
        important = kb.reading_queue("important")
        flagged = {f for c in kb.store.query("SELECT files FROM intel_checks WHERE severity = 'high'")
                   for f in json.loads(c["files"])}
        expect(important and important[0]["id"] in flagged and len(important) == len(queue),
               "--order important puts files behind a 'needs attention' check first")
        path, parts = kb.read("Documents\\minutes.rtf")
        expect("culvert" in "\n".join(t for _, t in parts), "kb.py read gives a file's text back from the database")

        kb.add_summary("Documents\\minutes.docx", "Design review minutes: culvert upsized to 36-inch RCP.", people=["J. Smith"])
        expect("Documents\\minutes.docx" not in [q["path"] for q in kb.reading_queue()], "a summarized file leaves the queue")

        _, f1 = kb.add_fact("The culvert is upsized to 36-inch RCP.", ["Documents\\minutes.docx"],
                            ["culvert", "person:J. Smith"], "2026-10-03", key=True)
        action, _ = kb.add_fact("The culvert is upsized to 36-inch RCP.", ["Misc\\readme.txt"])
        expect(action == "source added", "the same fact from another file adds a source, not a duplicate")
        for bad, label in ((lambda: kb.add_fact("No source.", []), "a fact without a source is rejected"),
                           (lambda: kb.add_fact("Bad source.", ["Nope\\x.pdf"]), "an unknown source is rejected"),
                           (lambda: kb.add_fact("Bad date.", ["Misc\\readme.txt"], date="Oct 3"), "a bad date is rejected")):
            try:
                bad()
                expect(False, label)
            except KnowledgeError:
                expect(True, label)
        _, f2 = kb.add_fact("The contractor is Acme Paving.", ["Misc\\readme.txt"], ["org:Acme Paving"], key=True)
        _, f3 = kb.add_fact("The contractor is Acme Paving Inc.", ["Misc\\readme.txt"], ["org:Acme Paving"], key=True,
                            supersedes=f2["id"])
        kb.add_fact("Photo dated 2026-09-14.", ["Photos\\IMG_0412.jpg"], date="2026-09-14", conflicts_with=[f1["id"]])
        kb.add_question("What does Change order 4 cover?", sources=["Email\\archive.mbox::000002 Change order 4"])
        expect(f2["id"] in kb.superseded_ids() and len(kb.facts()) == 4, "a correction supersedes; the old fact is kept")
        expect(kb.search("contractor")[0][2]["id"] == f3["id"], "search ranks the current fact first")
        action, again = kb.add_fact("The culvert is upsized to 36-inch RCP.", ["Misc\\readme.txt"], ["doc:Design minutes"])
        expect(action == "updated" and "doc:Design minutes" in again["topics"] and len(kb.facts()) == 4,
               "repeating a fact merges its new topics into the existing fact")
        kb.add_preference("Rule A")
        _, p2 = kb.add_preference("Rule B")
        kb.remove_preference(p2["id"])
        _, p3 = kb.add_preference("Rule C")
        expect(p3["id"] != p2["id"] and p2["id"] not in [p["id"] for p in kb.preferences()],
               f"a removed rule is retired and its id isn't reused ({p2['id']} -> {p3['id']})")
        for p in kb.preferences():
            kb.remove_preference(p["id"])
        name = store.get_meta("project_name")
        with store.lock:
            store.db.execute("DELETE FROM meta WHERE key = 'project_name'")
            store.db.commit()
        try:
            kb.add_fact("Should be refused.", ["Misc\\readme.txt"])
            expect(False, "recording without `kb.py init` is refused")
        except KnowledgeError:
            expect(True, "recording without `kb.py init` is refused")
        finally:
            store.set_meta("project_name", name)

        # A note Civil 3D MCP wrote (as it does, straight into the facts table, tool 'civil3d').
        with store.lock:
            store.db.execute("INSERT INTO facts(id, fact, sources, tool, added) VALUES ('fact-90', ?, ?, 'civil3d', ?)",
                             ("Storm pipes are on layer C-STRM.", json.dumps([{"file": "drawing:C:\\Jobs\\Site.dwg",
                                                                               "path": "Site.dwg"}]), projectdb.js_now()))
            store.db.commit()
        action, other = kb.add_fact("Storm pipes are on layer C-STRM.", ["Misc\\readme.txt"])
        expect(action == "unchanged" and other["tool"] == "civil3d" and len(other["sources"]) == 1,
               "another tool's fact is never changed by the analyzer")

        # Good practices: shared by every tool, in <shared>\\practices.json.
        practices.path().parent.mkdir(parents=True, exist_ok=True)
        practices.path().write_text(json.dumps({"practices": [
            {"id": "practice-1", "practice": "Label structures MH-n.", "topics": [], "source": "civil3d",
             "added": projectdb.js_now(), "extra": "kept"}]}, indent=2), encoding="utf-8")
        action, mine = practices.add("Storm pipe minimum slope is 0.5%.", ["storm"])
        again_action, _ = practices.add("storm pipe minimum slope is 0.5%.")
        try:
            practices.retire("practice-1")
            refused = False
        except practices.PracticeError:
            refused = True
        practices.retire(mine["id"])
        data = json.loads(practices.path().read_text(encoding="utf-8"))
        expect(action == "added" and again_action == "unchanged" and refused and data["practices"][0].get("extra") == "kept"
               and data["practices"][1].get("retired") and mine["id"] == "practice-2",
               "practices: added once, another tool's left alone, own retired, unknown fields kept")
        practices.add("Survey jobs in NAD83 Illinois East.")

        # practices.json.lock, shared with the MCPs: a live holder makes a change wait and then refuse; a dead
        # holder's lock is taken over; a change leaves no lock behind.
        lock = practices.path().with_name("practices.json.lock")
        expect(not lock.exists(), "practices: a change leaves no practices.json.lock behind")
        saved_wait = practices.LOCK_WAIT
        practices.LOCK_WAIT = 0.3
        try:
            lock.write_text(f"{os.getppid()}\n", encoding="ascii")   # the process that started this test: alive
            try:
                practices.add("Held lock practice.")
                waited = False
            except practices.PracticeError as error:
                waited = "practices.json.lock" in str(error)
            unchanged = "Held lock practice." not in practices.path().read_text(encoding="utf-8")
            lock.write_text("4000000000\n", encoding="ascii")   # no such process: left behind
            taken, _ = practices.add("Taken over lock practice.")
            expect(waited and unchanged and taken == "added" and not lock.exists(),
                   "practices: a live tool's lock is waited for and refused, a dead one's taken over")
        finally:
            practices.LOCK_WAIT = saved_wait
            lock.unlink(missing_ok=True)

        views_dir = REPORTS / "views"
        build_views(kb, views_dir)
        views = {n: (views_dir / n).read_text(encoding="utf-8") for n in
                 ("OVERVIEW.md", "FACTS-TIMELINE.md", "PEOPLE.md", "ISSUES.md", "INDEX.md")}
        expect("36-inch" in views["OVERVIEW.md"] and "file:///" in views["OVERVIEW.md"],
               "the overview lists key facts with links to the job's own files")
        expect("NAD83 Illinois East" in views["OVERVIEW.md"], "the overview lists the practices in use")
        expect(views["FACTS-TIMELINE.md"].index("2026-09-14") < views["FACTS-TIMELINE.md"].index("2026-10-03"),
               "the facts' timeline is in date order")
        expect("~~The contractor is Acme Paving.~~" in views["PEOPLE.md"], "people view shows the superseded fact struck out")
        expect("conflicts with" in views["ISSUES.md"] and "Change order 4" in views["ISSUES.md"], "issues view lists contradictions and questions")
        expect("C-STRM. *(Civil 3D)*" in views["INDEX.md"] or "C-STRM. *(Civil 3D)*" in views["OVERVIEW.md"]
               or "*(Civil 3D)*" in views["INDEX.md"], "a fact from Civil 3D MCP is shown as theirs")
        kb.answer_question("q-1", "Adds 40 ft of 8-inch pipe.")
        build_views(kb, views_dir)
        expect("Adds 40 ft" in (views_dir / "ISSUES.md").read_text(encoding="utf-8"), "answered questions are kept with their answer")

        hits = kb.search_text("culvert 36")
        expect(hits and any("minutes" in h["path"] for h in hits), f"the files' own text is searchable ({len(hits)} hits)")
        expect(kb.search_text("MH-3") and kb.search_text("12+50"), "codes like MH-3 and 12+50 are found as written")

        # Moving from the old JSON notes: a <slug>.json next to a new database is imported once, then renamed.
        old = SHARED / "projects" / "old-job.json"
        old.write_text(json.dumps({"name": "Old Job", "folders": ["C:\\Jobs\\Old\\CAD"], "notes": [
            {"id": "note-1", "note": "Point group Hide holds the shots beyond the right-of-way.", "added": "2026-10-20T10:00:00.000Z"},
            {"id": "note-2", "note": "The TBC project uses the NAD83 Illinois East zone.", "added": "2026-10-21T08:00:00.000Z", "source": "tbc"},
        ]}), encoding="utf-8")
        legacy = projectdb.connect(SHARED / "projects" / "old-job.db")
        rows = legacy.execute("SELECT tool, origin FROM facts ORDER BY id").fetchall()
        folder = legacy.execute("SELECT path FROM folders").fetchall()
        name = legacy.execute("SELECT value FROM meta WHERE key = 'project_name'").fetchone()
        legacy.close()
        expect([r[0] for r in rows] == ["civil3d", "tbc"] and json.loads(rows[0][1])["note_id"] == "note-1"
               and folder and name and name[0] == "Old Job" and (SHARED / "projects" / "old-job.json.imported").exists()
               and not old.exists(), "old JSON notes are imported once, owned by the tool that wrote them")
    finally:
        kb.close()

    print(f"\n{'Result':6} Knowledge base")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)

def check_transfer() -> bool:
    """Moving the job's database to another computer and merging one person's knowledge into another's.

    Uses check_knowledge's knowledge base as the manager's. Packages go to a folder outside the repository. Proves:
    export (a snapshot with and without the files' text); a package inside the repository is refused; import on
    "another computer" (under another name here) gets its own identity and refuses to overwrite; merging the
    manager's package into the employee's knowledge adds facts with their origin, merges a duplicate, re-points a
    correction, keeps the employee's summary, answers the employee's question, merges rules; merging again (or from
    the manager's database file itself) adds nothing; merging a database into itself is refused; files are matched by
    id, path or content; kb.py's commands work.
    """
    import subprocess

    from analyzer.knowledge import Knowledge
    from analyzer.transfer import FileMatcher, TransferError, export_package, import_package, merge
    from analyzer.views import _link

    results: list[tuple[bool, str]] = []

    def expect(ok: bool, label: str) -> None:
        results.append((bool(ok), label))

    def refused(action, label: str) -> None:
        """Passes only when `action` is refused with a TransferError."""
        try:
            action()
            expect(False, label)
        except TransferError:
            expect(True, label)

    pkg_dir = HOME / "packages"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    kb = Knowledge(Store(DB))
    kbe = None
    try:
        kb.add_summary("Misc\\readme.txt", "Readme for the job.")
        kb.add_preference("Manager rule: the 2019 folder is superseded.")
        manager_facts = kb.facts()
        package, light = pkg_dir / "manager.db", pkg_dir / "manager-light.db"
        m = export_package(kb, package, by="Manager", note="handover")
        export_package(kb, light, by="Manager", with_text=False)
        snap = projectdb.connect(package)
        snap_text = projectdb.text_stats(snap)["files"]
        snap.close()
        lean = projectdb.connect(light)
        kept_scans = lean.execute("SELECT count(*) FROM sqlite_master WHERE name = 'intel_scan'").fetchone()[0]
        lean.close()
        expect(kept_scans == 0, "a package without text leaves out the kept scans (they hold emails' bodies)")
        expect(m["counts"]["facts"] == len(manager_facts) and snap_text > 10 and light.stat().st_size < package.stat().st_size,
               f"a package is a snapshot of the database ({package.stat().st_size:,} bytes; {light.stat().st_size:,} without text)")
        refused(lambda: export_package(kb, Path(__file__).parent / "_work" / "x.db"),
                "a package inside the analyzer's repository is refused")

        r = import_package(package, source=str(SRC), name="Elm Street Drainage (employee)")
        dest = Path(r["db"])
        kbe = Knowledge(Store(dest))
        expect(kbe.identity() != kb.identity() and kbe.project()["imported"]["knowledge_id"] == kb.identity()
               and len(kbe.facts()) == len(manager_facts) and kbe.search_text("culvert"),
               "an imported package is a working database with its own identity")
        refused(lambda: import_package(package, name="Elm Street Drainage (employee)"),
                "importing over an existing database is refused (merge instead)")

        # The employee's own knowledge: start afresh, then a duplicate fact, an own summary, an open question, a rule.
        with kbe.store.lock:
            kbe.db.executescript("DELETE FROM facts; DELETE FROM summaries; DELETE FROM questions; DELETE FROM rules;")
        _, e1 = kbe.add_fact("The culvert is upsized to 36-inch RCP.", ["Documents\\minutes.rtf"])
        kbe.add_summary("Documents\\minutes.docx", "Employee's own summary of the minutes.")
        kbe.add_question("What does Change order 4 cover?")
        kbe.add_preference("Employee rule.")

        counts = merge(kbe, package)
        facts = kbe.facts()
        by_text = {f["fact"]: f for f in facts}
        dup = next(f for f in facts if f["id"] == e1["id"])
        expect(counts.get("facts added") == len(manager_facts) - 1 and len(facts) == len(manager_facts)
               and by_text["The contractor is Acme Paving Inc."]["origin"]["by"] == "Manager",
               f"merging adds the manager's facts, marked as theirs ({counts.get('facts added')} added)")
        expect(by_text["Storm pipes are on layer C-STRM."]["tool"] == "civil3d", "a merged Civil 3D note stays Civil 3D's")
        expect(any(s["path"] == "Documents\\minutes.docx" for s in dup["sources"]) and "Manager" in dup.get("confirmed_by", []),
               "a fact both had keeps one entry and gains the manager's sources")
        expect(by_text["The contractor is Acme Paving Inc."].get("supersedes") == by_text["The contractor is Acme Paving."]["id"]
               and by_text["Photo dated 2026-09-14."].get("conflicts_with") == [e1["id"]],
               "corrections and contradictions point at the right facts after the merge")
        summaries = kbe.summaries()
        docx_id = kbe.resolve_source("Documents\\minutes.docx").file
        readme_id = kbe.resolve_source("Misc\\readme.txt").file
        expect(summaries[docx_id]["summary"].startswith("Employee") and summaries[readme_id]["origin"]["by"] == "Manager",
               "the employee's own summary is kept; the manager's other summary is added")
        q = kbe.questions()[0]
        expect(len(kbe.questions()) == 1 and q["status"] == "answered" and q.get("answered_by") == "Manager",
               "the employee's open question gets the manager's answer")
        rules = {p["rule"]: p for p in kbe.preferences()}
        expect("Employee rule." in rules and "Manager rule: the 2019 folder is superseded." in rules,
               "standing rules are merged")
        again = merge(kbe, package)
        from_db = merge(kbe, DB, by="Manager")
        added = sum(n for c in (again, from_db) for k, n in c.items() if k.endswith(" added"))
        expect(added == 0 and len(kbe.facts()) == len(manager_facts),
               "merging the same package again, or the manager's database itself, adds nothing")
        refused(lambda: merge(kbe, dest), "merging a database into itself is refused")
        expect(len(kbe.project()["merges"]) == 3, "every merge is recorded")
        # Removed here: it doesn't come back with the next package. A question they settled arrives settled. A
        # correction only they recorded, of facts both have, is taken over.
        with kbe.store.lock:
            kbe.db.execute("UPDATE facts SET retired = '2026-11-01T00:00:00Z' WHERE fact = 'Photo dated 2026-09-14.'")
            kbe.db.execute("UPDATE facts SET supersedes = NULL WHERE fact = 'The contractor is Acme Paving Inc.'")
            kbe.db.execute("DELETE FROM questions")
            kbe.db.commit()
        kbe.remove_preference(rules["Manager rule: the 2019 folder is superseded."]["id"])
        counts = merge(kbe, package)
        now_here = {f["fact"]: f for f in kbe.facts()}
        expect("Photo dated 2026-09-14." not in now_here and [p["rule"] for p in kbe.preferences()] == ["Employee rule."]
               and counts.get("facts removed here before (left out)") == 1,
               f"a fact or rule removed here isn't brought back by the next merge ({counts})")
        expect([q["status"] for q in kbe.questions()] == ["answered"] and not merge(kbe, package).get("questions added"),
               "a question they have answered arrives answered")
        expect(now_here["The contractor is Acme Paving Inc."].get("supersedes") == now_here["The contractor is Acme Paving."]["id"],
               "a correction between two facts both have is taken over")
        _, first = kbe.add_fact("The inlet is Type C.", ["user"])
        _, second = kbe.add_fact("The inlet is Type D.", ["user"], supersedes=first["id"])
        action, third = kbe.add_fact("The inlet is Type C.", ["user"], ["person:Inés Muñoz"], supersedes=second["id"])
        expect(action == "added" and third["id"] not in kbe.superseded_ids() and second["id"] in kbe.superseded_ids(),
               f"going back to what was true before is a new fact, not two that strike each other out ({action})")
        expect(kbe.store.query("SELECT id FROM facts WHERE topics LIKE '%Inés Muñoz%'"),
               "a name with accents is stored so that a search finds it")
        lean_db = import_package(light, source=str(SRC), name="Elm Street Drainage (no text)")["db"]
        lean_store = Store(Path(lean_db))
        try:
            from analyzer.intel import Intel

            before = lean_store.query("SELECT COUNT(*) n FROM intel_entities")[0]["n"]
            kept = Intel(lean_store).build()
            expect(before and kept["entities"] == before == lean_store.query("SELECT COUNT(*) n FROM intel_entities")[0]["n"],
                   f"a package without text keeps the connections it came with ({before} -> {kept['entities']})")
        finally:
            lean_store.close()

        pdf = kbe.store.query("SELECT sha256 FROM files WHERE path = ?", ("Documents\\minutes.pdf",))[0]["sha256"]
        fm = FileMatcher(kbe, {"zzz": {"path": "Documents\\minutes.docx"},
                               "yyy": {"path": "Elsewhere\\renamed.pdf", "sha256": pdf},
                               "xxx": {"path": "Gone.pdf", "sha256": "0" * 64}})
        by_sha = fm.match("yyy")
        expect(fm.match("zzz") == docx_id and by_sha
               and kbe.store.query("SELECT sha256 FROM files WHERE id = ?", (by_sha,))[0]["sha256"] == pdf
               and fm.match("xxx") is None, "files are matched by id, then path, then content fingerprint")
        missing = fm.source({"file": "xxx", "path": "Gone.pdf"})
        expect(missing.get("missing_here") and _link(missing) == "Gone.pdf (not in this analysis)",
               "a source with no file here is kept and shown as not in this analysis")
    finally:
        kb.close()
        if kbe:
            kbe.close()

    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    status = subprocess.run([sys.executable, "-B", "kb.py", "status", "--db", str(dest)], capture_output=True,
                            text=True, cwd=Path(__file__).parent, env=env)
    expect(status.returncode == 0 and "merged" in status.stdout and "Manager" in status.stdout,
           "kb.py status lists the merges")
    cli = subprocess.run([sys.executable, "-B", "kb.py", "import-package", str(package), "--project",
                          "Elm Street Drainage (employee)"], capture_output=True, text=True, cwd=Path(__file__).parent, env=env)
    expect(cli.returncode == 1 and "merge" in cli.stdout, "kb.py import-package reports a refusal as an error")
    report = subprocess.run([sys.executable, "-B", "kb.py", "report", "--db", str(DB), "--to", str(REPORTS / "cli")],
                            capture_output=True, text=True, cwd=Path(__file__).parent, env=env)
    expect(report.returncode == 0 and (REPORTS / "cli" / "OVERVIEW.md").exists() and (REPORTS / "cli" / "CHECKS.md").exists(),
           "kb.py report writes the reports and views on request")

    print(f"\n{'Result':6} Transfer and merge")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)

def check_intel() -> bool:
    """Phase 1 intelligence on the self-test output: entities and aliases, timeline, threads, versions, amounts.

    Proves (read-only, from the intel_* tables and the reports written on request): John Smith, Robin Lee and Dana Okafor are each one
    person whatever way they're written (build_connected); Acme Paving is tied to acmepaving.com; RFI 12, CO 4, MH-3,
    12+50, C-104 and the places are found in at least N files each, and no made-up "CO 2" appears; the timeline has
    the email, photo and in-document dates; the RFI 12 thread holds question, reply and forward in date order with
    its participants; the report versions are ordered v1, v2, v3, FINAL with v2's added text shown; the minutes in
    other formats are grouped as versions; amounts are normalized ($1.2M = 1200000.00); find('J. Smith') works; the
    intel report files exist. Returns True when every line passed.
    """
    from analyzer.intel import find
    store = Store(DB)
    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        """Record one check: `ok` (anything truthy passes) and the label printed next to ok / FAIL."""
        results.append((bool(ok), label))

    def entity(kind: str, name: str):
        """The intel_entities row of that type and exact name as a dict (aliases decoded to a list), or None."""
        rows = store.query("SELECT * FROM intel_entities WHERE type = ? AND name = ?", (kind, name))
        return {**dict(rows[0]), "aliases": json.loads(rows[0]["aliases"])} if rows else None

    try:
        john = entity("person", "John Smith")
        expect(john and {"J. Smith", "jsmith@example.com"} <= set(john["aliases"]),
               f"John Smith = J. Smith = jsmith@example.com ({john and john['aliases']})")
        expect(john and john["files"] >= 5, f"John Smith is linked to the files that mention him ({john and john['files']})")
        robin = entity("person", "Robin Lee")
        expect(robin and {"R. Lee", "rlee@example.com"} <= set(robin["aliases"]),
               f"Robin Lee = R. Lee = rlee@example.com ({robin and robin['aliases']})")
        dana = entity("person", "Dana Okafor")
        expect(dana and "dokafor@acmepaving.com" in dana["aliases"], "Dana Okafor is linked to her email address")
        acme = entity("org", "Acme Paving")
        expect(acme and "@acmepaving.com" in acme["aliases"], f"Acme Paving is linked to acmepaving.com ({acme and acme['aliases']})")
        expect(entity("org", "City of Springfield"), "City of Springfield is found")
        for kind, name, minimum in (("docref", "RFI 12", 3), ("docref", "CO 4", 3), ("structure", "MH-3", 3),
                                    ("station", "12+50", 3), ("sheet", "C-104", 2), ("place", "123 Elm Street", 1),
                                    ("place", "Elm Street", 3), ("place", "Parcel 12-345-678", 1)):
            e = entity(kind, name)
            expect(e and e["files"] >= minimum, f"{name} is found in {minimum}+ files ({e and e['files']})")
        expect(not entity("docref", "CO 2"), "no false document numbers")

        events = store.query("SELECT * FROM intel_events")
        expect(any(e["date"] == "2026-10-05" and e["kind"] == "email" and e["confidence"] == "high" for e in events),
               "the timeline has the 2026-10-05 email")
        expect(any(e["date"] == "2026-09-14" and e["kind"] == "photo" for e in events), "the timeline has the photo's date")
        expect(any(e["date"] == "2026-11-03" and e["kind"] == "mentioned" and "Approved" in e["title"] for e in events),
               "dates written in documents are on the timeline with their context")

        threads = store.query("SELECT * FROM intel_threads WHERE title = 'RFI 12 - pipe class'")
        msgs = store.query("SELECT * FROM intel_thread_messages WHERE thread_id = ? ORDER BY position",
                           (threads[0]["id"],)) if threads else []
        expect([m["date"] for m in msgs] == ["2026-10-05", "2026-10-06", "2026-10-07"],
               "the RFI 12 thread has its three messages in order (reply and forward)")
        participants = json.loads(threads[0]["participants"]) if threads else []
        expect({"John Smith", "Robin Lee", "Dana Okafor"} <= set(participants),
               f"thread participants are resolved to people ({participants})")

        groups = store.query("SELECT v.group_id, v.position, f.name, v.added FROM intel_versions v "
                             "JOIN files f ON f.id = v.file_id ORDER BY v.group_id, v.position")
        report = [r for r in groups if r["name"].startswith("Drainage Report")]
        expect([r["name"] for r in report] == ["Drainage Report v1.docx", "Drainage Report v2.docx",
                                               "Drainage Report v3.txt", "Drainage Report FINAL.pdf"],
               f"report versions are found and ordered v1, v2, v3, FINAL ({[r['name'] for r in report]})")
        expect(report and "Change Order #4" in report[1]["added"], "what changed between versions is shown")
        expect(any(r["name"].startswith("minutes.") for r in groups), "the same minutes in other formats are grouped")

        amounts = {r["value"] for r in store.query("SELECT value FROM intel_mentions WHERE type = 'money'")}
        expect({"12500.00", "1200000.00"} <= amounts, "amounts are found and normalized ($1.2M = 1,200,000)")
        hits = find(store, "J. Smith")
        expect(hits and hits[0]["name"] == "John Smith" and len(hits[0]["file_list"]) >= 5, "find('J. Smith') returns John Smith's files")
        for name in ("ENTITIES.md", "TIMELINE.md", "THREADS.md", "VERSIONS.md", "AMOUNTS.md", "entities.csv",
                     "events.csv", "mentions.csv"):
            expect((REPORTS / name).exists(), f"{name} is written on request")
    finally:
        store.close()

    print(f"\n{'Result':6} Automatic connections (intel)")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_insights() -> bool:
    """Phase 2 on the self-test output: connections, story lines, checks, and the interactive pages.

    Proves (read-only): who emails whom (John Smith -> Robin Lee at least twice, and back); RFI 12 and CO 4 connected
    and told as one story with 6+ steps in date order, both CO 4 amounts and the people involved; attachment, reply and
    version links between files; each planted problem of build_connected found as a check (conflicting CO 4 amounts as
    'high', RFI 15 with no reply, CO 4 with no document of its own, the photo's date conflict, the version after
    FINAL, the quiet period after the kickoff) and the answered / documented RFI 12 NOT flagged; the report files and
    the graph / timeline pages with their data embedded. Returns True when every line passed.
    """
    store = Store(DB)
    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        """Record one check: `ok` (anything truthy passes) and the label printed next to ok / FAIL."""
        results.append((bool(ok), label))

    try:
        edges = [dict(r) for r in store.query("SELECT * FROM intel_edges")]
        emailed = {(e["src"], e["dst"]): e["weight"] for e in edges if e["kind"] == "emailed"}
        expect(emailed.get(("person:john-smith", "person:robin-lee"), 0) >= 2 and
               emailed.get(("person:robin-lee", "person:john-smith"), 0) >= 1,
               f"who emails whom: John Smith ⇄ Robin Lee ({emailed.get(('person:john-smith', 'person:robin-lee'))})")
        together = {frozenset((e["src"], e["dst"])) for e in edges if e["kind"] == "together"}
        expect(frozenset(("docref:rfi-12", "docref:co-4")) in together, "RFI 12 and CO 4 are connected (same thread)")
        kinds = Counter(e["kind"] for e in edges)
        expect(kinds["attached"] >= 3 and kinds["reply"] >= 2 and kinds["version"] >= 3,
               f"attachments, replies and versions link documents ({dict(kinds)})")

        stories = [dict(r) for r in store.query("SELECT * FROM intel_stories")]
        main_story = next((s for s in stories if "RFI 12" in s["title"] and "CO 4" in s["title"]), None)
        expect(main_story, f"RFI 12 and CO 4 are told as one story ({[s['title'] for s in stories]})")
        steps = [dict(r) for r in store.query("SELECT * FROM intel_story_steps WHERE story_id = ? ORDER BY position",
                                              (main_story["id"],))] if main_story else []
        dates = [s["date"] for s in steps if s["date"]]
        expect(len(steps) >= 6 and dates == sorted(dates), f"the story's {len(steps)} steps are in date order")
        amounts = {a["value"] for a in json.loads(main_story["amounts"])} if main_story else set()
        expect({"12500.00", "14200.00"} <= amounts, f"the story collects the amounts mentioned ({sorted(amounts)})")
        expect(main_story and "Dana Okafor" in json.loads(main_story["people"]), "the story lists the people involved")

        checks = [dict(r) for r in store.query("SELECT * FROM intel_checks")]
        def has(kind, *words):
            """True when some check of this kind mentions every one of `words` in its title or detail."""
            return any(c["kind"] == kind and all(w in c["title"] + c["detail"] for w in words) for c in checks)
        expect(has("conflicting amounts", "CO 4", "12,500.00", "14,200.00") and
               any(c["severity"] == "high" and c["kind"] == "conflicting amounts" for c in checks),
               "two different amounts for CO 4 are flagged as needing attention")
        expect(not any(c["kind"] == "conflicting amounts" and ("CO 7" in c["title"] or "CO 8" in c["title"])
                       for c in checks),
               "a contract table's neighbouring amounts (original contract, contract to date) aren't a CO's")
        expect(has("no reply", "RFI 15"), "RFI 15, never answered, is flagged")
        expect(not has("no reply", "RFI 12"), "RFI 12, which was answered, isn't flagged")
        expect(not has("no reply", "RFI 20"), "RFI 20, only cited in an email (not asked), isn't flagged")
        expect(has("missing document", "CO 4"), "CO 4, mentioned but with no document of its own, is flagged")
        expect(not has("missing document", "RFI 12"), "RFI 12, which has its own file, isn't flagged as missing")
        expect(has("date conflict", "IMG_0412.jpg", "2026-09-14", "2026-10-03"), "the photo showing a later date is flagged")
        expect(has("after final", "Drainage Report v3.txt", "Drainage Report FINAL.pdf"), "a version saved after FINAL is flagged")
        expect(has("quiet period", "2026-01-15"), "the long quiet period after the kickoff is flagged")

        for name in ("STORIES.md", "CHECKS.md", "graph.html", "timeline.html", "edges.csv", "stories.csv", "checks.csv"):
            expect((REPORTS / name).exists(), f"{name} is written on request")
        for page, key in (("graph.html", "nodes"), ("timeline.html", "events")):
            html = (REPORTS / page).read_text(encoding="utf-8")
            m = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)
            data = json.loads(m.group(1)) if m else {}
            expect(len(data.get(key, [])) > 5, f"{page} has its data embedded ({len(data.get(key, []))} {key})")
            if page == "timeline.html":
                files = data.get("files", [])
                paths = [f if isinstance(f, str) else f[0] for f in files]
                expect(files and all(isinstance(e["f"], int) and 0 <= e["f"] < len(files) for e in data["events"])
                       and len(set(paths)) == len(paths) and all(paths)
                       and all(isinstance(i, int) for flt in data["filters"] for i in flt["files"])
                       and "DATA.files[e.f]" in html,
                       f"timeline.html stores each file's path and link once; events point at it ({len(files)} files)")
                # Every kind of event gets a checkbox, so none is embedded but never shown (the change kinds once were).
                kinds = {e["k"] for e in data["events"]}
                expect(all(f"'{k}'" in html for k in ("change", "drawing change", "document change", "file change"))
                       and "KINDS.includes(e.k)" in html,
                       f"timeline.html can show every kind of event it holds ({sorted(kinds)})")
                # A link the page builds (the job folder's address + the path) is the one the analyzer would write.
                from analyzer.links import Linker
                from urllib.parse import quote

                store_paths = {r["path"]: r["id"] for r in store.query("SELECT id, path FROM files")}
                linker = Linker(store)
                built = [(p, data["base"] + "/".join(quote(s, safe="") for s in p.split("::")[0].split("\\")))
                         for p in paths if isinstance(files[paths.index(p)], str)]
                expect(data.get("base") and built and all(linker.url(store_paths[p]) == h for p, h in built if p in store_paths),
                       f"the links the page builds are the analyzer's own ({len(built)} files)")
                expect(any("t" not in e and e["k"] in ("photo", "document", "modified") for e in data["events"])
                       and "TITLED[e.k]" in html, "titles that are only a label and the file's name are rebuilt by the page")
    finally:
        store.close()

    print(f"\n{'Result':6} Connections, stories and checks (insights)")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_references() -> bool:
    """References in copied files: found relative to the top folder, or reported missing with where they should be.

    Proves, on the references planted by build_copied: the folder is treated as a copy; P:\\Jobs\\1234 Elm St is
    learned to be the Project folder; each case in `cases` gets the right kind, status, found path or expected path;
    the missing xref is a 'high' check and the missing permit (only mentioned in an email) a 'medium' one; found
    references become graph edges; relink_map.csv, REFERENCES.md and REPORT.md say the right things; the Topo.dwg
    xref is stored once (not again from the drawing summary text the analyzer writes itself). Finally it re-resolves
    with the user naming P:\\Jobs\\1234 Elm St and checks that this folder is placed at Project (where the files show
    it landed), not at the top folder. That last step rewrites the refs table and meta 'reference_roots' (same
    results). Returns True when every line passed.
    """
    store = Store(DB)
    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        """Record one check: `ok` (anything truthy passes) and the label printed next to ok / FAIL."""
        results.append((bool(ok), label))

    def ref(file_end: str, contains: str) -> dict | None:
        """The first reference made by a file whose path ends with `file_end` and whose normalized target contains
        `contains` (case-insensitive), as a dict with the referencing file's path added; None if there is none."""
        rows = store.query("SELECT r.*, f.path AS file_path FROM refs r JOIN files f ON f.id = r.file_id")
        return next((dict(r) for r in rows if r["file_path"].endswith(file_end) and contains.lower() in r["normalized"].lower()), None)

    try:
        expect("copy" in (store.get_meta("copy_status") or ""), f"the folder is treated as a copy ({store.get_meta('copy_status')})")
        from analyzer.references import roots_from_meta

        roots = json.loads(store.get_meta("reference_roots", "[]"))
        # Stored as the suite contract says (objects), the form both MCPs' locate read; pairs were stored up to 0.3.4.
        expect({"original": "p:\\jobs\\1234 elm st", "in_copy": "Project"} in roots,
               f"the original location P:\\Jobs\\1234 Elm St is worked out to be the Project folder ({roots})")
        expect(roots_from_meta('[["p:\\\\jobs\\\\1234 elm st", "Project"]]') == [("p:\\jobs\\1234 elm st", "Project")]
               and roots_from_meta(store.get_meta("reference_roots")) == [(r["original"], r["in_copy"]) for r in roots],
               "reference_roots is read back from the contract's objects and from the pairs an older database holds")
        # (referencing file's path ending, text in the reference, kind, status, found at or None = not checked,
        #  expected at or None = not checked)
        cases = [
            ("CAD\\Site.dwg", "Base.dwg", "xref", "found", "Project\\CAD\\Base.dwg", None),
            ("CAD\\Site.dwg", "Topo.dwg", "xref", "missing", None, "Project\\CAD\\Topo.dwg"),
            ("Survey files.eml", "Field Notes 1012", "path in text", "found", "Project\\Survey\\Field Notes 1012.txt", None),
            ("Survey files.eml", "Permit Application", "path in text", "missing", None, "Project\\Permits\\Permit Application.pdf"),
            ("Survey files.eml", "acad.ctb", "path in text", "support", None, None),
            ("Survey files.eml", "Elsewhere\\notes.txt", "path in text", "ambiguous", None, None),
            ("Survey files.eml", "Archive\\Old\\Pipe Spec", "path in text", "found by name", "Project\\Specs\\Pipe Spec.pdf", None),
            ("Pipe memo.docx", "P:\\Jobs\\1234 Elm St\\Specs", "hyperlink", "found", "Project\\Specs\\Pipe Spec.pdf", None),
            ("Pipe memo.docx", "..\\Survey", "hyperlink", "found", "Project\\Survey\\Field Notes 1012.txt", None),
            ("EG.xml", "fileserver", "path in text", "found", "Project\\CAD\\Base.dwg", None),
            ("Sheets.dst", "CAD\\Site.dwg", "path inside file", "found", "Project\\CAD\\Site.dwg", None),
            ("Sheets.dst", "C-104.dwg", "path inside file", "missing", None, "Project\\CAD\\Sheets\\C-104.dwg"),
        ]
        for file_end, contains, kind, status, target, expected in cases:
            r = ref(file_end, contains)
            ok = r and r["kind"] == kind and r["status"] == status and (target is None or r["target_path"] == target) \
                and (expected is None or r["expected_path"] == expected)
            got = f"{r['kind']}, {r['status']}, {r['target_path'] or r['expected_path']}" if r else "not captured"
            expect(ok, f"{file_end} → {contains}: {status} ({got})")

        checks = [dict(c) for c in store.query("SELECT * FROM intel_checks WHERE kind = 'missing file'")]
        topo = next((c for c in checks if "Topo.dwg" in c["title"]), None)
        permit = next((c for c in checks if "Permit Application.pdf" in c["title"]), None)
        expect(topo and topo["severity"] == "high", "the missing xref Topo.dwg is a 'needs attention' check")
        expect(permit and permit["severity"] == "medium", "the missing permit (only mentioned) is a 'worth checking' check")
        edges = store.query("SELECT COUNT(*) n FROM intel_edges WHERE kind = 'references'")[0]["n"]
        expect(edges >= 5, f"found references connect the files in the graph ({edges})")
        relink = (REPORTS / "relink_map.csv").read_text(encoding="utf-8-sig") if (REPORTS / "relink_map.csv").exists() else ""
        expect("P:\\Jobs\\1234 Elm St\\Survey\\Field Notes 1012.txt,Project\\Survey\\Field Notes 1012.txt" in relink,
               "relink_map.csv maps each original path to its place in the folder")
        report = (REPORTS / "REFERENCES.md").read_text(encoding="utf-8") if (REPORTS / "REFERENCES.md").exists() else ""
        expect("Topo.dwg" in report and "Project\\CAD\\Topo.dwg" in report, "REFERENCES.md lists missing files and where they belong")
        expect("References between files" in (REPORTS / "REPORT.md").read_text(encoding="utf-8"), "REPORT.md summarizes the references")
        topo_refs = store.query("SELECT COUNT(*) n FROM refs r JOIN files f ON f.id = r.file_id "
                                "WHERE r.normalized LIKE '%Topo.dwg' AND f.path LIKE '%Site.dwg'")[0]["n"]
        expect(topo_refs == 1, f"each reference is counted once, not again from the analyzer's own summary ({topo_refs})")

        # The user names the original folder, but it landed one level down (in Project\): the files' evidence wins.
        from analyzer.references import Resolver

        resolver = Resolver(store, store.get_meta("source_root"), ["P:\\Jobs\\1234 Elm St"])
        summary = resolver.run()
        c104 = store.query("SELECT expected_path FROM refs WHERE normalized LIKE '%C-104.dwg'")[0]["expected_path"]
        expect(("p:\\jobs\\1234 elm st", "Project") in summary["roots"] and c104 == "Project\\CAD\\Sheets\\C-104.dwg",
               f"a stated original folder is placed where the files show it landed ({c104})")

        def resolved(written: str) -> dict:
            """How `written`, a reference in Project\\CAD\\Site.dwg, is resolved now."""
            return resolver.resolve({"raw": written, "normalized": written, "file_path": "Project\\CAD\\Site.dwg"})

        expect(resolved("cid:image001.png@01D00000.00000000")["status"] == "ignored",
               "a picture embedded in an email (cid:) isn't a missing file")
        never_copied, copied = resolved("..\\dms00123\\Base.dwg"), resolved("..\\Survey\\Base.dwg")
        expect(never_copied["status"] == "found by name" and never_copied["target_path"] == "Project\\CAD\\Base.dwg",
               f"a file in a folder that was never copied (a ProjectWise working folder) is found by its name "
               f"({never_copied['status']}, {never_copied['target_path']})")
        expect(copied["status"] == "missing" and copied["expected_path"] == "Project\\Survey\\Base.dwg",
               f"...but not when the folder was copied without it ({copied['status']}, {copied['expected_path']})")
    finally:
        store.close()

    print(f"\n{'Result':6} References in copied files")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_suite_contract() -> bool:
    """The suite contract (docs/suite-knowledge.md) as the analyzer keeps it.

    - The contract's indexes (schema/project-db.sql) are on the job's database, also on the tables the connections
      rebuild (intel.py, insights.py and series.py drop and recreate theirs).
    - A database a newer suite tool wrote is read but never written: Store opens it read-only, `status` works, `update`
      refuses with a message, and its schema_version stays as it was.
    - A database an MCP created before the analyzer ever ran (the contract schema, meta, one TBC note and the folder it
      linked) is the job of that folder (projectdb.job_for_folder), and a run fills it keeping the note and the id.
    Returns True when every line passed.
    """
    import contextlib
    import sqlite3

    import analyze
    from analyzer import projectdb
    from analyzer.pipeline import Runner

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        """Record one check: `ok` (anything truthy passes) and the label printed next to ok / FAIL."""
        results.append((bool(ok), label))

    lines = projectdb.SCHEMA_FILE.read_text(encoding="utf-8").splitlines()
    wanted = {line.split()[5] for line in lines if line.startswith("CREATE INDEX IF NOT EXISTS")}
    store = Store(DB)
    try:
        have = {r["name"] for r in store.query("SELECT name FROM sqlite_master WHERE type = 'index'")}
    finally:
        store.close()
    expect(len(wanted) >= 11 and wanted <= have,
           f"the contract's {len(wanted)} indexes are on the job's database, also on the rebuilt tables "
           f"(missing: {sorted(wanted - have)})")

    work = HOME / "contract"
    work.mkdir(exist_ok=True)
    # A copy of the job's database as a newer suite tool would leave it.
    newer = work / "newer.db"
    original, copy = sqlite3.connect(DB), sqlite3.connect(newer)
    original.backup(copy)
    original.close()
    copy.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
    copy.commit()
    copy.close()
    store = Store(newer)
    try:
        files = store.query("SELECT COUNT(*) AS n FROM files")[0]["n"]
        try:
            store.set_meta("written_by_an_older_tool", "yes")
            wrote = True
        except sqlite3.OperationalError:
            wrote = False
        read_only = store.read_only
    finally:
        store.close()
    expect(read_only and files > 0 and not wrote,
           f"a database a newer tool wrote is read ({files} files) but not written")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        status = analyze.main(["status", "--db", str(newer)])
        update = analyze.main(["update", "--db", str(newer), "--no-restart"])
    con = sqlite3.connect(newer)
    version = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
    con.close()
    expect(status == 0 and update == 1 and "newer suite tool" in out.getvalue() and version == "99",
           f"`status` reads it, `update` refuses with a message, and it is left as it was (status {status}, "
           f"update {update}, schema {version})")

    # A job an MCP linked first: its database made as the MCPs make it, with a TBC note and the linked folder.
    job = work / "Linked first"
    job.mkdir(exist_ok=True)
    (job / "control.txt").write_text("Survey control: two monuments set at the north gate.", encoding="utf-8")
    first = SHARED / "projects" / "linked-first.db"
    con = sqlite3.connect(first)
    con.executescript(projectdb.SCHEMA_FILE.read_text(encoding="utf-8"))
    for key, value in (("schema_version", "1"), ("project_id", "abcdef123456"), ("created", "2026-10-01T00:00:00.000Z"),
                       ("project_name", "Linked first")):
        con.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (key, value))
    con.execute("INSERT INTO facts(id, fact, tool, added) VALUES ('fact-1', 'Pipe slopes are 0.5% minimum.', 'tbc', "
                "'2026-10-01T00:00:00.000Z')")
    con.execute("INSERT INTO folders(path, tool, added) VALUES (?, 'tbc', '2026-10-01T00:00:00.000Z')", (str(job),))
    con.commit()
    con.close()
    expect(projectdb.job_for_folder(job) == first and projectdb.job_for_folder(work) is None,
           "a folder an MCP linked is found as that job (so a run under another name doesn't make a second database)")
    store = Store(first)
    try:
        Runner(job, store, workers=1, backup_every_hours=0).run()
        read = store.query("SELECT COUNT(*) AS n FROM files WHERE status = 'done'")[0]["n"]
        note = store.query("SELECT tool FROM facts WHERE id = 'fact-1'")
        same = store.get_meta("project_id") == "abcdef123456" and store.get_meta("project_name") == "Linked first"
    finally:
        store.close()
    expect(read >= 1 and note and note[0]["tool"] == "tbc" and same,
           f"a run fills a database an MCP created, keeping its note, id and name ({read} file read)")
    # Only the self-test's own job databases stay in the shared folder (check_safety counts them).
    for leftover in (first, first.with_name(first.name + "-wal"), first.with_name(first.name + "-shm")):
        leftover.unlink(missing_ok=True)

    print(f"\n{'Result':6} The suite contract")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_detectors() -> bool:
    """Small, exact cases for the text detectors and helpers (no files needed): each guards a specific fix.

    Underlined CAD text keeps its words; surveyors' 'P.L.S.' is a credential; a lowercase line or a job title after a
    sign-off isn't a person; 'Incorporated' and 'Inc.' give the same organization key; invoice/permit numbers need a
    digit; underscores don't hide 'final' or a date in a file name; version fingerprints are the same on every run;
    a UTF-8 text cut in the middle of a character still decodes as UTF-8; same-named children get numbered.
    """
    from analyzer import dxftext, signals
    from analyzer.extract import decode_text
    from analyzer import dwgsections
    from analyzer import intel as intel_module
    from analyzer import readers as readers_module
    from analyzer.job import Job

    def sections_ok() -> bool:
        """analyzer/sections.py on two made-up section views 30 units apart: a 1:1 grid from offset -20 to 20 and
        elevation 100 to 110 (labels as Civil 3D draws them, the bottom-left '100' just under the grid), a leader
        'LIMITS' on both sides of each and a vertical dimension."""
        from analyzer import sections

        def view(y0: float, station: str):
            """A made-up section view's frame at height y0: its station title and offset / elevation labels."""
            texts = [(station, -20, y0 + 11, 0, 1.5), ("100", -22, y0 - 0.1, 0, 0.8), ("110", -22, y0 + 9.6, 0, 0.8)]
            texts += [(str(v), v + 0.4, y0 - 2, 90, 0.8) for v in (-20, -10, 0, 10, 20)]
            return sections.view_frame(texts, [-20, -10, 0, 10, 20], [y0, y0 + 5, y0 + 10], (-20, 20, y0, y0 + 10))

        frames = [view(0, "12+50"), view(30, "13+00")]
        views = []
        for f in frames:
            y0 = f["box"][2]
            views.append({"annotations": [
                sections.place(f, "leader", [(-15, y0)], text="LIMITS", layer="ANNO"),
                sections.place(f, "leader", [(15, y0)], text="LIMITS", layer="ANNO"),
                sections.place(f, "dimension", [(5, y0 + 2), (5, y0 + 3)], direction="vertical", value=1.0, layer="DIM")]})
        rows = {r["kind"]: r for r in sections.summarize(views)}
        leader = rows.get("leader", {})
        return (frames[0]["station"] == "12+50" and round(frames[1]["offset"](10), 2) == 10.0
                and round(frames[0]["elevation"](5), 2) == 105.0
                and sections.assign(frames, 0, 34) == 1 and sections.assign(frames, 200, 0) is None
                and views[0]["annotations"][0]["at"] == [[-15.0, 100.0]]
                and leader.get("views") == 2 and leader.get("per_view") == 2 and leader.get("offsets") == [-15.0, 15.0]
                and rows.get("dimension", {}).get("values") == [1.0, 1.0]
                and sections.station_value("STA 12+50.25") == 1250.25)

    def run_lock_ok() -> bool:
        """pipeline.take_run_lock on a new job's database (its folder not there yet): taken, as "PID CREATIONTIME";
        held by a live other process (this one's parent) refused, by its id alone (an older version's lock) too; its
        id with another start (a killed run's id given to a new process) taken over; held by a process that has ended
        taken over; a lock file just made and still empty waited for, not removed; released after."""
        import subprocess

        from analyzer.pipeline import RunLocked, process_started, release_run_lock, run_lock_file, take_run_lock

        def refused() -> bool:
            """True when take_run_lock refuses the lock as it is now."""
            try:
                take_run_lock(db)
                return False
            except RunLocked:
                return True

        db = HOME / "lock-test" / "projects" / "elm.db"
        take_run_lock(db)
        written = run_lock_file(db).read_text(encoding="ascii")
        parent = os.getppid()
        run_lock_file(db).write_text(f"{parent} {process_started(parent)}", encoding="ascii")
        held = refused()
        run_lock_file(db).write_text(str(parent), encoding="ascii")
        held_old = refused()
        run_lock_file(db).write_text(f"{parent} {process_started(parent) + 1}", encoding="ascii")
        reused = not refused()
        ended = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
        run_lock_file(db).write_text(ended.stdout.strip(), encoding="ascii")
        take_run_lock(db)
        taken_over = run_lock_file(db).read_text(encoding="ascii").split()[0] == str(os.getpid())
        # Another process has just made the file and writes its line a moment later.
        run_lock_file(db).write_text("", encoding="ascii")
        later = threading.Timer(0.3, lambda: run_lock_file(db).write_text(f"{parent} {process_started(parent)}",
                                                                          encoding="ascii"))
        later.start()
        waited = refused() and run_lock_file(db).read_text(encoding="ascii").startswith(f"{parent} ")
        later.join()
        run_lock_file(db).unlink()
        take_run_lock(db)
        release_run_lock(db)
        gone = not run_lock_file(db).exists()
        shutil.rmtree(HOME / "lock-test", ignore_errors=True)
        return (written == f"{os.getpid()} {process_started(os.getpid())}" and process_started(os.getpid()) > 0
                and held and held_old and reused and taken_over and waited and gone)

    def logon_task_ok() -> bool:
        """analyze.logon_task_xml: a well-formed Task Scheduler definition with the right trigger and settings, the
        command's quotes and an '&' in a path kept (escaped)."""
        import xml.dom.minidom

        import analyze

        text = analyze.logon_task_xml("C:/Python/pythonw.exe", '"C:/repo/analyze.py" update --db "C:/K/elm & co.db"',
                                      "PC/jsmith", 5).replace('encoding="UTF-16"', "")
        doc = xml.dom.minidom.parseString(text)

        def value(tag: str) -> str:
            """The text of the first element with this tag in the scheduled task's XML."""
            return doc.getElementsByTagName(tag)[0].firstChild.data

        return (value("Delay") == "PT5M" and value("Priority") == "7" and value("MultipleInstancesPolicy") == "IgnoreNew"
                and value("ExecutionTimeLimit") == "PT0S" and value("Arguments").endswith('"C:/K/elm & co.db"')
                and bool(doc.getElementsByTagName("LogonTrigger")))

    def dwg_pages_read() -> bool:
        """The last resort for a drawing both converters fail on, run on the test job's Site.dwg: its pages give its
        format and properties, and the file is left partial (a warning says why)."""
        site = next(SRC.rglob("Site.dwg"))
        scratch = HOME / "dwg-pages"
        scratch.mkdir(parents=True, exist_ok=True)
        job = Job(id="d" * 16, path="Project/CAD/Site.dwg", name="Site.dwg", ext=".dwg", kind="cad", local=site, tmp=scratch,
                  depth=0)
        kept = readers_module._read_dwg_pages(job, "the converter ran out of memory")
        scratch.rmdir()
        text = dict(job.sections).get("Drawing properties", "")
        return kept and "AC1032" in text and job.warnings and job.reader == "dwg pages"
    from analyzer.insights import missing_file_checks, numbered_document, same_document
    from analyzer.intel import _sketch, _versions, base_name, version_rank
    from analyzer.pipeline import numbered
    from analyzer.references import Resolver
    from analyzer.store import reader_upgraded

    sample = "one two three four five six seven eight nine ten eleven twelve"

    def grouped(names: list[str]) -> list[list[str]]:
        """The version groups _versions makes of files with these names and the same (form-like) text."""
        form = " ".join(f"field {i} of the standard transmittal form for the job" for i in range(40))
        docs = {f"f{i}": {"name": n, "date": ""} for i, n in enumerate(names)}
        groups = _versions({fid: _sketch(form) for fid in docs}, lambda fid: [], docs)
        return sorted(sorted(docs[m["id"]]["name"] for m in g["members"]) for g in groups)

    def one_of(hits: list[str], shas: dict[str, str]):
        """Resolver._one_of on these candidate paths, with these SHA-256s (by lowercase path)."""
        r = Resolver.__new__(Resolver)
        r.sha = shas
        return r._one_of(hits)

    def missing(original: str, kind: str, *by: str) -> dict:
        """One references.missing_targets group: `original` referred to as `kind` by the files `by`."""
        return {"original": original, "expected": None, "kinds": Counter({kind: len(by)}),
                "by": [{"file_id": f} for f in by]}

    # Severity and referring files of each missing-file check, by title.
    missing_checks = {title: (severity, files) for severity, title, _, files in missing_file_checks([
        missing("..\\dms1\\Gate.dwg", "xref", "f1"), missing("..\\..\\dms1\\gate.dwg", "xref", "f2"),
        missing("G:\\raster\\tiles\\tile_12.jpg", "linked image", "f1", "f3"),
        missing("G:\\Aerials\\2020\\ortho_7.sid", "linked image", "f3"),
        missing("P:\\Jobs\\Office\\Location map.png", "linked image", "f4"),
        missing("C:\\Users\\jsmith\\Desktop\\Grid.dxf", "path in text", "f5"),
        missing("..\\Downloads\\site photo.jpg", "linked image", "f6"),
        missing("PW_WORKDIR:d0765432\\Base.dwg", "xref", "f7"), missing("..\\d0123456\\Base.dwg", "xref", "f8"),
        missing("..\\dms12345\\dms_deleted.Old Gate.dwg", "xref", "f9")])}

    daily = [f"Daily Field Report_07-0{d}-25.pdf" for d in range(1, 7)]
    cases = [
        (dxftext.clean_text(r"{\LNOTE} 2 and \Ooverline\o end") == "NOTE 2 and overline end", "underlined CAD text keeps its words"),
        ([m[1] for m in signals.find_people("John Smith, P.L.S. and Bob Ray, P.E.")] == ["John Smith", "Bob Ray"],
         "'P.L.S.' and 'P.E.' are recognised credentials"),
        (signals.find_people("Thanks,\nsee attached\n") == [], "a lowercase line after a sign-off isn't a person"),
        (signals.find_people("Regards,\nProject Manager\n") == [], "a job title after a sign-off isn't a person"),
        (signals.org_key("Acme Incorporated") == signals.org_key("Acme Inc.") == "acme", "'Incorporated' = 'Inc.'"),
        (signals.org_key("Corporate Paving") == "corporate paving", "a suffix inside a word isn't removed"),
        ([m[1] for m in signals.find_docrefs("Invoice No. to follow; Permit Number pending; Invoice # INV-7")]
         == ["Invoice INV-7"], "invoice and permit numbers need a digit"),
        ([m[1] for m in signals.find_docrefs("Transmittal No. 02 41 00-12.0; TRANSMITTAL NO. 33 05 00_4.1; "
                                             "Submittal 03 30 00; Transmittal No. 15")]
         == ["Submittal 033000", "Transmittal 024100-12", "Transmittal 330500-4.1", "Transmittal 15"],
         "a spec-section number written with spaces is read whole ('Transmittal No. 02 41 00-12.0')"),
        (version_rank("Report_final.pdf") == (3, 0) and base_name("Plan_2026-01-05_draft.pdf") == "plan",
         "underscores don't hide 'final', 'draft' or a date"),
        (version_rank("Elm Street Final Grade Survey Map.pdf") == (1, 0)
         and version_rank("Final Inspection Report.pdf") == (1, 0)
         and version_rank("Final Report.pdf") == version_rank("Report FINAL.pdf") == (3, 0)
         and version_rank("Final Grade Survey FINAL.pdf") == (3, 0),
         "'final' before a kind of work ('Final Grade Survey') isn't a final version"),
        # The smallest fingerprint of this sample is the same number on every run and every computer.
        (min(_sketch(sample)) == 1695958785149, "version fingerprints are the same on every run"),
        (decode_text("Café ñandú".encode("utf-8")[:-1]) == "Café ñand", "a UTF-8 text cut mid-character stays UTF-8"),
        (numbered("image001.png", 2) == "image001 (2).png", "same-named attachments are numbered"),
        (grouped(["T-101 Signed form.pdf", "T-102 Signed form.pdf"]) == [],
         "filled-in forms with different numbers aren't versions of each other"),
        (grouped(daily) == [], "a daily report's different days aren't versions of each other"),
        (grouped(["Drainage Report v2.docx", "Drainage Report FINAL.pdf"])
         == [["Drainage Report FINAL.pdf", "Drainage Report v2.docx"]], "a report's v2 and FINAL are versions"),
        (grouped(["Sections 450.pdf", "Sections 460.pdf", "Sections 450 rev 2.pdf"])
         == [["Sections 450 rev 2.pdf", "Sections 450.pdf"]], "only the same station's sections are versions"),
        (grouped(["Sections.pdf", "Sections 450.pdf", "Sections 460.pdf"]) == [["Sections 450.pdf", "Sections.pdf"]],
         "a file without a number in its name doesn't join two numbered sheets into one group"),
        (grouped(["Border Sheet.dwg", "Asbuilt 424-450.dwg"]) == []
         and grouped(["Elm June Quantities.docx", "Elm July Quantities.docx"]) == []
         and grouped(["plot.log", "Old\\plot.log"]) == [],
         "names with no word in common, another month's issue, or a log aren't versions"),
        (one_of(["CAD\\base.dwg", "CAD\\backups\\base.dwg", "CAD\\Old\\base.dwg"], {})[0] == "CAD\\base.dwg",
         "a reference matching a file and its backup copies is the working file"),
        (one_of(["A\\base.dwg", "B\\base.dwg"], {"a\\base.dwg": "1", "b\\base.dwg": "1"}) is not None
         and one_of(["A\\base.dwg", "B\\base.dwg"], {"a\\base.dwg": "1", "b\\base.dwg": "2"}) is None
         and one_of(["Hold\\base.dwg", "B\\base.dwg"], {}) is None,
         "identical copies settle a reference; different files (or a 'Hold' folder) leave it unclear"),
        (reader_upgraded("noreader", "pointcloud") and reader_upgraded("text", "rinex")
         and not reader_upgraded("text", "unknown") and not reader_upgraded("cad", "ignored")
         and not reader_upgraded("pdf", "pdf"),
         "a file is read again when a newer reader reads its type (not for content-sniffed or skipped files)"),
        (missing_checks.get("Referenced file not found: Gate.dwg") == ("high", ["f1", "f2"]) and len(missing_checks) == 8,
         f"one missing-file check per file name, with every file that needs it ({sorted(missing_checks)})"),
        (missing_checks.get("Referenced file not found: tile_12.jpg", ("",))[0] == "medium"
         and missing_checks.get("Referenced file not found: ortho_7.sid", ("",))[0] == "medium"
         and missing_checks.get("Referenced file not found: Location map.png", ("",))[0] == "high",
         "a missing aerial or raster tile is medium; another missing linked image stays high"),
        (missing_checks.get("Referenced file not found: Grid.dxf", ("",))[0] == "info"
         and missing_checks.get("Referenced file not found: site photo.jpg", ("",))[0] == "medium",
         "a file only ever on someone's own computer (Desktop, Downloads) is one level lower"),
        (missing_checks.get("Referenced file not found: Base.dwg", ("",))[0] == "medium"
         and missing_checks.get("Referenced file not found: dms_deleted.Old Gate.dwg", ("",))[0] == "info",
         "an xref in the sender's ProjectWise is one level lower; one ProjectWise marks deleted is info"),
        (same_document("Transmittal 334100-156.0") == "Transmittal 334100-156"
         and same_document("Transmittal 334100-156.1") == "Transmittal 334100-156.1",
         "'Transmittal 334100-156.0' is the same document as 'Transmittal 334100-156' (one missing-document check)"),
        (signals.clean_person("Parker, Dana J CIV USARMY CESWF (USA)") == "Dana J Parker"
         and signals.clean_person("USACE Jordan Reyes") == "Jordan Reyes"
         and signals.clean_person("ROBIN LEE") == "Robin Lee" and signals.clean_person("Celia Smith") == "Celia Smith"
         and not signals.clean_person("Acme Surveying Inc") and not signals.clean_person("Suite"),
         "government display names, names in capitals, companies and 'Suite' are read right"),
        ([m[1] for m in signals.find_docrefs("base addendum: 412,300 points; tab CO 2026; CO 0; CO 4; RFI 12")]
         == ["RFI 12", "CO 4"], "a quantity, a year or zero after a document word isn't a document number"),
        ([m[1] for m in signals.find_docrefs("NOT INCLUDED IN THIS SUBMITTAL\n7.13' 6.99'; Submittal 3.3.6 Misfires; "
                                             "SUBMITTAL 1.74098; TRANSMITTAL NO. 1/12/2026; Submittal 5.1; "
                                             "Submittal 03.30.00; Transmittal No. 02 41 00 – 58; "
                                             "Submittal 334100-156.1; Transmittal No. 334100-156.0")]
         == ["Submittal 5.1", "Submittal 03.30.00", "Submittal 334100-156.1", "Transmittal 024100-58",
             "Transmittal 334100-156"],
         "an elevation after 'this submittal', a spec paragraph, a measurement or a date isn't a document number; "
         "a spaced section with an en dash keeps its item; a resubmittal's '.1' stays, a first issue's '.0' goes"),
        ([m[1] for m in signals.find_people("AEC_SHEET_INFO / AEC_DRAWER: DANA PARKER")] == ["Dana Parker"],
         "the Corps' A/E/C sheet block names its drawer (AEC_DRAWER)"),
        ([m[0] for m in signals.find_changes("Use 4000 psi instead of 3000. Meetings last no longer than an hour. "
                                             "This supersedes the old spec.")] == ["This supersedes the old spec."]
         and signals.find_changes("Use 4000 psi instead of 3000.", email=True),
         "in a document 'instead of' and 'no longer than' aren't changes; in an email 'instead of' is"),
        ([s.text for s in intel_module.parse_parts([("Sheet Tracker", "| Unnamed: 0 | DO NOT USE | NaN |"),
                                                    ("p.1", "NaN means not a number")])[0]]
         == ["| | DO NOT USE | |", "NaN means not a number"],
         "a spreadsheet's empty cells read as blank, not 'NaN' (also in text stored before)"),
        (dwgsections._decompress(bytes([0]) + bytes(156) + bytes([202]) + bytes(range(256)) * 156 + bytes(64)
                                 + bytes([0x19, 0, 0, 0x11]), 40_003)[-3:] == (bytes(range(256)) * 157)[7232:7235],
         "a DWG page's back-reference more than 32 KB back is read (bit 3 of codes 0x18-0x1F)"),
        (dwg_pages_read(), "a drawing no converter can read keeps its properties, read from its pages (partial)"),
        (logon_task_ok(), "the sign-in task starts after a delay, at below-normal priority, one at a time, with no time limit"),
        (sections_ok(), "section views: offsets and elevations from the grid labels (the corner '0' is an elevation label), "
                        "annotations placed in their view, repeats summed up with both sides of a symmetric leader"),
        (run_lock_ok(), "one run per job: a live run's lock is refused, a crashed run's lock is taken over (also once its "
                         "process id is used again), a lock being written is waited for, a new job's folder is made"),
        (intel_module.drawing_label("UPDATED ALIGNMENT | STA: 12+40.50 | OFF: 0.000")
         and intel_module.drawing_label("Revised Ditch Alignment: 5+00")
         and not intel_module.drawing_label("Revised grades per RFI 12 at MH-3, see sheet C-104."),
         "a drawing's labels (point and station labels, an alignment's name) aren't requirement changes"),
        (intel_module._name_from_address("jordan.reyes@example.mil") == "Jordan Reyes"
         and intel_module._name_from_address("jsmith@example.com") == ""
         and intel_module._group_address("fieldeveryone1-22@example.com"),
         "a person known only by an address gets the name it spells; a group inbox isn't a person"),
        (not signals.clean_person("Field Office User") and not signals.clean_person("opus")
         and signals.clean_person("Robin") == "Robin" and intel_module._automated_address("no-reply.pp@example.com")
         and not intel_module._automated_address("info@leesurvey.com")
         and not intel_module._resolve_people([("Survey Processing", "no-reply.pp@example.com", "f1", True)]),
         "a computer's account ('... User'), a program's lower-case name and a noreply sender aren't people"),
        ("Transmittal 334100-105" in numbered_document("334100-105.0_Signed 1180.pdf")
         and "Transmittal 334100-16" in numbered_document("33 41 00-16 response.pdf")
         and not numbered_document("1234-24-05-10.zip") and not numbered_document("Plan 334100-105.pdf"),
         "a file named by a spec-section number alone is that transmittal's (or submittal's) document"),
    ]
    print(f"\n{'Result':6} Detectors and helpers")
    for ok, label in cases:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in cases)


def ended_pid() -> int:
    """The id of a process that has ended: a made-up one like 999999 can name a live process, since Windows ignores an
    id's lowest two bits."""
    import subprocess

    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    return done.pid


def snapshot(folder: Path) -> dict:
    """Every file under `folder`: {relative path: (size, modification time in ns, sha256)}."""
    out = {}
    root = long_path(folder)
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            full = os.path.join(dirpath, name)
            st = os.stat(full)
            with open(full, "rb") as f:
                out[os.path.relpath(full, root)] = (st.st_size, st.st_mtime_ns, hashlib.sha256(f.read()).hexdigest())
    return out


def check_readers() -> bool:
    """The Markdown-first readers: which reader read each kind, and what they find in the files of build_readers."""
    store = Store(DB)
    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    def row(fragment: str):
        """The files row whose path ends with `fragment`, or None."""
        return next((r for r in store.query("SELECT * FROM files") if r["path"].endswith(fragment)), None)

    def text(fragment: str) -> str:
        """The stored text of the file whose path ends with `fragment` ("" when there is none)."""
        r = row(fragment)
        return store.full_text(r["id"]) if r else ""

    try:
        readers = {r["path"]: r["reader"] for r in store.query("SELECT path, reader FROM files")}
        for fragment, reader in (("Documents\\minutes.rtf", "pandoc"), ("Documents\\minutes.odt", "pandoc"),
                                 ("Documents\\budget.xlsx", "pandas"), ("scanned letter.pdf", "pdfplumber"),
                                 ("Drawings\\floorplan.dwg", "ezdxf"), ("Readers\\title sheet.dxf", "ezdxf"),
                                 ("Readers\\deck.pptx", "markitdown"), ("Readers\\old deck.ppt", "markitdown"),
                                 ("Readers\\EG surface.xml", "landxml"),
                                 ("Readers\\survey.jxl", "jobxml"), ("Readers\\stakeout.txt", "points")):
            got = next((v for k, v in readers.items() if k.endswith(fragment)), None)
            if got is None and fragment.endswith("floorplan.dwg"):
                got = next((v for k, v in readers.items() if k.endswith("CAD\\Base.dwg")), None)  # its identical copy
            if fragment.endswith(".dwg") and tools.available("oda"):
                reader = "oda+ezdxf"   # a DWG is converted with ODA File Converter when it is installed
            expect(got == reader, f"{fragment} is read by {reader} ({got})")
        sheet = row("title sheet.dxf")
        props = store.props(sheet["id"]) if sheet else {}
        expect(props.get("title_block.sheet") == "C-104" and props.get("title_block.revision") == "2",
               f"a drawing's title block becomes details ({ {k: v for k, v in props.items() if 'title' in k} })")
        refs = store.query("SELECT kind, normalized FROM refs WHERE file_id = ?", (sheet["id"],)) if sheet else []
        expect(any(r["kind"] == "xref" and r["normalized"].endswith("Topo.dwg") for r in refs)
               and any(r["kind"] == "linked image" for r in refs), "a drawing's xref and linked image are references")
        expect("MH-3 RIM 712.40" in text("title sheet.dxf") and "Layout C-104" in [label for label, _ in
               store.get_text(sheet["id"])], "drawing text is stored per layout")
        tracked = text("tracked.docx")
        expect("{.insertion" in tracked and "{.deletion" in tracked and "R. Lee" in tracked,
               "tracked changes are kept, with who made them")
        expect("12+00 to 18+75" in text("EG surface.xml") and "MH-3" in text("EG surface.xml")
               and "| P-1 | CB-12 | MH-3 | 36" in text("EG surface.xml") and "out 704.15" in text("EG surface.xml"),
               "LandXML: alignment stations, structures with inverts, pipes with sizes")
        jxl = text("survey.jxl")
        expect("| 103 | 5020.00 | 2005.00 | 705.00 | EP |" in jxl and "R12i" in jxl, "JobXML: points and instruments")
        points = store.props(row("stakeout.txt")["id"])
        expect(points.get("points.count") == "6", f"a point file is recognised and summarised ({points.get('points.count')})")
        pdf = row("Documents\\minutes.pdf") or row("minutes copy.pdf")
        labels = [label for label, _ in store.get_text(pdf["id"])] if pdf else []
        expect("p.1" in labels, f"PDF text is stored page by page ({labels[:3]})")
        stats = projectdb.text_stats(store.db)
        expect(stats["ratio"] > 1, f"text is stored compressed ({stats['raw_bytes']:,} bytes -> {stats['stored_bytes']:,}, "
                                   f"{stats['ratio']}x)")
    finally:
        store.close()
    # Page-by-page OCR stops at its time limit: the scanned letter, with PdfCraft's OCR giving nothing and no time left.
    from analyzer import readers
    from analyzer.job import Job

    # Read from a temporary copy, as the pipeline does: programs are never given a path in the job folder.
    (HOME / "ocr-limit").mkdir(parents=True, exist_ok=True)
    scan = HOME / "ocr-limit" / "scanned letter.pdf"
    shutil.copyfile(SRC / "Documents" / "scanned letter.pdf", scan)
    saved_ocr, saved_budget = readers._ocr_pdfcraft, readers.OCR_BUDGET_SECONDS
    readers._ocr_pdfcraft, readers.OCR_BUDGET_SECONDS = (lambda job, path, pages: []), -1
    try:
        job = Job(id="0" * 16, path=scan.name, name=scan.name, ext=".pdf", kind="pdf", local=scan,
                  tmp=HOME / "ocr-limit" / "tmp", depth=0)
        readers._read_pdf(job, scan)
    finally:
        readers._ocr_pdfcraft, readers.OCR_BUDGET_SECONDS = saved_ocr, saved_budget
        shutil.rmtree(HOME / "ocr-limit", ignore_errors=True)
    expect(job.facts.get("pdf_ocr", {}).get("pages_not_read") == 1
           and any("time limit" in s for s in job.summary),
           f"page-by-page OCR stops at its time limit, and says how many pages it left ({job.summary})")
    print(f"\n{'Result':6} Readers")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


USER_DIR = projectdb.user_knowledge_dir(DB)
# The user's own documents for the job. "Dana Whitfield" and 2026-03-15 appear only here, so the job's people and
# timeline must not show them; "classroom" and "setback" are the words searched for.
USER_DOCS = {
    "Proposal guidelines": ["Proposal guidelines for county drainage work, issued 2026-03-15 by Dana Whitfield.",
                            "Every proposal shows two culvert alternatives and a 20 ft setback from the right of way."],
}
USER_TEXT = {"Building types\\School requirements.md": "# Schools\n\nEach classroom wing needs its own storm inlet.\n",
             "Old checklist.txt": "Superseded checklist, to be removed by the user.\n"}


def check_user_knowledge() -> bool:
    """The job's User Knowledge folder: read into the database (Word, PDF, Markdown), searchable, kept out of the
    job's people and timeline and job-folder counts, only read, and a document the user removes drops out."""
    from analyze import read_user_knowledge
    from analyzer import readonly
    from analyzer.intel import Intel
    from analyzer.links import Linker
    from analyzer.report import write_report

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    (USER_DIR / "Building types").mkdir(parents=True, exist_ok=True)
    for stem, lines in USER_DOCS.items():
        word_doc(USER_DIR, stem, lines, [".docx", ".pdf"])
    for rel, text in USER_TEXT.items():
        (USER_DIR / rel).write_text(text, encoding="utf-8")
    before = snapshot(USER_DIR)
    store = Store(DB)
    try:
        job_before = store.query(f"SELECT COUNT(*) n FROM files WHERE {projectdb.job_files_only()}")[0]["n"]
        summary = read_user_knowledge(store, DB)
        rows = {r["path"]: r for r in store.query(f"SELECT * FROM files WHERE {projectdb.user_files_only()}")}
        u = projectdb.USER_PREFIX
        expect(summary["documents"] == 4 and summary["read"] == 4,
               f"all 4 user-knowledge documents read ({summary['read']} of {summary['documents']}: {summary['not_read']})")
        expect(rows.get(u + "Proposal guidelines.docx", {"reader": None})["reader"] == "pandoc",
               "a Word document in User Knowledge is read like a job file (pandoc)")
        expect(u + "Building types\\School requirements.md" in rows, "subfolders of User Knowledge are read")
        hits = projectdb.search_text(store.db, "classroom")
        expect(any(rows.get(store.query("SELECT path FROM files WHERE id = ?", (h["file_id"],))[0]["path"]) for h in hits),
               "search finds words in user knowledge, under '<user knowledge>\\' paths")
        hits = projectdb.search_text(store.db, "setback")
        expect(len(hits) == 2, f"the Word and the PDF copy of the guidelines are both searchable ({len(hits)} hits)")
        expect(store.query(f"SELECT COUNT(*) n FROM files WHERE {projectdb.job_files_only()}")[0]["n"] == job_before,
               "the job folder's files are untouched by reading user knowledge")
        expect(not store.pending_top_level() and not store.pending_top_level(user_knowledge=True),
               "nothing left pending in either area")
        expect(store.get_meta("user_knowledge_root") == os.path.abspath(USER_DIR) and store.get_meta("user_knowledge_read"),
               "meta records the User Knowledge folder and when it was read")
        expect(store.get_meta("source_root") == str(SRC.resolve()), "the job folder's source_root is unchanged")
        expect(not readonly.changed_files(store, SRC), "the job-folder change check ignores user knowledge")
        url = Linker(store).url(rows[u + "Proposal guidelines.docx"]["id"])
        expect(url and url.endswith("/User%20Knowledge/Proposal%20guidelines.docx"),
               f"report links to a user-knowledge document open it in the User Knowledge folder ({url})")
        expect(not store.query(f"SELECT 1 FROM refs WHERE file_id IN (SELECT id FROM files WHERE "
                               f"{projectdb.user_files_only()})"), "no references are recorded for user knowledge")
        Intel(store).build()
        people = {r["name"].lower() for r in store.query("SELECT name FROM intel_entities")}
        events = store.query("SELECT 1 FROM intel_events WHERE date LIKE '2026-03-15%'")
        expect("dana whitfield" not in people and not events,
               "user knowledge stays out of the job's people and timeline")
        from analyzer.insights import Insights
        from analyzer.people import job_span

        insights = Insights(store)
        insights._load()
        theirs = {r["id"] for r in store.query(f"SELECT id FROM files WHERE {projectdb.user_files_only()}")}
        span = job_span(store)
        with store.lock:
            store.db.execute("UPDATE files SET doc_date = '2027-01-01' WHERE id = ?", (rows[u + "Proposal guidelines.docx"]["id"],))
        expect(theirs and not theirs & set(insights.files) and job_span(store) == span,
               "nor does it count for the story lines, the checks or when the job began")
        store.db.rollback()
        report = write_report(store, REPORTS / "with-user-knowledge").read_text(encoding="utf-8")
        expect("User knowledge (the user's own documents for this job): **4**" in report,
               "REPORT.md counts the user-knowledge documents apart from the job folder")
        refused = False
        try:
            open(USER_DIR / "new.txt", "w")
        except readonly.SourceWriteRefused:
            refused = True
        expect(refused, "writing into the User Knowledge folder is refused while the analyzer runs")
    finally:
        store.close()
    after = snapshot(USER_DIR)
    expect(before == after, "the User Knowledge folder is byte-for-byte unchanged")
    return _user_knowledge_removal(results)


def _user_knowledge_removal(results: list) -> bool:
    """A document the user removed from User Knowledge drops out of the database on the next read. The file is
    removed by a separate Python process, as the user would (this process protects the folder)."""
    import subprocess

    from analyze import read_user_knowledge

    subprocess.run([sys.executable, "-c", "import os, sys; os.remove(sys.argv[1])", str(USER_DIR / "Old checklist.txt")],
                   check=True)
    store = Store(DB)
    try:
        summary = read_user_knowledge(store, DB)
        gone = not store.query("SELECT 1 FROM files WHERE path = ?", (projectdb.USER_PREFIX + "Old checklist.txt",))
        found = projectdb.search_text(store.db, "superseded")
    finally:
        store.close()
    results.append((summary["documents"] == 3 and gone and not found,
                    f"a document removed from User Knowledge is removed from the database ({summary['documents']} left)"))
    print(f"\n{'Result':6} User knowledge")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_shared_folder() -> bool:
    """Which shared folder is used (contract "Where"): the variables first, then Documents\\Project Knowledge, then an
    earlier default as it is; nothing is created or moved."""
    docs = HOME / "documents-test"
    saved = {v: os.environ.pop(v, None) for v in ("PROJECT_KNOWLEDGE_DIR", "CIVIL3D_KNOWLEDGE_DIR")}
    results = []
    try:
        docs.mkdir(parents=True, exist_ok=True)
        results.append((projectdb.shared_root(docs) == docs / "Project Knowledge" and not any(docs.iterdir()),
                        "a new PC gets Documents\\Project Knowledge (not created until a tool writes)"))
        (docs / "Civil3DMcp").mkdir()
        results.append((projectdb.shared_root(docs) == docs / "Civil3DMcp", "the pre-2.2.0 folder is used as it is"))
        (docs / "Civil3DMcp-KnowledgeBase").mkdir()
        results.append((projectdb.shared_root(docs) == docs / "Civil3DMcp-KnowledgeBase",
                        "an existing Civil3DMcp-KnowledgeBase is used as it is, never moved"))
        (docs / "Project Knowledge").mkdir()
        results.append((projectdb.shared_root(docs) == docs / "Project Knowledge",
                        "once renamed to Project Knowledge, that's the one used"))
        os.environ["CIVIL3D_KNOWLEDGE_DIR"] = str(docs / "old-variable")
        results.append((projectdb.shared_root(docs) == docs / "old-variable", "CIVIL3D_KNOWLEDGE_DIR is still honoured"))
        os.environ["PROJECT_KNOWLEDGE_DIR"] = str(docs / "new-variable")
        results.append((projectdb.shared_root(docs) == docs / "new-variable", "PROJECT_KNOWLEDGE_DIR comes first"))
        results.append((sorted(p.name for p in docs.iterdir()) == ["Civil3DMcp", "Civil3DMcp-KnowledgeBase",
                                                                   "Project Knowledge"], "no folder was moved or created"))
    finally:
        for v, value in saved.items():
            os.environ.pop(v, None)
            if value is not None:
                os.environ[v] = value
        shutil.rmtree(docs, ignore_errors=True)
    print(f"\n{'Result':6} Shared folder")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_connector() -> bool:
    """The connector for Claude (analyzer/connector.py): every page of the window is a tool, over MCP's own stdin and
    stdout, with the window's checks and questions; a long job is followed and stopped as a task; calls are answered
    side by side and can be cancelled; the job's own text is never reworded; adding it to Claude touches only its own
    entry. A shared folder, settings folder and tiny job of its own, so it can be run alone:
    python -c "import selftest, sys; sys.exit(not selftest.check_connector())" """
    import subprocess

    from analyzer import actions, connector, pipeline

    home = HOME / "connector"
    shutil.rmtree(home, ignore_errors=True)
    results: list[tuple[bool, str]] = []
    folders = own_settings(home / "settings")

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    def text(answer: dict) -> str:
        """The text of a tool call's answer, as an AI app sees it."""
        return answer["content"][0]["text"]

    try:
        _connector_tools(results)
        _connector_claude(home, results)
        job = _connector_stdio(home, results, text)
        _connector_here(home, job, results, text)
    finally:
        put_settings_back(folders)
    print(f"\n{'Result':6} The connector for Claude")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_plugins() -> bool:
    """Plug-ins (analyzer/plugins.py), with a made-up one: installed as a copy (its checkout's history and Python left
    behind) or linked; its pages join the window, control.py's pages and the connector's "Plug-ins" tool, and run in
    its own Python; one not set up says so; off and on; removed; a damaged one, one wanting a newer analyzer and one
    whose page key is taken add nothing and stop nothing; setting one up is asked first; its connector goes into
    Claude's settings beside the analyzer's, and the waiter keeps several wishes. A settings folder of its own:
    python -c "import selftest, sys; sys.exit(not selftest.check_plugins())" """
    import subprocess
    import tkinter as tk

    from analyzer import actions, connector, plugins, window

    home = HOME / "plugins"
    shutil.rmtree(home, ignore_errors=True)
    results: list[tuple[bool, str]] = []
    saved = (own_settings(home / "settings"), plugins.to_recycle_bin, os.environ.get("PYTHONPATH"))
    recycled: list[Path] = []
    plugins.to_recycle_bin = lambda path: recycled.append(Path(path)) or shutil.rmtree(path)

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    def made_up(where: Path, **change) -> Path:
        """A plug-in folder: a manifest, a module with two pages, and what a checkout has beside it."""
        (where / "elm_plugin").mkdir(parents=True)
        (where / "elm_plugin" / "__init__.py").write_text("", encoding="utf-8")
        (where / "elm_plugin" / "pages.py").write_text(
            "import json, sys\nverb, rest = sys.argv[1], sys.argv[2:]\n"
            "if verb == 'names':\n    print(json.dumps({'choices': [{'value': 'elm', 'label': 'Elm (pipes)'}, "
            "{'value': 'oak', 'label': 'Oak *', 'on': False}], 'note': '* Oak is slow.'}))\n    sys.exit()\n"
            "if verb == 'suggest':\n    print(json.dumps({'tick': ['oak'], 'note': 'Only oak runs here.'}))\n"
            "    sys.exit()\n"
            "print(f'Elm plug-in: {verb} {\" \".join(rest)}'.strip())\n", encoding="utf-8")
        (where / ".git").mkdir()
        (where / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (where / ".venv").mkdir()
        (where / "pyproject.toml").write_text('[project]\nname = "elm-plugin"\ndependencies = [\n  "pywin32>=306",\n  '
                                              '"mcp>=1.27,<2",\n]\n', encoding="utf-8")
        manifest = {"name": "elm-plugin", "title": "Elm Plug-in", "version": "0.1.0", "analyzer": ">=0.3.3",
                    "description": "A made-up plug-in for the self-test.", "python": sys.executable,
                    "pages": [{"key": "elm-hello", "title": "Say hello", "what": "Says hello.",
                               "module": "elm_plugin.pages", "command": "hello", "job": "none",
                               "fields": [{"option": "--name", "label": "Who to greet", "kind": "text"},
                                          {"option": "--tools", "label": "Tools to use", "kind": "ticks",
                                           "choices_from": "names", "suggest_from": "suggest",
                                           "suggest_button": "Check this computer", "more": True}]},
                              {"key": "elm-job", "title": "Elm job page", "what": "Works on the chosen job.",
                               "ai_confirm": "Work on the job?",
                               "module": "elm_plugin.pages", "command": "job", "job": "db"}],
                    "mcp_server": {"name": "elm-plugin", "module": "elm_plugin"},
                    "mail_source": {"module": "elm_plugin.export"}}
        manifest.update(change)
        (where / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
        return where

    try:
        expect(not plugins.installed() and plugins.all_actions() == actions.ACTIONS,
               "with no plug-ins, the pages are the analyzer's own")
        source = made_up(home / "checkout")
        plugin = plugins.install(source)
        copy = plugins.folder() / "elm-plugin"
        expect(plugin.folder == copy and (copy / "elm_plugin" / "pages.py").is_file() and not (copy / ".git").exists()
               and not (copy / ".venv").exists() and not plugin.linked and plugin.ready and not plugin.problem,
               "a plug-in is installed as a copy, leaving its checkout's history and Python behind")
        os.environ["PYTHONPATH"] = str(copy)   # its module, as its own Python would have it installed
        hello = plugins.by_key("elm-hello")
        expect(hello and hello.group == plugins.GROUP and hello.program == (sys.executable, "-m", "elm_plugin.pages")
               and hello in plugins.all_actions() and "elm-hello" not in actions.BY_KEY,
               "its pages join the window's list under Plug-ins, never the analyzer's own contract")
        command = actions.command_line(hello, actions.build_args(hello, {"--name": "Robin Lee"}))
        expect(command[:4] == [sys.executable, "-m", "elm_plugin.pages", "hello"], f"a page runs in its own Python "
                                                                                   f"({command})")
        task = actions.Task(hello.title, command, hello)
        task.start()
        task.process.wait(60)
        said = "".join(task.new_lines())
        expect("Elm plug-in: hello --name=Robin Lee" in said, f"its page runs and says what it says ({said!r})")
        expect(actions.problems(plugins.by_key("elm-job"), {}, None) == ["Choose a job at the top first."],
               "its pages are checked as the window's own are")
        tools_field = hello.fields[1]
        expect(tools_field.kind == "ticks" and tools_field.choices_from == ("names",)
               and plugins.fetch_choices(hello, tools_field) == ([("elm", "Elm (pipes)", True),
                                                                   ("oak", "Oak *", False)], "* Oak is slow.")
               and plugins.fetch_suggestion(hello, tools_field) == (["oak"], "Only oak runs here."),
               "a ticks field's choices come from the plug-in's own command (value, label, ticked at first, a note), "
               "and so does what its button suggests")
        expect(actions.build_args(hello, {"--tools": "elm\noak"}) == ["hello", "--tools=elm,oak"]
               and actions.build_args(hello, {"--tools": ""}) == ["hello"]
               and actions.problems(hello, {"--tools": actions.NONE_TICKED}) == ["Tools to use: tick at least one."]
               and "names separated by commas" in connector._kind_words(tools_field),
               "the ones ticked go to the command separated by commas, nothing given leaves it to the command, none ticked is refused")
        expect(plugins.by_key("elm-job").ai_confirm == "Work on the job?" and not plugins.by_key("elm-job").confirm
               and "asks the person first" in connector.describe(plugins.by_key("elm-job")),
               "a plug-in page's ai_confirm is asked of an AI only, as the window's own pages' is")
        expect(plugins.all_groups() == actions.GROUPS, "a plug-in without a section of its own adds no section")
        tools_ = {t["name"]: t for t in connector.tool_list()}
        enum = tools_["analyzer_plugins"]["inputSchema"]["properties"]["action"]["enum"]
        expect("elm-hello" in enum and "plugin-install" in enum and "Say hello" in tools_["analyzer_plugins"]["description"],
               "the connector's Plug-ins tool has the plug-in's pages and the analyzer's own")
        answer = connector.Connector().call("analyzer_plugins", {"action": "elm-hello", "values": {"name": "Dana"}})
        expect(not answer["isError"] and "Elm plug-in: hello --name=Dana" in answer["content"][0]["text"],
               f"Claude runs a plug-in's page through the connector ({answer['content'][0]['text'][-80:]})")
        expect(plugins.with_capability("mail_source").name == "elm-plugin", "a plug-in offering Outlook mail is found")
        entry = plugins.mcp_entry(plugin)
        expect(entry["command"] == sys.executable and entry["args"] == ["-m", "elm_plugin"]
               and entry["env"].get("SystemRoot"), "its connector starts in its own Python, with Windows' settings")

        # Off, on, not set up.
        plugins.set_enabled("elm-plugin", False)
        expect(not plugins.by_key("elm-hello") and plugins.with_capability("mail_source") is None,
               "turned off, its pages and its mail go")
        plugins.set_enabled("Elm Plug-in", True)
        expect(plugins.by_key("elm-hello") is not None, "turned on (found by its title too), they come back")
        manifest = json.loads((copy / "plugin.json").read_text(encoding="utf-8"))
        manifest["python"] = ".venv/Scripts/python.exe"
        (copy / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
        unready = plugins.find("elm-plugin")
        expect(not unready.ready and "isn't set up" in " ".join(actions.problems(plugins.by_key("elm-hello"), {}))
               and plugins.packages_wanted(unready) == ["pywin32>=306", "mcp>=1.27,<2"],
               "one not set up says so on its pages, and names the packages setting it up would install")
        steps = plugins.setup_commands(unready)
        expect(steps[0][1:3] == ["-m", "venv"] and steps[1][-2:] == ["-e", "."] and "pip" in steps[1],
               "setting it up makes its own Python, then installs it with its packages")
        cli = subprocess.run([sys.executable, "analyze.py", "plugins", "setup", "elm-plugin"], capture_output=True,
                             text=True, stdin=subprocess.DEVNULL, cwd=Path(__file__).parent,
                             env=dict(os.environ, PROJECT_ANALYZER_SETTINGS=str(actions.SETTINGS_FOLDER)))
        expect(cli.returncode == 1 and ("pywin32" in cli.stdout or "packaged app" in cli.stdout)
               and not (copy / ".venv" / "Scripts").exists(),
               f"setting up asks first: with nobody to say yes, nothing is downloaded ({cli.stdout[-120:]!r})")
        listing = subprocess.run([sys.executable, "analyze.py", "plugins", "list"], capture_output=True, text=True,
                                 cwd=Path(__file__).parent,
                                 env=dict(os.environ, PROJECT_ANALYZER_SETTINGS=str(actions.SETTINGS_FOLDER)))
        expect("elm-plugin  Elm Plug-in 0.1.0  [not set up]" in listing.stdout and "page: Say hello" in listing.stdout,
               f"`plugins list` says what each is and what's left to do ({listing.stdout[:160]!r})")
        manifest["python"] = sys.executable
        (copy / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")

        # A section of its own in the window's list.
        (copy / "plugin.json").write_text(json.dumps({**manifest, "section": "Elm Tools"}), encoding="utf-8")
        groups = plugins.all_groups()
        hello = plugins.by_key("elm-hello")
        tools_ = {t["name"]: t for t in connector.tool_list()}
        expect(hello.group == "Elm Tools" and groups[-2:] == ("Elm Tools", plugins.GROUP)
               and "elm-hello" in tools_["analyzer_plugins"]["inputSchema"]["properties"]["action"]["enum"]
               and len(tools_) == len({t["name"] for t in connector.tool_list()}),
               f"a plug-in's own section comes before Plug-ins, its pages in it, and in the connector's Plug-ins tool "
               f"({groups[-3:]})")
        wrong_kind = json.loads(json.dumps(manifest))
        wrong_kind["pages"][0]["fields"][0]["choices_from"] = "names"
        (copy / "plugin.json").write_text(json.dumps(wrong_kind), encoding="utf-8")
        expect("choices_from" in plugins.find("elm-plugin").problem,
               "choices_from on a field that isn't ticks is refused")
        (copy / "plugin.json").write_text(json.dumps({**manifest, "section": "Outlook"}), encoding="utf-8")
        taken = plugins.find("elm-plugin")
        expect(taken.problem and "section" in taken.problem and plugins.all_groups() == actions.GROUPS,
               f"a section named like one of the window's is refused, and adds nothing ({taken.problem[:80]})")
        (copy / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")

        # Ones that add nothing and stop nothing.
        try:
            plugins.install(made_up(home / "too new", name="elm-new", analyzer=">=99.0"))
            newer = "installed"
        except plugins.PluginError as error:
            newer = str(error)
        expect("needs Project Analyzer >=99.0" in newer, f"one needing a newer analyzer isn't installed ({newer})")
        clash = made_up(home / "clash", name="elm-clash", pages=[{"key": "search", "title": "Mine", "module": "m",
                                                                    "command": "go"}])
        plugins.install(clash, link=True)
        damaged = made_up(home / "damaged", name="elm-damaged")
        plugins.install(damaged, link=True)
        (damaged / "plugin.json").write_text("{not json", encoding="utf-8")
        state = {p.name: p for p in plugins.installed()}
        expect("same key" in state["elm-clash"].problem and "can't be read" in state["elm-damaged"].problem
               and plugins.by_key("search") is actions.BY_KEY["search"] and plugins.by_key("elm-hello"),
               "a damaged plug-in, or one whose page key is taken, is listed with what's wrong and adds nothing")
        expect(state["elm-clash"].linked and state["elm-clash"].folder == clash.resolve(),
               "a developer's checkout can be used where it is")
        tool_names = [t["name"] for t in connector.tool_list()]
        expect("analyzer_plugins" in tool_names, "the connector still starts beside them")

        # The window: the plug-in's pages under Plug-ins, and the Plug-ins page.
        try:
            root = tk.Tk()
        except tk.TclError:
            root = None
        if root is not None:
            root.withdraw()
            app = window.App(root)
            listed = [key for key in app.keys if key]
            page = app.page("plugins")
            page.refresh()
            root.update()
            shown = " ".join(str(w.cget("text")) for w in _all_widgets(page.top.inside) if isinstance(w, tk.Label))
            expect("elm-hello" in listed and "plugins" in listed and "plugin-install" not in listed,
                   "the window lists the Plug-ins page and the plug-in's pages; managing them is the page's buttons")
            expect("Elm Plug-in 0.1.0" in shown and "Can't be used" in shown,
                   "the Plug-ins page shows each plug-in, and what's wrong with one that can't be used")
            hello_page = app.page("elm-hello")
            boxes = hello_page.inputs["--tools"]
            waited = time.monotonic()
            while not boxes.boxes and time.monotonic() - waited < 60:
                root.update()
                time.sleep(0.05)
            labels = [box.cget("text") for box in boxes.boxes.values()]
            note = boxes.note.cget("text")
            as_at_first = hello_page.values()["--tools"]
            boxes.boxes["oak"].toggle()
            both = hello_page.values()["--tools"]
            boxes.boxes["elm"].toggle()
            one = hello_page.values()["--tools"]
            boxes.boxes["oak"].toggle()
            none = hello_page.values()["--tools"]
            hello_page.fill("--tools", "oak")
            filled = hello_page.values()["--tools"]
            hello_page.clear_fields()
            cleared = hello_page.values()["--tools"], boxes.boxes["oak"].get()
            expect(labels == ["[x] Elm (pipes)", "[ ] Oak *"] and note == "* Oak is slow." and as_at_first == ""
                   and both == "elm,oak" and one == "oak" and none == actions.NONE_TICKED and filled == "oak"
                   and cleared == ("", False),
                   f"the window shows a tick box for each, ticked as the plug-in says at first (then nothing is "
                   f"passed), with its note; the ticked ones are passed once changed ({labels}, {note!r}, "
                   f"{as_at_first!r}, {both!r}, {one!r}, {none!r}, {filled!r}, {cleared})")
            boxes.suggest_button.invoke()
            waited = time.monotonic()
            while boxes.said.cget("text") in ("", "Looking at this computer...") and time.monotonic() - waited < 60:
                root.update()
                time.sleep(0.05)
            expect(boxes.suggest_button.label.cget("text") == "CHECK THIS COMPUTER"
                   and hello_page.values()["--tools"] == "oak" and boxes.said.cget("text") == "Only oak runs here.",
                   f"its button ticks what the plug-in suggests, and only that, and says why "
                   f"({hello_page.values()['--tools']!r}, {boxes.said.cget('text')!r})")
            app.closed = True
            for scheduled in app.after_ids.values():
                root.after_cancel(scheduled)
            if app.link:
                app.link.close()
            root.destroy()

        # Claude: its connector beside the analyzer's, and the waiter keeping several wishes.
        claude = home / "claude"
        claude.mkdir()
        code = claude / ".claude.json"
        code.write_text(json.dumps({"mcpServers": {"project-analyzer": {"command": "x"}}}), encoding="utf-8")
        said = connector.change_claude(desktop=[], code=code, name="elm-plugin", wanted=entry)
        servers = json.loads(code.read_text(encoding="utf-8"))["mcpServers"]
        expect(servers.get("elm-plugin", {}).get("args") == ["-m", "elm_plugin"] and servers["project-analyzer"] ==
               {"command": "x"} and not connector.changes_failed(said),
               "a plug-in's connector goes into Claude's settings under its own name, beside the analyzer's")
        files = (connector.CHANGE_FILE, connector.CHANGE_LOG, connector.PID_FILE)
        try:
            connector.CHANGE_FILE = claude / "wishes.json"
            word = connector._wish_word(False, "elm-plugin", entry)
            connector._keep_wish(*connector._read_wish(word)[:2], entry)
            connector._keep_wish("project-analyzer", True, None)
            wishes = connector._wishes()
        finally:
            connector.CHANGE_FILE, connector.CHANGE_LOG, connector.PID_FILE = files
        expect(connector._read_wish(word) == ("elm-plugin", False, entry) and set(wishes) == {"elm-plugin",
                                                                                              "project-analyzer"}
               and wishes["project-analyzer"]["remove"],
               "the waiter carries a plug-in's wish on its command line, and keeps each connector's newest")

        # Removed: its copy to the Recycle Bin; a linked checkout only forgotten.
        plugins.remove("elm-plugin")
        plugins.remove("elm-clash")
        expect(recycled == [copy] and clash.exists() and not plugins.by_key("elm-hello")
               and [p.name for p in plugins.installed()] == ["elm-damaged"],
               "removing sends a copy to the Recycle Bin, and only forgets a linked checkout")
    finally:
        put_settings_back(saved[0])
        plugins.to_recycle_bin = saved[1]
        if saved[2] is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = saved[2]
    print(f"\n{'Result':6} Plug-ins")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def _all_widgets(widget) -> list:
    """Every widget inside `widget`, at any depth."""
    found = []
    for child in widget.winfo_children():
        found.append(child)
        found += _all_widgets(child)
    return found


def _connector_tools(results: list) -> None:
    """check_connector: the tools are the window's pages and say what each field takes; the words."""
    from analyzer import actions, connector

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    listed = connector.tool_list()
    names = [tool["name"] for tool in listed]
    pages = {key for tool in listed for key in tool["inputSchema"]["properties"].get("action", {}).get("enum", [])}
    expect(pages == {a.key for a in actions.ACTIONS if a.group}, "every page of the window is an action of a tool")
    described = all(f"{connector.field_name(field)} (" in tool["description"]
                    or f"also, as above: " in tool["description"] and connector.field_name(field) in tool["description"]
                    for tool in listed for action in actions.ACTIONS
                    if action.group and connector.TOOLS_OF_GROUPS[action.group] == tool["name"] for field in action.fields)
    expect(described, "every field of every page is described, by the name it's passed as")
    reading = next(tool for tool in listed if tool["name"] == "analyzer_read_job")["description"]
    expect(reading.count("    workers (") == 1 and "also, as above:" in reading and len(reading) < 7000,
           f"options several pages share are written out once ({len(reading)} characters)")
    expect(len(names) == len(set(names)) and {"analyzer_jobs", "analyzer_task", "analyzer_pick"} <= set(names),
           f"the tools ({names})")
    words = connector.ai_words("Run `analyze.py update --project X`, then `kb.py search` or add --moved.")
    expect(words == 'Run analyzer_read_job "update", then analyzer_find "search" or add `moved` in values.',
           f"messages name the connector's actions and values, not the command line ({words})")
    prose = "The culvert--and the swale--must be cleaned; see Note 3--typ. and --verbatim."
    expect(connector.ai_words(prose) == prose, "words that only look like options, in a document's text, stay as they are")
    unnamed = [f"{s} {c}" for s, c in {(a.script, a.command) for a in actions.ACTIONS if a.group}
               if ".py" in connector.ai_words(f"`{s}.py {c}`")]
    expect(not unnamed, f"every command a message can name has its place in the connector ({unnamed})")
    fill = connector._labels_as_names(actions.BY_KEY["read"], "Fill in: The job folder. Or stop it with the Stop "
                                                              "button below.")
    expect(fill == "Fill in: `source`. Or stop it with analyzer_task stop.",
           f"a refusal names the fields as the AI passes them ({fill})")
    from analyzer import projectdb

    paths = (r"C:\Jobs\Elm St #2\elm.db", r"\\server\share\projects\elm 1%.db", "relative.db")
    expect(all(actions._readonly_uri(p) == projectdb.readonly_uri(p) for p in paths),
           "the window opens a database at the same address as everything else")


def _connector_claude(home: Path, results: list) -> None:
    """check_connector: adding it to Claude, and the waiter that does it once Claude has quit."""
    from analyzer import actions, connector

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    claude = home / "claude"
    (claude / "app").mkdir(parents=True)
    code = claude / ".claude.json"
    original = json.dumps({"mcpServers": {"civil3d-mcp": {"command": "node"}}, "projects": {"x": 1}})
    code.write_text(original, encoding="utf-8")
    app = claude / "app" / "claude_desktop_config.json"
    said = connector.change_claude(desktop=[app], code=code)
    data, made = json.loads(code.read_text(encoding="utf-8")), json.loads(app.read_text(encoding="utf-8"))
    expect(data["mcpServers"]["project-analyzer"]["args"] == [str(actions.REPO / "connector.py")]
           and data["mcpServers"]["civil3d-mcp"] == {"command": "node"} and data["projects"] == {"x": 1}
           and made["mcpServers"]["project-analyzer"]["command"].lower().endswith("python.exe")
           and not connector.changes_failed(said),
           f"it's added to Claude Code and the Claude app, and nothing else changes ({said})")
    backup = code.with_name(".claude.json.before-project-analyzer.bak")
    expect(backup.is_file(), "the settings file is backed up first")
    again = connector.change_claude(desktop=[app], code=code)
    expect(all("already there" in line for line in again), f"adding it twice changes nothing ({again})")
    broken = claude / "app" / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    listing = claude / "app" / "listing.json"
    listing.write_text("[1, 2]", encoding="utf-8")
    odd = claude / "app" / "odd.json"
    odd.write_text(json.dumps({"mcpServers": ["a list"]}), encoding="utf-8")
    said = connector.change_claude(desktop=[broken, listing, odd], code=claude / "none.json")
    expect(broken.read_text(encoding="utf-8") == "{not json" and listing.read_text(encoding="utf-8") == "[1, 2]"
           and "a list" in odd.read_text(encoding="utf-8") and all(line.startswith("Left ") for line in said)
           and connector.changes_failed(said) and not (claude / "none.json").exists(),
           f"a settings file that isn't laid out as settings is left alone, and says so; Claude Code isn't set up "
           f"where it isn't installed ({said})")
    connector.change_claude(remove=True, desktop=[app], code=code)
    data = json.loads(code.read_text(encoding="utf-8"))
    expect("project-analyzer" not in data["mcpServers"] and "civil3d-mcp" in data["mcpServers"]
           and "project-analyzer" not in json.loads(app.read_text(encoding="utf-8"))["mcpServers"],
           "it's taken away again, and the other connectors stay")
    expect(backup.read_text(encoding="utf-8") == original, "the backup still holds the file as it was before any change")
    expect(connector.change_claude(desktop=[], code=claude / "none.json")[0].startswith("Neither"),
           "with no Claude on the computer, it says so")
    # The waiter, while Claude is open: it gets its wish on its command line (a file written from inside the Claude
    # app would be in the app's private AppData), the newest wish wins, a second waiter leaves it to the first, and a
    # waiter that's gone (a restart) is taken over whatever process has its id now.
    saved = (connector.CHANGE_FILE, connector.CHANGE_LOG, connector.PID_FILE, connector.claude_open,
             connector.change_claude)
    made: list[bool] = []
    try:
        connector.CHANGE_FILE, connector.CHANGE_LOG, connector.PID_FILE = (
            claude / "settings" / "c.json", claude / "settings" / "c.log", claude / "settings" / "c.pid")
        connector.claude_open = lambda: False
        connector.change_claude = lambda remove=False, **_which: made.append(remove) or ["done"]
        connector.PID_FILE.parent.mkdir(parents=True)
        connector.PID_FILE.write_text(str(os.getppid()), encoding="ascii")   # as a waiter already waiting
        second = connector.wait_and_change("remove")
        old = time.time() - connector.WAITER_STALE - 5
        os.utime(connector.PID_FILE, (old, old))   # that waiter's heartbeat stopped
        connector.wait_and_change("add")
        log = connector.CHANGE_LOG.read_text(encoding="utf-8")
        connector.change_claude = lambda remove=False, **_which: 1 / 0
        crashed = connector.wait_and_change("add")
        crash_log = connector.CHANGE_LOG.read_text(encoding="utf-8")
    finally:
        (connector.CHANGE_FILE, connector.CHANGE_LOG, connector.PID_FILE, connector.claude_open,
         connector.change_claude) = saved
    expect(second == 0 and made == [False] and "already waiting" in log and "done" in log,
           f"the waiter makes the newest wish once Claude has quit, and only one waiter does ({made}, {log!r})")
    expect(crashed == 1 and "ZeroDivisionError" in crash_log and not (claude / "settings" / "c.pid").exists(),
           "a waiter that fails says why in its log, though it has no window")


def _connector_stdio(home: Path, results: list, text) -> Path:
    """check_connector: over stdin and stdout, as an AI app starts it, on a job of its own. Returns the job folder."""
    import subprocess

    from analyzer import actions, connector, pipeline

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    job = home / "Elm Street job"
    job.mkdir(parents=True)
    (job / "minutes.txt").write_text("Meeting minutes. Decision: upsize culvert to 36 inch RCP. RFI 12.", encoding="utf-8")
    (job / "notes.txt").write_text("The culvert--and the swale--must be cleaned. Run analyze.py update --moved first.",
                                   encoding="utf-8")
    (job / "one long line.txt").write_text("".join(f"word{i:06d} " for i in range(12_000)), encoding="utf-8")
    from PIL import Image

    Image.new("RGB", (60, 40), (200, 30, 30)).save(job / "site photo.png")
    before = snapshot(job)
    env = dict(os.environ, PROJECT_KNOWLEDGE_DIR=str(home / "shared"), PROJECT_ANALYZER_SETTINGS=str(home / "settings"))
    errors = open(home / "connector-errors.txt", "w", encoding="utf-8")   # read, so a full pipe can't stall it
    server = subprocess.Popen([sys.executable, str(actions.REPO / "connector.py")], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=errors, env=env, text=True, encoding="utf-8")
    sent = [0]

    def send(message) -> None:
        """Write one MCP message (or a raw line) to the connector's stdin, as an AI app does."""
        server.stdin.write((message if isinstance(message, str) else json.dumps(message)) + "\n")
        server.stdin.flush()

    def answer_to(wanted) -> dict:
        """Read the connector's stdout until the answer with this id (notifications in between are skipped)."""
        while True:
            got = json.loads(server.stdout.readline())
            if got.get("id") == wanted:
                return got

    def rpc(method: str, params: dict | None = None) -> dict:
        """Send one request with the next id and wait for its answer."""
        sent[0] += 1
        send({"jsonrpc": "2.0", "id": sent[0], "method": method, "params": params or {}})
        return answer_to(sent[0])

    def call(tool: str, **args) -> dict:
        """Call one connector tool over stdio; its result."""
        return rpc("tools/call", {"name": tool, "arguments": args})["result"]

    try:
        hello = rpc("initialize", {"protocolVersion": "2024-11-05"})["result"]
        expect(hello["protocolVersion"] == "2024-11-05" and hello["serverInfo"]["name"] == "project-analyzer"
               and "only when the person asks" in hello["instructions"], "it starts as an MCP server, with its rules")
        expect(rpc("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == connector.PROTOCOLS[0],
               "an unknown protocol version gets the newest it speaks")
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        expect(len(rpc("tools/list")["result"]["tools"]) == len(connector.tool_list()), "its tools are listed")
        send("{not json")
        bad = json.loads(server.stdout.readline())
        send("[1, 2]")
        batch = json.loads(server.stdout.readline())
        unknown = rpc("no/such")
        expect(bad["error"]["code"] == -32700 and batch["error"]["code"] == -32600 and unknown["error"]["code"] == -32601,
               "a broken line, a batch and an unknown method get MCP's own errors, and it goes on")
        expect("no jobs" in text(call("analyzer_jobs")), "with no jobs yet, it says how to start one")
        made = call("analyzer_read_job", action="new-job", wait=45,
                    values={"project": "Connector Test", "source": str(job), "not-a-copy": True})
        expect(not made["isError"] and "Finished" in text(made), f"it reads a new job ({text(made)[-200:]})")
        expect(re.search(r"Task [0-9a-f]{4}-\d+:", text(made)), "a task's id is this connector's own, not a bare t1")
        expect(snapshot(job) == before, "the job folder is unchanged")
        jobs = json.loads(text(call("analyzer_jobs")))["jobs"]
        expect([j["name"] for j in jobs] == ["Connector Test"] and jobs[0]["folder"] == str(job),
               f"the job is listed with its folder ({jobs})")
        found = call("analyzer_find", action="search", values={"query": "culvert"})
        expect("minutes.txt" in text(found) and not found["isError"], "a quick page is answered at once: a search")
        notes = json.loads(text(call("analyzer_pick", lookup="files", words="notes")))["rows"][0]["value"]
        read = call("analyzer_find", action="read-file", values={"file": notes})
        expect("culvert--and the swale--must" in text(read) and "analyze.py update --moved" in text(read),
               f"a file's text comes back exactly as it was read ({text(read)[-120:]})")
        long_line = json.loads(text(call("analyzer_pick", lookup="files", words="long line")))["rows"][0]["value"]
        page = call("analyzer_find", action="read-file", values={"file": long_line})
        whole = text(page)
        while "(cut here:" in text(page):
            task_id = re.search(r"Task ([0-9a-f]{4}-\d+)", text(page)).group(1)
            upto = int(re.findall(r"from_line=(\d+)", text(page))[-1])
            page = call("analyzer_task", task=task_id, from_line=upto)
            whole += text(page)
        expect("word000000" in whole and "word011999" in whole,
               "a line longer than one answer is paged through to its end, nothing lost")
        wrong = call("analyzer_find", action="search", values={"words": "culvert"})
        expect(wrong["isError"] and "fields: query" in text(wrong), "a field the page hasn't got is refused, naming its own")
        empty = call("analyzer_find", action="search")
        expect(empty["isError"] and "Fill in: `query`" in text(empty),
               f"a required field left empty is refused, by its name ({text(empty)})")
        noaction = call("analyzer_find", action="restore")
        expect(noaction["isError"] and "search" in text(noaction), "an action of another tool is refused, naming its own")
        inside = job / "survey.db"
        sqlite_db = __import__("sqlite3").connect(inside)
        sqlite_db.execute("CREATE TABLE meta(key, value)")
        sqlite_db.execute("INSERT INTO meta VALUES ('schema_version', '1')")
        sqlite_db.commit()
        sqlite_db.close()
        refused = call("analyzer_this_job", action="rename", job=str(inside), values={"name": "X"})
        inside.unlink()
        other = home / "not a job.db"
        __import__("sqlite3").connect(other).close()
        stranger = call("analyzer_this_job", action="progress", job=str(other))
        expect(refused["isError"] and "only ever read" in text(refused) and stranger["isError"]
               and "isn't a Project Analyzer job" in text(stranger),
               "a database among a job's files, or one that isn't a job's, is never taken for a job")
        listing = text(call("analyzer_task"))
        asked = call("analyzer_keep_safe", action="restore", values={"backup": 1})
        expect("confirmed: true" in text(asked) and text(call("analyzer_task")) == listing,
               "a page that asks first starts nothing without the person's yes")
        files = json.loads(text(call("analyzer_pick", lookup="files", words="photo")))["rows"]
        expect(len(files) == 1 and files[0]["shown"] == "site photo.png", f"pick offers the job's files ({files})")
        drawn = call("analyzer_find", action="show", values={"file": files[0]["value"]}, wait=45)
        expect(any(part["type"] == "image" for part in drawn["content"]),
               f"a picture a page makes comes with the answer ({text(drawn)[-160:]})")
        shutil.rmtree(TEMP / "show", ignore_errors=True)   # `show` keeps its last pictures; check_readonly wants none left
        # A long job: answered with a task, followed to its end. A ping is answered while a call waits, and so is
        # another call: the Claude app shares one connector between its chats.
        sent[0] += 1
        long_id = sent[0]
        send({"jsonrpc": "2.0", "id": long_id, "method": "tools/call",
              "params": {"name": "analyzer_read_job", "arguments": {"action": "intel", "job": "connector test", "wait": 3}}})
        send({"jsonrpc": "2.0", "id": "ping", "method": "ping"})
        first = json.loads(server.stdout.readline())
        expect(first["id"] == "ping", "a ping is answered while a tool call is being waited for")
        started = answer_to(long_id)["result"]
        named = re.search(r"Task ([0-9a-f]{4}-\d+)", text(started))
        expect(named, f"a long job is answered with a task to follow ({text(started)[:160]})")
        task_id = named.group(1) if named else "none"
        sent[0] += 1
        slow_id = sent[0]
        send({"jsonrpc": "2.0", "id": slow_id, "method": "tools/call",
              "params": {"name": "analyzer_task", "arguments": {"task": task_id, "wait": 45}}})
        sent[0] += 1
        send({"jsonrpc": "2.0", "id": sent[0], "method": "tools/call", "params": {"name": "analyzer_jobs", "arguments": {}}})
        quick_id = sent[0]
        order = []
        while len(order) < 2:
            got = json.loads(server.stdout.readline())
            if got.get("id") in (slow_id, quick_id):
                order.append(got["id"])
                if got["id"] == slow_id:
                    followed = got["result"]
        expect(order[0] == quick_id or "Finished" in text(followed),
               "a quick call is answered while another waits, side by side")
        expect("Finished" in text(followed), f"a long job is followed to its end ({text(started)[:80]} / {text(followed)[:80]})")
        paged = call("analyzer_task", task=task_id, from_line=1)
        expect("Lines 2 to" in text(paged), "its output can be read from any line")
        db = home / "shared" / "projects" / "connector-test.db"
        lock = pipeline.run_lock_file(db)
        lock.write_text(str(os.getpid()), encoding="ascii")
        clash = call("analyzer_read_job", action="update")
        expect(clash["isError"] and "Another program" in text(clash) and "analyzer_task stop" in text(clash),
               f"a read doesn't start while another program reads the job, and says what to do ({text(clash)[-80:]})")
        going = text(call("analyzer_task", job="Connector Test"))
        expect("being read" in going, f"a read another program started is followed ({going[:80]})")
        lock.unlink()
    finally:
        server.stdin.close()
        try:
            server.wait(30)
        except subprocess.TimeoutExpired:
            server.kill()
        errors.close()
    expect(server.returncode == 0, f"it ends when the AI app closes its input ({server.returncode})")
    return job


def _connector_here(home: Path, job: Path, results: list, text) -> None:
    """check_connector, in this process: stopping, cancelling, a command asked twice, progress, pictures, practices,
    the environment, the run lock and the long jobs of other programs."""
    from analyzer import actions, connector

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    # Stopping, as the window's Stop button: a job that must finish isn't stopped; one that only reads is ended, and
    # says it stopped rather than that something went wrong.
    here = connector.Connector()
    slow = [str(actions.console_python()), "-c", "import time; time.sleep(60)"]
    for key, stops in (("backup", False), ("survey", True)):
        task = actions.Task("Slow", slow, actions.BY_KEY[key])
        task.start()
        here.tasks["t1"] = {"id": "t1", "task": task, "action": actions.BY_KEY[key], "db": None, "started": "now",
                            "command": slow}
        busy = here.call("analyzer_read_job", {"action": "survey", "values": {"source": str(job)}})
        said = text(here.call("analyzer_task", {"task": "t1", "stop": True}))
        time.sleep(1)
        expect(task.running != stops, f"stop on \"{key}\": {said}")
        if key == "backup":
            expect(busy["isError"] and "one long job" in text(busy), "one long job runs at a time")
        else:
            ended = here.call("analyzer_task", {"task": "t1"})
            expect(not ended["isError"] and "Stopped. Nothing read is lost" in text(ended),
                   f"a job stopped by hand says so, not that something went wrong ({text(ended)[:120]})")
        task.stop_now()

    # A long job another window or chat started counts too: one long job at a time on this computer.
    other = actions.Task("Count what's in a folder", slow, actions.BY_KEY["survey"])
    other.start()
    fresh = connector.Connector()
    blocked = fresh.call("analyzer_read_job", {"action": "survey", "values": {"source": str(job)}})
    other.stop_now()
    time.sleep(0.5)
    expect(blocked["isError"] and "another window or a chat" in text(blocked),
           f"a long job started by another program is seen ({text(blocked)[:120]})")
    expect(not actions.long_jobs_going(), "the note of a long job that ended is removed")

    # The same quick command asked again while it runs follows the first; a cancelled wait ends at once.
    here = connector.Connector()
    search = actions.BY_KEY["search"]
    saved_env = os.environ.get("PROJECT_KNOWLEDGE_DIR")
    os.environ["PROJECT_KNOWLEDGE_DIR"] = str(home / "shared")
    running = actions.Task("Search everything", slow, search)
    try:
        db = here.find_job("Connector Test").db
        command = actions.command_line(search, actions.build_args(search, {"query": "culvert"}, db))
        running.start()
        here.tasks["abcd-1"] = {"id": "abcd-1", "task": running, "action": search, "db": db, "started": "now",
                                "command": command}
        again = here.call("analyzer_find", {"action": "search", "job": "Connector Test", "values": {"query": "culvert"},
                                            "wait": 1})
        here.cancel("r9")
        start = time.time()
        cancelled = here.call("analyzer_task", {"task": "abcd-1", "wait": 30}, request_id="r9")
        took = time.time() - start
    finally:
        if saved_env is None:
            os.environ.pop("PROJECT_KNOWLEDGE_DIR", None)
        else:
            os.environ["PROJECT_KNOWLEDGE_DIR"] = saved_env
        running.stop_now()
    expect("abcd-1" in text(again) and len(here.tasks) == 1,
           f"a quick command asked again while it runs follows the first, not a second copy ({text(again)[:80]})")
    expect(took < 5 and "Still running" in text(cancelled), f"a call the app cancelled stops waiting at once ({took:.1f} s)")

    # While a long job is waited for, an app that asked is told how far it has got; the number only goes up.
    told: list[dict] = []
    here = connector.Connector(notify=lambda method, params: told.append(params))
    reading = actions.Task("Read", [str(actions.console_python()), "-c", "import time; print('2026-11-03 10:00:00 INFO "
                                    "progress: 12/48 files (25.0%), 0 found inside them, 0.1 GB read, 1.0 min elapsed, "
                                    "~3.0 min left', flush=True); time.sleep(8)"], actions.BY_KEY["read"])
    reading.start()
    here.tasks["t1"] = {"id": "t1", "task": reading, "action": actions.BY_KEY["read"], "db": None, "started": "now",
                        "command": []}
    answer = here.call("analyzer_task", {"task": "t1", "wait": 5}, progress_token="p1")
    reading.stop_now()
    numbers = [t["progress"] for t in told]
    expect(told and told[-1]["progressToken"] == "p1" and "12 of 48 files" in told[-1]["message"]
           and numbers == sorted(set(numbers)) and "Still running: 12 of 48" in text(answer),
           f"a read's progress reaches the app while it waits, only ever going up ({told[-2:]})")
    told.clear()
    here.call("analyzer_task", {"task": "t1", "wait": 1})
    expect(not told, "an app that didn't ask for progress isn't sent any")

    # A picture too big for an answer is made smaller; one that's small enough goes as it is.
    import random

    from PIL import Image

    noise = Image.frombytes("RGB", (1500, 1500), bytes(random.getrandbits(8) for _ in range(1500 * 1500 * 3)))
    big = home / "big.png"
    noise.save(big)
    block = connector.picture_block(big)
    expect(big.stat().st_size > connector.MOST_PICTURE and block and block["mimeType"] == "image/jpeg"
           and len(block["data"]) * 3 / 4 <= connector.MOST_PICTURE, "a picture too big for an answer is made smaller")

    # The suite's good practices come with the rules, as Civil 3D MCP sends them.
    from analyzer import practices

    saved = os.environ["PROJECT_KNOWLEDGE_DIR"]
    os.environ["PROJECT_KNOWLEDGE_DIR"] = str(home / "shared")
    try:
        plain_rules = connector.instructions()
        practices.add("Storm pipe minimum slope is 0.5%.")
        rules = connector.instructions()
    finally:
        os.environ["PROJECT_KNOWLEDGE_DIR"] = saved
    expect(plain_rules == connector.INSTRUCTIONS and rules.endswith("[practice-1] Storm pipe minimum slope is 0.5%."),
           "the suite's good practices come with its rules")

    # What an AI app leaves out of the environment is put back from Windows' own settings.
    kept = os.environ.pop("OS", None)
    try:
        connector.fill_environment()
        expect(os.environ.get("OS") == "Windows_NT", "a Windows setting an app left out is put back")
    finally:
        if kept is not None:
            os.environ["OS"] = kept

    # The run lock names one process for good: its id and when it started.
    me = os.getpid()
    expect(actions.run_lock_alive([str(me), str(actions.process_started(me))]) and actions.run_lock_alive([str(me)])
           and not actions.run_lock_alive([str(me), str(actions.process_started(me) + 1)])
           and not actions.run_lock_alive(["", "x"]),
           "a run lock counts only for the process that took it, not for one that got its id later")


def check_safety() -> bool:
    """Safety for long runs, on a small job of its own: stopping inside an archive is quick and the next run goes on
    from there; --retry-failed reads failed files again; backups are checked, rotated, copied to a second place and
    restored; a damaged database is never kept as a backup; the limits stop a run and say why."""
    from analyzer import backups, pipeline

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    # Its own job folder and database, away from the main test job (check_readonly looks at those folders).
    src = HOME / "safety-job"
    src.mkdir(parents=True)
    with zipfile.ZipFile(src / "bundle.zip", "w") as z:
        for i in range(6):
            z.writestr(f"note{i}.txt", f"Field note number {i}: grade checked at point {100 + i}.")
    (src / "broken.pdf").write_bytes(b"%PDF-1.4 this is not really a PDF")
    db = HOME / "safety-shared" / "projects" / "safety-test.db"

    def run(stop_after: int | None = None, retry: bool = False,
            reread: dict | None = None) -> tuple[Runner, list[str], list[str]]:
        """One run of the small job; returns the runner, the top-level files processed and the inner files read."""
        store = Store(db, "Safety test")
        runner = Runner(src, store, workers=1, retry=retry, backup_every_hours=0, reread=reread)
        tops, inner = [], []
        process_top, process_child = runner._process_top, runner._process_child_file

        def top(row):
            """Note each top-level file the run reads, then read it as usual."""
            tops.append(row["path"])
            process_top(row)

        def child(c, parent, logical, cid):
            """Note each file read inside another, read it, and stop the run after `stop_after` of them."""
            inner.append(logical.rsplit("::", 1)[-1])
            process_child(c, parent, logical, cid)
            if stop_after and len(inner) >= stop_after:
                runner.stop.set()   # as Ctrl+C does

        runner._process_top, runner._process_child_file = top, child
        runner.run()
        store.close()
        return runner, tops, inner

    try:
        runner, _tops, inner = run(stop_after=2)
        store = Store(db)
        zip_row = store.query("SELECT id, status FROM files WHERE path = 'bundle.zip'")[0]
        done_inside = store.query("SELECT COUNT(*) n FROM files WHERE root_id = ? AND id != ? AND status = 'done'",
                                  (zip_row["id"], zip_row["id"]))[0]["n"]
        store.close()
        expect(runner.interrupted and inner == ["note0.txt", "note1.txt"],
               f"stopping inside an archive stops at its next member, not at its end (read {inner})")
        expect(zip_row["status"] == "running" and done_inside == 2,
               "the archive stays unfinished, with what was read inside it kept")
        runner, tops, inner = run()
        store = Store(db)
        statuses = store.query("SELECT path, status FROM files WHERE root_id = ? ORDER BY path", (zip_row["id"],))
        broken = store.query("SELECT status FROM files WHERE path = 'broken.pdf'")[0]["status"]
        found = projectdb.search_text(store.db, "grade checked")
        store.close()
        expect(tops == ["bundle.zip"] and inner == [f"note{i}.txt" for i in range(2, 6)],
               f"the next run goes on inside the archive, reading only the 4 members left ({inner})")
        expect(all(r["status"] == "done" for r in statuses) and len(statuses) == 7 and len(found) == 6,
               "then the archive and all 6 members are done and searchable")
        expect(broken in ("failed", "partial") and "broken.pdf" not in tops,
               f"a failed file isn't read again by a plain rerun ({broken})")
        _runner, tops, _inner = run(retry=True)
        expect(tops == ["broken.pdf"], f"--retry-failed reads the failed file again, and nothing else ({tops})")
        # --reread KIND: every file of that kind read again though unchanged; once read again, not again.
        _runner, skipped, _inner = run(reread={"archive:section view": projectdb.js_now()})
        store = Store(db)
        zip_id = store.query("SELECT id FROM files WHERE path = 'bundle.zip'")[0]["id"]
        store.db.execute("INSERT INTO props (file_id, key, value) VALUES (?, 'drawing', ?)",
                         (zip_id, '{"civil3d":{"AECC_GRAPH_SECTION_VIEW":3}}'))
        store.commit()
        store.close()
        _runner, picked, _inner = run(reread={"archive:section view": projectdb.js_now()})
        expect(skipped == [] and picked == ["bundle.zip"],
               f"--reread \"KIND:object type\" takes only the files listing it (by name or class) ({skipped}, {picked})")
        _runner, tops, inner = run(reread={"archive": projectdb.js_now()})
        _runner, again, _inner = run(reread={"archive": "2000-01-01T00:00:00.000Z"})
        expect(tops == ["bundle.zip"] and len(inner) == 6 and again == [],
               f"--reread archive reads the archive again and nothing else, and a resumed run doesn't repeat it ({tops}, {again})")

        # Backups: checked, the newest 3 kept, also in a second place; a restore keeps the replaced database.
        far = HOME / "other-drive"
        made = []
        for _ in range(4):
            made.append(backups.make(db, far))
            time.sleep(1.1)   # copies are named by the second
        here, there = backups.copies(db), backups.copies(db, far)
        expect(len(here) == 3 and len(there) == 3 and here[-1] == made[-1]["path"] and not made[-1]["other_error"],
               f"backups: the newest {backups.KEEP} are kept, here and in the second place")
        expect(all(backups.check(p) == "ok" for p in here + there), "every backup passes SQLite's check")
        # The oldest copy open in another program (`restore` checking the backups): the new backup is still made, and
        # the old one goes next time. The error used to end the run.
        with open(here[0], "rb"):
            time.sleep(1.1)
            while_open = backups.make(db)
            held_back = len(backups.copies(db))
        time.sleep(1.1)
        backups.make(db)
        here = backups.copies(db)
        expect(while_open["path"].exists() and held_back == 4 and len(here) == 3,
               f"a backup is made while the oldest one is open, which is deleted next time ({held_back}, {len(here)})")
        store = Store(db)
        store.set_meta("written_after_backup", "yes")
        store.close()
        kept = backups.restore(db, here[-1])
        store = Store(db)
        restored = store.get_meta("written_after_backup") is None and store.get_meta("project_name") == "Safety test"
        store.close()
        expect(restored and kept.exists() and kept.name.startswith("safety-test.db.before-restore-"),
               "restore puts the backup back and keeps the database it replaced beside it")
        # The window opens the database for a moment every few seconds (its log): a restore landing then waits.
        import sqlite3

        time.sleep(1.1)   # the kept database is named by the second
        reader = sqlite3.connect(projectdb.readonly_uri(db), uri=True, check_same_thread=False)
        reader.execute("SELECT count(*) FROM meta").fetchone()
        __import__("threading").Timer(1.0, reader.close).start()   # (this function imports threading further down)
        started = time.time()
        busy = backups.restore(db, here[-1])
        expect(busy.exists() and busy != kept and time.time() - started >= 0.5,
               "a restore waits out a program that has the database open for a moment, instead of failing")
        # Restoring a damaged database (the usual reason), as `analyze.py restore --backup 1` does it.
        import contextlib

        import sqlite3

        import analyze

        con = sqlite3.connect(db)   # everything into the main file first, so the damage isn't covered by the log
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()
        with db.open("r+b") as f:
            f.seek(4096)
            f.write(b"\xff" * 4096 * 6)
        expect(analyze.integrity_problem(db), "(the test database is damaged)")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = analyze.main(["restore", "--db", str(db), "--backup", "1", "--yes"])
        store = Store(db)
        back = store.get_meta("project_name") == "Safety test"
        store.close()
        expect(code == 0 and back and analyze.integrity_problem(db) is None,
               f"restore --yes works on a damaged database ({out.getvalue().strip()[-120:]})")
        # Nobody to answer (a scheduled task, `< NUL`): no question is asked. On Windows NUL says it's a terminal.
        import subprocess

        asked = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import analyze; "
                                "print(analyze.interactive())", str(Path(__file__).resolve().parent)],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout.strip()
        expect(asked == "False", f"with input from NUL, nobody is asked a question ({asked})")
        damaged = HOME / "damaged" / "damaged.db"
        damaged.parent.mkdir()
        damaged.write_bytes(b"this is not a database " * 200)
        try:
            backups.make(damaged)
            refused = False
        except backups.BackupError:
            refused = True
        expect(refused and not backups.copies(damaged), "a damaged database is never kept as a backup")

        # Limits: each one gives a reason, and a run stopped by one says why and is left to resume.
        store = Store(db)
        runner = Runner(src, store, workers=1, backup_every_hours=0)
        saved = pipeline.MIN_FREE_GB, pipeline.MAX_TEMP_GB
        try:
            pipeline.MIN_FREE_GB = 10**7
            low = runner._check_limits()
            pipeline.MIN_FREE_GB, pipeline.MAX_TEMP_GB = saved[0], 0
            (runner.tmp_dir / "big.bin").write_bytes(b"x" * 4096)
            big = runner._check_limits()
        finally:
            pipeline.MIN_FREE_GB, pipeline.MAX_TEMP_GB = saved
        expect(low and "free" in low and big and "temporary folder" in big,
               "the limits notice low disk space and a temporary folder out of bounds")
        expect(runner._check_limits() is None, "and nothing is wrong when nothing is")
        # A killed run's temporary folder is cleared when the next run starts, once its process is gone (another job's
        # run going on at the same time keeps its folder).
        import subprocess

        from analyzer import readonly

        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        base = readonly.temp_base()
        dead, alive = base / f"run-20260101-000000-{gone.pid}", base / f"run-20260101-000000-{os.getpid()}"
        for folder in (dead, alive):
            (folder / "copy").mkdir(parents=True, exist_ok=True)
            (folder / "copy" / "drawing.dwg").write_bytes(b"AC1032")
        new = readonly.temp_root()
        expect(not dead.exists() and alive.exists(),
               "a killed run's temporary folder is cleared at the next start; a live run's is kept")
        # A file a killed run was reading goes to the back of the next run's queue (four slow files cut off again and
        # again kept 130 quick ones from ever being read); one cut off in MAX_INTERRUPTED runs is left out as failed.
        cut_job = HOME / "cut-off-job"
        cut_job.mkdir(exist_ok=True)
        for name in ("a slow scan.txt", "b note.txt", "c note.txt"):
            (cut_job / name).write_text(f"{name}: field note.\n", encoding="utf-8")
        cut_store = Store(HOME / "cut-shared" / "projects" / "cut.db", "Cut off")
        try:
            Runner(cut_job, cut_store, workers=1, backup_every_hours=0).run()
            slow = cut_store.query("SELECT id FROM files WHERE name = 'a slow scan.txt'")[0]["id"]
            orders = []
            for _ in range(pipeline.MAX_INTERRUPTED):
                cut_store.update(slow, status="running")   # as a killed run leaves it
                for name in ("b note.txt", "c note.txt"):
                    cut_store.query("UPDATE files SET status = 'pending' WHERE name = ?", (name,))
                cut_store.commit()
                cut_runner = Runner(cut_job, cut_store, workers=1, backup_every_hours=0)
                order, process = [], cut_runner._process_top
                cut_runner._process_top = lambda row, order=order, process=process: (order.append(row["name"]),
                                                                                     process(row))
                cut_runner.run()
                orders.append(order)
            gave_up = cut_store.query("SELECT status, error FROM files WHERE id = ?", (slow,))[0]
        finally:
            cut_store.close()
        expect(orders[0] == ["b note.txt", "c note.txt", "a slow scan.txt"] and "a slow scan.txt" not in orders[-1]
               and gave_up["status"] == "failed" and "cut off" in (gave_up["error"] or ""),
               f"a file a killed run was reading is read last next time; cut off in {pipeline.MAX_INTERRUPTED} runs, "
               f"it is left out as failed ({orders}, {gave_up['status']})")
        for folder in (alive, new):
            shutil.rmtree(folder, ignore_errors=True)
        now_ = "2030-01-01T00:00:00.000Z"
        store.db.executemany("INSERT INTO files(id, root_id, depth, path, name, ext, kind, status, finished) VALUES "
                             "(?, ?, 1, ?, ?, '.pdf', 'pdf', 'failed', ?)",
                             [(f"{i:016x}", f"{i:016x}", f"fake{i}.pdf", f"fake{i}.pdf", now_) for i in range(200)])
        many = runner._check_limits()
        store.db.execute("DELETE FROM files WHERE finished = ?", (now_,))
        store.commit()
        expect(many and re.search(r"\d+ of the last \d+ files read failed \(mostly pdf", many),
               f"most recent files failing stops the run, saying which kind ({many})")
        runner._stop_if(low)
        runner.run()
        reason = store.get_meta("last_stop_reason") or ""
        store.close()
        expect(runner.interrupted and "free" in reason, "a run stopped by a limit is marked stopped and keeps the reason")
    finally:
        pass

    # `analyze.py stop`: a run notices the request, stops like Ctrl+C, and removes it; an old request is ignored.
    from analyzer.pipeline import stop_request_file

    stop_request_file(db).write_text("stop\n")
    store = Store(db)
    runner = Runner(src, store, workers=1, backup_every_hours=0)
    runner.run()   # an old request, left from before the run started, is cleared and ignored
    old_ignored = not runner.interrupted and not stop_request_file(db).exists()
    runner = Runner(src, store, workers=1, retry=True, backup_every_hours=0)   # retry: broken.pdf is read again
    threading_ = __import__("threading")
    threading_.Timer(1, lambda: stop_request_file(db).write_text("stop\n")).start()
    saved_wait = runner.stop.wait
    runner.stop.wait = lambda timeout=None: saved_wait(min(timeout or 2, 2))   # check every 2 s, not 30
    process = runner._process_top
    runner._process_top = lambda row: (time.sleep(5), process(row))   # slow enough to be stopped
    runner.run()
    store.close()
    expect(old_ignored and runner.interrupted and not stop_request_file(db).exists(),
           "`analyze.py stop` stops a run as Ctrl+C does; an old request doesn't stop the next run")

    # --later: a kind left pending by one run is read by the next one without it.
    later_src = HOME / "later-job"
    later_src.mkdir()
    (later_src / "a.txt").write_text("First note.", encoding="utf-8")
    (later_src / "b.csv").write_text("1,100.0,200.0,10.0,TOE\n", encoding="utf-8")
    later_db = HOME / "later-shared" / "projects" / "later-test.db"
    store = Store(later_db, "Later test")
    Runner(later_src, store, workers=1, backup_every_hours=0, later=("text",)).run()
    held = [r["status"] for r in store.query("SELECT status FROM files ORDER BY path")]
    Runner(later_src, store, workers=1, backup_every_hours=0).run()
    after = [r["status"] for r in store.query("SELECT status FROM files ORDER BY path")]
    store.close()
    expect(held == ["pending", "pending"] and after == ["done", "done"],
           f"--later leaves a kind pending, and the next run reads it ({held} -> {after})")

    # --skip: a folder of the job folder is left out of the walk entirely.
    skip_src = HOME / "skip-job"
    (skip_src / "Office" / "Other jobs").mkdir(parents=True)
    (skip_src / "Office" / "notes.txt").write_text("This job's notes.", encoding="utf-8")
    (skip_src / "Office" / "Other jobs" / "other.txt").write_text("Another job's notes.", encoding="utf-8")
    store = Store(HOME / "skip-shared" / "projects" / "skip-test.db", "Skip test")
    Runner(skip_src, store, workers=1, backup_every_hours=0, skip=("Office/Other jobs",)).run()
    paths = [r["path"] for r in store.query("SELECT path FROM files")]
    store.close()
    expect(paths == ["Office\\notes.txt"], f"--skip leaves a folder out of the job entirely ({paths})")

    # A reader that still holds too much memory after a file is retired with its pool: fresh readers take the next
    # files, nothing is lost or read twice. (Kept, two idle readers held 32 GB each after big drawings.) The limit is
    # set to nothing here, so every reader is retired after its file.
    fresh_src = HOME / "fresh-readers-job"
    fresh_src.mkdir()
    for n in range(6):
        (fresh_src / f"note {n}.txt").write_text(f"Field note {n} about MH-{n}.", encoding="utf-8")
    import logging

    store = Store(HOME / "fresh-shared" / "projects" / "fresh-test.db", "Fresh readers test")
    said_lines: list[str] = []

    class Said(logging.Handler):
        """Keeps the run's log lines, to see what it said."""

        def emit(self, record) -> None:
            said_lines.append(record.getMessage())

    said = Said(logging.INFO)
    logging.getLogger("analyzer").addHandler(said)
    os.environ["PROJECT_ANALYZER_READER_KEEP_GB"] = "0"
    try:
        Runner(fresh_src, store, workers=2, backup_every_hours=0).run()
    finally:
        del os.environ["PROJECT_ANALYZER_READER_KEEP_GB"]
        logging.getLogger("analyzer").removeHandler(said)
    statuses = sorted(r["status"] for r in store.query("SELECT status FROM files"))
    retired = [line for line in said_lines if "fresh reader processes take over" in line]
    store.close()
    expect(statuses == ["done"] * 6 and retired,
           f"a reader holding too much after a file is retired: fresh readers read the rest, every file once "
           f"({statuses}, {len(retired)} times)")
    from analyzer import memory as memory_module

    expect(memory_module.reader_keep_limit() >= 3 * 1024**3, "and a reader may keep a few GB before that (4% of memory)")

    # A file's text and its `done` are saved together, whatever another worker does meanwhile: starting its own file
    # (reset_children) used to save the `done` alone, and a run killed just then lost that text for good.
    import sqlite3

    together = Store(HOME / "together-shared" / "projects" / "together.db", "Together")
    for n, name in enumerate(("a.txt", "b.txt")):
        together.upsert_discovered({"id": f"{n:016x}", "path": name, "name": name, "ext": ".txt", "kind": "text",
                                    "size": 9, "mtime": "2026-01-01", "ctime": "2026-01-01", "status": "pending"})
    together.commit()
    together.put_text("0" * 16, [("", "Rim of MH-3 is 712.40.")])
    together.update("0" * 16, status="done")
    together.reset_children(f"{1:016x}")           # another worker starts its file
    elsewhere = sqlite3.connect(together.path)       # what is on the disk if the run is killed now
    on_disk = (elsewhere.execute("SELECT status FROM files WHERE path = 'a.txt'").fetchone()[0],
               elsewhere.execute("SELECT count(*) FROM text_parts WHERE file_id = ?", ("0" * 16,)).fetchone()[0])
    elsewhere.close()
    together.close()
    expect(on_disk == ("done", 1), f"a file is never saved as done without its text ({on_disk})")

    # --skip also leaves out files a stopped run had listed there before the folder was skipped; a file that was
    # waiting for room when the run was stopped isn't counted as one the run was cut off in.
    store = Store(HOME / "skip-shared" / "projects" / "skip-later.db", "Skip later")
    walker = Runner(skip_src, store, workers=1, backup_every_hours=0)
    walker.discover()                                # listed, then stopped before reading
    shutil.rmtree(walker.tmp_dir, ignore_errors=True)
    Runner(skip_src, store, workers=1, backup_every_hours=0, skip=("Office/Other jobs",)).run()
    left_out = {r["path"]: r["status"] for r in store.query("SELECT path, status FROM files")}
    stopper = Runner(skip_src, store, workers=1, backup_every_hours=0)

    def stopped_waiting(row) -> None:
        """As _copy_room does when the run stops while a file waits for room."""
        store.update(row["id"], status="running")
        raise pipeline.Stopping()

    stopper._process_top = stopped_waiting
    stopper._process_one(store.query("SELECT * FROM files WHERE path = 'Office\\notes.txt'")[0])
    waiting, cut = store.query("SELECT status FROM files WHERE path = 'Office\\notes.txt'")[0]["status"], store.cut_off_files()
    store.close()
    shutil.rmtree(stopper.tmp_dir, ignore_errors=True)
    expect(left_out == {"Office\\notes.txt": "done", "Office\\Other jobs\\other.txt": "pending"},
           f"--skip leaves out files already listed there too ({left_out})")
    expect(waiting == "pending" and cut == [], f"a stop while a file waits isn't counted against that file ({waiting}, {cut})")

    # The reader processes when things go wrong: a pool another file's crash broke is replaced, and the file handed
    # over goes to the new one, never to this process; when Windows can't start a reader (no memory) the run waits
    # and tries again, and one that can't start more goes on with those it has.
    from concurrent.futures.process import BrokenProcessPool

    class StandInPool:
        """A pool whose submit does what the test says: raise the given error, or read the file here."""

        def __init__(self, error=None):
            self.error, self.ended = error, False

        def submit(self, _work, state):
            if self.error:
                raise self.error
            return __import__("types").SimpleNamespace(result=lambda: {"read": state["path"], "kept": 0})

        def shutdown(self, **_how) -> None:
            self.ended = True

    store = Store(db)
    runner = Runner(src, store, workers=2, backup_every_hours=0)
    broken_pool, good_pool, tries = StandInPool(BrokenProcessPool("a reader died")), StandInPool(), []

    def new_readers(workers=None):
        """Windows can't start a reader the first time, and can the second."""
        tries.append(workers)
        if len(tries) == 1:
            raise OSError(1455, "The paging file is too small for this operation to complete")
        return good_pool

    saved_waits, pipeline.READER_START_WAITS = pipeline.READER_START_WAITS, (0,)
    runner._readers, runner._new_readers = broken_pool, new_readers
    try:
        got = runner._read_in_pool({"path": "next.txt"})
        alone = runner._read_big_drawing({"path": "big.dwg"})
    finally:
        pipeline.READER_START_WAITS = saved_waits
    expect(got and got["read"] == "next.txt" and broken_pool.ended and runner._readers is good_pool and tries[:2] == [None, None],
           f"a broken reader pool is replaced, waiting while Windows can't start one ({got}, {tries})")
    expect(alone and alone["read"] == "big.dwg" and tries[-1] == 1 and good_pool.ended,
           "a big drawing gets a reader process of its own, ended right after")
    runner._readers = None
    store.close()
    shutil.rmtree(runner.tmp_dir, ignore_errors=True)
    short_pool = pipeline.ReaderPool(max_workers=2)
    short_pool._spawn_process = lambda: (_ for _ in ()).throw(OSError(1455, "The paging file is too small"))
    try:
        short_pool._adjust_process_count()
        none_running = "went on"
    except OSError:
        none_running = "told"
    short_pool._processes[1] = None
    short_pool._adjust_process_count()               # one is running: no error
    short_pool._processes.clear()
    short_pool.shutdown(wait=False)
    expect(none_running == "told", "a pool that can't start another reader goes on with those it has")

    # Backups never go into the job folder: refused before the place is remembered, and by the guard if it already was.
    import contextlib

    import analyze

    inside_job = src / "Backups"
    with contextlib.redirect_stdout(io.StringIO()) as said_out:
        refused_code = analyze.main(["backup", "--db", str(db), "--backup-to", str(inside_job)])
    store = Store(db)
    remembered = store.get_meta("backup_to")
    store.set_meta("backup_to", str(inside_job))    # as an earlier version kept it
    store.close()
    with contextlib.redirect_stdout(io.StringIO()):
        analyze.main(["backup", "--db", str(db)])
    store = Store(db)
    store.set_meta("backup_to", "")
    store.close()
    expect(refused_code == 1 and "outside the job folder" in said_out.getvalue() and not remembered and not inside_job.exists(),
           f"`backup --backup-to` inside the job folder is refused, and nothing is written there ({said_out.getvalue()[:80]})")

    # The copy cap: files wait for room under --max-copy-gb; one bigger than the cap goes alone.
    import threading

    store = Store(db)
    runner = Runner(src, store, workers=2, backup_every_hours=0, max_copy_gb=100 / 1024**3)   # a 100-byte cap
    order, holding = [], threading.Event()

    def work(name: str, size: int, hold: float) -> None:
        """Hold room for a copy of `size` for `hold` seconds, noting when it got in and out."""
        with runner._copy_room(size):
            order.append(f"{name} in")
            holding.set()
            time.sleep(hold)
            order.append(f"{name} out")

    first = threading.Thread(target=work, args=("A", 80, 0.5))
    first.start()
    holding.wait()
    second = threading.Thread(target=work, args=("B", 50, 0))   # 80 + 50 > 100: waits for A
    second.start()
    first.join()
    second.join()
    expect(order == ["A in", "A out", "B in", "B out"], f"a file that doesn't fit waits for room ({order})")
    order.clear()
    work("C", 500, 0)   # bigger than the cap on its own: goes when nothing else is in progress
    expect(order == ["C in", "C out"] and runner._copying == 0, "a file bigger than the cap is read alone")
    store.close()
    shutil.rmtree(runner.tmp_dir, ignore_errors=True)   # this runner never ran, so it didn't clear its folder

    # Big survey files: binary data isn't copied to the temporary folder; a big LandXML surface is read in constant
    # memory, with its point table capped.
    import tracemalloc

    from analyzer import readers
    from analyzer.job import Job

    binaries = HOME / "binary-job"
    binaries.mkdir()
    (binaries / "scan.las").write_bytes(b"LASF" + bytes(70_000))          # LiDAR, with a "text" extension
    (binaries / "drawing.bak").write_bytes(b"AC1032" + bytes(70_000))     # an AutoCAD backup, beside its drawing
    (binaries / "drawing.dwg").write_bytes(b"AC1032" + bytes(70_000))
    (binaries / "cloud.e57").write_bytes(b"ASTM-E57" + bytes(70_000))     # a point cloud
    (binaries / "readme.txt").write_text("Plain notes about the survey control.", encoding="utf-8")
    store = Store(HOME / "binary-shared" / "projects" / "binary-test.db", "Binary test")
    runner = Runner(binaries, store, workers=1, backup_every_hours=0)
    copied = []
    copy = runner._copy_and_hash
    runner._copy_and_hash = lambda src, dst: (copied.append(Path(src).name), copy(src, dst))[1]
    runner.run()
    rows = {r["path"]: r for r in store.query("SELECT path, status, summary, sha256, reader FROM files")}
    store.close()
    expect([n for n in copied if n != "drawing.dwg"] == ["readme.txt"] and rows["drawing.bak"]["status"] == "ignored"
           and all(rows[n]["sha256"] for n in ("scan.las", "cloud.e57"))
           and rows["cloud.e57"]["status"] == "no_reader" and rows["scan.las"]["status"] == "done"
           and rows["readme.txt"]["status"] == "done",
           f"point clouds are read on the drive, not copied; a backup beside its drawing is skipped (copied {copied})")
    expect("points" in (rows["scan.las"]["summary"] or "") and rows["scan.las"]["reader"] == "las header",
           f"a binary .las is read as LiDAR, from its header ({rows['scan.las']['summary']})")
    surface = HOME / "surface.xml"
    with open(surface, "w", encoding="utf-8") as out:
        out.write('<?xml version="1.0"?><LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2"><Surfaces>'
                  '<Surface name="EG"><Definition surfType="TIN"><Pnts>')
        out.writelines(f'<P id="{i}">{5000 + i * 0.01:.3f} {7000 + i * 0.01:.3f} {10 + i % 40:.2f}</P>'
                       for i in range(300_000))
        out.write("</Pnts><Faces>")
        out.writelines(f"<F>{i} {i + 1} {i + 2}</F>" for i in range(300_000))
        out.write("</Faces></Definition></Surface></Surfaces><CgPoints>")
        out.writelines(f'<CgPoint name="{i}" code="EP">{5000 + i} {7000 + i} 12.0</CgPoint>'
                       for i in range(readers.MAX_POINT_ROWS + 500))
        out.write("</CgPoints></LandXML>")
    job = Job(id="0" * 16, path="surface.xml", name="surface.xml", ext=".xml", kind="text", local=surface,
              tmp=HOME / "surface-tmp", depth=0)
    tracemalloc.start()
    readers._read_text(job)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    text = "\n".join(body for _title, body in job.sections)
    expect("300,000 points, 300,000 faces" in text and peak < 40 * 1024**2,
           f"a big LandXML surface is read in constant memory (peak {peak / 1024**2:.0f} MB)")
    expect(job.facts["landxml"]["points"] == readers.MAX_POINT_ROWS + 500
           and any("only the first 20,000" in w for w in job.warnings),
           "its point table is capped, with every point still counted")
    print(f"\n{'Result':6} Long-run safety")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


# Two emails and a specification with requirement changes, and sentences that must not count as one.
CHANGE_EMAILS = {
    "update.eml": ("Mon, 02 Mar 2026 09:15:00 -0500", "Pat Delgado <pat@example.com>", "Labels",
                   "Hi team,\n\nGoing forward, please label every inlet with its structure number, as on MH-3.\n"
                   "Thanks\n\n-----Original Message-----\nFrom: Sam Okafor\nSent: Friday\n\n"
                   "From now on use 2 ft contours.\n"),
    "earlier.eml": ("Sat, 10 Jan 2026 14:00:00 -0500", "Sam Okafor <sam@example.com>", "Contours",
                    "Please use 1 ft contours on all plan sheets.\n"),
}
CHANGE_SPEC = "Section 3. Rev B supersedes Rev A of this specification. The contractor shall keep daily records.\n"


def check_changes() -> bool:
    """Requirement changes: found in an email's own words (not in the quoted earlier message) and in documents, dated
    by the email, put on the timeline, first in the reading queue, listed newest first in CHANGES.md and by kb.py."""
    import contextlib
    import io
    from argparse import Namespace

    import kb
    from analyzer.intel import Intel, render_reports
    from analyzer.knowledge import Knowledge

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    src = HOME / "changes-job"
    src.mkdir(parents=True)
    for name, (date, sender, subject, body) in CHANGE_EMAILS.items():
        (src / name).write_text(f"Date: {date}\nFrom: {sender}\nTo: crew@example.com\nSubject: {subject}\n"
                                f"Content-Type: text/plain\n\n{body}", encoding="utf-8")
    (src / "spec.txt").write_text(CHANGE_SPEC, encoding="utf-8")
    db = HOME / "changes-shared" / "projects" / "changes-test.db"
    store = Store(db, "Changes test")
    Runner(src, store, workers=1, backup_every_hours=0).run()
    Intel(store).build()
    changes = store.query("SELECT date, title, file_id FROM intel_events WHERE kind = 'change' ORDER BY date")
    titles = [c["title"] for c in changes]
    expect(len(changes) == 3, f"3 requirement changes found ({titles})")
    expect(any(c["date"] == "2026-03-02" and c["title"].startswith("Pat Delgado: Going forward, please label")
               and "(about MH-3)" in c["title"] for c in changes),
           "an email's change is dated by the email, says who wrote it and what it's about")
    expect(not any("2 ft contours" in t for t in titles), "a change quoted from an earlier message isn't counted again")
    expect(any("Rev B supersedes Rev A" in t for t in titles) and not any("shall keep" in t for t in titles),
           "a document's change is found; an ordinary 'shall' in a specification isn't one")
    weight = Knowledge(store).importance()
    expect(all(weight.get(c["file_id"], 0) >= 50 for c in changes), "files with changes go first in the reading queue")
    written = render_reports(store, REPORTS / "changes")
    text = (REPORTS / "changes" / "CHANGES.md").read_text(encoding="utf-8")
    expect(REPORTS / "changes" / "CHANGES.md" in written and text.index("2026-03") < text.index("2026-01"),
           "CHANGES.md lists them newest first")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        kb.cmd_changes(Knowledge(store), Namespace(words=["contours"], since=None, limit=50))
    expect("1 ft contours" in out.getvalue() and "1 change." in out.getvalue(),
           "kb.py changes lists them, filtered by words")
    store.close()
    print(f"\n{'Result':6} Requirement changes")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def _sheet(path: Path, revision: str, date_: str, topo_color: int, extra_layer: str | None, manhole: str,
           note_height: float) -> None:
    """A made-up plan sheet for check_drawings: layers, a manhole block used three times, a note, a title block."""
    import ezdxf

    doc = ezdxf.new("R2018", setup=True)
    doc.layers.add("C-TOPO", color=topo_color)
    doc.layers.add("C-ANNO", color=2)
    doc.layers.add("C-NPLT", color=6).dxf.plot = 0
    if extra_layer:
        doc.layers.add(extra_layer, color=4)
    doc.styles.add("NOTES", font="arial.ttf").dxf.height = note_height
    block = doc.blocks.new(manhole)
    block.add_circle((0, 0), 2, dxfattribs={"layer": "C-ANNO"})
    title = doc.blocks.new("TITLE")
    title.add_lwpolyline([(0, 0), (40, 0), (40, 10), (0, 10)], close=True)
    for i, tag in enumerate(("SHEET", "TITLE", "DATE", "REV")):
        title.add_attdef(tag, (1, 1 + 2 * i), dxfattribs={"height": 1})
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 20), (200, 0)], dxfattribs={"layer": "C-TOPO"})
    msp.add_line((0, 0), (0, 50), dxfattribs={"layer": "C-NPLT"})
    for x in (20, 60, 120):
        msp.add_blockref(manhole, (x, 10), dxfattribs={"layer": "C-ANNO"})
    msp.add_text("MATCH LINE STA 12+50", dxfattribs={"layer": "C-ANNO", "height": 2, "style": "NOTES"}).set_placement((10, 30))
    insert = msp.add_blockref("TITLE", (220, 0))
    insert.add_auto_attribs({"SHEET": "C-101", "TITLE": "GRADING PLAN", "DATE": date_, "REV": revision})
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(path)


def check_drawings() -> bool:
    """Drawings over time, on two made-up versions of one sheet (DXF, so no converter is needed): each drawing's
    setup is stored; the newer version's changes (title-block revision, a layer's color, a new layer, the manhole
    block swapped, a text style's height) are found, put on the timeline as 'drawing change' and in DRAWINGS.md;
    label formats compare as patterns; a layout is drawn to a picture, without its no-plot layers."""
    from analyzer import drawing_history, drawings, render
    from analyzer.intel import Intel, render_reports

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    src = HOME / "drawings-job"
    _sheet(src / "2026-01 package" / "C-101 GRADING.dxf", "0", "2026-01-05", 3, None, "MH-OLD", 0.08)
    _sheet(src / "2026-02 package" / "C-101 GRADING (2).dxf", "1", "2026-02-10", 5, "C-TOPO-FILL", "MH-NEW", 0.10)
    db = HOME / "drawings-shared" / "projects" / "drawings-test.db"
    store = Store(db, "Drawings test")
    Runner(src, store, workers=1, backup_every_hours=0).run()
    Intel(store).build()
    loaded = drawing_history.load(store)
    expect(len(loaded) == 2 and all(d["profile"]["layers"].get("C-TOPO") for d in loaded),
           "each drawing's setup is stored (layers, blocks, styles) as one value")
    groups = drawing_history.series(store)
    expect(list(groups) == ["c 101 grading / grading plan"] and [d["date"] for d in next(iter(groups.values()))]
           == ["2026-01-05", "2026-02-10"], f"the two files are one series, in title-block date order ({list(groups)})")
    events = store.query("SELECT date, title FROM intel_events WHERE kind = 'drawing change'")
    said = events[0]["title"] if events else ""
    for fragment, label in (("title block revision 0 -> 1", "the title-block revision"),
                            ("layers added: C-TOPO-FILL", "a new layer"),
                            ("C-TOPO (color 3 -> 5)", "a layer's color"),
                            ("blocks now used: MH-NEW", "a block swapped in"),
                            ("blocks no longer used: MH-OLD", "and the one it replaced")):
        expect(fragment in said, f"the change shows {label} ({fragment})")
    full = drawing_history.steps(next(iter(groups.values())))[0]["changes"]
    expect(any("text style NOTES: height 0.08 -> 0.1" in c for c in full), "a text style's new height is found")
    expect(len(events) == 1 and events[0]["date"] == "2026-02-10",
           "it is on the timeline once, as a 'drawing change' dated by the newer version")
    written = render_reports(store, REPORTS / "drawings")
    report = (REPORTS / "drawings" / "DRAWINGS.md").read_text(encoding="utf-8")
    seen = drawing_history.practices(store)
    expect(REPORTS / "drawings" / "DRAWINGS.md" in written and "C-101 GRADING (2).dxf" in report
           and "layers added: C-TOPO-FILL" in report and "## How the drawing practice changed, by month" in report,
           "DRAWINGS.md lists the series with their changes, and the practice by month")
    expect(seen["layers"]["C-TOPO-FILL"]["first"] == "2026-02-10" and seen["blocks"]["MH-OLD"]["last"] == "2026-01-05"
           and seen["layers"]["C-TOPO"]["drawings"] == 2,
           "the practice over time: when each layer and block was first and last used, and how often")
    common = {"TOP", "OF", "WALL", "EL"}
    expect(drawings.label_pattern("TOP OF WALL | EL. 10.51'", common) == "TOP OF WALL | EL. #.##'"
           and drawings.label_pattern("1001 | 10.250 | EP", set()) == "# | #.### | A",
           "label formats compare as patterns: numbers keep their decimals, shared words stay")
    import ezdxf

    doc = ezdxf.readfile(str(src / "2026-02 package" / "C-101 GRADING (2).dxf"))
    picture = render.layout_png(doc, "Model", HOME / "drawing.png", size=800)
    from PIL import Image

    with Image.open(picture) as img:
        dark = sum(1 for p in img.convert("L").tobytes() if p < 128)
    expect(picture and dark > 200 and not doc.layers.get("C-NPLT").is_on(),
           f"a layout is drawn to a picture ({dark} dark pixels), with its no-plot layer left out")
    store.close()

    # Word documents: the format is read from the .docx (the main test job's minutes, made by WordCraft), and two
    # versions' formats compare.
    from analyzer import word_format

    main = Store(DB)
    try:
        # The minutes are in the folder and attached to an email; whichever was read first holds the details.
        minutes = main.query("SELECT id FROM files WHERE path LIKE '%minutes.docx' AND status IN ('done', 'partial') "
                             "ORDER BY depth")
        stored = main.props(minutes[0]["id"]).get("document") if minutes else None
        text = main.full_text(minutes[0]["id"]) if minutes else ""
    finally:
        main.close()
    layout = json.loads(stored) if stored else {}
    expect(layout.get("sections") and layout["sections"][0].get("paper") and "Document format" in text
           and "Default font:" in text, f"a Word document's format is read and stored ({layout.get('sections')})")
    older = {"sections": [{"paper": "Letter", "orientation": "portrait", "margins_in": {"top": 1.0}}],
             "default_font": {"font": "Calibri", "size": 11.0}, "styles_used": {"Normal": 9, "Heading 1": 2},
             "headers_footers": [{"part": "footer1", "text": "Page", "fields": {"PAGE": 1}}]}
    newer = {"sections": [{"paper": "Letter", "orientation": "landscape", "margins_in": {"top": 0.75}}],
             "default_font": {"font": "Arial", "size": 10.0}, "styles_used": {"Normal": 9, "Spec Section": 3},
             "headers_footers": [{"part": "footer1", "text": "Page / Rev B", "fields": {"PAGE": 1}}]}
    said = "; ".join(word_format.changes(older, newer))
    expect(all(f in said for f in ("landscape", "default font Calibri 11.0 -> Arial 10.0", "styles now used: Spec "
                                   "Section", "styles no longer used: Heading 1", "footer1 text 'Page' -> 'Page / Rev B'")),
           f"two versions' formats compare: page setup, fonts, styles, footer ({said[:120]}...)")

    # Excel workbooks: each tab's format is read and stored (the main test job's budget.xlsx), and two versions made
    # here with openpyxl compare: a new tab, a number format, a formula function, frozen panes, the print setup.
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    from analyzer import readers, sheet_format

    main = Store(DB)
    try:
        budget = main.query("SELECT id FROM files WHERE path = 'Documents\\budget.xlsx'")
        stored = main.props(budget[0]["id"]).get("workbook") if budget else None
        text = main.full_text(budget[0]["id"]) if budget else ""
    finally:
        main.close()
    book = json.loads(stored) if stored else {}
    expect(book.get("sheets") and book["sheets"][0].get("formulas") and "Workbook format" in text,
           f"an Excel workbook's format is read and stored, tab by tab ({str(book.get('sheets'))[:100]})")
    folder = HOME / "workbooks"
    folder.mkdir(parents=True, exist_ok=True)
    for version in (1, 2):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Quantities"
        ws.append(["Item", "Qty", "Unit cost", "Total"])
        for i in range(2, 12):
            ws.append([f"Item {i}", i, 10.5, f"=B{i}*C{i}" if version == 1 else f"=ROUND(B{i}*C{i},2)"])
            ws[f"C{i}"].number_format = "0.00" if version == 1 else "$#,##0.00"
        ws["A1"].font = Font(name="Arial", bold=True)
        ws["A1"].fill = PatternFill("solid", fgColor="FFFF00")
        ws.column_dimensions["A"].width = 30
        ws.page_setup.orientation = "portrait" if version == 1 else "landscape"
        if version == 2:
            ws.freeze_panes = "B2"
            wb.create_sheet("Log")
        wb.save(folder / f"v{version}.xlsx")
    a, b = sheet_format.profile(folder / "v1.xlsx"), sheet_format.profile(folder / "v2.xlsx")
    first = (a or {}).get("sheets", [{}])[0]
    expect(first.get("formulas") == 10 and "=R*R" in first.get("formula_shapes", {}) and first.get("fills") == {"FFFF00": 1}
           and first.get("column_widths", {}).get("A") == 30 and "Arial bold" in first.get("fonts", {}),
           f"a tab's formulas (as shapes), fills, column widths and fonts are read ({str(first)[:150]})")
    said = "; ".join(sheet_format.changes(a, b)) if a and b else ""
    expect(all(f in said for f in ("sheets added: Log", "new number formats $#,##0.00", "new functions ROUND",
                                   "frozen at None -> B2", "print orientation portrait -> landscape")),
           f"two versions of a workbook compare: tabs, number formats, functions, panes, printing ({said[:150]})")

    # A .dwg that isn't one (a crashed save) fails with that reason, without trying the other reader.
    from analyzer.job import Job

    junk = folder / "leftover_recover.dwg"
    junk.write_bytes(bytes(range(256)) * 13)
    try:
        readers.HANDLERS["cad"](Job(id="0" * 16, path=junk.name, name=junk.name, ext=".dwg", kind="cad", local=junk,
                                    tmp=folder / "tmp", depth=0))
        said = "read"
    except Exception as error:  # noqa: BLE001
        said = f"{type(error).__name__}: {error}"
    expect(said.startswith("NotThisFormat: not a DWG file"), f"a .dwg that isn't a drawing says so ({said[:90]})")

    # A drawing too big for this PC's memory is read as a stream (dxfstream) instead of filling the memory: the same
    # text, title block, layers and xref as loading it whole, from a text DXF and a binary one.
    import ezdxf

    from analyzer import memory as memory_module

    def cad_job(path: Path) -> Job:
        """Read one drawing with the drawing reader directly, outside a run; the Job it filled."""
        job = Job(id="0" * 16, path=path.name, name=path.name, ext=".dxf", kind="cad", local=path, tmp=folder / "tmp",
                  depth=0)
        readers.HANDLERS["cad"](job)
        return job

    small = folder / "memory test.dxf"
    _sheet(small, "0", "2026-01-05", 3, None, "MH-OLD", 0.08)
    doc = ezdxf.readfile(str(small))
    doc.add_xref_def("..\\Base\\Existing.dwg", "EXISTING")
    doc.layout("Layout1").add_text("SHEET NOTE 4", dxfattribs={"layer": "C-ANNO"})
    doc.blocks.get("TITLE").add_text("PROJECT LOGO", dxfattribs={"layer": "0"})
    doc.saveas(small)
    binary = folder / "memory test binary.dxf"
    doc.saveas(binary, fmt="bin")
    whole = cad_job(small)
    saved_memory, saved_limit = readers.memory_bytes, memory_module.reader_limit
    readers.memory_bytes = memory_module.reader_limit = lambda: 1024
    try:
        streamed = [cad_job(small), cad_job(binary)]
    except Exception as error:  # noqa: BLE001
        streamed = []
        expect(False, f"a drawing too big for the memory is read as a stream ({type(error).__name__}: {error})")
    finally:
        readers.memory_bytes, memory_module.reader_limit = saved_memory, saved_limit
    keep = ("Model", "Layout Layout1", "Title block Model", "Text in blocks", "Layers")
    want = {t: b for t, b in whole.sections if t in keep}
    for job, form in zip(streamed, ("text", "binary")):
        got = {t: b for t, b in job.sections if t in keep}
        expect(got == want and job.facts.get("title_block") == whole.facts.get("title_block")
               and ("xref", "..\\Base\\Existing.dwg", "EXISTING") in job.refs and "stream" in job.reader
               and "read as a stream" in " ".join(job.summary),
               f"a drawing too big for the memory is read as a stream ({form} DXF): same text, title block, layers, "
               f"xref ({sorted(set(got.items()) ^ set(want.items()))[:2]})")

    # A drawing the estimate let through that runs out of memory anyway, loading or once loaded: read as a stream,
    # with nothing left over from the attempt.
    def out_of_memory(*_args, **_kwargs):
        """Stand-in for a drawing too big for the memory: holds some memory, then raises MemoryError."""
        hog = [bytearray(1024 * 1024) for _ in range(64)]   # a half-loaded drawing the error would keep alive
        raise MemoryError(len(hog))

    def partly_read(job, doc, made_by):
        """Stand-in for a reader that runs out of memory halfway, after storing part of a layout."""
        job.add_text("Model", "half of a layout")
        out_of_memory()

    for label, name, patch in (("loading", "_load_dxf", None), ("reading the loaded drawing", "_read_loaded_cad",
                                                               partly_read)):
        saved = getattr(readers, name)
        if patch is None:
            import ezdxf as ezdxf_module

            saved_readfile, ezdxf_module.readfile = ezdxf_module.readfile, out_of_memory
        else:
            setattr(readers, name, patch)
        try:
            job = cad_job(small)
        except Exception as error:  # noqa: BLE001
            job = None
            said = f"{type(error).__name__}: {error}"
        finally:
            if patch is None:
                ezdxf_module.readfile = saved_readfile
            else:
                setattr(readers, name, saved)
        got = {t: b for t, b in job.sections if t in keep} if job else {}
        expect(job and "stream" in job.reader and got == want and [t for t, _ in job.sections].count("Model") == 1,
               f"a drawing that runs out of memory {label} is read as a stream instead "
               f"({job.reader if job else said})")

    # A huge LandXML (contours from TBC, 1-2 GB) is summarized as a stream that keeps no text: units, coordinate system,
    # names and counts. Here a small one, with the size limit lowered.
    contour = folder / "contours.xml"
    contour.write_text('<?xml version="1.0"?><LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2"><Units>'
                       '<Imperial linearUnit="USSurveyFoot"/></Units><CoordinateSystem epsgCode="6438"/><Surfaces>'
                       '<Surface name="Top of cover"><Definition><Pnts><P id="1">5000 2000 700</P><P id="2">5001 2000 '
                       '701</P></Pnts></Definition></Surface></Surfaces><PlanFeatures><PlanFeature name="Contour 700">'
                       '<CoordGeom><Line><Start>1 2</Start><End>3 4</End></Line></CoordGeom></PlanFeature>'
                       '</PlanFeatures></LandXML>', encoding="utf-8")
    saved_limit = readers.LANDXML_FULL_BYTES
    readers.LANDXML_FULL_BYTES = 0
    try:
        summed = Job(id="0" * 16, path=contour.name, name=contour.name, ext=".xml", kind="text", local=contour,
                     tmp=folder / "tmp", depth=0)
        readers.HANDLERS["text"](summed)
    finally:
        readers.LANDXML_FULL_BYTES = saved_limit
    said = summed.sections[0][1] if summed.sections else ""
    expect(summed.reader == "landxml summary" and "Surface (1): Top of cover" in said and "epsgCode 6438" in said
           and "PlanFeature (1): Contour 700" in said and "5000 2000 700" not in said,
           f"a huge LandXML is summarized without its coordinates ({said[:120]})")

    # A file called just ".pdf" (saved without typing a name) is a PDF; ".gitignore" still has no extension. A field
    # job TBC keeps with no extension (a project's InternalData) goes to the JobXML reader, found by its content.
    from analyzer.kinds import ext_of, kind_of

    expect((kind_of(".pdf"), ext_of(".pdf"), ext_of(".gitignore")) == ("pdf", ".pdf", ""),
           "a file named just .pdf is read as a PDF; a hidden name like .gitignore has no extension")
    jobxml = folder / "69f889462e763c19"
    shutil.copy(SRC / "Readers" / "survey.jxl", jobxml)
    found = Job(id="0" * 16, path=jobxml.name, name=jobxml.name, ext="", kind="text", local=jobxml,
                tmp=folder / "tmp", depth=0)
    readers.HANDLERS["text"](found)
    expect(found.reader == "jobxml" and "Illinois East" in " ".join(t for _, t in found.sections),
           f"a JobXML file with no extension is read by the JobXML reader ({found.reader})")

    # A PDF page with heavy linework (a drawing sheet) is read by pdfium, in milliseconds, with the same words.
    pages = readers._pdfium_pages(SRC / "Documents" / "minutes.pdf")
    expect(pages and "culvert" in pages[0][0].lower() and pages[0][1] > 0,
           f"pdfium reads a PDF page's text and counts its drawing objects ({pages and pages[0][1]})")
    print(f"\n{'Result':6} Drawings over time")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_reader_details() -> bool:
    """What the readers used to lose without a word, each with a small made-up file: attachments deep inside an email,
    a body in an unusual form, spreadsheet numbers, a drawing's tables, dimensions and underlays, a PDF's markups, a
    damaged file inside a zip, tables of a SQLite file. To run it alone:
    python -c "import selftest, sys; sys.exit(not selftest.check_reader_details())" """
    import sqlite3
    import struct
    import zipfile
    from datetime import datetime, timezone

    import ezdxf
    import openpyxl

    from analyzer import dxfstream, extract, mail, pipeline, readers, sheet_format, survey_formats
    from analyzer.job import Job, PasswordProtected

    results = []

    def expect(ok, label) -> None:
        """Note one check."""
        results.append((bool(ok), label))

    folder = HOME / "reader-details"
    folder.mkdir(parents=True, exist_ok=True)

    def read(path: Path, kind: str, handler=None) -> Job:
        """One file through its reader, outside a run; the Job it filled (its children kept, not read)."""
        job = Job(id="0" * 16, path=path.name, name=path.name, ext=path.suffix.lower(), kind=kind, local=path,
                  tmp=folder / "tmp", depth=0)
        job.children_seen = []
        job.add_child = job.children_seen.append
        (handler or pipeline.HANDLERS[kind])(job)
        return job

    # --- email ---
    def part(kind: str, content: str, extra: str = "") -> str:
        """One MIME part."""
        return f"Content-Type: {kind}\r\n{extra}\r\n{content}\r\n"

    def multi(kind: str, name: str, *parts: str) -> str:
        """A multipart of `parts`."""
        return f'Content-Type: multipart/{kind}; boundary="{name}"\r\n\r\n' + "".join(
            f"--{name}\r\n{p}" for p in parts) + f"--{name}--\r\n"

    head = "From: John Smith <js@example.com>\r\nTo: rl@example.com\r\nSubject: RFI 12\r\nMIME-Version: 1.0\r\n"
    pdf = part("application/pdf", "JVBERi0xLjQK", 'Content-Transfer-Encoding: base64\r\nContent-Disposition: attachment; '
               'filename="plan.pdf"\r\n')
    picture = part("image/png", "iVBORw0KGgo=", "Content-Transfer-Encoding: base64\r\nContent-Disposition: inline; "
                   'filename="image001.png"\r\nContent-ID: <1>\r\n')
    text, rich = part("text/plain", "See the plan."), part("text/html", "<p>See the plan.</p>")
    for label, message, want in (
            ("Apple Mail, the PDF beside the HTML version", multi("alternative", "a", text, multi("mixed", "b", rich, pdf)),
             ["plan.pdf"]),
            ("signed", multi("signed", "a", multi("mixed", "b", text, pdf), part("application/pkcs7-signature", "AAAA",
             'Content-Transfer-Encoding: base64\r\nContent-Disposition: attachment; filename="smime.p7s"\r\n')),
             ["plan.pdf", "smime.p7s"]),
            ("a pasted picture and an attachment", multi("mixed", "a", multi("related", "b", multi(
                "alternative", "c", text, rich), picture), pdf), ["image001.png", "plan.pdf"]),
            ("a scanner's, only the PDF", pdf, ["plan.pdf"]),
            ("an invitation's nameless calendar version", multi("alternative", "a", text, rich, part(
                "text/calendar", "BEGIN:VCALENDAR")), []),
            ("an ordinary one", multi("mixed", "a", text, pdf), ["plan.pdf"])):
        found = mail._parse_mime((head + message).encode())
        expect([c.inner for c in found[4]] == want and ("See the plan." in found[0] or message is pdf),
               f"every attachment of an email is found: {label} ({[c.inner for c in found[4]]})")
    empty_plain = mail._parse_mime((head + multi("alternative", "a", part("text/plain", " "), rich)).encode())[0]
    odd = mail._parse_mime((head + part("text/plain; charset=x-unknown", "Pour 3 is Monday.")).encode())[0]
    expect(empty_plain.endswith("See the plan.") and odd.endswith("Pour 3 is Monday."),
           "an email's text is read when its plain version is empty, and in a character set nobody knows")
    broken = mail._parse_mime(b'From: js@example.com\nTo: "\nCc: js@[10.0.0.1\nSubject: RFI 13\n\nStill here.')
    expect(broken[3] == "RFI 13" and "Still here." in broken[0], f"a damaged address header doesn't lose the email ({broken[0][:80]!r})")
    _mbox(folder / "box.mbox", [(f"m{n}@example.com", f"Note {n}", f"Text {n}") for n in range(1, 4)])
    parse, mail._parse_mime = mail._parse_mime, lambda raw: parse(raw) if b"Note 2" not in raw else {}["damaged"]
    try:
        box = read(folder / "box.mbox", "mailbox")
    finally:
        mail._parse_mime = parse
    expect(len(box.children_seen) == 2 and "1 damaged" in " ".join(box.warnings),
           f"a damaged message in a mailbox is skipped and counted ({len(box.children_seen)}, {box.warnings})")
    sent = datetime(2026, 3, 6, 1, 15)
    expect(mail._iso(mail._local_time(sent)) == sent.replace(tzinfo=timezone.utc).astimezone().isoformat()
           and mail._local_time(None) is None, "a mailbox's times (UTC) are given in this computer's time zone")

    # --- spreadsheets ---
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Control"
    for row in (["Point", "Northing", "Note", "Qty"], ["CP-1", 2145678.25, "N/A", 5], ["CP-2", 2145679.1234567, "None", None],
                ["CP-3", 0, "a | b", 12]):
        sheet.append(row)
    sheet["B9000"] = 7
    book.save(folder / "control.xlsx")
    control_sheet = read(folder / "control.xlsx", "sheet")
    said = dict(control_sheet.sections).get("Sheet Control", "")
    expect("| CP-1 | 2145678.25 | N/A | 5 |" in said and "| CP-2 | 2145679.1234567 | None |  |" in said
           and "| CP-3 | 0 | a \\| b | 12 |" in said and control_sheet.reader == "pandas",
           f"a sheet's numbers and words are kept as written ({said[:260]!r})")
    expect(len(said) < 400 and said.rstrip().endswith("| 7 |  |  |"),
           f"thousands of empty rows before a stray cell are one ({len(said)} characters)")
    whole = openpyxl.load_workbook(folder / "control.xlsx")
    layout = sheet_format._sheet(whole["Control"], True)
    expect(layout["cells"] == 16 and len(whole["Control"]._cells) < 100,
           f"and the format reader looks only at the cells there are ({layout['cells']}, {len(whole['Control']._cells)})")

    # --- drawings: read whole and as a stream, the same ---
    doc = ezdxf.new("R2018", setup=True)
    model = doc.modelspace()
    model.add_text("RIM 712.40")
    dimension = model.add_linear_dim(base=(0, 2), p1=(0, 0), p2=(1.5, 0), override={"dimlfac": 40, "dimpost": "<>'"})
    dimension.render()
    bare = model.add_linear_dim(base=(0, 9), p1=(0, 7), p2=(12345.678, 7))   # never drawn: its measurement is what there is
    bare.dimension.dxf.actual_measurement = 12345.678
    bare.dimension.dxf.discard("geometry")
    table = doc.blocks.new("*T1")
    for n, cell in enumerate(("STRUCTURE TABLE", "MH-3", "RIM 101.25")):
        table.add_mtext(cell, dxfattribs={"insert": (0, -n)})
    drawing = folder / "table and dims.dxf"
    doc.saveas(drawing)
    raw = drawing.read_text(encoding="utf-8")
    owner = model.block_record_handle
    acad_table = (f"  0\nACAD_TABLE\n  5\nFFF1\n330\n{owner}\n100\nAcDbEntity\n  8\n0\n100\nAcDbBlockReference\n"
                  "  2\n*T1\n 10\n0.0\n 20\n0.0\n 30\n0.0\n100\nAcDbTable\n")
    at = raw.index("ENTITIES\n") + len("ENTITIES\n")
    raw = raw[:at] + acad_table + raw[at:]
    root = doc.rootdict.dxf.handle
    underlay = (f"  0\nPDFDEFINITION\n  5\nFFF2\n330\n{root}\n100\nAcDbUnderlayDefinition\n  1\n..\\Base\\Plan.pdf\n  2\n1\n")
    end = raw.rindex("  0\nENDSEC")
    drawing.write_text(raw[:end] + underlay + raw[end:], encoding="utf-8")
    loaded = read(drawing, "cad")
    lines = dict(loaded.sections).get("Model", "").splitlines()
    expect({"STRUCTURE TABLE", "MH-3", "RIM 101.25", "RIM 712.40"} <= set(lines), f"a table's cells are read ({lines})")
    expect("60'" in lines and "12345.678" in lines and "1.5" not in lines,
           f"a dimension says what the sheet shows, or else its full measurement ({lines})")
    expect(("PDF underlay", "..\\Base\\Plan.pdf", "1") in loaded.refs, f"a PDF under a drawing is a reference ({loaded.refs})")
    streamed = dxfstream.scan(drawing)
    expect(dict((n, l) for n, l, _a, _t in streamed["layouts"]).get("Model") == lines
           and ("PDF underlay", "..\\Base\\Plan.pdf", "1") in streamed["refs"],
           f"and the same when it is read as a stream ({streamed['layouts'][:1]}, {streamed['refs']})")
    leader = [(304, "SEE DETAIL 4"), (304, "LEADER_LINE{")]
    expect(dxfstream._text("MULTILEADER", leader) == "SEE DETAIL 4" and dxfstream._text("MULTILEADER", leader[1:]) is None,
           "a leader without text adds none")
    old = ezdxf.new("R12")
    old.modelspace().add_text("OLD PLAN NOTE")
    old.blocks.new("DETAIL").add_text("DETAIL NOTE")
    old.saveas(folder / "old.dxf")
    old_way = (folder / "old.dxf").read_text(encoding="cp1252").replace("\r", "")
    (folder / "old.dxf").write_text(re.sub(r"\n330\n[0-9A-F]+(?=\n)", "", old_way), encoding="cp1252")
    streamed = dxfstream.scan(folder / "old.dxf")
    expect([l for _n, l, _a, _t in streamed["layouts"]] == [["OLD PLAN NOTE"]] and streamed["objects"] == 1
           and "DETAIL: DETAIL NOTE" in streamed["block_text"],
           f"an R12 drawing read as a stream has its model and blocks ({streamed['layouts']}, {streamed['block_text']})")

    # --- a PDF's comments and form fields are said not to be read ---
    from types import SimpleNamespace

    page = SimpleNamespace(annots=[{"data": {"Subtype": SimpleNamespace(name="FreeText"), "Contents": b"REVISE RIM"}},
                                   {"data": {"Subtype": SimpleNamespace(name="Widget"), "V": b"SET MH-3"}},
                                   {"data": {"Subtype": SimpleNamespace(name="Widget"), "V": SimpleNamespace(name="Off")}},
                                   {"data": {"Subtype": SimpleNamespace(name="Link")}}])
    expect(readers._pdf_marks(page) == (1, 1), f"a PDF's comments and filled fields are counted ({readers._pdf_marks(page)})")

    # --- archives, old slides, pictures, GIS and SQLite ---
    with zipfile.ZipFile(folder / "parts.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for name in ("a.txt", "b.txt", "c.txt"):
            z.writestr(name, f"{name} " * 400)
        start = z.getinfo("b.txt").header_offset
    data = bytearray((folder / "parts.zip").read_bytes())
    data[start + 35:start + 45] = b"\xff" * 10       # the packed bytes of b.txt: zlib refuses them
    (folder / "parts.zip").write_bytes(data)
    parts = read(folder / "parts.zip", "archive", extract.handle_archive)
    expect([c.inner for c in parts.children_seen] == ["a.txt", "c.txt"] and "b.txt" in " ".join(parts.warnings),
           f"one damaged file in a zip doesn't stop the others ({[c.inner for c in parts.children_seen]}, {parts.warnings})")
    said = []
    for name, content in (("damaged.pptx", b"not a zip"), ("locked.pptx", b"\xd0\xcf\x11\xe0" + "EncryptedPackage".encode("utf-16-le"))):
        (folder / name).write_bytes(content)
        try:
            read(folder / name, "slides", extract.handle_slides)
        except Exception as error:  # noqa: BLE001
            said.append(type(error))
    expect(said == [RuntimeError, PasswordProtected], f"damaged slides aren't called password protected ({said})")
    con = sqlite3.connect(folder / "survey.gpkg")
    con.execute("CREATE TABLE points (name TEXT, code TEXT)")
    con.execute("INSERT INTO points VALUES ('CP-1', CAST(x'4DFC' AS TEXT))")
    con.execute("PRAGMA writable_schema = 1")
    con.execute("INSERT INTO sqlite_master(type, name, tbl_name, rootpage, sql) VALUES ('table', 'idx', 'idx', 0, "
                "'CREATE VIRTUAL TABLE idx USING VirtualSpatialIndex()')")
    con.commit()
    con.close()
    tables = read(folder / "survey.gpkg", "sqlite", survey_formats.read_sqlite)
    said = "\n".join(t for _n, t in tables.sections)
    expect("CP-1" in said and "not read: no such module" in said and "1 not read" in " ".join(tables.summary),
           f"a SQLite file's readable tables are kept beside one that can't be opened ({tables.summary})")
    shape = struct.pack(">i20xi", 9994, 64) + struct.pack("<ii4d32x", 1000, 1, 1.0, 2.0, 3.0, 4.0) + struct.pack(">ii", 1, 10) + bytes(20)
    (folder / "points.shp").write_bytes(shape)
    points = read(folder / "points.shp", "gis", survey_formats.read_gis)
    expect(points.facts["gis"]["geometry"] == "point" and points.facts["gis"]["features"] == 1,
           f"a shapefile is read without loading it ({points.facts})")
    print(f"\n{'Result':6} What the readers used to lose")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def _mbox(path: Path, messages: list[tuple[str, str, str]]) -> None:
    """A made-up Unix mailbox: (Message-ID, subject, body) per message."""
    blocks = [f"From field@example.com Mon Mar  2 08:00:00 2026\nMessage-ID: <{mid}>\nFrom: Field Crew "
              f"<field@example.com>\nTo: office@example.com\nDate: Mon, 2 Mar 2026 08:00:00 +0000\nSubject: {subject}\n"
              f"\n{body}\n" for mid, subject, body in messages]
    path.write_text("\n".join(blocks), encoding="utf-8")


def _png(size: int, seed: int = 0) -> bytes:
    """A made-up PNG picture of about `size` bytes (noise, so it doesn't compress)."""
    import random
    import struct
    import zlib

    rng = random.Random(seed)
    side = max(4, int((size / 3) ** 0.5))
    raw = b"".join(b"\x00" + bytes(rng.randrange(256) for _ in range(side * 3)) for _ in range(side))

    def chunk(tag: bytes, data: bytes) -> bytes:
        """One PNG chunk: length, tag, data and CRC."""
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


# A stand-in for the Outlook Classic Reader plug-in's mail source (its export module): the same protocol, JSON lines on
# stdout, read from a made-up mailbox (messages.json). FAKE_OUTLOOK=closed answers as when Outlook isn't open, =cut stops
# before its "done" line. What it was asked is kept in asked.json.
FAKE_READER = r"""
import json, os, sys
from pathlib import Path

here = Path(__file__).resolve().parent
args = sys.argv[1:]
asked = here / "asked.json"
seen = json.loads(asked.read_text(encoding="utf-8")) if asked.exists() else []
value = lambda name: args[args.index(name) + 1] if name in args else None
known = {line.strip().lower() for line in sys.stdin if line.strip()} if "--known-stdin" in args else set()
seen.append({"verb": args[0] if args else None, "folder": value("--folder"), "since": value("--since"),
             "known": sorted(known)})
asked.write_text(json.dumps(seen), encoding="utf-8")
mode = os.environ.get("FAKE_OUTLOOK")
if mode == "closed":
    print(json.dumps({"error": "Outlook Classic is not running; open it and try again", "code": "not_running"}))
    sys.exit(3)
mails = json.loads((here / "messages.json").read_text(encoding="utf-8"))
if args[:1] == ["folders"]:
    for path in sorted({m["folder"] for m in mails}):
        print(json.dumps({"path": path, "store": "Mailbox", "count": sum(m["folder"] == path for m in mails)}))
    print(json.dumps({"done": True}))
    sys.exit(0)
since = value("--since") or ""
mine = [m for m in mails if m["folder"].lower() == (value("--folder") or "").lower() and m["received"] > since]
sent = [m for m in mine if m["message_id"].lower() not in known]
for m in mine:
    if m["message_id"].lower() in known:
        print(json.dumps({"seen": m["message_id"].lower(), "folder": m["folder"]}))
done = {"done": True, "count": 0, "newest": None, "known": len(mine) - len(sent), "skipped": 0, "older_not_read": 2}
for m in sent:
    if m.get("outlook_wont_give"):
        print(json.dumps({"skipped": m["entry_id"], "subject": m["subject"], "error": "The operation failed."}))
        done["skipped"] += 1
        continue
    print(json.dumps(m), flush=True)
    done["count"] += 1
    done["newest"] = max(done["newest"] or m["received"], m["received"])
if mode != "cut":
    print(json.dumps(done))
"""


def _then_fail(items, error):
    """`items`, then `error` raised: a reader that ends badly after giving what it had."""
    yield from items
    raise error("it ended badly")


def _check_outlook_parts(expect, analyze, mails: list, inbox: Path) -> None:
    """Subfolders are a job's parts (outlook.sync_linked, job_parts), on a made-up job, Quarry Road, whose Outlook
    folder has subfolders: one link reads them all, each a part; a subfolder made later is read; a message re-filed in
    Outlook moves part; the parts say what they hold; folders of other jobs can't be taken in; and from the command
    line, linking reads at once and lists the parts. `analyze` runs analyze.py with the stand-in reader installed,
    whose mailbox is `mails` (written to `inbox`)."""
    from analyzer import outlook
    from analyzer.intel import Intel

    q = "Inbox/Projects/Quarry Rd"

    def mail(folder: str, n: int, subject: str, sender: str, body: str) -> dict:
        """One made-up message as the Outlook reader's mail source sends it (JSON)."""
        return {"folder": folder, "entry_id": f"Q{n}", "message_id": f"<q{n}@example.com>", "conversation_id": "",
                "in_reply_to": "", "references": "", "subject": subject, "from_name": sender,
                "from_address": f"{sender.split()[0].lower()}@example.com", "to": "Robin Lee", "cc": "",
                "date": f"2026-10-{10 + n:02d}T09:00:00-04:00", "received": f"2026-10-{10 + n:02d}T09:00:05-04:00",
                "body": body, "attachments": []}

    quarry = [mail(q, 1, "Quarry Road kickoff", "Pat Delgado", "Kickoff for Quarry Road. RFI 21 is open."),
              mail(f"{q}/Crew data", 2, "Crew data day 1", "Dana Okafor", "Crew 2 shot TOE and EP. See RFI 21."),
              mail(f"{q}/Crew data", 3, "Crew data day 2", "Dana Okafor", "Crew 2 shot the grid for RFI 21."),
              mail(f"{q}/Survey requests", 4, "Survey request 5", "Inés Muñoz", "Please stake CB-21 per CO 7.")]
    reader, own_inbox = _fake_outlook_reader(HOME / "outlook-reader-parts")
    own_inbox.write_text(json.dumps(quarry), encoding="utf-8")
    qdb = HOME / "outlook-shared" / "projects" / "quarry-road.db"
    store = Store(qdb, "Quarry Road")
    try:
        refused = None
        try:
            outlook.link_folder(store, "Inbox/Projects")
        except outlook.OutlookError as error:
            refused = error
        expect(refused and "holds or is inside" in str(refused),
               f"a folder holding other jobs' folders (Elm St, Oak Ave are in Inbox/Projects) is refused ({refused})")
        outlook.link_folder(store, f"{q}/Survey requests")
        expect(outlook.link_folder(store, q) == q and outlook.linked_folders(store) == [q]
               and outlook.link_folder(store, f"{q}/Crew data") == q,
               "linking the folder that holds this job's linked subfolder takes it in; a subfolder of it is already in")
        results = outlook.sync_job(store, reader, processes=False)
        parts = {r["part"]: r["added"] for r in results}
        expect(parts == {"": 1, "Crew data": 2, "Survey requests": 1},
               f"one link reads the folder and each of its subfolders, each a part of the job ({parts})")
        crew = store.query("SELECT f.id FROM files f WHERE f.path = ?", (outlook.folder_path(f"{q}/Crew data"),))
        props = {r["key"]: r["value"] for r in store.query("SELECT key, value FROM props WHERE file_id = ?",
                                                           (crew[0]["id"],))} if crew else {}
        expect(props.get("outlook.part") == "Crew data" and props.get("outlook.linked") == q,
               f"each subfolder's row says its part and the folder it belongs to ({props})")
        # Next month: a new subfolder, and a message re-filed from Crew data to Survey requests.
        quarry.append(mail(f"{q}/Survey requests/2026", 5, "Survey request 6", "Inés Muñoz", "Stake the outfall."))
        quarry[2]["folder"] = f"{q}/Survey requests"
        own_inbox.write_text(json.dumps(quarry), encoding="utf-8")
        again = outlook.sync_job(store, reader, processes=False)
        added = {r["part"]: r["added"] for r in again if r["added"]}
        expect(added == {"Survey requests/2026": 1} and sum(r["moved"] for r in again) == 1,
               f"a subfolder made later is read without linking again, and a re-filed message moves part, read "
               f"once ({added}, moved {sum(r['moved'] for r in again)})")
        Intel(store).build()
        found = {p["part"]: p for p in outlook.job_parts(store)}
        expect({k: v["emails"] for k, v in found.items()} == {outlook.TOP_PART: 1, "Crew data": 1, "Survey requests": 2,
                                                             "Survey requests/2026": 1},
               f"the parts count each email where it is filed now ({ {k: v['emails'] for k, v in found.items()} })")
        expect(found["Crew data"]["senders"] == [("Dana Okafor", 1)] and found["Crew data"]["first"] == "2026-10-12",
               f"a part says who writes and when ({found['Crew data']})")
        about = {name for p in found.values() for name, _n in p["about"]}
        expect(any("21" in name for name in about),
               f"the parts say which documents they're about, from the connections ({about})")
        alone = outlook.link_folder(store, q, subfolders=False)
        quarry.append(mail(f"{q}/Crew data", 6, "Crew data day 3", "Dana Okafor", "Crew 2 shot the outfall."))
        own_inbox.write_text(json.dumps(quarry), encoding="utf-8")
        only = outlook.sync_job(store, reader, processes=False)
        expect(alone == q and [r["part"] for r in only] == [""],
               "a folder linked without its subfolders is read alone")
        outlook.link_folder(store, q, subfolders=True)
        # A copy of one message in a second subfolder: it stays where the job has it, every time.
        as_it_was = list(quarry)
        quarry.append({**quarry[1], "folder": f"{q}/Survey requests", "entry_id": "Q2b"})
        own_inbox.write_text(json.dumps(quarry), encoding="utf-8")
        moves = [sum(r["moved"] for r in outlook.sync_job(store, reader, processes=False)) for _ in range(2)]
        expect(moves == [0, 0], f"a message with a copy in two subfolders doesn't move back and forth ({moves})")
        # One subfolder that can't be read, and a reading cut off after its first message.
        quarry += [mail(f"{q}/Crew data", 7, "Crew data day 4", "Dana Okafor", "Crew 2 shot the weir."),
                   mail(f"{q}/Survey requests", 8, "Survey request 8", "Inés Muñoz", "Stake the weir.")]
        own_inbox.write_text(json.dumps(quarry), encoding="utf-8")
        store.set_meta("mail_added", "")
        stream = outlook._stream

        def cut_off(command, given=None):
            """The reader, ending after the first new message of Crew data."""
            for data in stream(command, given):
                yield data
                if "Crew data" in " ".join(command) and data.get("message_id") == "<q7@example.com>":
                    raise outlook.OutlookError("it ended halfway")

        outlook._stream = cut_off
        try:
            partly = {r["part"]: r for r in outlook.sync_job(store, reader, processes=False)}
        finally:
            outlook._stream = stream
        expect("halfway" in partly["Crew data"].get("error", "") and partly["Survey requests"]["added"] == 1,
               f"a subfolder that can't be read doesn't stop the others ({ {k: v.get('error') for k, v in partly.items()} })")
        store.query("DELETE FROM meta WHERE key = 'mail_added'")
        quarry.append(mail(f"{q}/Crew data", 9, "Crew data day 5", "Dana Okafor", "Crew 2 shot the apron."))
        own_inbox.write_text(json.dumps(quarry), encoding="utf-8")
        outlook._stream = lambda command, given=None: _then_fail(stream(command, given), outlook.OutlookError)
        try:
            outlook.sync_folder(store, f"{q}/Crew data", reader, processes=False, linked=q)
        except outlook.OutlookError:
            pass
        finally:
            outlook._stream = stream
        expect(store.get_meta("mail_added"), "mail kept from a reading cut off halfway still has the connections rebuilt")
        quarry[:] = as_it_was
        outlook.unlink_folder(store, q)
    finally:
        store.close()
    other = Store(HOME / "outlook-shared" / "projects" / "oak-avenue.db")
    try:
        outlook.link_folder(other, "Inbox/Projects/Oak Ave")
    finally:
        other.close()
    # One click: linking from the window (or the command line) reads at once, parts and all, and lists them.
    cli = HOME / "outlook-shared" / "projects" / "quarry-road-2.db"
    Store(cli, "Quarry Road 2").close()
    mails.extend(quarry)
    inbox.write_text(json.dumps(mails), encoding="utf-8")
    code, said = analyze("outlook", "--db", str(cli), "--link", q)
    expect(code == 0 and "with its subfolders" in said and "Reading it now" in said
           and f"Outlook folder {q} > Crew data: 2 new emails" in said and "part by part" in said
           and "Survey requests/2026: 1 email" in said,
           f"linking reads the folder and its parts at once and sums them up ({said.strip()[-600:]})")
    code, said = analyze("outlook", "--db", str(cli), "--list")
    expect(code == 0 and "Crew data: 2 emails, 2026-10-12 to 2026-10-16" in said and "mostly from Dana Okafor (2)" in said,
           f"the job's Outlook folders are listed part by part ({said.strip()[-500:]})")
    # Claude reads through the reader only the folders the person linked to jobs: the job list, kept up to date.
    from types import SimpleNamespace

    from analyzer import actions, connector, plugins

    shared = HOME / "outlook-shared"
    listed = json.loads(outlook.reader_list_path(shared).read_text(encoding="utf-8"))["folders"]
    expect({(f["path"], f["subfolders"], f["job"]) for f in listed} >= {(q, True, "quarry-road-2"),
                                                                      ("Inbox/Projects/Oak Ave", True, "oak-avenue")}
           and not any(f["path"] == "Inbox/Projects" for f in listed),
           f"linking writes the job list the reader's connector for Claude is limited to ({listed})")
    code, said = analyze("outlook", "--db", str(cli), "--unlink", q)
    listed = json.loads(outlook.reader_list_path(shared).read_text(encoding="utf-8"))["folders"]
    expect(code == 0 and not any(f["path"] == q for f in listed), f"an unlinked folder leaves the job list ({listed})")
    store = Store(cli, "Quarry Road 2")
    try:
        outlook.link_folder(store, q, subfolders=False)
    finally:
        store.close()
    listed = outlook.write_reader_list(shared)
    expect(any(f["path"] == q and f["subfolders"] is False for f in listed),
           f"a folder linked without its subfolders is listed so, and the reader keeps them out ({listed})")
    reader_plugin = SimpleNamespace(python=Path(sys.executable), mcp_server={
        "name": "outlook-classic-reader", "module": "outlook_reader_mcp",
        "job_folders_env": "OUTLOOK_READER_FOLDERS_FILE"})
    env = plugins.mcp_entry(reader_plugin)["env"]
    expect(env.get("OUTLOOK_READER_FOLDERS_FILE") == str(projectdb.shared_root() / outlook.READER_LIST),
           f"the reader's entry in Claude names the job list ({env.get('OUTLOOK_READER_FOLDERS_FILE')})")
    page = actions.BY_KEY["outlook-link"]
    expect(page.group == "Outlook" and not page.confirm and "asks the person first" in connector.describe(page)
           and {a.key for a in actions.ACTIONS if a.group == "Outlook"} == {
               "outlook-link", "outlook-sync", "outlook-list", "outlook-unlink", "outlook-sync-all", "outlook-list-all",
               "outlook"},
           "the Outlook pages have a group of their own; linking a folder asks the person when an AI does it, not in "
           "the window, where the person picks it")


def _fake_outlook_reader(folder: Path) -> tuple[list[str], Path]:
    """Write the stand-in mail source into `folder`: (the command that runs it, its messages.json to fill)."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "fake_outlook_reader.py").write_text(FAKE_READER, encoding="utf-8")
    (folder / "asked.json").unlink(missing_ok=True)
    inbox = folder / "messages.json"
    inbox.write_text("[]", encoding="utf-8")
    return [sys.executable, str(folder / "fake_outlook_reader.py")], inbox


def check_outlook() -> bool:
    """Emails from an Outlook folder (analyze.py outlook, analyzer/outlook.py), on a small job of its own: messages
    saved into a drop folder (.eml, an Outlook .msg when the samples are there) are read into the folder's row,
    attachments read and not kept, signature pictures not read, the drop folder emptied; the linked folder read from
    Outlook itself through a stand-in for the reader plug-in (only what's new, Outlook closed, a reader cut short); a
    message already in the job (same Message-ID, from a file in the job folder) or imported before isn't added again;
    the replies join their threads; an update of the job folder leaves the Outlook emails alone; old signature pictures
    are forgotten; a drop folder inside the job folder is refused."""
    from analyzer import mail, outlook, readonly
    from analyzer.intel import Intel
    from analyzer.report import write_report

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    expect(mail.layout_picture("Outlook-a1b2c3d4.png", 22_284) and mail.layout_picture("~WRD0042.jpg", 823)
           and not mail.layout_picture("image001.png", 900) and not mail.layout_picture("Outlook-site.jpg", 900_000),
           "signature pictures: small Outlook-*.png and ~WRD*.jpg only; pasted screenshots and big pictures are read")
    src = HOME / "outlook-job"
    (src / "Email").mkdir(parents=True)
    (src / "Email" / "RFI 12 pipe class.eml").write_bytes(eml_full(
        "Robin Lee <rlee@example.com>", "John Smith <jsmith@example.com>", "Mon, 05 Oct 2026 08:00:00 -0400",
        "RFI 12 pipe class", "Which pipe class is required at MH-3?", "<rfi12-q@example.com>"))
    # A message forwarded as an attachment inside another email: the original isn't "already in the job" because of it.
    forwarded = EmailMessage()
    forwarded["From"], forwarded["Subject"], forwarded["Message-ID"] = "Robin Lee <rlee@example.com>", "Pour schedule", \
        "<pour@example.com>"
    forwarded["Date"] = "Thu, 08 Oct 2026 07:00:00 -0400"
    forwarded.set_content("Wall panel 3 pours Friday.")
    outer = EmailMessage()
    outer["From"], outer["Subject"], outer["Message-ID"] = "John Smith <jsmith@example.com>", "FW: Pour schedule", \
        "<fw-pour@example.com>"
    outer["Date"] = "Thu, 08 Oct 2026 08:00:00 -0400"
    outer.set_content("See below.")
    outer.add_attachment(forwarded)
    (src / "Email" / "FW Pour schedule.eml").write_bytes(outer.as_bytes())
    db = HOME / "outlook-shared" / "projects" / "outlook-test.db"
    store = Store(db, "Outlook test")
    try:
        Runner(src, store, workers=1, backup_every_hours=0).run()
        # As in a job read before the Message-ID was kept: the first import reads it from the stored headers.
        store.query("DELETE FROM props WHERE key = 'email.message_id'")
        store.commit()
        drop = HOME / "outlook-drop"

        def fill() -> None:
            drop.mkdir(exist_ok=True)
            answer = EmailMessage()
            answer["From"], answer["To"] = "John Smith <jsmith@example.com>", "Robin Lee <rlee@example.com>"
            answer["Date"], answer["Subject"] = "Tue, 06 Oct 2026 09:15:00 -0400", "RE: RFI 12 pipe class"
            answer["Message-ID"], answer["In-Reply-To"] = "<rfi12-a@example.com>", "<rfi12-q@example.com>"
            answer.set_content("Class III RCP at MH-3. See the attached response.")
            answer.add_attachment(b"RFI 12 response: Class III RCP at MH-3, 36-inch.\n", maintype="text",
                                  subtype="plain", filename="RFI 12 response.txt")
            answer.add_attachment(_png(2_000, 1), maintype="image", subtype="png", filename="Outlook-a1b2c3d4.png")
            answer.add_attachment(_png(2_000, 2), maintype="image", subtype="png", filename="image001.png")
            (drop / "answer.eml").write_bytes(answer.as_bytes())
            # The question again, as Outlook still has it: already in the job (same Message-ID).
            (drop / "question.eml").write_bytes(eml_full(
                "Robin Lee <rlee@example.com>", "John Smith <jsmith@example.com>", "Mon, 05 Oct 2026 08:00:00 -0400",
                "RFI 12 pipe class", "Which pipe class is required at MH-3?", "<rfi12-q@example.com>"))
            sample = OUTLOOK_SRC / "example_received_unicode.msg"
            if sample.exists():
                shutil.copyfile(sample, drop / sample.name)

        fill()
        (drop / "broken.msg").write_bytes(b"not an Outlook message")
        temp_before = set(readonly.temp_base().iterdir()) if readonly.temp_base().exists() else set()
        result = outlook.import_folder(store, "Inbox/Projects/Elm St", drop, processes=False)
        temp_after = set(readonly.temp_base().iterdir()) if readonly.temp_base().exists() else set()
        msg = (OUTLOOK_SRC / "example_received_unicode.msg").exists()
        expect(result["added"] == 1 + msg and result["already"] == 1,
               f"new messages are added, the one already in the job folder (same Message-ID) isn't ({result})")
        expect(sorted(p.name for p in drop.iterdir()) == ["broken.msg"] and result["failed"]
               and result["failed"][0][0] == "broken.msg",
               "the drop folder is emptied; a file that isn't a message stays there and is reported")
        top = outlook.folder_path("Inbox/Projects/Elm St")
        rows = {r["path"][len(top) + 2:]: dict(r) for r in store.query("SELECT * FROM files WHERE path LIKE ?", (top + "::%",))}
        email = rows.get("2026-10-06 0915 RE: RFI 12 pipe class") or {}
        expect(email.get("kind") == "email" and email.get("status") == "done"
               and "1 signature picture not read" in (email.get("summary") or ""),
               f"an .eml becomes an email in the Outlook folder's row ({email.get('summary')})")
        names = {k.rsplit("::", 1)[-1] for k in rows if k.count("::") == 1}
        expect("RFI 12 response.txt" in names and "image001.png" in names and "Outlook-a1b2c3d4.png" not in names,
               f"attachments are read, the signature picture isn't ({sorted(names)})")
        text = store.full_text(rows["2026-10-06 0915 RE: RFI 12 pipe class::RFI 12 response.txt"]["id"])
        expect("Class III RCP" in text, "an attachment's text is stored, under the email it came from")
        expect(temp_after <= temp_before, "nothing of the messages or attachments is left in the temporary folder")
        if msg:
            expect(any("please ignore" in store.full_text(r["id"]) for r in rows.values() if r["kind"] == "email"),
                   "an Outlook .msg dragged into the drop folder is read too")
        fill()
        expect(outlook.linked_folders(store) == ["Inbox/Projects/Elm St"], "the first import links the folder to the job")
        added_at = store.get_meta("mail_added")
        again = outlook.import_folder(store, None, drop, processes=False)
        expect(store.get_meta("mail_added") == added_at,
               "an import that adds nothing leaves the connections up to date (no rebuild on the next run)")
        expect(again["added"] == 0 and again["already"] == 2 + msg,
               f"importing the same messages again adds nothing, and the job's only folder needn't be named ({again})")
        (drop / "broken.msg").unlink()

        # The linked folder read from Outlook itself, through a stand-in for the Outlook Classic Reader plug-in that
        # streams its messages as it does (JSON lines), newer than what was read last.
        reader, inbox = _fake_outlook_reader(HOME / "outlook-reader")
        mails = [{"folder": "Inbox/Projects/Elm St", "entry_id": "E1", "message_id": "<co4@example.com>",
                  "conversation_id": "", "in_reply_to": "", "references": "", "subject": "CO 4 approved",
                  "from_name": "John Smith", "from_address": "jsmith@example.com", "to": "Robin Lee", "cc": "",
                  "date": "2026-10-07T14:02:00-04:00", "received": "2026-10-07T14:02:05-04:00",
                  "body": "CO 4 is approved.",
                  "attachments": [
                      {"name": "CO 4 summary.txt", "size": 52, "type": 1, "error": None,
                       "data_b64": base64.b64encode(b"Change Order 4: $12,500.00 for added inlet CB-12.\n").decode()},
                      {"name": "image006.png", "size": 2000, "type": 1, "error": None,
                       "data_b64": base64.b64encode(_png(2_000, 1)).decode()},
                      {"name": "CO 4 backup.txt", "size": 48000, "type": 1, "error": None,
                       "data_b64": base64.b64encode(b"Backup for CO 4: inlet CB-12, 1 EA, $12,500.00.\n" * 1_000).decode()},
                      {"name": "Scan of the field sketch.pdf", "size": 90_000_000, "type": 1, "data_b64": None,
                       "error": "too big to read from Outlook"}]}]
        inbox.write_text(json.dumps(mails), encoding="utf-8")
        temp_before = set(readonly.temp_base().iterdir()) if readonly.temp_base().exists() else set()
        synced = outlook.sync_folder(store, "Inbox/Projects/Elm St", reader, processes=False)
        temp_after = set(readonly.temp_base().iterdir()) if readonly.temp_base().exists() else set()
        rows = {r["path"][len(top) + 2:]: dict(r) for r in store.query("SELECT * FROM files WHERE path LIKE ?", (top + "::%",))}
        co4 = rows.get("2026-10-07 1402 CO 4 approved") or {}
        co4_text = store.full_text(co4["id"]) if co4 else ""
        expect(synced["added"] == 1 and "Folder: Inbox/Projects/Elm St" in co4_text and "CO 4 is approved" in co4_text
               and "From: John Smith <jsmith@example.com>" in co4_text and "Message-ID: <co4@example.com>" in co4_text
               and "2026-10-07 1402 CO 4 approved::CO 4 summary.txt" in rows,
               f"a message read from Outlook itself: its headers, body and attachments are stored ({synced})")
        big = rows.get("2026-10-07 1402 CO 4 approved::CO 4 backup.txt") or {}
        expect(big.get("status") == "done" and "inlet CB-12" in store.full_text(big["id"]),
               "a big attachment is read from a temporary copy (not held in memory with the others)")
        expect("2026-10-07 1402 CO 4 approved::image006.png" not in rows
               and hashlib.sha256(_png(2_000, 1)).hexdigest() in json.loads(store.get_meta("signature_pictures") or "[]"),
               "the same logo under another name (image006.png) isn't read either: its fingerprint is remembered")
        expect("Scan of the field sketch.pdf: too big to read from Outlook" in co4_text,
               "an attachment Outlook couldn't give is named in the email, with why")
        expect(temp_after <= temp_before, "nothing of the messages read from Outlook is left in the temporary folder")
        marks = json.loads(store.get_meta(outlook.READ) or "{}")
        expect(marks.get("inbox/projects/elm st") == "2026-10-07T14:02:05-04:00",
               f"the newest message read is remembered for the folder ({marks})")
        # What's new is by Message-ID, not by date: a message filed into the folder today that arrived before the
        # newest one read (here the day before CO 4) is still read, and one Outlook wouldn't give comes again.
        mails.append({**mails[0], "entry_id": "E2", "message_id": "<pour@example.com>", "subject": "Pour schedule",
                      "from_name": "Robin Lee", "from_address": "rlee@example.com", "body": "Wall panel 3 pours Friday.",
                      "date": "2026-10-06T07:00:00-04:00", "received": "2026-10-06T07:00:03-04:00", "attachments": []})
        mails.append({**mails[0], "entry_id": "E5", "message_id": "<rfi14@example.com>", "subject": "RFI 14 grate",
                      "body": "Which grate at CB-14?", "date": "2026-10-08T08:00:00-04:00",
                      "received": "2026-10-08T08:00:01-04:00", "attachments": [], "outlook_wont_give": True})
        inbox.write_text(json.dumps(mails), encoding="utf-8")
        pour = outlook.sync_folder(store, "Inbox/Projects/Elm St", reader, processes=False)
        asked = json.loads((HOME / "outlook-reader" / "asked.json").read_text(encoding="utf-8"))
        expect(pour["added"] == 1 and "<co4@example.com>" in asked[-1]["known"] and "<rfi12-q@example.com>"
               in asked[-1]["known"] and "<pour@example.com>" not in asked[-1]["known"],
               f"the reader is told the Message-IDs the job has (the job folder's too), and a message filed late, or "
               f"only forwarded inside another email, is read ({pour})")
        expect(pour["skipped"] == 1 and any("asked for again next time" in why for _, why in pour["failed"])
               and not store.query("SELECT 1 FROM files WHERE path LIKE ?", (top + "::%RFI 14 grate",)),
               f"a message Outlook wouldn't give is reported and not stored ({pour['failed']})")
        mails[-1].pop("outlook_wont_give")
        inbox.write_text(json.dumps(mails), encoding="utf-8")
        again = outlook.sync_folder(store, "Inbox/Projects/Elm St", reader, processes=False)
        expect(again["added"] == 1 and again["older"] == 2, f"it comes the next time; older mail is counted ({again})")
        quiet = outlook.sync_folder(store, "Inbox/Projects/Elm St", reader, processes=False)
        expect(quiet["added"] == 0 and quiet["newest"] == "2026-10-08T08:00:01-04:00", "nothing new: nothing added")
        os.environ["FAKE_OUTLOOK"] = "closed"
        try:
            closed = None
            try:
                outlook.sync_folder(store, "Inbox/Projects/Elm St", reader, processes=False)
            except outlook.OutlookClosed as error:
                closed = str(error)
        finally:
            os.environ.pop("FAKE_OUTLOOK", None)
        expect(closed and "not running" in closed and json.loads(store.get_meta(outlook.READ))["inbox/projects/elm st"]
               == "2026-10-08T08:00:01-04:00", f"Outlook closed is said plainly, and nothing is marked read ({closed})")
        os.environ["FAKE_OUTLOOK"] = "cut"
        try:
            cut = None
            try:
                outlook.sync_folder(store, "Inbox/Projects/Elm St", reader, processes=False)
            except outlook.OutlookError as error:
                cut = str(error)
        finally:
            os.environ.pop("FAKE_OUTLOOK", None)
        expect(cut and "stopped before it had finished" in cut, f"a reader cut short isn't taken as done ({cut})")
        other = Store(HOME / "outlook-shared" / "projects" / "oak-avenue.db", "Oak Avenue")
        try:
            taken = None
            try:
                outlook.link_folder(other, "Inbox/Projects/Elm St")
            except outlook.OutlookError as error:
                taken = error
            expect(taken and "outlook-test" in str(taken) and outlook.link_folder(other, "Inbox/Projects/Oak Ave")
                   == "Inbox/Projects/Oak Ave",
                   "one Outlook folder goes with one job: another job can't take it, but links its own")
        finally:
            other.close()
        expect(outlook.link_folder(store, "Inbox/Elm St submittals") and len(outlook.linked_folders(store)) == 2,
               "a job can have several Outlook folders")
        several = None
        try:
            outlook.folder_for_import(store, None)
        except outlook.OutlookError as error:
            several = error
        expect(several and "several" in str(several), "with several, an import must name its folder")
        expect(outlook.unlink_folder(store, "INBOX/elm st submittals") and outlook.linked_folders(store)
               == ["Inbox/Projects/Elm St"], "a folder can be unlinked (case doesn't matter)")
        refused = None
        try:
            outlook.import_folder(store, "Inbox", src / "Email")
        except outlook.OutlookError as error:
            refused = error
        expect(refused and "outside the job folder" in str(refused), "a drop folder inside the job folder is refused")
        Intel(store).build()
        thread = store.query("SELECT m.thread_id FROM intel_thread_messages m JOIN files f ON f.id = m.file_id "
                             "WHERE f.id IN (?, ?)", (email.get("id"), store.query(
                                 "SELECT id FROM files WHERE path = 'Email\\RFI 12 pipe class.eml'")[0]["id"]))
        expect(len(thread) == 2 and len({r["thread_id"] for r in thread}) == 1,
               "the reply read from Outlook joins the question's thread from the job folder")
        expect(not store.get_meta("mail_added") or store.get_meta("mail_added") <= store.get_meta("insights_built"),
               "after a rebuild the connections count as up to date")
        # Signature pictures earlier versions read: forgotten, unless another file is a copy of one.
        parent = email["id"]
        for fid, name, dup in (("a" * 16, "Outlook-old.png", None), ("b" * 16, "Outlook-kept.png", None),
                               ("c" * 16, "logo copy.png", "b" * 16)):
            store.query("INSERT INTO files(id, root_id, parent_id, depth, path, name, ext, kind, size, status, "
                        "duplicate_of) VALUES (?, ?, ?, 2, ?, ?, '.png', 'image', 900, ?, ?)",
                        (fid, email["root_id"], parent if fid != "c" * 16 else None, f"x::{name}", name,
                         "duplicate" if dup else "done", dup))
        store.commit()
        dropped = store.drop_layout_pictures()
        left = {r["id"] for r in store.query("SELECT id FROM files WHERE id IN (?, ?)", ("a" * 16, "b" * 16))}
        expect(dropped == 1 and left == {"b" * 16},
               f"old signature pictures are forgotten, one another file is a copy of stays ({dropped}, {left})")
        store.query("DELETE FROM files WHERE id IN (?, ?)", ("b" * 16, "c" * 16))
        store.commit()
        built = store.get_meta("insights_built")
        store.drop_layout_pictures()
        expect(store.get_meta("files_forgotten") and store.get_meta("files_forgotten") >= (built or ""),
               "forgetting signature pictures marks the connections out of date")
        report = write_report(store, HOME / "outlook-report").read_text(encoding="utf-8")
        expect(f"Emails read from Outlook: **{4 + msg}** in 1 folder" in report,
               "REPORT.md counts the emails read from Outlook")
        from analyzer.links import Linker

        expect(Linker(store).url(email["id"]) is None, "a report has no link to open for an email read from Outlook")
    finally:
        store.close()
    # An update of the job folder: the Outlook folder isn't in it, but isn't removed, pending or changed either.
    store = Store(db)
    try:
        runner = Runner(src, store, workers=1, backup_every_hours=0)
        runner.run()
        gone = store.query("SELECT COUNT(*) n FROM props WHERE key = 'gone'")[0]["n"]
        expect(runner.progress["done"] == 0 and not gone and not readonly.changed_files(store, src)
               and store.query("SELECT status FROM files WHERE path = ?", (top,))[0]["status"] == "done",
               "an update of the job folder leaves the Outlook folder alone (not removed, not re-read)")
        from analyzer import series

        series.build(store)
        expect(not store.query("SELECT 1 FROM intel_series WHERE path LIKE '<outlook>%'"),
               "Outlook emails aren't files on the drive, so they have no 'latest version'")
    finally:
        store.close()
    # From the command line, with the stand-in installed as the reader plug-in (a settings folder of its own): link a
    # folder, read every job's linked folders at once, and an update that reads the job's own.
    import subprocess

    from analyzer import actions, plugins

    reader_home = HOME / "outlook-reader"
    (reader_home / "plugin.json").write_text(json.dumps(
        {"name": "fake-outlook-reader", "title": "Outlook reader stand-in", "version": "0.1.0", "analyzer": ">=0.3.3",
         "python": sys.executable, "mail_source": {"module": "fake_outlook_reader"}}), encoding="utf-8")
    settings = HOME / "outlook-settings"
    shutil.rmtree(settings, ignore_errors=True)
    saved = own_settings(settings), os.environ.get("PYTHONPATH")
    try:
        # The link page's Pick list: Outlook's own folders, through the reader plug-in.
        actions._outlook_folders.clear()
        none = actions.pick_rows(db, "outlook_folders")
        expect(none and none[0][0] == "" and "plug-in isn't installed" in none[0][1],
               f"without the reader plug-in, the Pick list says why it's empty ({none})")
        update_page = actions.BY_KEY["update"]
        without = actions.what(update_page)
        plugins.install(reader_home, link=True)
        with_reader = actions.what(update_page)
        expect("Outlook" not in without and with_reader.startswith(update_page.what) and "Outlook folders linked to this "
               "job" in with_reader, "Read new and changed files speaks of the Outlook emails only once a reader plug-in "
               "is installed")
        os.environ["PYTHONPATH"] = str(reader_home)
        os.environ["FAKE_OUTLOOK"] = "closed"
        closed = actions.pick_rows(db, "outlook_folders")
        os.environ.pop("FAKE_OUTLOOK")
        rows = actions.pick_rows(db, "outlook_folders")
        expect(len(closed) == 1 and closed[0][0] == "" and "not running" in closed[0][1]
               and rows == [("Inbox/Projects/Elm St", f"Inbox/Projects/Elm St   ({len(mails)} messages)")]
               and actions.pick_rows(db, "outlook_folders", "elm ST") == rows[:1]
               and actions.pick_rows(db, "outlook_folders", "nothing like it") == [],
               f"the Pick list shows Outlook's folders, narrowed by words; with Outlook closed it says so ({closed}, "
               f"{rows})")
        tree = actions.folder_tree([("Inbox", 5), ("Inbox/Projects", 0), ("Inbox/Projects/Quarry Rd", 1),
                                    ("Inbox/Projects/Quarry Rd/Crew data", 2), ("Inbox/Projects/Quarry Rd/Main job", 1),
                                    ("//Shared Projects/Inbox", 3), ("//Shared Projects/Inbox/Elm St", 1)])
        expect([line for _p, line in tree] == [
            "Inbox   (5 messages)", "└─ Projects   (0 messages)", "   └─ Quarry Rd   (1 message)",
            "      ├─ Crew data   (2 messages)", "      └─ Main job   (1 message)",
            "//Shared Projects/Inbox   (3 messages)", "└─ Elm St   (1 message)"]
               and tree[3][0] == "Inbox/Projects/Quarry Rd/Crew data"
               and [p for p, _l in actions.folder_tree([f for f in [("Inbox", 5), ("Inbox/Projects", 0),
                                                                    ("Inbox/Projects/Quarry Rd", 1)]], "quarry")]
               == ["Inbox", "Inbox/Projects", "Inbox/Projects/Quarry Rd"],
               f"the Pick list is a tree: each subfolder under its folder, by its own name, and narrowing keeps the "
               f"folders it is in ({[line for _p, line in tree]})")
        link_field = actions.BY_KEY["outlook-link"].fields[0]
        expect(link_field.kind == "pick" and link_field.lookup == "outlook_folders",
               "the link page's folder has a Pick button with Outlook's folders")
    finally:
        put_settings_back(saved[0])
        actions._outlook_folders.clear()
        os.environ.pop("FAKE_OUTLOOK", None)
        if saved[1] is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = saved[1]
    env = {**os.environ, "PROJECT_ANALYZER_SETTINGS": str(settings), "PYTHONPATH": str(reader_home),
           "PROJECT_KNOWLEDGE_DIR": str(HOME / "outlook-shared"), "PYTHONIOENCODING": "utf-8"}
    env.pop("FAKE_OUTLOOK", None)

    def analyze(*words: str, closed: bool = False) -> tuple[int, str]:
        """Run analyze.py with the stand-in mail source (as if Outlook were closed when `closed`); (exit code, output)."""
        done = subprocess.run([sys.executable, str(Path(__file__).with_name("analyze.py")), *words], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=600,
                              env={**env, "FAKE_OUTLOOK": "closed"} if closed else env)
        return done.returncode, done.stdout + done.stderr

    mails = json.loads(inbox.read_text(encoding="utf-8"))
    mails.append({**mails[-1], "entry_id": "E3", "message_id": "<sub7@example.com>", "subject": "Submittal 7 returned",
                  "body": "Submittal 7 is returned, approved as noted.", "date": "2026-10-09T10:30:00-04:00",
                  "received": "2026-10-09T10:30:02-04:00"})
    inbox.write_text(json.dumps(mails), encoding="utf-8")
    code, said = analyze("outlook", "--db", str(db), "--link", "Inbox/Elm St submittals", "--link-only")
    expect(code == 0 and "Linked the Outlook folder Inbox/Elm St submittals" in said and "Outlook has no folder" in said
           and "Reading it now" not in said,
           f"--link --link-only links a folder without reading it, and says so when Outlook has no folder by that name "
           f"({said.strip()[-300:]})")
    code, said = analyze("outlook", "--all-jobs", "--list")
    expect(code == 0 and "outlook-test: Inbox/Projects/Elm St; Inbox/Elm St submittals" in said
           and "oak-avenue: Inbox/Projects/Oak Ave" in said, f"--all-jobs --list shows every job's folders ({said})")
    code, said = analyze("outlook", "--sync", "--all-jobs", "--no-intel")
    expect(code == 0 and "--- outlook-test" in said and "--- oak-avenue" in said
           and "Outlook folder Inbox/Projects/Elm St: 1 new emails" in said
           and "Outlook has no folder Inbox/Projects/Oak Ave just now" in said
           and "Outlook has no folder Inbox/Elm St submittals just now" in said,
           f"--sync --all-jobs reads only what's new in every job's linked folders, and names one Outlook hasn't got "
           f"without stopping the others ({said.strip()[-400:]})")
    code, said = analyze("outlook", "--sync", "--all-jobs", closed=True)
    expect(code == 1 and said.count("Outlook mail not read: Outlook Classic is not running") == 1
           and "--- outlook-test" not in said,
           f"with Outlook closed it says so once and stops ({said.strip()[-300:]})")
    code, said = analyze("outlook", "--db", str(db), "--sync", closed=True)
    expect(code == 1 and "not running" in said, f"--sync of one job with Outlook closed fails plainly ({code})")
    code, said = analyze("update", "--db", str(db), "--no-restart", closed=True)
    expect(code == 0 and "Reading the job's linked Outlook folders" in said and "Outlook mail not read" in said,
           f"an update with Outlook closed still ends well; the mail waits ({code}, {said.strip()[-300:]})")
    mails.append({**mails[-1], "entry_id": "E4", "message_id": "<rfi13@example.com>", "subject": "RFI 13 inlet grate",
                  "body": "Which grate at CB-12?", "date": "2026-10-10T08:00:00-04:00",
                  "received": "2026-10-10T08:00:01-04:00"})
    inbox.write_text(json.dumps(mails), encoding="utf-8")
    code, said = analyze("update", "--db", str(db), "--no-restart")
    expect(code == 0 and "Outlook folder Inbox/Projects/Elm St: 1 new emails" in said
           and "2 older messages in it weren't read" in said,
           f"an update reads what's new in the job's linked folders when Outlook is open ({said.strip()[-300:]})")
    env["FAKE_OUTLOOK"] = "cut"
    try:
        code, said = analyze("update", "--db", str(db), "--no-restart")
    finally:
        env.pop("FAKE_OUTLOOK", None)
    expect(code == 1 and "stopped before it had finished" in said,
           f"a reading that fails for another reason fails the update, so a scheduled one shows it ({code})")
    store = Store(db)
    try:
        expect(outlook.link_folder(store, "\\\\Shared Projects\\Inbox\\Elm St") == "//Shared Projects/Inbox/Elm St",
               "a folder in another mailbox keeps its mailbox when linked")
        outlook.unlink_folder(store, "//Shared Projects/Inbox/Elm St")
    finally:
        store.close()
    _check_outlook_parts(expect, analyze, mails, inbox)
    shutil.rmtree(settings, ignore_errors=True)
    print(f"\n{'Result':6} Emails from Outlook")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_files_field() -> bool:
    """A field of several files (actions.Field kind "files", as PDF Crosscheck's "Read PDFs thoroughly" has): each line
    one file, passed as the command's own values in order (or as a repeated option); a file that isn't there stops it
    with its name; a plug-in may use the kind, and Claude's connector names it. And the job never goes through a PDF
    reader plug-in: no `pdfs` step, no `update --thorough-pdfs`, and an older plug-in's "pdf_reader" is only ignored.
    python -c "import selftest, sys; sys.exit(not selftest.check_files_field())" """
    import subprocess

    from analyzer import actions, connector, plugins

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    home = HOME / "files-field"
    shutil.rmtree(home, ignore_errors=True)
    home.mkdir(parents=True)
    a, b = home / "Elm St spec.pdf", home / "MH-3 detail.pdf"
    for path in (a, b):
        path.write_bytes(b"%PDF-1.4\n%%EOF\n")
    plain = actions.Action("t-files", "Plug-ins", "Read PDFs", "", "plugin:t", "read",
                           (actions.Field("", "The PDFs", "files", required=True, name="pdf"),
                            actions.Field("--out", "Where", "folder")), job="none")
    values = {"pdf": f"{a}\n\n  \"{b}\"  \n", "--out": str(home / "out")}
    expect(actions.build_args(plain, values, None) == ["read", f"--out={home / 'out'}", "--", str(a), str(b)],
           f"each file is a value of its own, in order, quotes and empty lines left out "
           f"({actions.build_args(plain, values, None)})")
    with_option = actions.Action("t-files2", "Plug-ins", "Read PDFs", "", "plugin:t", "read",
                                 (actions.Field("--pdf", "The PDFs", "files"),), job="none")
    expect(actions.build_args(with_option, {"--pdf": f"{a}\n{b}"}, None) == ["read", f"--pdf={a}", f"--pdf={b}"],
           "with an option, the option is repeated for each file")
    missing = actions.problems(plain, {"pdf": f"{a}\n{home / 'gone.pdf'}"})
    expect(missing == [f"There is no file {home / 'gone.pdf'}."], f"a file that isn't there is named ({missing})")
    expect(actions.problems(plain, {"pdf": ""}) == ["Fill in: The PDFs."], "none at all: it says to fill it in")
    expect("files" in plugins.KINDS and connector._kind_words(plain.fields[0]) == "a list of files' full paths",
           "a plug-in may use the kind, and the connector tells Claude what it takes")
    # An older PDF Crosscheck's manifest, "pdf_reader" and all, still loads; nothing reads a job through it.
    old = home / "old-plugin"
    old.mkdir()
    (old / "plugin.json").write_text(json.dumps(
        {"name": "old-pdf-reader", "title": "Old PDF reader", "version": "0.1.0", "analyzer": ">=0.3.3",
         "pdf_reader": {"module": "fake_pdf_reader"},
         "pages": [{"key": "old-read", "title": "Read PDFs", "module": "fake_pdf_reader", "command": "read",
                    "job": "none", "fields": [{"name": "pdf", "label": "The PDFs", "kind": "files",
                                               "required": True}]}]}), encoding="utf-8")
    loaded = plugins.load({"name": "old-pdf-reader", "folder": str(old), "enabled": True}, set())
    expect(not loaded.problem and loaded.pages and loaded.pages[0].fields[0].kind == "files"
           and not hasattr(loaded, "pdf_reader"),
           f"an older manifest with pdf_reader loads, its files field too ({loaded.problem or 'ok'})")
    said = subprocess.run([sys.executable, str(Path(__file__).parent / "analyze.py"), "pdfs", "--help"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    update = subprocess.run([sys.executable, str(Path(__file__).parent / "analyze.py"), "update", "--help"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    expect(said.returncode != 0 and "--thorough-pdfs" not in update.stdout and "pdfs" not in actions.BY_KEY
           and not (Path(__file__).parent / "analyzer" / "thorough.py").exists(),
           "a job is never read through a PDF reader plug-in: no pdfs step, no update --thorough-pdfs")
    shutil.rmtree(home, ignore_errors=True)
    print(f"\n{'Result':6} A field of several files")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)

def _offline(path: Path) -> None:
    """Give a file the Windows attribute of a file kept only online (FILE_ATTRIBUTE_OFFLINE, as OneDrive's
    online-only files have; analyzer/pipeline.online_only), without any cloud program involved."""
    import ctypes

    from analyzer.pipeline import OFFLINE

    attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
    if not ctypes.windll.kernel32.SetFileAttributesW(str(path), attrs | OFFLINE):
        raise OSError(f"could not mark {path} as offline")


def check_people() -> bool:
    """Who worked on the job and when (kb.py people, analyzer/people.py), on the connected test job: the days someone
    sent an email or authored a document are their "worked" range; the files naming them their "named" range; a
    person only ever named has no worked range; a name two people share counts for neither; kb.py people works."""
    import subprocess

    from analyzer.people import _keys, people

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    expect(_keys("Robin Lee <rlee@example.com>") == {"rlee@example.com", "robin lee"}
           and "robin lee" in _keys("Lee, Robin"), "a sender line gives its address and name ('Lee, Robin' too)")
    store = Store(DB)
    try:
        rows = {r["name"]: r for r in people(store)}
        dana = rows.get("Dana Okafor", {})
        expect(dana.get("worked_from") == "2026-01-15" and dana.get("worked_until") == "2026-10-13"
               and dana.get("emails_sent", 0) >= 4,
               f"someone's emails give the days they worked on the job ({ {k: dana.get(k) for k in ('worked_from', 'worked_until', 'emails_sent')} })")
        expect(all(bool(r["emails_sent"] or r["documents"]) == bool(r["worked_from"]) for r in rows.values()),
               "a worked range comes only from emails sent or documents authored (someone only named has none)")
        order = [r["worked_from"] for r in rows.values() if r["worked_from"]]
        expect(list(people(store)) and [r["worked_from"] for r in people(store) if r["worked_from"]] == sorted(order),
               "those who worked on the job come first, by when they started")
        expect([r["name"] for r in people(store, "okafor")] == ["Dana Okafor"], "--name picks people by a part of a name")
        from analyzer.intel import _resolve_people

        portal = "noreply@portal.example.com"
        found = _resolve_people([("John Smith", portal, "f1", True), ("Robin Lee", portal, "f2", True),
                                 ("Elm Portal", portal, "f3", True), ("John Smith", "js@example.com", "f4", True),
                                 ("Robin Lee", "", "f5", True)])
        inbox = "permits@example.gov"
        both = _resolve_people([("John Smith", inbox, "f1", True), ("Robin Lee", inbox, "f2", True)])
        expect(sorted((p["name"], sorted(p["files"])) for p in both) == [("John Smith", ["f1"]), ("Robin Lee", ["f2"])],
               f"two people who write from one shared inbox stay two, and the inbox isn't a third ({both})")
        expect(sorted((p["name"], sorted(p["files"])) for p in found) == [("John Smith", ["f1", "f4"]), ("Robin Lee", ["f2", "f5"])],
               f"people a service writes for from one noreply address stay apart ({[(p['name'], p['aliases']) for p in found]})")
    finally:
        store.close()
    # On a copy: a Word file Dana last saved, made from Robin Lee's template; a PDF whose author field is Robin Lee;
    # "Mike" alone in a sign-off.
    import shutil
    import sqlite3

    copy = TEMP / "people-check.db"
    shutil.copy(DB, copy)
    con = sqlite3.connect(copy)
    try:
        # ...and an old standard Dana last saved in 2006, brought into the job for reference.
        for fid, kind, name, when in (("a" * 16, "word", "Pipe memo.docx", "2026-01-10T10:00:00Z"),
                                      ("b" * 16, "pdf", "Pipe memo.pdf", "2026-01-10T10:00:00Z"),
                                      ("c" * 16, "word", "Old standard.docx", "2006-05-22T10:00:00Z")):
            con.execute("INSERT INTO files (id, root_id, depth, path, name, ext, kind, status, doc_date, author) "
                        "VALUES (?, ?, 0, ?, ?, ?, ?, 'done', ?, 'Robin Lee')",
                        (fid, fid, name, name, name[-5:].lstrip("."), kind, when))
        con.executemany("INSERT INTO props (file_id, key, value) VALUES (?, ?, ?)",
                        [("a" * 16, "doc.creator", "Robin Lee"), ("a" * 16, "doc.last_modified_by", "Dana Okafor"),
                         ("a" * 16, "doc.modified", "2026-01-12T09:00:00Z"), ("b" * 16, "pdf.author", "Robin Lee"),
                         ("c" * 16, "doc.last_modified_by", "Dana Okafor")])
        con.execute("INSERT INTO intel_entities (id, type, name, aliases, files) "
                    "VALUES ('person:mike', 'person', 'Mike', '[\"Mike\"]', 3)")
        con.commit()
    finally:
        con.close()
    store = Store(copy)
    try:
        rows = {r["name"]: r for r in people(store)}
    finally:
        store.close()
        for leftover in (copy, Path(f"{copy}-wal"), Path(f"{copy}-shm")):
            leftover.unlink(missing_ok=True)
    dana, robin = rows.get("Dana Okafor", {}), rows.get("Robin Lee", {})
    expect(dana.get("worked_from") == "2026-01-10" and dana.get("documents") == 1
           and robin.get("documents", 0) == 0 and robin.get("worked_from") != "2026-01-10",
           "a document counts for its last saver, not for its template's creator, a PDF's author field, or a "
           "reference document from before the job (2006) "
           f"({ {k: dana.get(k) for k in ('worked_from', 'documents')} }, Robin Lee {robin.get('documents')})")
    expect("Mike" not in rows, "a first name alone, with no address, isn't listed as one person")
    out = subprocess.run([sys.executable, "kb.py", "people", "--db", str(DB)], cwd=Path(__file__).resolve().parent,
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    expect("Dana Okafor" in out and "2026-01-15 to 2026-10-13" in out, "kb.py people prints the list")
    print(f"\n{'Result':6} People and when they worked")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_new_computer() -> bool:
    """Moving the whole knowledge base to another computer where the job folder is somewhere else (a different drive,
    several folders deeper), with the commands docs/TRANSFER-AND-MERGE.md gives, run as the user would: each
    "computer" is its own shared folder (PROJECT_KNOWLEDGE_DIR) and every step is a separate kb.py / analyze.py
    process. Proves: export, import-package --source <new place>, copying practices.json, the MCPs' know-how and the
    job's User Knowledge folder, then run on the new place reads nothing again and loses nothing (facts, practices,
    user knowledge, the job's files with no 'removed' ones), and the new place names the job. Then the other way:
    the whole shared folder copied as it is, then run on the new place with --moved."""
    import subprocess

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    repo = Path(__file__).resolve().parent
    base = HOME / "move"
    here_shared, there_shared, copied_shared = base / "this PC", base / "work PC", base / "work PC (copied)"
    job_here = base / "D" / "1234 Elm St"
    job_there = base / "P" / "Projects" / "2026" / "Active" / "1234 Elm St"
    (job_here / "Survey").mkdir(parents=True)
    (job_here / "Email").mkdir()
    (job_here / "notes.txt").write_text("Kickoff: the culvert at MH-3 is 36-inch RCP. Survey at 12+50.\n", encoding="utf-8")
    (job_here / "Survey" / "CP.csv").write_text("1,5000.00,2000.00,700.00,CP\n", encoding="utf-8")
    (job_here / "Email" / "RFI 12.eml").write_bytes(eml_full(
        "Robin Lee <rlee@example.com>", "John Smith <jsmith@example.com>", "Mon, 05 Oct 2026 08:00:00 -0400",
        "RFI 12 pipe class", "Which pipe class is required at MH-3?", "<rfi12-move@example.com>"))
    project = "Elm Street Drainage"
    slug = "elm-street-drainage"

    def cli(shared: Path, *argv: str) -> tuple[int, str]:
        """Run one of this repo's scripts with `shared` as the shared folder, as on that computer; (exit code, output)."""
        env = dict(os.environ, PROJECT_KNOWLEDGE_DIR=str(shared), PROJECT_ANALYZER_TEMP=str(TEMP),
                   PYTHONIOENCODING="utf-8")
        r = subprocess.run([sys.executable, *argv], cwd=repo, env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600)
        return r.returncode, r.stdout + r.stderr

    def db_of(shared: Path):
        """The test job's database in that shared folder, opened read-only."""
        import sqlite3

        con = sqlite3.connect((shared / "projects" / f"{slug}.db").resolve().as_uri() + "?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        return con

    # This computer: the job read, a fact recorded, a practice, a document of the user's own, the MCPs' know-how.
    code, out = cli(here_shared, "analyze.py", "run", str(job_here), "--project", project, "--no-intel", "--no-restart")
    cli(here_shared, "kb.py", "add-fact", "--project", project, "--fact", "The culvert at MH-3 is 36-inch RCP.",
        "--source", "notes.txt")
    cli(here_shared, "kb.py", "practices", "add", "Storm pipe minimum slope is 0.5%.")
    guide = here_shared / "projects" / slug / "User Knowledge" / "Proposal guide.txt"
    guide.parent.mkdir(parents=True, exist_ok=True)
    guide.write_text("Proposals list every structure by its MH or CB number.\n", encoding="utf-8")
    for tool in ("tbc", "civil3d"):
        (here_shared / tool).mkdir(exist_ok=True)
        (here_shared / tool / "preferences.json").write_text('[{"id": 100001, "text": "Plot at 1:30."}]', encoding="utf-8")
    expect(code == 0, f"this computer: the job is read ({out.strip().splitlines()[-1] if out.strip() else code})")

    # 1-3. Export the job; copy the rest of the knowledge base.
    package = base / "Handover" / "elm.db"
    package.parent.mkdir(parents=True)
    code, out = cli(here_shared, "kb.py", "export", "--project", project, "--to", str(package))
    expect(code == 0 and package.exists(), "export: one package file with everything known about the job")
    # The job folder on the work computer: a copy of the project folder, several folders deeper on another drive.
    shutil.copytree(job_here, job_there, copy_function=shutil.copy2)
    there_shared.mkdir(parents=True)
    shutil.copy2(here_shared / "practices.json", there_shared / "practices.json")
    for tool in ("tbc", "civil3d"):
        shutil.copytree(here_shared / tool, there_shared / tool)
    shutil.copytree(here_shared / "projects" / slug, there_shared / "projects" / slug)

    # 5. Import the job, pointing at where it is there; 6. the first read there.
    code, out = cli(there_shared, "kb.py", "import-package", str(package), "--source", str(job_there))
    expect(code == 0 and (there_shared / "projects" / f"{slug}.db").exists(), "import-package --source <its place there>")
    code, out = cli(there_shared, "analyze.py", "run", str(job_there), "--project", project, "--not-a-copy",
                    "--no-intel", "--no-restart")
    con = db_of(there_shared)
    try:
        meta = {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM meta")}
        expect(code == 0 and "nothing changed" in out and meta.get("source_root") == str(job_there.resolve()),
               "the first run there reads nothing again: the job folder's new place, files matched by their path")
        expect(not con.execute("SELECT 1 FROM props WHERE key = 'gone'").fetchone()
               and con.execute("SELECT COUNT(*) FROM files WHERE depth = 0 AND path NOT LIKE '<%'").fetchone()[0] == 3,
               "no file of the job is taken as removed")
        expect(con.execute("SELECT 1 FROM facts WHERE fact LIKE '%36-inch RCP%' AND retired IS NULL").fetchone(),
               "the facts recorded on the first computer are there")
        expect(con.execute("SELECT status FROM files WHERE path LIKE '<user knowledge>%Proposal guide.txt'").fetchone()
               and meta.get("copy_status", "").startswith("not a copy"),
               "the job's User Knowledge document is read there; --not-a-copy says it is the live folder")
    finally:
        con.close()
    code, out = cli(there_shared, "kb.py", "practices", "list")
    expect("0.5%" in out and (there_shared / "tbc" / "preferences.json").exists(),
           "the practices and the MCPs' own know-how came along")
    sys.path.insert(0, str(repo))
    from analyzer import projectdb as pdb

    expect(pdb.job_for_folder(job_there, there_shared) == there_shared / "projects" / f"{slug}.db",
           "a drawing or TBC project in the new place names the job (how the MCPs find it)")

    # The other way: the whole shared folder copied as it is, the job folder in its new place, the old one still there.
    shutil.copytree(here_shared, copied_shared)
    code, out = cli(copied_shared, "analyze.py", "run", str(job_there), "--project", project, "--no-intel",
                    "--no-restart")
    expect(code == 1 and "--moved" in out, "a copied shared folder: the old job folder is still there, so --moved is asked for")
    code, out = cli(copied_shared, "analyze.py", "run", str(job_there), "--project", project, "--moved",
                    "--not-a-copy", "--no-intel", "--no-restart")
    con = db_of(copied_shared)
    try:
        expect(code == 0 and "nothing changed" in out and not con.execute("SELECT 1 FROM props WHERE key = 'gone'").fetchone()
               and con.execute("SELECT 1 FROM facts WHERE fact LIKE '%36-inch RCP%'").fetchone(),
               "...with --moved it reads nothing again and keeps everything")
    finally:
        con.close()
    print(f"\n{'Result':6} Moving to another computer")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_document_dates() -> bool:
    """A document made from someone else's or a template keeps that one's "created" date; it is dated by its last
    save instead (extract.office_date), both when read and, for documents read before, from their stored
    properties (Store.redate_documents), which marks the connections out of date."""
    from analyzer import intel
    from analyzer.extract import office_date

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    expect(office_date("2024-07-10T19:23:00Z", "2025-09-22T18:13:00Z", "P. Smith", "R. Jones") == "2025-09-22T18:13:00Z",
           "made from someone else's form, saved months later: dated by the last save")
    expect(office_date("2024-07-10T19:23:00Z", "2025-09-22T18:13:00Z", "R. Jones", "R. Jones") == "2024-07-10T19:23:00Z",
           "one person's own document edited over months: dated when it was created, as before")
    expect(office_date("2026-10-01T08:00:00Z", "2026-10-09T08:00:00Z", "P. Smith", "R. Jones") == "2026-10-01T08:00:00Z",
           "a document someone else finished within the month: dated when it was created")
    db = HOME / "dates-shared" / "projects" / "dates-test.db"
    store = Store(db, "Dates test")
    try:
        store.query("INSERT INTO files(id, root_id, parent_id, depth, path, name, ext, kind, status, doc_date) VALUES "
                    "(?, ?, NULL, 0, 'Field\\Daily report 2025-09-22.docx', 'Daily report 2025-09-22.docx', '.docx', "
                    "'document', 'done', '2024-07-10T19:23:00Z')", ("d" * 16, "d" * 16))
        store.insert_many("INSERT INTO props(file_id, key, value) VALUES (?, ?, ?)", [
            ("d" * 16, "doc.created", "2024-07-10T19:23:00Z"), ("d" * 16, "doc.modified", "2025-09-22T18:13:00Z"),
            ("d" * 16, "doc.creator", "P. Smith"), ("d" * 16, "doc.last_modified_by", "R. Jones")])
        store.set_meta("intel_started", "2026-10-01T00:00:00.000Z")
        store.set_meta("insights_built", "2026-10-01T01:00:00.000Z")
        store.set_meta("intel_code", intel.code_fingerprint())
        store.set_meta("last_run_started", "2026-10-01T00:00:00.000Z")
        expect(intel.up_to_date(store), "(the connections start out up to date)")
        changed = store.redate_documents()
        row = store.query("SELECT doc_date FROM files WHERE id = ?", ("d" * 16,))[0]
        expect(changed == 1 and row["doc_date"] == "2025-09-22T18:13:00Z",
               "a document read before is re-dated from its stored properties, nothing read again")
        expect(not intel.up_to_date(store), "...and the connections are rebuilt on the next run")
        expect(store.redate_documents() == 0, "re-dating again changes nothing")
    finally:
        store.close()
    print(f"\n{'Result':6} Document dates")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def _folders_edit(survey: Path, later: float) -> None:
    """check_job_folders' change between runs (run in a separate process): the survey folder's control file changes."""
    (survey / "CP.txt").write_text("CP-7 N 5000.00 E 2000.00 EL 700.12 (re-shot)\n", encoding="utf-8")
    os.utime(survey / "CP.txt", (later, later))


def check_job_folders() -> bool:
    """A job with more than one folder (`run ... --also FOLDER`): the other folder's files are read with the job
    folder's under "<job folder: NAME>\\", references into it are found, reports link into it, an update reads both,
    the folder can be moved or removed, and its path names the job. A different folder given as the job folder while
    the old one is still there is refused (without --moved), so its files aren't all taken as removed."""
    import contextlib
    import subprocess

    import analyze
    from analyzer.links import Linker

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    base = HOME / "folders"
    job, survey, other = base / "D" / "1234 Elm St", base / "P" / "Survey", base / "E" / "Elsewhere"
    for folder in (job, survey, other):
        folder.mkdir(parents=True)
    (survey / "CP.txt").write_text("CP-7 N 5000.00 E 2000.00 EL 700.00\n", encoding="utf-8")
    (survey / "Notes").mkdir()
    (survey / "Notes" / "crew.txt").write_text("Crew set CP-7 on the north bank.\n", encoding="utf-8")
    (job / "Control.txt").write_text(f"Survey control: see {survey / 'CP.txt'}\n", encoding="utf-8")
    (other / "readme.txt").write_text("Another job's file.\n", encoding="utf-8")
    db = HOME / "folders-shared" / "projects" / "folders-test.db"

    def cli(*argv: str) -> tuple[int, str]:
        """Run an analyze.py command in this process on the test database; (exit code, output)."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = analyze.main([*argv, "--db", str(db), "--no-restart", "--no-intel"])
        return code, out.getvalue()

    code, out = cli("run", str(job), "--not-a-copy", "--also", str(survey))
    store = Store(db)
    try:
        rows = {r["path"]: dict(r) for r in store.query("SELECT id, path, status FROM files WHERE depth = 0")}
        prefix = projectdb.folder_prefix("Survey")
        expect(code == 0 and rows.get(prefix + "CP.txt", {}).get("status") == "done"
               and prefix + "Notes\\crew.txt" in rows and "Control.txt" in rows,
               f"--also: the other folder's files are read with the job folder's, under '{prefix}' ({sorted(rows)})")
        expect(projectdb.job_folders(store.get_meta("job_folders")) == [{"name": "Survey", "path": str(survey.resolve())}],
               "the other folder is remembered for the job")
        # A path written in one folder pointing into the other (made-up drives: this test's folders are under
        # AppData, where paths count as program files and aren't resolved).
        from analyzer.references import Resolver

        real = store.get_meta("job_folders")
        store.set_meta("job_folders", json.dumps([{"name": "Survey", "path": "Q:\\Survey"}]))
        found = Resolver(store, "R:\\Jobs\\1234 Elm St").resolve(
            {"raw": "Q:\\Survey\\CP.txt", "normalized": "Q:\\Survey\\CP.txt", "file_path": "Control.txt"})
        store.set_meta("job_folders", real)
        expect(found["status"] == "found" and found["target_path"] == prefix + "CP.txt",
               f"a path written in one folder that points into the other is found ({found})")
        url = Linker(store).url(rows[prefix + "CP.txt"]["id"])
        expect(url and url.endswith("/P/Survey/CP.txt"), f"a report links to the file in its own folder ({url})")
        expect(projectdb.job_for_folder(survey, HOME / "folders-shared") == db,
               "the other folder's path names the job (as the job folder's does)")
    finally:
        store.close()
    subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import selftest; from pathlib "
                    "import Path; selftest._folders_edit(Path(sys.argv[2]), float(sys.argv[3]))",
                    str(Path(__file__).resolve().parent), str(survey), str(time.time() + 120)], check=True)
    code, out = cli("update")
    store = Store(db)
    try:
        cp = store.query("SELECT id FROM files WHERE path = ?", (prefix + "CP.txt",))[0]["id"]
        expect(code == 0 and "re-shot" in store.full_text(cp) and not store.query("SELECT 1 FROM props WHERE key = 'gone'"),
               "an update reads every folder of the job (the changed file again), nothing taken as removed")
    finally:
        store.close()
    code, out = cli("run", str(other))
    expect(code == 1 and "--moved" in out and "--also" in out,
           "a different folder as the job folder, while the old one is still there, is refused and says what to do")
    code, out = cli("run", str(job), "--also", str(job / ".." / ".." / "D"))
    expect(code == 1 and "read twice" in out, "a folder holding the job folder (files read twice) is refused")
    twin = base / "T" / "Survey"
    twin.mkdir(parents=True)
    (twin / "levels.txt").write_text("BM-2 EL 702.10\n", encoding="utf-8")
    code, out = cli("run", str(job), "--also", str(twin))
    store = Store(db)
    try:
        names = [f["name"] for f in projectdb.job_folders(store.get_meta("job_folders"))]
        expect(code == 0 and names == ["Survey", "Survey 2"] and store.query(
            "SELECT 1 FROM files WHERE path = ?", (projectdb.folder_prefix("Survey 2") + "levels.txt",)),
               f"--also with another folder of a name the job has, while that one is still there: added beside it ({names})")
    finally:
        store.close()
    cli("run", str(job), "--remove-folder", "Survey 2")
    moved = base / "Q" / "Survey"
    _move_folder(survey, moved)
    code, out = cli("run", str(job), "--also", str(moved))

    def gone_in_survey(store) -> set:
        """Paths of the second folder's files that are marked removed (props `gone`)."""
        return {r["path"] for r in store.query("SELECT f.path FROM files f JOIN props p ON p.file_id = f.id WHERE "
                                                "p.key = 'gone'") if r["path"].startswith(prefix)}

    store = Store(db)
    try:
        expect(code == 0 and "it is" in out and projectdb.job_folders(store.get_meta("job_folders"))[0]["path"]
               == str(moved.resolve()) and not gone_in_survey(store),
               "--also with a folder of the same name when that one is gone: that folder moved (nothing taken as removed)")
    finally:
        store.close()
    _move_folder(moved, base / "Q" / "Survey away")
    code, out = cli("update")
    store = Store(db)
    try:
        expect(code == 0 and store.get_meta("source_unchanged") == "yes" and not gone_in_survey(store)
               and not store.query("SELECT 1 FROM files WHERE status = 'failed'"),
               "a folder of the job that isn't there (drive not connected): left out, nothing removed, failed or 'changed'")
    finally:
        store.close()
    code, out = cli("run", str(job), "--remove-folder", "Survey")
    store = Store(db)
    try:
        gone = gone_in_survey(store)
        expect(code == 0 and gone == {prefix + "CP.txt", prefix + "Notes\\crew.txt"}
               and not projectdb.job_folders(store.get_meta("job_folders")),
               f"--remove-folder: its files are marked removed, their knowledge kept ({sorted(gone)})")
    finally:
        store.close()
    print(f"\n{'Result':6} More than one folder per job")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def _online_edit(src: Path, later: float) -> None:
    """check_online_only's changes between its runs (run in a separate process): a new file and the report's new
    version, both then kept only online."""
    (src / "cloud.txt").write_text("Only in OneDrive: survey control at CP-7.\n", encoding="utf-8")
    (src / "report.txt").write_text("Version 2 of the drainage report, changed online.\n", encoding="utf-8")
    os.utime(src / "report.txt", (later, later))
    _offline(src / "cloud.txt")
    _offline(src / "report.txt")
    _mbox(src / "box.mbox", [("b1@example.com", "Pour log", "Panel 1 poured.")])
    os.utime(src / "box.mbox", (later, later))
    _offline(src / "box.mbox")


def _move_folder(old: Path, new: Path) -> None:
    """Move a folder from a separate process (the test's own process protects the job's folders)."""
    import subprocess

    subprocess.run([sys.executable, "-c", "import os, sys; os.makedirs(os.path.dirname(sys.argv[2]), exist_ok=True); "
                    "os.rename(sys.argv[1], sys.argv[2])", str(old), str(new)], check=True)


def check_online_only() -> bool:
    """Files kept only online (OneDrive) aren't opened, so nothing is downloaded: a new one is listed with status
    `online`, one read before keeps its knowledge (even if it changed), neither is taken as removed, and `survey` and
    `verify-source` count them without reading them. With --download-online-files they are read."""
    import contextlib
    from argparse import Namespace

    import analyze
    from analyzer import readonly

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    if os.name != "nt":
        print("\n(online-only files: Windows only; skipped)")
        return True
    src = HOME / "online-job"
    src.mkdir(parents=True)
    (src / "local.txt").write_text("Kept on this computer: crew staked 12+50.\n", encoding="utf-8")
    (src / "report.txt").write_text("Version 1 of the drainage report.\n", encoding="utf-8")
    db = HOME / "online-shared" / "projects" / "online-test.db"

    def run(download: bool = False) -> Runner:
        """One run on the folder with online-only files, downloading them when `download`."""
        store = Store(db, "Online test")
        runner = Runner(src, store, workers=1, backup_every_hours=0, download_online=download)
        runner.run()
        store.close()
        return runner

    import subprocess

    run()
    # From another process, as OneDrive would change them (this one protects the job folder).
    subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import selftest; from pathlib "
                    "import Path; selftest._online_edit(Path(sys.argv[2]), float(sys.argv[3]))",
                    str(Path(__file__).resolve().parent), str(src), str(time.time() + 120)], check=True)
    # A mailbox an earlier run stopped half way through, the same file as now (kept only online since).
    from analyzer.pipeline import file_id, iso_time

    box = os.stat(src / "box.mbox")
    store = Store(db)
    store.query("INSERT INTO files(id, root_id, parent_id, depth, path, name, ext, kind, size, mtime, status) VALUES "
                "(?, ?, NULL, 0, 'box.mbox', 'box.mbox', '.mbox', 'mailbox', ?, ?, 'running')",
                (file_id("box.mbox"), file_id("box.mbox"), box.st_size, iso_time(box.st_mtime)))
    store.commit()
    store.close()
    second = run()
    store = Store(db)
    try:
        rows = {r["path"]: r for r in store.query("SELECT path, status, sha256 FROM files")}
        expect(rows["box.mbox"]["status"] == "online" and second.progress["done"] == 0,
               "a mailbox stopped half way and now kept only online isn't resumed (that would download it)")
        expect(sorted(p for p, _ in second.online) == ["box.mbox", "cloud.txt", "report.txt"]
               and rows["cloud.txt"]["status"] == "online" and not rows["cloud.txt"]["sha256"],
               f"a file kept only online is listed as `online` and not opened ({second.online})")
        expect(rows["report.txt"]["status"] == "done" and "Version 1" in store.full_text(
            store.query("SELECT id FROM files WHERE path = 'report.txt'")[0]["id"]),
               "a file read before that is now kept only online keeps what is known about it")
        expect(not store.query("SELECT 1 FROM props WHERE key = 'gone'"), "neither is taken as removed")
        not_checked = readonly.rehash(store, src)
        expect(not_checked == ["report.txt (kept only online: not checked)"],
               f"verify-source doesn't read (download) a file kept only online ({not_checked})")
        from analyzer.report import write_report

        said = write_report(store, HOME / "online-report").read_text(encoding="utf-8")
        expect("| online | 2 |" in said, "the report's table of statuses has the files kept only online")
    finally:
        store.close()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        analyze.cmd_survey(Namespace(source=str(src), workers=4))
    expect("3 files" in out.getvalue() and "kept only online" in out.getvalue(),
           "survey says how many files are kept only online")
    third = run(download=True)
    store = Store(db)
    try:
        rows = {r["path"]: r for r in store.query("SELECT id, path, status FROM files")}
        expect(not third.online and rows["cloud.txt"]["status"] == "done"
               and "CP-7" in store.full_text(rows["cloud.txt"]["id"])
               and "Version 2" in store.full_text(rows["report.txt"]["id"]),
               "with --download-online-files they are read (the changed one again)")
    finally:
        store.close()
    fourth = run()
    expect(not fourth.online, f"files read before and unchanged online aren't reported again ({fourth.online})")
    store = Store(db)
    try:
        expect(not readonly.changed_files(store, src), "nor taken as changed by the end-of-run check")
    finally:
        store.close()
    print(f"\n{'Result':6} Files kept only online")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def _survey_samples(folder: Path) -> None:
    """Small made-up files of each survey_formats kind: a LAS 1.2 header, an E57 with one scan, a .ctb and a .stb,
    a two-line shapefile with its dBASE table, a SQLite survey database, a RINEX observation file, and a .las that is
    AutoCAD layer states (text)."""
    import sqlite3
    import struct
    import zlib

    folder.mkdir(parents=True, exist_ok=True)
    las = bytearray(227)
    las[0:4] = b"LASF"
    las[24:26] = bytes([1, 2])
    las[26:32] = b"SCAN 1"
    las[58:66] = b"TestScan"
    struct.pack_into("<HHHIIBHI", las, 90, 100, 2026, 227, 227, 0, 1, 28, 1500)
    struct.pack_into("<6d", las, 179, 5200.0, 5000.0, 2400.0, 2300.0, 712.5, 698.25)
    (folder / "north reach.las").write_bytes(bytes(las))
    (folder / "layer states.las").write_text("  0\nLAYERSTATEDICTIONARY\n  0\nLAYERSTATE\n  1\nPLAN - EXISTING\n",
                                             encoding="utf-8")
    xml = ('<e57Root xmlns="http://www.astm.org/COMMIT/E57/2010-e57-v1.0" type="Structure"><data3D type="Vector">'
           '<vectorChild type="Structure"><name type="String">Station 1</name><sensorVendor type="String">Trimble'
           '</sensorVendor><sensorModel type="String">X9</sensorModel><points type="CompressedVector" '
           'recordCount="4096"/><pose type="Structure"><translation type="Structure"><x type="Float">5010.5</x>'
           '<y type="Float">2310.25</y><z type="Float">701</z></translation></pose></vectorChild></data3D>'
           '</e57Root>').encode()
    logical, page = b"\0" * 48 + xml, 1024
    physical = bytearray()
    for i in range(0, len(logical), page - 4):
        physical += logical[i:i + page - 4].ljust(page - 4, b"\0") + b"CRC!"
    struct.pack_into("<8sIIQQQQ", physical, 0, b"ASTM-E57", 1, 0, len(physical), 48, len(xml), page)
    (folder / "scan.e57").write_bytes(bytes(physical))
    for name, kind, body in (
            ("company.ctb", "CTBVER1", 'plot_style{\n 0{\n  name="Color_1\n  color=-16777216\n  screen=100\n  '
                                       'lineweight=10\n }\n 1{\n  name="Color_2\n  color=-16777216\n  screen=100\n  '
                                       'lineweight=10\n }\n 2{\n  name="Color_3\n  color=-1006632961\n  screen=50\n'
                                       '  lineweight=0\n }\n}\ncustom_lineweight_table{\n 0=0.0\n 10=0.35 (>A2N1^%Z/D ^=0)\n}\n'),
            ("named.stb", "STBVER1", 'plot_style{\n 0{\n  name="Normal\n  color=-1006632961\n  screen=100\n  '
                                     'lineweight=0\n }\n 1{\n  name="Screened_60%\n  color=-1023410176\n  screen=60\n'
                                     '  lineweight=0\n }\n}\ncustom_lineweight_table{\n 0=0.0\n}\n')):
        packed = zlib.compress(body.encode("latin-1"))
        head = f"PIAFILEVERSION_2.0,{kind},compress\r\npmzlibcodec".encode().ljust(48, b" ")
        (folder / name).write_bytes(head + struct.pack("<III", 0, len(body), len(packed)) + packed)
    records = b""
    for i, (x0, x1) in enumerate(((5000.0, 5100.0), (5100.0, 5200.0)), 1):
        content = struct.pack("<i4dii", 3, x0, 2300.0, x1, 2400.0, 1, 2) + struct.pack("<i", 0) + \
            struct.pack("<4d", x0, 2300.0, x1, 2400.0)
        records += struct.pack(">ii", i, len(content) // 2) + content
    header = struct.pack(">i5ii", 9994, 0, 0, 0, 0, 0, (100 + len(records)) // 2) + struct.pack("<ii", 1000, 3) + \
        struct.pack("<8d", 5000.0, 2300.0, 5200.0, 2400.0, 0, 0, 0, 0)
    (folder / "alignment.shp").write_bytes(header + records)
    fields = b"NAME".ljust(11, b"\0") + b"C" + b"\0" * 4 + bytes([10]) + b"\0" * 15
    dbf = struct.pack("<B3BIHH20x", 3, 126, 10, 28, 2, 32 + len(fields) + 1, 11) + fields + b"\r"
    dbf += b" " + b"CL-NORTH".ljust(10) + b" " + b"CL-SOUTH".ljust(10) + b"\x1a"
    (folder / "alignment.dbf").write_bytes(dbf)
    con = sqlite3.connect(folder / "Survey.sqlite")
    con.execute("CREATE TABLE Point (Id INTEGER, Name TEXT, Northing REAL, Easting REAL, Code TEXT)")
    con.executemany("INSERT INTO Point VALUES (?, ?, ?, ?, ?)", [(1, "101", 2300.5, 5001.2, "TOE"),
                                                               (2, "102", 2310.0, 5010.0, "TOP")])
    con.commit()
    con.close()
    head = ["     2.11           OBSERVATION DATA    M (MIXED)           RINEX VERSION / TYPE",
            "TestRINEX           Field crew          20260302 120000 UTC PGM / RUN BY / DATE",
            "BASE1                                                       MARKER NAME",
            "1234567             TRIMBLE R12i        6.25                REC # / TYPE / VERS",
            "   153464.0462 -4883305.1290  4086613.9841                  APPROX POSITION XYZ",
            "    10.000                                                  INTERVAL",
            "  2026     3     2     8     0    0.0000000     GPS         TIME OF FIRST OBS",
            "                                                            END OF HEADER"]
    epochs = [" 26  3  2  8  0  0.0000000  0  1G01", "  20000000.000", " 26  3  2  8  0 10.0000000  0  1G01",
              "  20000001.000"]
    (folder / "BASE1.26o").write_text("\n".join(head + epochs) + "\n", encoding="latin-1")
    rows = ["X,Y,Z,Classification"] + [f"{5000 + i * 0.01:.3f},{2300 + (i % 997) * 0.1:.3f},{700 + (i % 50) * 0.02:.3f},2"
                                      for i in range(250_000)]
    (folder / "scan points.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")


def check_survey_formats() -> bool:
    """The survey, scanning, GIS and plotting readers (survey_formats.py) through a whole run, on made-up files of
    each kind: what each one stores, and that the points, observations and plot style bodies aren't stored as text."""
    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    src = HOME / "survey-formats-job"
    _survey_samples(src)
    db = HOME / "survey-formats-shared" / "projects" / "survey-formats.db"
    store = Store(db, "Survey formats")
    Runner(src, store, workers=2, backup_every_hours=0).run()
    try:
        rows = {r["path"]: r for r in store.query("SELECT * FROM files")}
        props = {path: store.props(r["id"]) for path, r in rows.items()}
        status = {path: r["status"] for path, r in rows.items()}
        expect(all(s == "done" for s in status.values()), f"every file is read ({status})")
        las = props.get("north reach.las", {})
        expect(las.get("pointcloud.points") == "1500" and las.get("pointcloud.easting") == "5000.00 to 5200.00"
               and las.get("pointcloud.created") == "2026-04-10" and las.get("pointcloud.software") == "TestScan",
               f"a LAS file: point count, extents, date and software from its header ({las})")
        text = rows.get("layer states.las")
        expect(text and text["kind"] == "pointcloud" and "LAYERSTATE" in store.full_text(text["id"]),
               "a .las that is AutoCAD layer states is read as text")
        e57 = props.get("scan.e57", {})
        expect(e57.get("pointcloud.scans") == "1" and e57.get("pointcloud.points") == "4096"
               and "Trimble X9" in e57.get("pointcloud.scan_list", "") and "5010.50" in e57.get("pointcloud.scan_list", ""),
               f"an E57 file: its scans, scanner, points and position from its XML ({e57})")
        ctb = props.get("company.ctb", {})
        expect('"black, 0.35 mm": "colors 1-2"' in ctb.get("plotstyle.plots_as", "")
               and "object color, object lineweight, screened 50%" in ctb.get("plotstyle.plots_as", ""),
               f"a .ctb: what each pen plots as, grouped ({ctb.get('plotstyle.plots_as')})")
        stb = props.get("named.stb", {})
        expect("Screened_60%" in stb.get("plotstyle.plots_as", "") and stb.get("plotstyle.styles") == "2",
               f"a .stb: its named styles ({stb.get('plotstyle.plots_as')})")
        shp = props.get("alignment.shp", {})
        expect(shp.get("gis.features") == "2" and shp.get("gis.geometry") == "polyline"
               and shp.get("gis.easting") == "5000.00 to 5200.00", f"a shapefile: geometry, features, extents ({shp})")
        dbf = rows.get("alignment.dbf")
        expect(dbf and "CL-NORTH" in store.full_text(dbf["id"]), "a dBASE table's records are stored as a table")
        sqlite = rows.get("Survey.sqlite")
        expect(sqlite and "| 101 | 2300.5 |" in store.full_text(sqlite["id"]) and props["Survey.sqlite"].get(
            "sqlite.tables") == "1", "a SQLite database: its tables, columns and rows")
        rinex = props.get("BASE1.26o", {})
        rinex_text = store.full_text(rows["BASE1.26o"]["id"]) if "BASE1.26o" in rows else ""
        expect(rinex.get("rinex.epochs") == "2" and rinex.get("rinex.receiver") == "TRIMBLE R12i 6.25"
               and "lat 40.1000000, lon -88.2000000" in rinex.get("rinex.approx_position", "") and "20000000.000" not in rinex_text,
               f"a RINEX file: the header and session, not the observations ({rinex.get('rinex.approx_position')})")
        table = rows.get("scan points.csv")
        table_props = props.get("scan points.csv", {})
        expect(table and table["reader"] == "numeric table" and table_props.get("table.rows") == "250000"
               and table_props.get("table.ranges.x") == "5000 to 7499.99" and table["chars"] < 100_000,
               f"a big table of numbers (XYZ points) is summarized: rows, column ranges, a sample ({table_props})")
    finally:
        store.close()
    print(f"\n{'Result':6} Survey formats")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_series() -> bool:
    """The latest version of each file (series.py), on a small job of made-up files with set dates: a revision in a
    later package is the latest; one name used in two phases' folders is one series, and words about the folder pick
    one; a higher revision in an older file is noted; a lookup by path or a part of the name finds the series."""
    from analyzer import series
    from analyzer.intel import Intel

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    src = HOME / "series-job"
    day = 86400
    start = time.time() - 30 * day
    for i, (path, text) in enumerate((("Package 2026-01/C-101 grading.txt", "Grading plan, first issue."),
                                      ("Package 2026-02/C-101 grading rev1.txt", "Grading plan, revised pond."),
                                      ("Phase 2/C-200 sections.txt", "Sections for phase 2."),
                                      ("Phase 7/C-200 sections.txt", "Sections for phase 7."),
                                      ("C-300 rev2.txt", "Profile, second revision."),
                                      ("C-300.txt", "Profile, saved later without a marker."),
                                      ("C-3.txt", "Notes sheet."), ("C-3.1 rev2.txt", "Detail sheet."))):
        (src / path).parent.mkdir(parents=True, exist_ok=True)
        (src / path).write_text(text + "\n", encoding="utf-8")
        os.utime(src / path, (start + i * day, start + i * day))
    db = HOME / "series-shared" / "projects" / "series-test.db"
    store = Store(db, "Series test")
    try:
        Runner(src, store, workers=1, backup_every_hours=0).run()
        Intel(store).build()
        c101 = series.lookup(store, "C-101 grading")
        expect(len(c101) == 1 and len(c101[0]) == 2 and c101[0][-1]["path"] == "Package 2026-02\\C-101 grading rev1.txt"
               and c101[0][-1]["latest"] == 1, f"a revision in a later package is the latest ({c101 and c101[0][-1]['path']})")
        c200 = series.lookup(store, "C-200 sections")
        near = series.lookup(store, "C-200 sections", near="phase 2")
        expect(c200 and c200[0][-1]["path"] == "Phase 7\\C-200 sections.txt" and near
               and [m["path"] for m in near[0]] == ["Phase 2\\C-200 sections.txt"] and near[0][-1]["latest"] == 1,
               "one name in two phases' folders: words about the folder pick the right one")
        c300 = series.lookup(store, "C-300.txt")
        expect(c300 and c300[0][-1]["path"] == "C-300.txt" and "C-300 rev2.txt" in (c300[0][-1]["note"] or ""),
               f"a higher revision in an older file is noted ({c300 and c300[0][-1]['note']})")
        dotted = [series.lookup(store, n)[0][-1]["path"] for n in ("C-3.1", "C-3.1 rev 1", "C-3", "C-3.1.txt")]
        expect(dotted == ["C-3.1 rev2.txt", "C-3.1 rev2.txt", "C-3.txt", "C-3.1 rev2.txt"],
               f"a sheet number with a dot is looked up whole ({dotted})")
        by_path = series.lookup(store, "Package 2026-01\\C-101 grading.txt")
        expect(by_path and by_path[0][-1]["path"].endswith("rev1.txt"), "a lookup by an old version's path finds its series")
    finally:
        store.close()
    print(f"\n{'Result':6} Latest versions")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def _updates_edit(src: Path, later: float) -> None:
    """check_updates' changes to its job between the two runs (run in a separate process): a note file gets two
    lines, a spec is deleted, a point file moves to another folder, the mailbox gets a third message, the drawing a
    new revision, and a new file appears."""
    with (src / "Field" / "notes.txt").open("a", encoding="utf-8") as f:
        f.write("Day 3: fill placed at 13+00.\nDay 4: survey of the top of wall.\n")
    (src / "Old spec.txt").unlink()
    (src / "Survey").mkdir()
    (src / "points.csv").rename(src / "Survey" / "points.csv")
    _mbox(src / "mail.mbox", [("m1@example.com", "Staking request", "Please stake the toe."),
                              ("m2@example.com", "Grade check", "Grade at 12+50 is good."),
                              ("m3@example.com", "RFI 12 answer", "Use 4000 psi from now on.")])
    _sheet(src / "C-101 GRADING.dxf", "1", "2026-02-10", 5, "C-TOPO-FILL", "MH-NEW", 0.10)
    (src / "Field" / "new photo log.txt").write_text("Photos 1-12 of the north reach.\n", encoding="utf-8")
    (src / "Reports" / "Sent").mkdir()
    (src / "Reports" / "March report.txt").rename(src / "Reports" / "Sent" / "March report.txt")
    with (src / "Reports" / "Sent" / "March report.txt").open("a", encoding="utf-8") as f:
        f.write("Revised: top cover also placed from 275+00 to 277+00.\n")
    # Edited, renamed and moved at once: only its text can tell it's the same file.
    with (src / "Reports" / "Pour log.txt").open("a", encoding="utf-8") as f:
        f.write("Pour 4: wall panel 4 at 13+80, 9 cubic yards, slump 4 inches.\n")
    (src / "Reports" / "Pour log.txt").rename(src / "Field" / "Concrete pours 2026.txt")
    # The same for a short memo that the edit makes 30 words or longer, where texts are compared another way.
    with (src / "Reports" / "Memo.txt").open("a", encoding="utf-8") as f:
        f.write("Edited before it was moved.\n")
    (src / "Reports" / "Memo.txt").rename(src / "Field" / "North gate.txt")
    for changed in ("Field/notes.txt", "mail.mbox", "C-101 GRADING.dxf", "Reports/Spec A.txt"):
        os.utime(src / changed, (later, later))


def check_updates() -> bool:
    """Keeping a job up to date (analyze.py update), on a small job of its own read twice. The second run reads only
    what is new or changed, and records: a text file's lines added; a drawing's new revision; a mailbox exported again
    with one new message (only that message is read); a removed file (its knowledge kept, marked gone); a moved file;
    a new file. Old versions don't pile up; the changes reach the timeline. A run that finds most files missing (a
    drive not connected) marks nothing removed. `schedule` creates a daily task running `update`."""
    import contextlib
    import subprocess

    import analyze
    from analyzer import updates
    from analyzer.intel import Intel

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    src = HOME / "updates-job"
    (src / "Field").mkdir(parents=True)
    (src / "Field" / "notes.txt").write_text("Day 1: crew staked the toe of slope.\nDay 2: grade checked at 12+50.\n",
                                            encoding="utf-8")
    (src / "Old spec.txt").write_text("Cutoff wall concrete shall be 3000 psi.\n", encoding="utf-8")
    (src / "points.csv").write_text("1,5000.00,2000.00,700.00,CP\n2,5010.00,2005.00,701.50,EP\n", encoding="utf-8")
    (src / "Reports").mkdir()
    (src / "Reports" / "March report.txt").write_text("Top cover placed from 270+00 to 275+00.\n", encoding="utf-8")
    (src / "Reports" / "Spec A.txt").write_text("Section 31 00 00: compaction to 95 percent.\n", encoding="utf-8")
    (src / "Reports" / "Pour log.txt").write_text(
        "Pour 1: wall panel 1 at 12+50, 8 cubic yards, slump 4 inches, cylinders taken.\n"
        "Pour 2: wall panel 2 at 12+90, 9 cubic yards, slump 5 inches, cylinders taken.\n"
        "Pour 3: wall panel 3 at 13+40, 8 cubic yards, slump 4 inches, cylinders taken.\n", encoding="utf-8")
    (src / "Reports" / "Memo.txt").write_text(
        "The north gate stays open until the fence crew is done, then it is locked every night by the last crew "
        "to leave the site.\n", encoding="utf-8")
    _mbox(src / "mail.mbox", [("m1@example.com", "Staking request", "Please stake the toe."),
                              ("m2@example.com", "Grade check", "Grade at 12+50 is good.")])
    _sheet(src / "C-101 GRADING.dxf", "0", "2026-01-05", 3, None, "MH-OLD", 0.08)
    db = HOME / "updates-shared" / "projects" / "updates-test.db"

    def run(folder: Path = src) -> tuple[Runner, list[str], list[str]]:
        """One run (an update after the first), then the connections; (runner, top-level files read, files read inside
        others), so a check can tell what was read again."""
        store = Store(db, "Updates test")
        runner = Runner(folder, store, workers=1, backup_every_hours=0)
        tops, inner = [], []
        process_top, process_child = runner._process_top, runner._process_child_file

        def top(row):
            """Note each top-level file the run reads, then read it as usual."""
            tops.append(row["path"])
            process_top(row)

        def child(c, parent, logical, cid):
            """Note each file read inside another, then read it as usual."""
            inner.append(logical.rsplit("::", 1)[-1])
            process_child(c, parent, logical, cid)

        runner._process_top, runner._process_child_file = top, child
        runner.run()
        if not runner.interrupted:
            Intel(store).build()
        store.close()
        return runner, tops, inner

    later = time.time() + 120
    runner, _tops, _inner = run()
    store = Store(db)
    first = store.query("SELECT count(*) n FROM file_changes")[0]["n"]
    store.close()
    expect(not runner.incremental and first == 0, "the first run records no changes")
    store = Store(db)
    points_id = store.query("SELECT id FROM files WHERE path = 'points.csv'")[0]["id"]
    for fact_id, tool in (("fact-1", "project-analyzer"), ("fact-2", "civil3d")):
        store.query("INSERT INTO facts(id, fact, sources, tool, added) VALUES (?, ?, ?, ?, ?)",
                    (fact_id, "Control points CP and EP were set.", json.dumps([{"file": points_id, "path": "points.csv"}]),
                     tool, projectdb.js_now()))
    store.commit()
    store.close()

    # The job changes, as the user would change it: from another process (this one protects the job folder).
    subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import selftest; from pathlib "
                    "import Path; selftest._updates_edit(Path(sys.argv[2]), float(sys.argv[3]))",
                    str(Path(__file__).resolve().parent), str(src), str(later)], check=True)

    runner, tops, inner = run()
    store = Store(db)
    try:
        rows = {(r["change"], r["path"]): r for r in store.query("SELECT * FROM file_changes")}
        expect(runner.incremental and sorted(tops) == sorted(["C-101 GRADING.dxf", "Field\\Concrete pours 2026.txt",
                                                              "Field\\North gate.txt", "Field\\new photo log.txt",
                                                              "Field\\notes.txt", "Survey\\points.csv", "mail.mbox",
                                                              "Reports\\Sent\\March report.txt"]),
               f"the update reads only what is new or changed ({sorted(tops)})")
        expect(inner == ["000003 RFI 12 answer"],
               f"a mailbox exported again: only the new message is read ({inner})")
        notes = rows.get(("changed", "Field\\notes.txt"))
        details = json.loads(notes["details"]) if notes else {}
        expect(notes and "2 lines added, 0 removed" in notes["summary"]
               and "Text: Day 3: fill placed at 13+00." in details.get("text", {}).get("lines_added", []),
               f"a changed file: the lines added are recorded ({notes and notes['summary']})")
        sheet = rows.get(("changed", "C-101 GRADING.dxf"))
        expect(sheet and "revision 0 -> 1" in sheet["summary"] and "C-TOPO-FILL" in sheet["details"]
               and "MH-NEW" in sheet["details"],
               f"a drawing's new revision: title block, layers and blocks ({sheet and sheet['summary'][:120]})")
        mailbox = rows.get(("changed", "mail.mbox"))
        expect(mailbox and "1 new message" in mailbox["summary"],
               f"the mailbox's change says how many new messages ({mailbox and mailbox['summary']})")
        gone = store.query("SELECT f.id, p.value FROM files f JOIN props p ON p.file_id = f.id AND p.key = 'gone' "
                           "WHERE f.path = 'Old spec.txt'")
        expect(("removed", "Old spec.txt") in rows and gone and "3000 psi" in store.full_text(gone[0]["id"]),
               "a removed file is recorded, and what it said is kept (marked gone)")
        from analyzer.references import Resolver

        there_now = Resolver(store, str(src)).by_path
        expect("old spec.txt" not in there_now and "points.csv" not in there_now and "survey\\points.csv" in there_now,
               "a reference isn't found in a file that is gone, or at the old place of one that moved")
        # A file removed before it was ever read is still `pending` in its row: the report called it "not processed
        # yet", and counted every removed file as still on the source.
        from analyzer.report import write_report

        store.query("UPDATE files SET status = 'pending' WHERE path = 'Old spec.txt'")
        report_text = write_report(store, HOME / "updates-report").read_text(encoding="utf-8")
        store.query("UPDATE files SET status = 'done' WHERE path = 'Old spec.txt'")
        store.commit()
        there = sum(p.is_file() for p in src.rglob("*"))
        expect("- No longer in the job folder: **1**" in report_text and "not processed yet" not in report_text
               and f"- Files on the source: **{there}**" in report_text and "Old spec.txt" not in report_text,
               f"REPORT.md counts only the files still in the job folder, and says how many are gone ({there})")
        import contextlib

        import analyze

        with contextlib.redirect_stdout(io.StringIO()) as status_text:
            analyze.main(["status", "--db", str(db)])
        expect(re.search(r"^  gone +1$", status_text.getvalue(), re.M), "`status` doesn't count moved files as gone")
        moved = rows.get(("moved", "Survey\\points.csv"))
        expect(moved and moved["old_path"] == "points.csv" and ("removed", "points.csv") not in rows,
               f"a moved file is recorded as moved, from where ({moved and moved['old_path']})")
        expect(("added", "Field\\new photo log.txt") in rows, "a new file is recorded as added")
        now_at = store.query("SELECT id, status, kind FROM files WHERE path = 'Survey\\points.csv'")[0]
        old_row = store.query("SELECT status, duplicate_of FROM files WHERE id = ?", (points_id,))[0]
        facts = {r["id"]: json.loads(r["sources"])[0] for r in store.query("SELECT id, sources FROM facts")}
        expect(now_at["status"] == "done" and "5010.00" in store.full_text(now_at["id"])
               and store.props(points_id).get("moved_to") == now_at["id"] and old_row["duplicate_of"] == now_at["id"]
               and "5010.00" in store.full_text(points_id),
               "a moved file's knowledge follows it to its new path; the old path points there (moved_to)")
        expect(facts["fact-1"] == {"file": now_at["id"], "path": "Survey\\points.csv"}
               and facts["fact-2"]["file"] == points_id,
               "the analyzer's own facts cite the new path; another tool's notes are left to it (moved_to resolves them)")
        expect("Reports\\Spec A.txt" not in tops and not any(p == "Reports\\Spec A.txt" for _c, p in rows),
               "a file with a new date but the same content isn't read again (checked by its fingerprint)")
        report = rows.get(("moved", "Reports\\Sent\\March report.txt"))
        expect(report and report["old_path"] == "Reports\\March report.txt" and "1 line added" in report["summary"]
               and ("removed", "Reports\\March report.txt") not in rows,
               f"a file edited and moved: recorded as moved, with what changed ({report and report['summary']})")
        pours = rows.get(("moved", "Field\\Concrete pours 2026.txt"))
        expect(pours and pours["old_path"] == "Reports\\Pour log.txt" and "renamed" in pours["summary"]
               and "1 line added" in pours["summary"] and ("removed", "Reports\\Pour log.txt") not in rows,
               f"a file edited, renamed and moved at once: matched by its text ({pours and pours['summary']})")
        memo = rows.get(("moved", "Field\\North gate.txt"))
        expect(memo and memo["old_path"] == "Reports\\Memo.txt" and ("removed", "Reports\\Memo.txt") not in rows,
               f"the same for a short memo the edit took past 30 words ({memo and memo['summary']})")
        leftover = store.query("SELECT count(*) n FROM file_versions")[0]["n"]
        expect(leftover == 0, "old versions are deleted once compared (nothing piles up)")
        timeline = store.query("SELECT title FROM intel_events WHERE kind = 'file change'")
        expect(any("notes.txt changed" in r["title"] for r in timeline) and any("Old spec.txt removed" in r["title"]
                                                                               for r in timeline),
               f"the changes are on the timeline as 'file change' ({len(timeline)})")
        listed = updates.whats_new(store)
        expect(len(listed) == len(rows) and listed[0]["seen"] >= listed[-1]["seen"],
               f"whats-new lists them, newest first ({len(listed)})")
        from analyzer import readonly

        unchanged = readonly.changed_files(store, src)
        expect(unchanged == [], f"the job-folder check after an update leaves out the files it found removed or moved "
                                f"({unchanged[:3]})")
        before = store.query("SELECT count(*) n FROM file_changes")[0]["n"]
    finally:
        store.close()

    # Three rules of an update, straight on the database: a file that failed at its old place and was read at its new
    # one keeps the good reading; removals are still noticed in a job that lost most of its files over the years; new
    # files an update listed but was stopped before reading are recorded as added by the next one.
    rules = Store(HOME / "updates-shared" / "projects" / "rules.db", "Update rules")
    for n in range(50):
        rules.upsert_discovered({"id": f"{n:016x}", "path": f"f{n}.txt", "name": f"f{n}.txt", "ext": ".txt",
                                 "kind": "text", "size": 9, "mtime": "2026-01-01", "ctime": "2026-01-01",
                                 "status": "pending"})
    rules.query("UPDATE files SET status = 'done'")
    ids = [f"{n:016x}" for n in range(50)]
    first_loss = updates.mark_gone(rules, set(ids[:30]), set())
    second_loss = updates.mark_gone(rules, set(ids[:20]), set())
    unplugged = updates.mark_gone(rules, set(ids[:3]), set())
    expect((first_loss, second_loss, unplugged) == ((20, 0), (10, 0), (0, 0)),
           f"files removed earlier don't hide later removals ({first_loss}, {second_loss}, {unplugged})")
    rules.update(ids[49], status="failed", error="timed out", chars=0)
    rules.put_text(ids[0], [("", "Pour 1 at 12+50.")])
    rules.update(ids[0], chars=16)
    rules.commit()
    updates.adopt(rules, ids[49], ids[0])
    rules.commit()
    kept_row = rules.query("SELECT status, chars, error FROM files WHERE id = ?", (ids[0],))[0]
    old_place = rules.query("SELECT status, duplicate_of FROM files WHERE id = ?", (ids[49],))[0]
    expect(tuple(kept_row) == ("done", 16, None) and "12+50" in rules.full_text(ids[0])
           and tuple(old_place) == ("duplicate", ids[0]) and rules.props(ids[49]).get("moved_to") == ids[0],
           f"a moved file read well at its new place keeps that reading ({tuple(kept_row)}, {tuple(old_place)})")
    rules.close()
    late = HOME / "late-job"
    late.mkdir()
    (late / "first.txt").write_text("First note.\n", encoding="utf-8")
    late_store = Store(HOME / "updates-shared" / "projects" / "late.db", "Late")
    Runner(late, late_store, workers=1, backup_every_hours=0).run()
    subprocess.run([sys.executable, "-c", "import sys; open(sys.argv[1], 'w').write('Second note.')",
                    str(late / "second.txt")], check=True)
    halted = Runner(late, late_store, workers=1, backup_every_hours=0)
    halted.stop.set()                                # stopped once the walk was done
    halted.run()
    Runner(late, late_store, workers=1, backup_every_hours=0).run()
    Runner(late, late_store, workers=1, backup_every_hours=0).run()
    recorded = [(r["change"], r["path"]) for r in late_store.query("SELECT change, path FROM file_changes")]
    left_note = late_store.get_meta("new_files")
    late_store.close()
    expect(recorded == [("added", "second.txt")] and not left_note,
           f"a new file is recorded as added also when the update that found it was stopped ({recorded}, {left_note!r})")

    # The drive isn't connected (an almost empty folder): nothing is marked removed.
    empty = HOME / "updates-job-unplugged"
    (empty / "Field").mkdir(parents=True)
    shutil.copy(src / "Field" / "notes.txt", empty / "Field" / "notes.txt")
    os.utime(empty / "Field" / "notes.txt", (later, later))
    run(empty)
    store = Store(db)
    try:
        removed = store.query("SELECT count(*) n FROM file_changes WHERE change = 'removed'")[0]["n"]
    finally:
        store.close()
    expect(removed == 1, f"a run that finds most files missing marks nothing removed ({removed - 1} more)")

    # The job folder moves (the live project folder, a few folders deep), and a copy tool gave some files new dates:
    # files are matched by their path inside the job folder and by content, so nothing is read again.
    moved_job = HOME / "Server" / "Projects" / "2026" / "Updates Job"
    shutil.copytree(src, moved_job)
    for name in ("Field/notes.txt", "Reports/Sent/March report.txt", "C-101 GRADING.dxf"):
        os.utime(moved_job / name, (later + 600, later + 600))
    store = Store(db)
    try:
        changes_before = store.query("SELECT count(*) n FROM file_changes")[0]["n"]
    finally:
        store.close()
    runner, tops, inner = run(moved_job)
    store = Store(db)
    try:
        root = store.get_meta("source_root")
        changes_after = store.query("SELECT count(*) n FROM file_changes")[0]["n"]
    finally:
        store.close()
    expect(runner.incremental and tops == [] and not inner and changes_after == changes_before
           and root == str(moved_job.resolve()),
           f"the job folder moved, some files with new dates: nothing is read again ({tops})")

    # A crashed run goes on by itself (the child exits with a crash code twice, then finishes); a stopped or finished
    # one isn't started again; a damaged database is refused before anything is written; a PC short of memory makes
    # the run wait for the files in progress.
    from analyzer import memory

    # (exit code, ended on purpose): an error nothing caught, an access violation, ended from outside (taskkill exits
    # 1), a fatal error inside a library (abort exits 3), then done. A deliberate exit leaves the supervisor its note.
    outcomes = iter([(analyze.CRASHED, False), (3221225477, False), (1, False), (3, False), (0, True)])
    started = []

    def child(command, env=None):
        """Stand-in for the supervised worker process: notes it started and ends with the next planned outcome."""
        started.append(env.get(analyze.CHILD_VARIABLE))
        code, meant = next(outcomes)
        if meant:
            Path(env[analyze.EXIT_FILE_VARIABLE]).write_text(str(code), encoding="utf-8")
        return code

    saved_call, saved_sleep, saved_restarts = analyze.subprocess.call, analyze.time.sleep, analyze.MAX_RESTARTS
    analyze.subprocess.call, analyze.MAX_RESTARTS = child, 5
    analyze.time.sleep = lambda seconds: None
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            went_on = analyze.supervise(["update", "--db", str(db)])
            outcomes = iter([(3, True)])
            stopped = analyze.supervise(["update", "--db", str(db)])
    finally:
        analyze.subprocess.call, analyze.time.sleep, analyze.MAX_RESTARTS = saved_call, saved_sleep, saved_restarts
    expect(went_on == 0 and started == ["1"] * 6 and stopped == 3,
           f"a crashed run is started again by itself, also one ended from outside (exit 1) or aborted (exit 3); a "
           f"stopped one isn't ({started}, {went_on}, {stopped})")
    damaged = HOME / "damaged.db"
    shutil.copy(db, damaged)
    with damaged.open("r+b") as f:
        f.seek(4096 * 2)
        f.write(b"\xff" * 4096 * 3)
    expect(analyze.integrity_problem(db) is None and analyze.integrity_problem(damaged),
           "the integrity check passes a good database and catches a damaged one")
    saved_status = memory.status
    memory.status = lambda: (8 * 1024**3, 100, 20 * 1024**3, 1024**3)
    try:
        short = memory.low()
    finally:
        memory.status = saved_status
    expect(short and "1.0 GB of 20.0 GB" in short, f"a PC short of memory is noticed ({short})")
    capped = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); from analyzer import memory; "
                             "ok = memory.limit_process(300 * 1024**2)\ntry:\n    block = bytearray(600 * 1024**2)\n"
                             "    print('allocated')\nexcept MemoryError:\n    print('capped' if ok else 'no cap')",
                             str(Path(__file__).resolve().parent)], capture_output=True, text=True)
    expect(capped.stdout.strip() == "capped",
           f"a reader's memory is capped: past it, only that reader fails ({capped.stdout.strip()} {capped.stderr[-200:]})")
    held = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); from analyzer import memory; "
                           "before = memory.process_private_bytes(); block = bytearray(300 * 1024**2); "
                           "print(memory.process_private_bytes() - before)", str(Path(__file__).resolve().parent)],
                          capture_output=True, text=True)
    grew = int(held.stdout.strip() or 0)
    expect(grew >= 280 * 1024**2, f"what a reader holds is measured (300 MB more: {grew / 1024**2:.0f} MB)")

    # Big drawings are read one at a time, and the other files keep going meanwhile (a big one whose turn hasn't come
    # waits for later instead of tying up a worker).
    from analyzer import pipeline

    big_job = HOME / "big-drawings-job"
    big_job.mkdir()
    for i in range(3):
        _sheet(big_job / f"C-50{i}.dxf", "0", "2026-01-05", 3, None, "MH-OLD", 0.08)
    for i in range(4):
        (big_job / f"note {i}.txt").write_text(f"Field note {i}.\n", encoding="utf-8")
    saved_big = pipeline.BIG_DRAWING_MB
    pipeline.BIG_DRAWING_MB = 0                     # every drawing counts as big here
    big_store = Store(HOME / "big-shared" / "projects" / "big.db", "Big drawings")
    try:
        runner = Runner(big_job, big_store, workers=3, backup_every_hours=0)
        busy, most, order, finished, lock = [0], [0], [], [], threading.Lock()
        process_one = runner._process_one

        def one(row):
            with lock:
                busy[0] += row["kind"] == "cad"
                most[0] = max(most[0], busy[0])
                order.append(row["name"])
            try:
                time.sleep(12.0 if row["name"] == "note 0.txt" else 0.3)   # one slow file holds its worker
                process_one(row)
            finally:
                with lock:
                    busy[0] -= row["kind"] == "cad"
                    finished.append(row["name"])

        runner._process_one = one
        runner.run()
        read = {r["name"]: r["status"] for r in big_store.query("SELECT name, status FROM files")}
    finally:
        pipeline.BIG_DRAWING_MB = saved_big
        big_store.close()
    expect(most[0] == 1 and len(order) == 7 and all(s == "done" for s in read.values())
           and order.index("C-502.dxf") > min(order.index(f"note {i}.txt") for i in range(4))
           and finished.index("C-502.dxf") < finished.index("note 0.txt"),
           f"big drawings are read one at a time while the other files go on, without waiting for a slow one "
           f"({finished})")

    # While a run reads, another program (an MCP adding a note) can write: what the run wrote is committed every
    # COMMIT_EVERY seconds, not only when a file finishes (a big drawing held the write lock for minutes).
    import sqlite3

    def note_from_elsewhere(path: Path) -> str:
        """Add a fact as an MCP would, with a short wait; "written" or the SQLite error it got."""
        other = sqlite3.connect(path, timeout=2)
        try:
            with other:
                other.execute("INSERT INTO facts(id, fact, sources, tool, added) VALUES (?, 'A note.', '[]', 'civil3d', ?)",
                              (f"note-{time.time()}", projectdb.js_now()))
            return "written"
        except sqlite3.OperationalError as error:
            return str(error)
        finally:
            other.close()

    lock_store = Store(HOME / "lock-shared" / "projects" / "lock.db", "Lock test")
    lock_store.query("INSERT INTO meta(key, value) VALUES ('lock test', 'a write left open')")   # as `running` is
    without = note_from_elsewhere(lock_store.path)
    lock_store.keep_committing(every=0.3)
    lock_store.query("INSERT OR REPLACE INTO meta(key, value) VALUES ('lock test', 'another write left open')")
    with_it = note_from_elsewhere(lock_store.path)
    # Writing without a pause (the rebuild's batches, many small files): after each commit the run gives way
    # (store.GIVE_WAY), or the note never finds the database free.
    busy, written = threading.Event(), [0]

    def write_on() -> None:
        """Write log rows nonstop through the Store, as a run does, until told to stop."""
        while not busy.is_set():
            with lock_store.lock:
                lock_store.db.execute("INSERT INTO log(time, level, message) VALUES (?, 'INFO', 'busy')",
                                      (projectdb.js_now(),))
            written[0] += 1

    writer = threading.Thread(target=write_on, daemon=True)
    writer.start()
    time.sleep(1.0)   # a second of writing first
    under_load = note_from_elsewhere(lock_store.path)
    busy.set()
    writer.join()
    lock_store.close()
    expect(without == "database is locked" and with_it == "written" and under_load == "written",
           f"another program can write while a run has a write open: the run commits every few seconds and gives way "
           f"after each commit (without: {without}; with: {with_it}; while it writes non-stop: {under_load}, "
           f"{written[0]:,} rows meanwhile)")
    # A damaged database: every command says so and how to put a backup back, never a traceback.
    broken = HOME / "lock-shared" / "projects" / "broken.db"
    shutil.copyfile(HOME / "lock-shared" / "projects" / "lock.db", broken)
    with broken.open("r+b") as f:
        f.seek(0)
        f.write(b"\xff" * 4096)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        status = analyze.main(["status", "--db", str(broken)])
    expect(status == 3 and "analyze.py restore" in out.getvalue(),
           f"a damaged database: `status` says so and how to restore ({status}: {out.getvalue().strip()[:90]})")
    broken.unlink()

    # A run that changed nothing needn't rebuild the connections (an hour on a big job), unless the build before was
    # interrupted or made by other code.
    from analyzer import intel as intel_module

    run()
    store = Store(db)
    try:
        fresh = intel_module.up_to_date(store)
        store.set_meta("intel_code", "older code")
        other_code = intel_module.up_to_date(store)
        store.set_meta("intel_code", intel_module.code_fingerprint())
        store.set_meta("intel_started", "9999")   # started after the last complete build: it was interrupted
        cut_short = intel_module.up_to_date(store)
    finally:
        store.close()
    expect(fresh and not other_code and not cut_short,
           "after a run that changed nothing the connections are up to date; not when the code changed or the last "
           f"build was cut short ({fresh}, {other_code}, {cut_short})")

    # schedule: the daily task, without really creating it.
    calls = []
    saved = analyze.subprocess.run
    analyze.subprocess.run = lambda command, *a, **k: calls.append(list(command)) or subprocess.CompletedProcess(
        command, 0, "", "")
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            code = analyze.main(["schedule", "--db", str(db), "--at", "05:30"])
            analyze.main(["schedule", "--db", str(db), "--remove"])
            bad = analyze.main(["schedule", "--db", str(db), "--at", "25:00"])
            here_now = os.getcwd()
            os.chdir(db.parent)
            try:
                analyze.main(["schedule", "--db", db.name, "--at", "05:30"])
            finally:
                os.chdir(here_now)
    finally:
        analyze.subprocess.run = saved
    create = calls[0] if calls else []
    expect(code == 0 and create[:4] == ["schtasks", "/Create", "/F", "/SC"] and "05:30" in create
           and f'update --db "{db}"' in create[create.index("/TR") + 1] and calls[1][:2] == ["schtasks", "/Delete"]
           and bad == 1 and len(calls) == 3 and f'update --db "{db}"' in calls[2][calls[2].index("/TR") + 1],
           "schedule creates (and removes) a daily task that runs update, with the database's full path; a wrong time "
           "is refused")
    with contextlib.redirect_stdout(io.StringIO()) as said:
        compacted = analyze.main(["compact", "--db", str(db)])
    expect(compacted == 0 and "Compacted" in said.getvalue() and list((db.parent / f"{db.stem}.backups").glob("*")),
           f"compact makes a backup, then gives back the space of replaced text ({said.getvalue().strip()[-80:]})")
    # Not enough free space for the backup and compacting's copy: refused before anything is written.
    kept_backups = sorted((db.parent / f"{db.stem}.backups").glob("*"))
    saved_usage = analyze.shutil.disk_usage
    analyze.shutil.disk_usage = lambda _path: shutil._ntuple_diskusage(10**12, 10**12 - 1024, 1024)
    try:
        with contextlib.redirect_stdout(io.StringIO()) as said:
            cramped = analyze.main(["compact", "--db", str(db)])
    finally:
        analyze.shutil.disk_usage = saved_usage
    expect(cramped == 1 and "Not compacted" in said.getvalue() and "free" in said.getvalue()
           and sorted((db.parent / f"{db.stem}.backups").glob("*")) == kept_backups,
           f"compact with too little free space says so and writes nothing ({said.getvalue().strip()[-90:]})")
    # After a killed run (started later than the last finish) with a note written just now: compact still works,
    # since it holds the run lock itself.
    store = Store(db)
    store.set_meta("last_run_started", "9999-01-01T00:00:00.000Z")
    store.close()
    with contextlib.redirect_stdout(io.StringIO()) as said:
        after_kill = analyze.main(["compact", "--db", str(db)])
    expect(after_kill == 0 and "Compacted" in said.getvalue(),
           f"compact after a killed run isn't taken for a run still going ({said.getvalue().strip()[-80:]})")
    store = Store(db)
    store.set_meta("last_run_started", store.get_meta("last_run_finished") or "")
    store.close()
    # outlook, knowledge and references write the job too: during another program's run they don't start.
    holder = subprocess.Popen([sys.executable, "-c",
                               f"import sys, time; sys.path.insert(0, r'{Path(__file__).parent}'); "
                               f"from pathlib import Path; from analyzer import pipeline; "
                               f"pipeline.take_run_lock(Path(r'{db}')); print('held', flush=True); time.sleep(60)"],
                              stdout=subprocess.PIPE, text=True)
    holder.stdout.readline()
    try:
        refused = []
        for words in (["outlook", "--db", str(db), "--list"], ["knowledge", "--db", str(db)],
                      ["references", "--db", str(db)]):
            with contextlib.redirect_stdout(io.StringIO()) as said:
                code = analyze.main(words)
            refused.append(code == 3 and "Another program is working on this job" in said.getvalue())
    finally:
        holder.kill()
        holder.wait()
        holder.stdout.close()
    expect(all(refused), f"outlook, knowledge and references don't start during a run on the job ({refused})")
    # AutoCAD's backups (.bak), autosaves (.sv$) and Recover leftovers (_recover.dwg) are skipped when their drawing is
    # beside them; without one they are the only copy and are read as the drawing (when they are DWG files).
    left = HOME / "leftovers-job"
    left.mkdir(parents=True)
    dwg = b"AC1032" + b"\0" * 64
    for name, data in (("C-200.dwg", dwg), ("C-200.bak", dwg), ("Orphan.bak", dwg), ("notes.bak", b"plain notes\n"),
                       ("X.dwg", dwg), ("X_recover.dwg", b")#\xbe\x84" * 8), ("Lone_recover.dwg", dwg),
                       ("Plan R3_1_31123_a205e9.sv$", dwg), ("Plan R3.dwg", dwg), ("9E_recover.dwg", b")#" * 8),
                       ("9E.bak", dwg)):
        (left / name).write_bytes(data)
    left_store = Store(HOME / "leftovers-shared" / "projects" / "leftovers.db", "Leftovers")
    try:
        walker = Runner(left, left_store, workers=1, backup_every_hours=0)
        walker.discover()
        shutil.rmtree(walker.tmp_dir, ignore_errors=True)   # only walked, never run: its temporary folder goes here
        kinds = {r["name"]: r["kind"] for r in left_store.query("SELECT name, kind FROM files")}
    finally:
        left_store.close()
    expect(kinds["C-200.bak"] == kinds["X_recover.dwg"] == kinds["Plan R3_1_31123_a205e9.sv$"] == "ignored"
           and kinds["Orphan.bak"] == kinds["Lone_recover.dwg"] == "cad" and kinds["notes.bak"] == "unknown"
           and kinds["9E_recover.dwg"] == "ignored" and kinds["9E.bak"] == "cad",
           f"AutoCAD leftovers are skipped beside their drawing, read as the drawing without one ({kinds})")

    # A drone orthophoto too big for Pillow's guard (here 60 megapixels; real ones reach a billion): its details are
    # read without decoding it, OCR is skipped, and it doesn't fail.
    from PIL import Image

    from analyzer import extract
    from analyzer.job import Job

    big = HOME / "ortho.png"
    Image.new("L", (10000, 6000), 255).save(big)
    guard = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = 50_000_000   # as for a billion-pixel photo with the usual guard
    try:
        photo = Job(id="0" * 16, path=big.name, name=big.name, ext=".png", kind="image", local=big, tmp=HOME / "tmp",
                    depth=0)
        extract.handle_image(photo)
    finally:
        Image.MAX_IMAGE_PIXELS = guard
    expect(photo.facts.get("width") == 10000 and not photo.warnings and "too big for OCR" in " ".join(photo.summary),
           f"a huge orthophoto: its details are read, OCR skipped, no failure ({photo.summary})")
    from PIL import TiffImagePlugin, TiffTags

    tags = TiffImagePlugin.ImageFileDirectory_v2()
    tags[33550] = (0.5, 0.5, 0.0)                          # pixel size
    tags.tagtype[33550] = TiffTags.DOUBLE
    tags[33922] = (0.0, 0.0, 0.0, 5000.0, 2400.0, 0.0)     # pixel (0, 0) is at E 5000, N 2400
    tags.tagtype[33922] = TiffTags.DOUBLE
    geotiff = HOME / "ortho.tif"
    Image.new("L", (400, 200), 128).save(geotiff, tiffinfo=tags)
    mapped = Job(id="0" * 16, path=geotiff.name, name=geotiff.name, ext=".tif", kind="image", local=geotiff,
                 tmp=HOME / "tmp", depth=0)
    extract.handle_image(mapped)
    geo = mapped.facts.get("georeference") or {}
    expect(geo.get("easting") == "5000.00 to 5200.00" and geo.get("northing") == "2300.00 to 2400.00"
           and geo.get("pixel") == 0.5, f"a GeoTIFF: where it sits on the ground is read ({geo})")
    try:
        import pillow_heif

        heic = HOME / "phone photo.heic"
        pillow_heif.from_pillow(Image.new("RGB", (640, 480), (120, 140, 160))).save(heic)
        phone = Job(id="0" * 16, path=heic.name, name=heic.name, ext=".heic", kind="image", local=heic,
                    tmp=HOME / "tmp-heic", depth=0)
        extract.handle_image(phone)
        expect(phone.facts.get("format") == "HEIF" and phone.facts.get("width") == 640,
               f"an iPhone photo (.heic) is opened ({phone.facts.get('format')}, {phone.warnings})")
    except ImportError:
        expect(True, "iPhone photos (.heic): pillow-heif isn't installed, so they get a warning (not tested)")
    print(f"\n{'Result':6} Updates")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results) and before > 0


def check_install() -> bool:
    """`analyze.py install` installs only what's missing, only after a yes, with the program's own installer (the user
    picks the folder), never accepts a licence for the user, finds a program by the folder the user types, warns about
    what's still missing, and without a terminal only prints the commands. Nothing is really installed:
    subprocess.run is replaced, and the saved locations go to a test file."""
    import builtins
    import contextlib
    import io

    import analyze
    from analyzer import packages

    class Terminal(io.StringIO):
        """A stand-in console input: someone is at the keyboard."""

        def isatty(self):
            """Always a console."""
            return True

    saved = (dict(tools.TOOLS), analyze.MODULES, analyze.subprocess.run, analyze.shutil.which, sys.stdin, builtins.input,
             tools.LOCATIONS_FILE)
    calls, results = [], []
    elsewhere = HOME / "apps" / "7-Zip"

    def install(stdin, answers=()):
        """Run `analyze.py install` with this input and these typed answers; (exit code, output)."""
        calls.clear()
        replies = iter(answers)
        sys.stdin = stdin
        builtins.input = lambda _prompt="": next(replies, "")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = analyze.cmd_install(None)
        return code, out.getvalue()

    try:
        tools.LOCATIONS_FILE = HOME / "programs-test.json"
        # Only these two missing, whatever this computer has: every other program is found (an empty stand-in), or
        # the answers typed below would go to another missing program's questions.
        present = HOME / "apps" / "present"
        present.mkdir(parents=True, exist_ok=True)
        for name in list(tools.TOOLS):
            (present / f"{name}.exe").write_bytes(b"")
            tools.TOOLS[name] = present / f"{name}.exe"
        tools.TOOLS["7z"] = HOME / "missing" / "7z.exe"
        tools.TOOLS["wordcraft"] = HOME / "missing" / "wordcraft-cli.exe"
        analyze.MODULES = analyze.MODULES + (("no_such_module_for_selftest", "test"),)
        # What it runs to install; `check`'s look at Task Scheduler (schtasks, which only reads) isn't counted.
        analyze.subprocess.run = lambda command, *a, **k: None if command[0] == "schtasks" else calls.append(list(command))
        analyze.shutil.which = lambda name: "winget.exe" if name == "winget" else None

        code, out = install(io.StringIO(""))
        results.append((not calls and "winget install --id 7zip.7zip -e --source winget --interactive" in out
                        and "ArtCraft Launcher" in out and code == 1,
                        "without a terminal: nothing installed, the commands are printed"))
        # Answers: pip? / 7-Zip? / 7-Zip's folder / WordCraft's folder
        code, out = install(Terminal(""), ["n", "n", "", ""])
        results.append((not calls, "answering no installs nothing"))
        results.append(("WARNING" in out and "might not work correctly" in out and "7-Zip: those archives aren't opened"
                        in out and "WordCraft" in out and "doesn't retry" in out,
                        "what's still missing gets a warning: which files won't be read"))
        elsewhere.mkdir(parents=True, exist_ok=True)
        (elsewhere / "7z.exe").write_bytes(b"")
        install(Terminal(""), ["n", "n", str(elsewhere), ""])
        results.append((tools.TOOLS["7z"] == elsewhere / "7z.exe" and tools.find("7z") == elsewhere / "7z.exe"
                        and tools.saved_locations() == {"7z": str(elsewhere / "7z.exe")},
                        "a program installed in another folder is found by the folder the user types, and remembered"))
        tools.LOCATIONS_FILE.unlink()
        tools.TOOLS["7z"] = HOME / "missing" / "7z.exe"
        install(Terminal(""), ["y", "y", ""])
        pips = [call for call in calls if call[1:4] == ["-m", "pip", "install"]]
        results.append((len(pips) == 2 and "--dry-run" in pips[0] and "--dry-run" not in pips[1]
                        and pips[1][-2:] == ["-r", str(packages.REQUIREMENTS)] and "--user" in pips[1]
                        and calls[-1] == ["winget.exe", "install", "--id", "7zip.7zip", "-e", "--source", "winget",
                                          "--interactive"],
                        "a yes installs that item: pip from requirements.txt (asked first whether this Python can have "
                        "them all), then 7-Zip's own installer via winget"))
        results.append((not any("accept" in part for call in calls for part in call),
                        "no licence or agreement is accepted for the user"))
        results.append((set(tools.PROGRAMS) == set(saved[0]), "every program has install details"))
        # On a new computer pip makes the per-user package folder, which Python left off its list when it started.
        import site

        fresh = HOME / "user-site"
        saved_site = site.getusersitepackages

        def pip(command, *_a, **_k):
            """Stands in for pip: makes the user package folder and one package in it, as on a new computer."""
            if command[0] == "schtasks":
                return None
            calls.append(list(command))
            if "pip" in command:
                fresh.mkdir(parents=True, exist_ok=True)
                (fresh / "selftest_new_package.py").write_text("", encoding="utf-8")

        site.getusersitepackages = lambda: str(fresh)
        analyze.subprocess.run = pip
        analyze.MODULES = saved[1] + (("selftest_new_package", "test"),)
        tools.TOOLS.update(saved[0])
        try:
            code, out = install(Terminal(""), ["y", "n", "", "", "", ""])
        finally:
            site.getusersitepackages = saved_site
            while str(fresh) in sys.path:
                sys.path.remove(str(fresh))
            sys.modules.pop("selftest_new_package", None)
            shutil.rmtree(fresh, ignore_errors=True)
        results.append(("MISSING selftest_new_package" not in out and "OK      selftest_new_package" in out,
                        "packages pip has just installed are seen by the check that follows, on a new computer too"))
        # Python from the Microsoft Store is a packaged app itself: its AppData going to its own package is no warning;
        # going to another app's package (the Claude app's) is.
        saved_prefix = sys.base_prefix
        try:
            sys.base_prefix = r"C:\Program Files\WindowsApps\PythonSoftwareFoundation.Python.3.12_3.12.10_x64__qbz5n2kfra8p0"
            own = tools._other_package(r"C:\Users\jsmith\AppData\Local\Packages\PythonSoftwareFoundation.Python.3.12_"
                                       r"qbz5n2kfra8p0\LocalCache\Roaming\Python")
            other = tools._other_package(r"C:\Users\jsmith\AppData\Local\Packages\Claude_pzs8sxrjxfjjc\LocalCache"
                                         r"\Roaming\Python")
        finally:
            sys.base_prefix = saved_prefix
        results.append((not own and other and tools.private_view() == tools.private_view(),
                        "inside a packaged app: Store Python's own package isn't a private view, another app's is "
                        "(asked once per process)"))
        results += _install_for_a_python_that_has_them()
    finally:
        tools.TOOLS.clear()
        tools.TOOLS.update(saved[0])
        (analyze.MODULES, analyze.subprocess.run, analyze.shutil.which, sys.stdin, builtins.input,
         tools.LOCATIONS_FILE) = saved[1:]
        shutil.rmtree(HOME / "apps", ignore_errors=True)
    print(f"\n{'Result':6} Installing what's missing")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def _install_for_a_python_that_has_them() -> list[tuple[bool, str]]:
    """check_install: the packages go to a Python they're all published for (analyzer/packages.py). The Python running
    is too new for one of them (markitdown needs onnxruntime, which has no packages for the newest Python), another
    Python here has them all: they're installed for that one and it's noted as the window's. With none that has them
    all, they're installed one at a time, so one that can't be doesn't stop the others. Nothing is really installed:
    pip is a stand-in, the Pythons are made up, and the settings are the test's own."""
    import subprocess

    from analyzer import actions, packages

    results = []
    newest, older = Path("C:/P315/python.exe"), Path("C:/P312/python.exe")
    listing = f" -V:3.15 *  {newest}\n -V:3.12  {older}\n -V:3.11  C:/P311/python.exe"
    calls: list = []
    older_has_them = [True]

    def pip(command, *_a, **_k):
        """Stands in for pip and for asking a Python its version: the newest can't have markitdown."""
        calls.append(list(command))
        exe = command[0]
        if "-c" in command:
            return subprocess.CompletedProcess(command, 0, "3.12\n" if exe == str(older) else "3.15\n", "")
        if "--dry-run" in command:
            ok = exe == str(older) and older_has_them[0]
            return subprocess.CompletedProcess(command, 0 if ok else 1, "", "" if ok else (
                "ERROR: Cannot install markitdown because these package versions have conflicting dependencies.\n"
                "    markitdown 0.1.4 depends on onnxruntime<=1.20.1; sys_platform == \"win32\"\n"))
        failed = "-r" not in command and command[-1].startswith("markitdown")
        return subprocess.CompletedProcess(command, 1 if failed else 0, "", "")

    before = actions.SETTINGS_FILE.read_text(encoding="utf-8") if actions.SETTINGS_FILE.exists() else None
    saved_running = packages.running_python
    packages.running_python = lambda: newest
    said: list[str] = []
    try:
        code = packages.install(said.append, pip, listing)
        installs = [c for c in calls if c[1:4] == ["-m", "pip", "install"] and "--dry-run" not in c]
        results.append((code == 0 and len(installs) == 1 and installs[0][0] == str(older)
                        and installs[0][-2:] == ["-r", str(packages.REQUIREMENTS)]
                        and actions.settings().get("python") == str(older)
                        and any("close its window and open it again" in line for line in said)
                        and not any("P311" in c[0] for c in calls),
                        "the packages go to a Python that can have them all when the newest can't (markitdown on a "
                        "too-new Python), and the window opens with it from then on; one older than 3.12 isn't tried"))
        actions.save_settings({"last_job": "selftest"})
        results.append((actions.settings().get("python") == str(older),
                        "a window that read its settings before keeps that Python when it saves them"))
        calls.clear()
        said.clear()
        older_has_them[0] = False
        code = packages.install(said.append, pip, listing)
        one_by_one = [c for c in calls
                      if c[1:4] == ["-m", "pip", "install"] and "-r" not in c and "--dry-run" not in c]
        results.append((code == 1 and len(one_by_one) == len(packages.requirements())
                        and all(c[0] == str(newest) for c in one_by_one)
                        and any(line.startswith("\nNot installed: markitdown") and "3.12" in line for line in said),
                        "with no Python that can have them all, they're installed one at a time, so the others still "
                        "are, and the person is told which are missing and that Python 3.12 has them"))
    finally:
        packages.running_python = saved_running
        if before is None:
            actions.SETTINGS_FILE.unlink(missing_ok=True)
        else:
            actions.SETTINGS_FILE.write_text(before, encoding="utf-8")
    return results


def check_window() -> bool:
    """The window (analyzer/actions.py, window.py): every command and option of both programs can be reached from it and
    is accepted by the real command line, no command-line word shows, a command runs in the background and outlives the
    window, the window starts nothing by itself, and it opens on a computer without the Python packages. Uses a shared
    folder of its own and a tiny job, so it can be run alone, also while a big job is being read:
    python -c "import selftest, sys; sys.exit(not selftest.check_window())" """
    from analyzer import actions

    home = HOME / "window"
    shutil.rmtree(home, ignore_errors=True)
    saved = (os.environ["PROJECT_KNOWLEDGE_DIR"], actions.SETTINGS_FOLDER, actions.SETTINGS_FILE, actions.LOG_FOLDER,
             actions.LONG_FOLDER)
    os.environ["PROJECT_KNOWLEDGE_DIR"] = str(home / "shared")
    # The long-job notes too: a real read going on beside the test (another window's) would stop its long jobs.
    actions.SETTINGS_FOLDER, actions.SETTINGS_FILE, actions.LOG_FOLDER, actions.LONG_FOLDER = \
        home, home / "w.json", home / "logs", home / "long jobs"
    results: list[tuple[bool, str]] = []
    try:
        _window_words(results)
        _window_running_marks(results)
        _window_setup_fits(results)
        _window_split_share(results)
        _window_tray(results)
        db = _window_commands(home, results)
        _window_records(home, results)
        _window_itself(home, db, results)
        _window_review(home, db, results)
        _window_outside(home, db, results)
        _window_link(home, db, results)
    finally:
        (os.environ["PROJECT_KNOWLEDGE_DIR"], actions.SETTINGS_FOLDER, actions.SETTINGS_FILE, actions.LOG_FOLDER,
         actions.LONG_FOLDER) = saved
    print(f"\n{'Result':6} The window")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def _window_tray(results: list) -> None:
    """check_window: the icon by the clock (tray.py). Added; a left-click (the message Windows sends) opens the window;
    X hides the window there and says so once; a click on the icon brings it back; closing takes the icon away. The
    right-click menu is a Windows popup and isn't driven here."""
    import ctypes
    import tkinter as tk

    from analyzer import tray, window

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    opened: list = []
    icon = tray.Tray(window.ICON, "Project Analyzer test", lambda: opened.append(1), lambda: None).start()
    if icon is None:
        print("(No notification area: the icon's checks are skipped.)")
        return
    user32 = ctypes.windll.user32
    user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    user32.SendMessageW(icon.hwnd, tray.CALLBACK_MESSAGE, 1, tray.WM_LBUTTONUP)
    expect(opened == [1], "the icon by the clock: a left-click on it asks to open the window")
    icon.remove()
    expect(not icon.added and not icon._thread.is_alive(), "removing the icon takes it away and ends its thread")
    try:
        root = tk.Tk()
    except tk.TclError:
        return
    root.withdraw()
    app = window.App(root)
    root.deiconify()
    app.start_tray()
    app.hide_to_tray()
    root.update()
    expect(app.tray is not None and root.state() == "withdrawn" and app.told_tray,
           "X hides the window by the clock (it keeps running), and says where it went the first time")
    app.tray.on_open()   # what a click does, from the icon's own thread
    end = time.time() + 5
    while root.state() != "normal" and time.time() < end:
        root.update()
        app._tick_once()
        time.sleep(0.02)
    expect(root.state() == "normal", "a click on the icon brings the window back")
    app.ask = lambda question: True
    kept = app.tray
    app.close()
    expect(app.closed and not kept.added, "closing the window takes its icon away")


def _window_split_share(results: list) -> None:
    """check_window: the bar between a page's fields and its results. Its handle is half a line tall (it was the
    2-pixel line, hard to catch); the fields and the results share the height half and half at first, and keep their
    share as the window is resized; dragging the bar sets a new share, kept in window.json and used on every page."""
    import tkinter as tk

    from analyzer import actions, window

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    try:
        root = tk.Tk()
    except tk.TclError:
        return
    root.withdraw()
    try:
        app = window.App(root)
        app.saved.pop("split_share", None)
        root.deiconify()

        def show(width: int, height: int) -> None:
            """The window at this size, laid out and fitted (the page fits itself after it's drawn)."""
            root.geometry(f"{width}x{height}")
            for _ in range(6):
                root.update()
                time.sleep(0.05)

        def share(page) -> float:
            """Where the bar is, as a share of the height above and below it."""
            room = page.split.winfo_height() - page.grab_height()
            return page.split.sash_coord(0)[1] / room

        app.open("search")
        page = app.shown
        show(1400, 900)
        expect(page.grab_height() >= 3 * window.BORDER and int(page.split.cget("sashwidth")) == page.grab_height(),
               f"the bar's handle is easy to catch: {page.grab_height()} pixels, not the 2-pixel line")
        first = share(page)
        expect(abs(first - 0.5) < 0.03, f"the fields and the results share the height half and half at first ({first:.2f})")
        show(1400, 1300)
        expect(abs(share(page) - 0.5) < 0.03, f"and keep it when the window is made taller ({share(page):.2f})")
        room = page.split.winfo_height() - page.grab_height()
        page.split.sash_place(0, 0, round(room * 0.3))
        root.update()
        page._bar_moved()
        expect(abs(app.saved.get("split_share", 0) - 0.3) < 0.02
               and abs(actions.settings().get("split_share", 0) - 0.3) < 0.02,
               "dragging the bar keeps its new share, in window.json too")
        show(1400, 800)
        expect(abs(share(page) - 0.3) < 0.03, f"the dragged share is kept when the window is resized ({share(page):.2f})")
        app.open("people")
        show(1400, 800)
        expect(abs(share(app.shown) - 0.3) < 0.03, f"and on every page ({share(app.shown):.2f})")
    finally:
        try:
            app.ask = lambda _question: True
            app.close()
        except Exception:  # noqa: BLE001 - a window that didn't finish building has nothing to close
            root.destroy()


def _window_setup_fits(results: list) -> None:
    """check_window: What's installed fits the page at any width: its table's "What it reads" column wraps to what the
    other columns (buttons, bold titles, at Windows' display scaling) really leave: nothing runs past the right edge."""
    import tkinter as tk

    from analyzer import window

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    try:
        root = tk.Tk()
    except tk.TclError:
        return
    root.withdraw()
    try:
        app = window.App(root)
        page = app.page("install")
        ch = app.look.ch
        too_wide = []
        for columns in (60, 100, 110, 130, 160, 220):
            width = columns * ch
            page.winfo_width = lambda w=width: w       # the page as if this wide on the screen
            page.refresh(look_again=False)
            root.update_idletasks()     # the table drawn, then fitted (after_idle)
            root.update_idletasks()     # ... and measured again with its wrapping
            tables = [w for w in page.top.inside.winfo_children()
                      if isinstance(w, tk.Frame) and w.cget("bg") == window.TEXT]
            # Its margins (ch * 2 each side) and the scroll bar (about ch * 2) are outside the table.
            if not tables or tables[0].winfo_reqwidth() > width - ch * 6:
                too_wide.append((columns, page.stacked, tables[0].winfo_reqwidth() if tables else 0, width - ch * 6))
        expect(not too_wide, f"What's installed fits the page at every width, as a table or stacked {too_wide or ''}")
    finally:
        root.destroy()


def _window_running_marks(results: list) -> None:
    """check_window: the list on the left. Without the Outlook reader its pages aren't listed (adding saved emails
    is); a page whose command runs is marked there; and a quick command that would change what a long one uses waits.
    Nothing is run: the running entry is a stand-in."""
    import tkinter as tk
    from types import SimpleNamespace

    from analyzer import actions, plugins, window

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    try:
        root = tk.Tk()
    except tk.TclError:
        return
    root.withdraw()
    real = plugins.with_capability
    try:
        plugins.with_capability = lambda capability: None
        app = window.App(root)
        listed = set(app.keys)
        expect(not listed & actions.NEEDS_MAIL_READER and "outlook" in listed,
               "without the Outlook reader its pages aren't listed; adding saved emails is")
        plugins.with_capability = lambda capability: SimpleNamespace() if capability == "mail_source" else None
        app.fill_listing()
        expect(actions.NEEDS_MAIL_READER <= set(app.keys), "with the reader set up, all the Outlook pages are listed")
        row = app.keys.index("read")
        page = app.page("read")
        stand_in = (page, SimpleNamespace(title="Read the job folder"), {}, None)
        app.running.append(stand_in)
        app._mark_running()
        expect(app.listing.get(row) == window.RUNNING_MARK + "Read the job folder",
               f"a page whose command runs is marked in the list ({app.listing.get(row)!r})")
        app.running.remove(stand_in)
        app._mark_running()
        expect(app.listing.get(row) == "  Read the job folder", "and the mark goes when it ends")
        expect(actions.clash_quick(actions.BY_KEY["outlook-unlink"], "Read the job folder")
               and actions.clash_quick(actions.BY_KEY["plugin-remove"], "Read the job folder")
               and actions.clash_quick(actions.BY_KEY["rename"], "Read the job folder"),
               "taking an Outlook folder off, removing a plug-in or renaming the job waits while a long job runs")
        expect(actions.clash_quick(actions.BY_KEY["search"], "Read the job folder") is None
               and actions.clash_quick(actions.BY_KEY["add-fact"], "Read the job folder") is None,
               "a search or a note goes on beside it")
    finally:
        plugins.with_capability = real
        root.destroy()


def _window_link(home: Path, db: Path, results: list) -> None:
    """check_window: working on one window together: control.py against the real window, the same questions and refusals
    a person gets, each side seeing what the other did, and only with the token."""
    import json
    import socket
    import subprocess
    import tkinter as tk

    from analyzer import actions, control, window

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    expect(doctest_window() == 0, "the examples in window.py hold")
    try:
        root = tk.Tk()
    except tk.TclError:
        return
    root.withdraw()
    app = window.App(root)
    app.start_link()

    def call(command: str, **args) -> dict:
        """One request, with the window running meanwhile, as it does when another process asks."""
        found: list = []
        thread = threading.Thread(target=lambda: found.append(control.send(command, **args)))
        thread.start()
        while thread.is_alive():
            root.update()
            time.sleep(0.01)
        return found[0]

    def pump(done, seconds: float = 60) -> bool:
        """Let the window run until `done()` is true (True) or the time is up (False)."""
        end = time.time() + seconds
        while time.time() < end:
            root.update()
            if done():
                return True
            time.sleep(0.02)
        return False

    expect([w["pid"] for w in control.open_windows()] == [os.getpid()], "the open window can be found")
    state = call("state")
    expect(state["ok"] and state["job"] and state["page"] == "overview" and not state["question"], "state says what it shows")
    expect(any(p["key"] == "search" for p in call("pages")["pages"]), "pages lists every page")
    expect(any(f["name"] == "query" for f in call("fields", key="search")["fields"]), "fields lists what a page needs")
    window_file = json.loads(app.link.file.read_text(encoding="utf-8"))
    with socket.create_connection(("127.0.0.1", window_file["port"]), timeout=5) as connection:
        connection.sendall(json.dumps({"token": "wrong", "command": "close"}).encode() + b"\n")
        said = connection.recv(4096)
    expect(b"refused" in said and not app.closing, "a request without the token is refused")
    expect(window_file["port"] and socket.gethostbyname("localhost") == "127.0.0.1"
           and app.link.socket.getsockname()[0] == "127.0.0.1", "it listens on this computer only")
    expect("no field" in call("open", key="search", values={"nonsense": "x"}).get("error", ""), "a wrong field is refused")
    expect("no page" in call("open", key="nonsense").get("error", ""), "a wrong page is refused")
    expect("no such request" in call("nonsense").get("error", ""), "a wrong request is refused")
    expect(call("open", key="search", values={"query": "culvert"})["ok"], "a page opens, with its field filled in")
    expect(app.shown.action.key == "search" and app.shown.values()["query"] == "culvert", "and shows on screen")
    expect(call("start")["ok"], "start presses the page's button")
    pump(lambda: app.running)
    pump(lambda: not app.running)
    answer = call("results")
    expect(answer["ok"] and "minutes.txt" in answer["text"], "results reads what the page shows")
    expect("From the command line" in app.progress.cget("text"), "the window says what the command line did")
    app.open("people")
    history = call("history")["history"]
    expect(any(h["who"] == "command line" and "Search" in h["what"] for h in history)
           and history[-1]["who"] == "person" and "Who worked" in history[-1]["what"],
           "the history tells what each side did, so each can see the other's work")
    seen: dict = {}

    def questions() -> None:
        """The part with a question on screen, from another thread as from another process: the window waits for the
        answer inside its own loop, so whoever answers can't be that loop."""
        def asked(wanted: bool) -> str | None:
            """Wait up to 15 s, through control.py's link, for a question to be on screen (or gone); the question."""
            end = time.time() + 15
            while time.time() < end:
                question = control.send("state").get("question")
                if bool(question) == wanted:
                    return question
                time.sleep(0.05)
            return None

        control.send("open", key="restore", values={"--backup": "1"})
        control.send("start")
        seen["question"] = asked(True)
        seen["running"] = bool(control.send("state").get("running"))
        seen["answered"] = control.send("answer", answer="no").get("ok")
        asked(False)
        seen["history"] = control.send("history")["history"][-1]["what"]
        seen["wrong button"] = control.send("press", words="Nonsense").get("error", "")
        seen["pressed"] = control.send("press", words="Put it back").get("ok")
        seen["asked again"] = asked(True)
        control.send("answer", answer="no")
        asked(False)

    thread = threading.Thread(target=questions)
    thread.start()
    pump(lambda: not thread.is_alive(), 90)
    expect(seen.get("question") and "Replace the job's database" in seen["question"],
           "a question on screen can be read from the command line")
    expect(seen.get("running") is False, "nothing starts until it's answered")
    expect(seen.get("answered") and "answered no" in seen.get("history", ""), "it can be answered, and a no starts nothing")
    expect("no button" in seen.get("wrong button", ""), "a button that isn't there is told, with those that are")
    expect(seen.get("pressed") and seen.get("asked again"), "a button can be pressed by its words")
    expect(not app.running and app.dialog is None, "and with no, nothing ran")
    expect(call("layout")["problems"] == [], "layout finds nothing wrong")
    expect(call("where", words="Put it back")["rect"][2] > 0, "where finds a button")
    link_file = app.link.file
    app.link.close()
    app.link = None
    expect(not link_file.exists() and control.send("state")["ok"] is False, "with the window closed, it says none is open")
    gone = ended_pid()
    stale = control.link_folder() / f"{control.LINK_PREFIX}{gone}.json"
    stale.write_text(json.dumps({"port": 1, "token": "x", "pid": gone}), encoding="utf-8")
    expect(not control.open_windows() and not stale.exists(), "what a dead window left is cleared away")
    app.ask = lambda _question: True
    app.close()

    # The real thing: another process, on a small screen at 150%, used with control.py itself.
    env = dict(os.environ, PROJECT_ANALYZER_SETTINGS=str(home / "second"), PROJECT_ANALYZER_SCALE="1.5",
               PROJECT_ANALYZER_SCREEN="1024x768")
    repo = Path(__file__).parent

    def control_py(*args) -> tuple[int, str]:
        """Run control.py as a person would; (exit code, output)."""
        done = subprocess.run([sys.executable, str(repo / "control.py"), *args], capture_output=True, text=True, env=env, timeout=60)
        return done.returncode, done.stdout

    window_process = subprocess.Popen([sys.executable, str(repo / "Project Analyzer.pyw"), "--window"], env=env)
    try:
        end = time.time() + 30
        code, said = 1, ""
        while code and time.time() < end:
            code, said = control_py("state")
            time.sleep(0.3)
        state = json.loads(said) if not code else {}
        expect(not code and state.get("scale") == 1.5 and state.get("size", [9999])[0] <= 1024,
               f"control.py works from another process, and the window fits a small screen at 150% ({state.get('size')})")
        control_py("open", "search", "query=culvert")
        control_py("start")
        code, said = control_py("wait", "--seconds", "60")
        expect(not code, f"wait waits for it ({said[-100:]})")
        code, said = control_py("layout")
        expect(not code and json.loads(said)["problems"] == [], f"and everything fits ({said[:160]})")
        control_py("close")
        expect(window_process.wait(20) == 0, "close closes it")
    finally:
        if window_process.poll() is None:
            window_process.kill()


def doctest_window() -> int:
    """The failures among the examples in window.py and control.py's module."""
    import doctest

    from analyzer import window

    return doctest.testmod(window, verbose=False).failed


def _window_records(home: Path, results: list) -> None:
    """check_window: what the window leaves behind when it goes wrong, since a .pyw has no console to say it on."""
    import ctypes
    import runpy
    import struct
    import subprocess
    from types import SimpleNamespace

    from analyzer import actions, window

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    problems = home / "logs" / actions.PROBLEM_FILE_NAME
    repo = str(Path(__file__).parent)
    crash = (f"import sys; sys.path.insert(0, r'{repo}'); from pathlib import Path; from analyzer import actions, window; "
             f"actions.LOG_FOLDER = Path(r'{home / 'logs'}'); window.keep_records(); import faulthandler; "
             "faulthandler._sigsegv()")
    done = subprocess.run([sys.executable, "-c", crash], capture_output=True, text=True, timeout=60)
    expect(done.returncode != 0 and "Fatal Python error" in problems.read_text(encoding="utf-8", errors="replace"),
           "a native crash leaves a record")
    late = (f"import sys, threading; sys.path.insert(0, r'{repo}'); from pathlib import Path; "
            f"from analyzer import actions, window; actions.LOG_FOLDER = Path(r'{home / 'logs'}'); window.keep_records(); "
            "t = threading.Thread(target=lambda: 1 / 0); t.start(); t.join(); raise ValueError('on the main thread')")
    subprocess.run([sys.executable, "-c", late], capture_output=True, text=True, timeout=60)
    noted = problems.read_text(encoding="utf-8", errors="replace")
    expect("ZeroDivisionError" in noted and "ValueError: on the main thread" in noted,
           "an error nothing caught leaves a record, on any thread")
    idle = SimpleNamespace(closed=False, beat=0.0)
    window.watch_over(idle)
    end = time.time() + 10
    while "hasn't run for" not in problems.read_text(encoding="utf-8", errors="replace") and time.time() < end:
        time.sleep(0.1)
    idle.closed = True
    expect("hasn't run for" in problems.read_text(encoding="utf-8", errors="replace"),
           "a window that stops responding leaves a record of what each thread was doing")
    start_file = runpy.run_path(str(Path(__file__).with_name("Project Analyzer.pyw")), run_name="start file")
    watch, told = start_file["watch"], []
    watch.__globals__["tell"] = told.append
    expect(watch([sys.executable, "-c", "raise SystemExit(0)"]) == 0 and not told, "closing normally says nothing")
    expect(watch([sys.executable, "-c", "raise SystemExit(7)"]) == 7 and told and "code 7" in told[0]
           and "exit code 7" in problems.read_text(encoding="utf-8", errors="replace"),
           "a window that dies is noted with its exit code, and the person is told")
    data = window.ICON.read_bytes()
    count = struct.unpack("<HHH", data[:6])[2]
    sizes = {data[6 + 16 * n] or 256 for n in range(count)}
    expect({16, 32, 48, 256} <= sizes, f"the logo has every size from 16 to 256 ({sorted(sizes)})")
    closed = (f"import gc, sys, threading, tkinter as tk; sys.path.insert(0, r'{repo}'); from pathlib import Path; "
              f"from analyzer import actions, window; actions.LOG_FOLDER = Path(r'{home / 'logs'}'); "
              f"actions.SETTINGS_FOLDER = actions.LOG_FOLDER; actions.SETTINGS_FILE = actions.LOG_FOLDER / 'closed.json'\n"
              "def use():\n    r = tk.Tk(); r.withdraw(); a = window.App(r); r.update(); a.close()\n"
              "gc.disable(); use(); t = threading.Thread(target=gc.collect); t.start(); t.join(); print('survived')")
    done = subprocess.run([sys.executable, "-c", closed], capture_output=True, text=True, timeout=60)
    expect(done.returncode == 0 and "survived" in done.stdout,
           f"a closed window freed on another thread can't end the process ({done.returncode}: {done.stderr[-160:]})")
    window.set_app_id()
    found = ctypes.c_wchar_p()
    ctypes.windll.shell32.GetCurrentProcessExplicitAppUserModelID(ctypes.byref(found))
    expect(found.value == window.APP_ID, "Windows groups the window as its own app, not as Python")


def _window_review(home: Path, db: Path, results: list) -> None:
    """check_window: what a review of the window found. Output files held open, output with no line ends, an exit code
    that says it went well, settings two windows save, the command line's link against strangers, paths with "\\n" in
    them, and a question during which the chosen job changes."""
    import socket
    import subprocess
    import tkinter as tk

    from analyzer import actions, control, window

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    # A quiet long job holds its output file open; tidying old ones must skip it, not stop every command starting.
    logs = actions.LOG_FOLDER
    logs.mkdir(parents=True, exist_ok=True)
    old = time.time() - 3 * 86400
    for n in range(actions.KEEP_LOGS + 5):
        path = logs / f"old-{n:03d}.log"
        path.write_text("x", encoding="utf-8")
        os.utime(path, (old + n, old + n))
    held = logs / "old-000.log"
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], stdout=open(held, "ab"))
    try:
        actions.tidy_logs()
        left = sorted(p.name for p in logs.glob("old-*.log"))
        task = actions.Task("Quick", [sys.executable, "-c", "print('ok')"])
        task.start()
        started = task.process is not None
    finally:
        holder.kill()
        holder.wait()
    expect("old-000.log" in left and len(left) <= actions.KEEP_LOGS + 1 and started,
           f"an old output file still held open is skipped, and commands go on starting ({len(left)} left)")

    # Output with no line ends at all: shown in pieces while it runs, and wholly once it ends.
    blob = actions.Task("Blob", [sys.executable, "-c", "import sys, time; sys.stdout.write('y' * 600000); "
                                                       "sys.stdout.flush(); time.sleep(1)"])
    blob.start()
    got, end = [], time.time() + 20
    while time.time() < end:
        got += blob.new_lines()
        if not blob.running:
            got += blob.new_lines() + blob.new_lines()
            break
        time.sleep(0.05)
    expect(sum(len(line) for line in got) == 600000, f"output with no line ends comes through whole "
                                                      f"({sum(len(line) for line in got)} of 600000)")

    # A read the window starts for a folder that isn't there says so at once: only a read nobody follows (a sign-in
    # update) waits for a drive Windows hasn't connected yet.
    import analyze

    missing = actions.Task("Read", [str(actions.console_python()), str(actions.REPO / "analyze.py"), "run",
                                    str(home / "no such drive" / "job"), "--project", "Nowhere", "--no-restart"],
                           actions.BY_KEY["read"])
    begun = time.time()
    missing.start()
    missing.process.wait(120)
    took, said = time.time() - begun, "".join(missing.new_lines())
    expect(actions.WATCHED_VARIABLE == analyze.WATCHED_VARIABLE and took < 60 and "Not found" in said,
           f"a read the window starts for a missing folder says so at once ({took:.0f} s: {said[-80:]!r})")

    # A 0 says it went well, whatever was printed above it: a run that crashed, started again by itself and finished.
    said = actions.outcome(actions.BY_KEY["read"], 0, ["Traceback (most recent call last):", "MemoryError", "Done."])
    expect(said.kind == "done", f"a command that ended well isn't called a problem for a traceback above ({said})")

    # Two windows each save what they read when they opened: the databases one chose by hand stay.
    saved_file = actions.SETTINGS_FILE
    actions.save_settings({"extra_jobs": ["C:/a.db"], "last_job": "C:/a.db"})
    actions.save_settings({"extra_jobs": ["C:/b.db"], "last_job": "C:/b.db"})
    kept = actions.settings()
    expect(kept.get("extra_jobs") == ["C:/a.db", "C:/b.db"] and kept.get("last_job") == "C:/b.db"
           and not saved_file.with_name(saved_file.name + ".new").exists(),
           f"settings two windows save keep both's databases, written whole ({kept})")

    # The link answers strangers without dying, and drops what its sender gave up on.
    handled: list = []
    link = control.Link(lambda command, args: handled.append(command) or {"ok": True})
    try:
        answers = []
        for raw in (b"[1, 2]\n", json.dumps({"token": "\u00e9t\u00e9", "command": "state"}).encode() + b"\n",
                    b"[" * 100000 + b"\n"):
            with socket.create_connection(("127.0.0.1", link.port), timeout=5) as connection:
                connection.sendall(raw)
                connection.settimeout(10)
                try:
                    answers.append(connection.recv(1000))
                except OSError:
                    answers.append(b"")
        gave_up = __import__("threading").Event()
        gave_up.set()
        link.waiting.put(({"token": link.token, "command": "answer"}, __import__("queue").Queue(), gave_up))
        link.pump()
    finally:
        link.close()
    expect(all(b"refused" in answer or answer == b"" for answer in answers) and "answer" not in handled,
           f"the link turns away what isn't a request, and drops one its sender gave up on ({answers})")
    values = control.values_from(["source=D:\\new survey", "also=P:\\Jobs\\north", "also=S:\\Survey"])
    expect(values == {"source": "D:\\new survey", "also": "P:\\Jobs\\north\nS:\\Survey"},
           f"a path with \\n in it stays a path; a name given again adds a line ({values})")
    fields = window.App._fields_of(actions.BY_KEY["add-summary"], {"--summary": "one\\ntwo", "--file": "C:\\new\\a.txt"})
    expect(fields == {"--summary": "one\ntwo", "--file": "C:\\new\\a.txt"},
           f"only prose takes \\n as a new line ({fields})")

    # A question during which the chosen job changes starts nothing on the wrong job.
    try:
        root = tk.Tk()
    except tk.TclError:
        return
    root.withdraw()
    app = window.App(root)
    other = actions.Job("Elm Street Drainage", home / "elsewhere.db")
    app.ask = lambda _question: (app.select_job(other), True)[1]
    app.tell = lambda _message: None
    app.open("schedule-daily")
    page = app.pages["schedule-daily"]

    def settle(seconds: float = 20) -> None:
        """Let the window run until the page has checked its fields and shows its banner."""
        end = time.time() + seconds
        while time.time() < end and (page.checking or not page.banner.cget("text")):
            root.update()
            time.sleep(0.02)

    page.start()
    settle()
    # Choosing a job starts its Overview by itself; nothing else may have started.
    others = [e for e in app.running if e[1].action and e[1].action.key != "overview"]
    expect(not others and "job changed" in page.banner.cget("text"),
           f"a question during which the job changes starts nothing ({page.banner.cget('text')})")
    # Checking a page's fields looks at the disk, which a lost network drive makes slow: the window goes on meanwhile.
    app.select_job(next(job for job in app.jobs if job.db == db))
    app.ask = lambda _question: False
    real_problems = actions.problems
    actions.problems = lambda *args: time.sleep(3) or real_problems(*args)
    try:
        page.say("", "")
        begun = time.time()
        page.start()
        returned = time.time() - begun
        ticked = time.time() + 1
        beats = 0
        while time.time() < ticked:
            root.update()
            beats += 1
            time.sleep(0.02)
        busy = app._page_busy(page)
        settle()
    finally:
        actions.problems = real_problems
    expect(returned < 0.5 and beats > 10 and busy and not page.checking,
           f"a page's slow checks run away from the window, which goes on drawing ({returned:.2f} s, {beats} beats)")
    app.select_job(next(job for job in app.jobs if job.db == db))
    app.closed = True
    for scheduled in app.after_ids.values():
        root.after_cancel(scheduled)
    if app.link:
        app.link.close()
    root.destroy()


def _window_outside(home: Path, db: Path, results: list) -> None:
    """check_window: other programs working on the job while the window is open, each a separate process, as the AI's
    commands and the MCPs' notes are. Only the tiny made-up job."""
    import subprocess
    import tkinter as tk

    from analyzer import actions, pipeline, window

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    try:
        root = tk.Tk()
    except tk.TclError:
        return
    root.withdraw()
    app = window.App(root)
    root.after_cancel(app.after_ids["poll"])   # the looks are taken below, so each check sees exactly one
    asked = []
    app.ask = lambda question: asked.append(question) or True
    app.tell = asked.append
    longest = [0.0]

    def pump(done, seconds: float = 30) -> bool:
        """Let the window run until `done()` is true, noting the longest time it was held up between two turns."""
        end = last = time.time()
        end += seconds
        while time.time() < end:
            root.update()
            longest[0] = max(longest[0], time.time() - last)
            last = time.time()
            if done():
                return True
            time.sleep(0.02)
        return False

    # A start checks its fields away from the window first (Page.start): look once that moment has passed.
    real_open = app.open

    def open_checked(key: str, values: dict | None = None, start: bool = False) -> None:
        """App.open, then wait until a started page has checked its fields (that happens away from the window)."""
        real_open(key, values, start)
        if start:
            pump(lambda: not app.pages[key].checking, 30)

    app.open = open_checked

    def look() -> None:
        """One of the window's looks at the job, finished."""
        seen = []
        real = app._polled
        app._polled = lambda found: (real(found), seen.append(1))
        app._poll_now()
        pump(lambda: seen, 10)
        app._polled = real
        pump(lambda: not app.running, 30)

    def command(script: str, *args, check: bool = True):
        """Run analyze.py or kb.py from outside the window (another program changing the job), checking it ran."""
        done = subprocess.run([str(actions.console_python()), str(Path(__file__).with_name(script)), *args],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
        if check:
            expect(done.returncode == 0, f"outside: {script} {args[0]} ran ({done.stdout[-120:]} {done.stderr[-120:]})")
        return done

    def text(page) -> str:
        """What a page's results show."""
        return page.results.get("1.0", "end")

    db_text = str(db)
    pump(lambda: not app.running)
    look()
    look()
    search = app.page("search")
    app.open("search", {"query": "culvert"}, start=True)
    pump(lambda: not app._page_busy(search))
    look()
    before = text(search)
    command("kb.py", "search", "--db", db_text, "culvert")
    look()
    expect(not search.stale.cget("text"), "another program only reading the job changes nothing here")
    stamp = actions.job_stamp(db)
    command("kb.py", "add-fact", "--db", db_text, "--fact", "RFI 12 was answered.", "--source", "user")
    expect(actions.job_stamp(db) != stamp, "a note from another program shows in the file's size or date")
    look()
    expect("may be out of date" in search.stale.cget("text") and text(search) == before,
           "other pages say the job changed, and leave their results in place")
    app.open("search", {"query": "culvert"}, start=True)
    pump(lambda: not app._page_busy(search))
    expect(not search.stale.cget("text"), "searching again clears the note")
    app.open("overview")
    overview = app.pages["overview"]
    pump(lambda: not app._page_busy(overview))
    look()
    app.last_auto = 0.0
    shown = text(overview)
    command("kb.py", "add-fact", "--db", db_text, "--fact", "Headwall note two.", "--source", "user")
    command("kb.py", "init", "--db", db_text, "--name", "Window Test Renamed")
    look()
    pump(lambda: not app._page_busy(overview))
    auto = app.last_auto
    expect(auto > 0, "the Overview refreshes by itself when another program changes the job")
    pump(lambda: "Window Test Renamed" in text(overview) or app.job.name == "Window Test Renamed", 10)
    expect(app.job.name == "Window Test Renamed", "a new name from another program shows at the top")
    look()
    command("kb.py", "add-fact", "--db", db_text, "--fact", "Headwall note three.", "--source", "user")
    look()
    expect(app.change_waiting, "a second change within the minute waits")
    look()
    pump(lambda: not app._page_busy(overview))
    expect(app.last_auto > auto, "and it catches up once the job has gone quiet")
    settled = app.last_auto
    look()
    look()
    expect(app.last_auto == settled, "its own refresh doesn't start another: no endless loop")
    _ = shown

    # Jobs that come and go.
    command("kb.py", "init", "--project", "Second Window Test")
    look()
    pump(lambda: any(j.name == "Second Window Test" for j in app.jobs), 10)
    expect(any(j.name == "Second Window Test" for j in app.jobs) and app.job.db == db,
           "a job another program makes appears, and the chosen one stays")
    second = next(j for j in app.jobs if j.name == "Second Window Test")
    app.select_job(second)
    pump(lambda: not app.running)
    look()
    for path in second.db.parent.glob(second.db.name + "*"):
        path.unlink()
    look()
    pump(lambda: app.job and app.job.db == db, 10)
    expect(app.job and app.job.db == db and "no longer on this computer" in app.progress.cget("text"),
           "a chosen job that's removed is left, and the window says so")

    # A run from another program.
    holder = subprocess.Popen([sys.executable, "-c",
                               f"import sys, time; sys.path.insert(0, r'{Path(__file__).parent}'); "
                               f"from pathlib import Path; from analyzer import pipeline; "
                               f"pipeline.take_run_lock(Path(r'{db}')); print('held', flush=True); time.sleep(60)"],
                              stdout=subprocess.PIPE, text=True)
    holder.stdout.readline()
    try:
        expect(actions.job_running(db), "a run in another process is seen")
        for key, values in (("compact", {}), ("restore", {"--backup": "1"}), ("intel", {}), ("update", {}),
                            ("report", {"--to": str(home / "reports 2")}),
                            ("merge", {"source": str(db)}), ("read", {"source": str(home / "Elm Street job")})):
            app.open(key, values)
            page = app.pages[key]
            count = len(asked)
            page.start()
            pump(lambda: not page.checking, 30)
            expect("Another program is working on this job" in page.banner.cget("text") and not app._page_busy(page)
                   and len(asked) == count, f"{page.action.title} doesn't start during another program's run")
        expect(not app.long, "nothing started")
        app.open("search", {"query": "culvert"}, start=True)
        pump(lambda: not app._page_busy(search))
        expect("minutes.txt" in text(search), "a search still works during another program's run")
        look()
        expect(app.other_run and app.stop_button.enabled, "and the bar offers to stop it")
        for args in (("analyze.py", "restore", "--db", db_text, "--backup", "1", "--yes"),
                     ("analyze.py", "compact", "--db", db_text), ("analyze.py", "intel", "--db", db_text),
                     ("kb.py", "merge", "--db", db_text, db_text)):
            done = command(*args, check=False)
            expect(done.returncode != 0 and "Another program is working on this job" in done.stdout,
                   f"from the command line too: {args[1]} is refused during a run ({done.stdout[-100:]})")
    finally:
        holder.kill()
        holder.wait()
        holder.stdout.close()
    pipeline.run_lock_file(db).unlink(missing_ok=True)
    look()
    expect(not app.other_run, "the bar clears when it's over")
    backups = command("analyze.py", "restore", "--db", db_text, check=False)
    expect("1." in backups.stdout and "check: ok" in backups.stdout, f"the job has a backup to put back ({backups.stdout[-100:]})")
    backups = command("analyze.py", "restore", "--db", db_text, "--no-check", check=False)
    expect("1." in backups.stdout and "check:" not in backups.stdout, "the backups can be listed without checking each one")

    # A real run and a real note at once, with the window open.
    (home / "Elm Street job" / "more notes.txt").write_text("John Smith added a note on the headwall.", encoding="utf-8")
    import ezdxf

    ezdxf.new().saveas(home / "Elm Street job" / "blank.dxf")
    run = subprocess.Popen([str(actions.console_python()), str(Path(__file__).with_name("analyze.py")), "update", "--db",
                            db_text], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True)
    command("kb.py", "add-fact", "--db", db_text, "--fact", "Headwall note four.", "--source", "user")
    longest[0] = 0.0
    while run.poll() is None:
        pump(lambda: run.poll() is not None, 2)
        look()
    said = run.stdout.read()
    run.stdout.close()
    expect(run.returncode == 0, f"a run from another program finishes beside the open window ({said[-160:]})")
    look()
    look()
    app.open("search", {"query": "headwall"}, start=True)
    pump(lambda: not app._page_busy(search))
    expect("more notes.txt" in text(search), "what it read shows in the window")
    done = command("kb.py", "search", "--db", db_text, "headwall note four")
    expect("Headwall note four." in done.stdout, "no note was lost beside the run")
    expect(longest[0] < 3, f"the window kept running all the while (longest gap {longest[0]:.2f} s)")
    if tools.available("oda"):
        app.open("show", {"file": "blank.dxf"}, start=True)
        pump(lambda: not app.long, 60)
        expect(app.pages["show"].banner.cget("text").startswith("NOTE: Nothing to draw"),
               f"a drawing with nothing to draw says so ({app.pages['show'].banner.cget('text')[:80]})")
        shutil.rmtree(TEMP / "show", ignore_errors=True)   # `show` keeps its last pictures; check_readonly wants none left
    app.close()


def _window_words(results: list) -> None:
    """check_window: every command and option has a page, the real command lines accept what the pages start, and what
    a person reads holds no command-line word."""
    import argparse
    import ast
    import contextlib
    import doctest
    import runpy

    import analyze
    import kb
    from analyzer import actions

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    expect(doctest.testmod(actions, verbose=False).failed == 0, "the examples in actions.py hold")
    best_python = runpy.run_path(str(Path(__file__).with_name("Project Analyzer.pyw")), run_name="start file")["best_python"]
    expect(best_python(" -3.8-64 *  C:\\P38\\python.exe\n -3.12-64   C:\\P312\\python.exe") == "C:\\P312\\python.exe"
           and best_python(" -V:3.13 *  C:\\P313\\python.exe\n -V:3.12  C:\\P312\\python.exe") == "C:\\P313\\python.exe"
           and best_python(" -3.8-64 *  C:\\P38\\python.exe") is None,
           "an older default Python finds the newest one that will do, whatever the launcher's default is")
    parsers = {"analyze": analyze.build_parser(), "kb": kb.build_parser()}

    def commands(script: str) -> dict:
        """The commands of analyze.py or kb.py, from its own argument parser."""
        return next(a for a in parsers[script]._actions if isinstance(a, argparse._SubParsersAction)).choices

    pages = {(a.script, a.command) for a in actions.ACTIONS}
    every = [(script, name) for script in parsers for name in commands(script)]
    expect(len(every) >= 40, f"both programs' commands are counted ({len(every)})")
    missing = [c for c in every if c not in pages and c not in actions.SAME_COMMAND]
    expect(not missing, f"every command has a page ({missing})")
    expect(pages <= set(every), f"no page names a command that doesn't exist ({pages - set(every)})")
    options = []
    for script, name in every:
        target = actions.SAME_COMMAND.get((script, name), (script, name))
        reachable = {x for a in actions.ACTIONS if (a.script, a.command) == target
                     for x in (*a.fixed, *(f.option for f in a.fields))}
        for option in commands(script)[name]._actions:
            options += [f"{name} {flag}" for flag in option.option_strings if flag.startswith("--")
                        and flag not in reachable and flag not in actions.CHOSEN_AT_THE_TOP and flag != "--help"]
    expect(not options, f"every option has a field ({options})")

    def sample(field) -> object:
        """A value of the right kind for a field, to prove its command line parses."""
        return {"tick": True, "number": "7", "decimal": "2.5", "time": "03:30", "lines": "one\ntwo",
                "folders": "C:\\one\nC:\\two", "words": "first second",
                "choice": field.choices[-1] if field.choices else ""}.get(field.kind, "-12 sample")

    refused = []
    for action in actions.ACTIONS:
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                parsers[action.script].parse_args(actions.build_args(action, {f.key: sample(f) for f in action.fields},
                                                                     "C:\\Jobs\\elm.db"))
        except SystemExit:
            refused.append(action.key)
    expect(not refused, f"the real command line accepts every page with every field filled in ({refused})")
    read = actions.BY_KEY["read"]
    parsed = parsers["analyze"].parse_args(actions.build_args(read, {"source": "-odd folder", "--skip": "Old\nOlder",
                                                                     "--moved": True, "--workers": "4"}, "C:\\elm.db"))
    expect(parsed.source == "-odd folder" and parsed.skip == ["Old", "Older"] and parsed.moved
           and parsed.db == "C:\\elm.db", "a value starting with a dash stays a value, lines repeat the option")
    expect(f"--workers={actions.WORKERS}" not in actions.build_args(read, {"source": "x", "--workers": actions.WORKERS},
                                                                     "d")
           and parsers["analyze"].parse_args(actions.build_args(read, {"source": "x"}, "d")).workers
           == int(actions.WORKERS), "what the command does anyway isn't passed on (files read at once: this PC's own)")
    parsed = parsers["kb"].parse_args(actions.build_args(actions.BY_KEY["rule-add"], {"text": "-no drafts"}, "d"))
    expect(parsed.action == "add" and parsed.text == ["-no drafts"], "add, list and remove get their first word")

    shown = [t for a in actions.ACTIONS for t in (a.title, a.what, a.button, a.confirm,
                                                  *(x for f in a.fields for x in (f.label, f.help)))]
    expect(not [w for w in (*shown, *actions.GROUPS) if re.search(r"--|\.py\b|argument|stdin|argv|command", w, re.I)],
           "no page shows a command-line word")
    expect(len({a.title for a in actions.ACTIONS}) == len(actions.ACTIONS), "every page has its own title")
    left = []
    for script in ("analyze.py", "kb.py"):
        tree = ast.parse(Path(__file__).with_name(script).read_text(encoding="utf-8"))
        for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "print"):
            for text in (n.value for n in ast.walk(call) if isinstance(n, ast.Constant) and isinstance(n.value, str)):
                if re.search(r"\.py\b|(?<![\w-])--[a-z]", actions.plain(text)):
                    left.append(actions.plain(text)[:80])
    expect(not left, f"no message of either program keeps a command-line word ({left[:4]})")
    damaged = actions.outcome(actions.BY_KEY["overview"], 3, [analyze.DAMAGED_MESSAGE.format(problem="malformed")])
    expect(damaged.kind == "problem" and '"Put back a backup"' in damaged.message, "a damaged job names the page to use")
    crash = ["Traceback (most recent call last):", "  File x", "analyzer.readonly.SourceWriteRefused: write refused"]
    said = actions.outcome(actions.BY_KEY["people"], 1, crash)
    expect(said.kind == "problem" and "only reads" in said.message and "Traceback" not in said.message,
           "an error nothing caught is told in plain words")
    said = actions.outcome(actions.BY_KEY["overview"], 1, ["Traceback (most recent call last):", "ValueError: x"])
    expect(said.kind == "problem" and "Nothing read is lost" in said.message, "even one nobody foresaw")
    # A plug-in's page runs in the plug-in's own Python: a part missing there isn't one What's installed can add.
    import dataclasses

    plugin_page = dataclasses.replace(actions.BY_KEY["overview"], key="elm-read", program=("python.exe", "-m", "elm"))
    missing = ["Traceback (most recent call last):", "ModuleNotFoundError: No module named 'pypdf'"]
    said = actions.outcome(plugin_page, 1, missing)
    expect(said.kind == "problem" and "plug-in" in said.message and "What's installed" not in said.message,
           "a part missing from a plug-in's own Python is told as the plug-in's, not Project Analyzer's")
    expect("What's installed" in actions.outcome(actions.BY_KEY["overview"], 1, missing).message,
           "one missing from Project Analyzer's still points to What's installed")
    said = actions.outcome(plugin_page, 1, ["status: 40% reading", "Traceback (most recent call last):",
                                            "ValueError: x"])
    expect("plug-in" in said.message and "inside Project Analyzer" not in said.message,
           "a plug-in's own error isn't called Project Analyzer's")
    status = "status: 42% reading: 5 of 19 engines done"
    expect(actions.plain_line(status) is None
           and actions.progress_text(status) == (0.42, "reading: 5 of 19 engines done")
           and actions.progress_text("status: copying the PDF") == (None, "copying the PDF"),
           "a plug-in's status lines move the bar and say what it's doing, and stay out of the results")
    expect(actions.outcome(actions.BY_KEY["find"], 1, ["Nothing found."]).kind == "note", "finding nothing is no failure")
    expect(actions.outcome(actions.BY_KEY["sections"], 1, ["error: No section records yet."]).kind == "note",
           "nor is a job with none of these yet")
    expect(actions.outcome(actions.BY_KEY["update"], 0, ["2026-11-01 10:00:00 WARNING Stopping: asked to by x"]).kind
           == "note", "a stopped run says it can go on")
    said = actions.outcome(actions.BY_KEY["update"], 1, ["2026-11-01 10:00:00 ERROR Stopping: only 12 GB free on C:. Free some."])
    expect(said.kind == "problem" and "only 12 GB free" in said.message, "a run that stopped itself says why")
    expect(actions.plain_line("2026-11-01 10:00:30 INFO progress: 3/4 files (75.0%), 0 found inside them, 0.1 GB read, "
                              "1 min elapsed, ~0 min left | now: a") == "10:00  3 of 4 files read (75%), almost done",
           "progress is told in words")
    expect(actions.plain_line("  2026-11-01T10:00:30 info: intel: {'files': 2}") is None
           and actions.plain_line("  2026-11-01T10:00:30 info: Run finished") == "10:00  Run finished",
           "the log's raw counts don't show")
    expect(actions.plain_line("  no_reader         12", actions.BY_KEY["overview"]).strip()
           == "listed only: nothing reads this kind of file: 12", "a file's status says what it means")
    expect(actions.file_id_in("  a.txt  [0123456789abcdef]") == "0123456789abcdef"
           and actions.file_id_in("0123456789abcdef  text") == "0123456789abcdef" and not actions.file_id_in("[12]"),
           "a line of results that names a file is a link")
    expect(actions.problems(actions.BY_KEY["people"], {}) == ["Choose a job at the top first."],
           "a job is asked for in plain words")
    wrong = actions.problems(actions.BY_KEY["new-job"], {"source": "Z:\\no such folder", "--project": "x",
                                                         "--workers": "many"})
    expect(any("Is the drive connected" in w for w in wrong) and any("whole number" in w for w in wrong),
           "a wrong field is told before anything starts")
    expect(actions.problems(actions.BY_KEY["schedule-daily"], {"--at": "25:00"}, "d")[0].endswith("like 02:00."),
           "a wrong time too")
    expect(not [a.key for a in actions.ACTIONS if a.auto and a.key != "overview"], "only the overview fills itself")
    if shutil.which("winget"):
        expect(analyze.install_command("7z").split() == ["winget", *actions.winget_command("7zip.7zip")[1:]],
               "a program is installed exactly as `analyze.py install` does")
    expect(actions.pip_command()[1:] == ["-m", "analyzer.packages"],
           "the packages too, for a Python they're all published for (analyzer/packages.py)")


def _window_commands(home: Path, results: list) -> Path:
    """check_window: commands in the background, as the window starts them, on a tiny job. Returns its database."""
    import sqlite3
    import subprocess

    from analyzer import actions, pipeline

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    def wait(task, seconds: float = 180) -> list[str]:
        """Follow a background Task until it ends (stopped after `seconds`); every line it wrote."""
        end, lines = time.time() + seconds, []
        while time.time() < end:
            lines += task.new_lines()
            if not task.running:
                return lines + task.new_lines()
            time.sleep(0.05)
        task.stop_now()
        return lines + ["(timed out)"]

    job_folder = home / "Elm Street job"
    job_folder.mkdir(parents=True)
    (job_folder / "minutes.txt").write_text("Meeting minutes. Decision: upsize culvert to 36 inch RCP. RFI 12.",
                                            encoding="utf-8")
    (job_folder / "notes.txt").write_text("Robin Lee checked the culvert headwall.", encoding="utf-8")
    db = home / "shared" / "projects" / "window-test.db"
    expect(pipeline.run_lock_file(db) == db.with_name(db.name + ".run"), "the window looks at the run's own lock file")
    setup = actions.setup_state()
    expect(len(setup["programs"]) == len(tools.PROGRAMS) and setup["python"][0], "what's installed is listed")
    before = snapshot(job_folder)
    action = actions.BY_KEY["new-job"]
    values = {"--project": "Window Test", "source": str(job_folder), "--not-a-copy": True}
    expect(actions.database_for(action, values, None) == db, "a new job's database is known before it exists")
    task = actions.Task(action.title, actions.command_line(action, actions.build_args(action, values)), action)
    task.start()
    lines = wait(task)
    expect(task.code == 0 and db.exists(), f"a job is read in the background, with nobody to ask ({task.code}: {lines[-2:]})")
    expect(snapshot(job_folder) == before, "the job folder is unchanged")
    jobs = actions.list_jobs()
    expect([j.name for j in jobs] == ["Window Test"] and jobs[0].folder == str(job_folder),
           f"the job is listed with its folder ({[(j.name, j.folder) for j in jobs]})")
    expect(actions.latest_log(db, 5), "its messages can be read back")
    rows = actions.pick_rows(db, "files", "minutes")
    expect(len(rows) == 1 and rows[0][1] == "minutes.txt", "a file can be picked by a word of its name")
    expect(actions.pick_rows(home / "no such.db", "files") == [], "the list of a missing database is empty")
    damaged = db.with_name("damaged.db")
    damaged.write_bytes(b"not a database" * 100)
    listed = {j.db.name: j for j in actions.list_jobs()}
    expect("can't be opened" in listed["damaged.db"].note, "a damaged job is still listed, so a backup can be put back")
    damaged.unlink()
    lock = pipeline.run_lock_file(db)
    expect(not actions.job_running(db), "a job nobody reads isn't running")
    lock.write_text(str(os.getpid()), encoding="ascii")
    expect(actions.job_running(db), "a run's lock shows the job is being read")
    lock.write_text(str(ended_pid()), encoding="ascii")
    expect(not actions.job_running(db), "the lock of a run that's gone doesn't count")
    lock.unlink()
    slow = actions.Task("Slow", [str(actions.console_python()), "-c", "import time; print('one', flush=True); "
                                 "time.sleep(60)"])
    slow.start()
    end, seen = time.time() + 20, []
    while not seen and time.time() < end:
        seen += slow.new_lines()
        time.sleep(0.05)
    expect(seen == ["one"] and slow.running, "output is seen while the command runs, and nothing waits for it")
    slow.stop_now()
    expect(wait(slow, 20) == [] and not slow.running, "a command can be ended at once")
    repo = str(Path(__file__).parent)
    starter = (f"import sys; sys.path.insert(0, r'{repo}'); from pathlib import Path; from analyzer import actions; "
               f"actions.LOG_FOLDER = Path(r'{home / 'logs'}'); t = actions.Task('x', [sys.executable, '-c', "
               "'import time; time.sleep(2); print(\"outlived\")']); t.start(); print(t.log)")
    log = subprocess.run([sys.executable, "-c", starter], capture_output=True, text=True).stdout.strip()
    time.sleep(4)
    expect(log and "outlived" in Path(log).read_text(encoding="utf-8"), "a command outlives the window that started it")
    new_pc = (f"import sys; sys.modules['zstandard'] = None; sys.path.insert(0, r'{repo}'); "
              "import analyzer.actions as a; assert 'tkinter' not in sys.modules; assert a.list_jobs() == []; "
              "import tkinter as tk, analyzer.window as w; r = tk.Tk(); r.withdraw(); x = w.App(r); "
              "print(x.shown.action.key); x.closed = True; r.destroy()")
    done = subprocess.run([sys.executable, "-c", new_pc], capture_output=True, text=True, timeout=60)
    expect(done.returncode == 0 and done.stdout.strip() == "install",
           f"on a computer without the packages it opens on What's installed {done.stderr[-300:]}")
    for script, command_name in (("analyze.py", "status"), ("kb.py", "status")):
        blocked = (f"import sys, runpy; sys.modules['zstandard'] = None; sys.argv = ['{script}', '{command_name}']; "
                   f"sys.path.insert(0, r'{repo}'); runpy.run_path(r'{Path(repo) / script}', run_name='__main__')")
        done = subprocess.run([sys.executable, "-c", blocked], capture_output=True, text=True, timeout=60)
        expect(done.returncode == 1 and "Traceback" not in done.stderr and "analyze.py install" in done.stdout + done.stderr,
               f"on a new computer {script} says what to do ({done.stderr[-160:]})")
    new_pc_check = (f"import sys, runpy; sys.modules['zstandard'] = None; sys.argv = ['analyze.py', 'check']; "
                    f"sys.path.insert(0, r'{repo}'); runpy.run_path(r'{Path(repo) / 'analyze.py'}', run_name='__main__')")
    done = subprocess.run([sys.executable, "-c", new_pc_check], capture_output=True, text=True, timeout=60)
    expect(done.returncode == 1 and "MISSING zstandard" in done.stdout and "Traceback" not in done.stderr,
           f"and `check` works there, listing what's missing ({done.stderr[-160:]})")
    empties = home / "Empties"
    empties.mkdir()
    for name in ("first.dwg", "second.txt", "third.pdf"):
        (empties / name).write_bytes(b"")
    empty_db = home / "shared" / "projects" / "empty-files.db"
    action = actions.BY_KEY["new-job"]
    values = {"--project": "Empty Files", "source": str(empties), "--not-a-copy": True}
    task = actions.Task(action.title, actions.command_line(action, actions.build_args(action, values)), action)
    task.start()
    wait(task)
    con = sqlite3.connect(empty_db.resolve().as_uri() + "?mode=ro", uri=True)
    statuses = dict(con.execute("SELECT name, status FROM files WHERE depth = 0"))
    con.close()
    expect(len(statuses) == 3 and "duplicate" not in statuses.values(),
           f"empty files aren't copies of each other, so their results don't depend on timing ({statuses})")
    drop = home / "drop"
    drop.mkdir()
    (drop / "one.eml").write_text("From: John Smith <john@example.com>\nSubject: Elm Street pipe\nDate: Mon, 2 Nov 2026 09:00:00 "
                                  "+0000\nMessage-ID: <elm-2@example.com>\n\nUse 18 inch pipe.\n", encoding="utf-8")
    shutil.move(str(empties), str(home / "Empties unplugged"))
    done = subprocess.run([sys.executable, str(Path(repo) / "analyze.py"), "outlook", "--db", str(empty_db), "--folder", "Inbox/Elm",
                           str(drop)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
    expect(done.returncode == 0 and "1 emails added" in done.stdout,
           f"emails can be added with the job's drive unplugged ({done.returncode}: {done.stdout[-160:]} {done.stderr[-120:]})")
    for path in empty_db.parent.glob("empty-files*"):
        shutil.rmtree(path) if path.is_dir() else path.unlink()

    # A drive that goes away during a read. `subst` makes a drive out of a folder, and takes it away again.
    # A letter an interrupted run of this test left behind points into its own folder, which is gone now, so the letter
    # looks free and `subst` would refuse it: such letters are freed first. Only this test's own folder is looked at.
    for line in subprocess.run(["subst"], capture_output=True, text=True).stdout.splitlines():
        drive, _, target = line.partition(" => ")
        if target and target.strip().lower().startswith(str(HOME).lower()):
            subprocess.run(["subst", drive.strip()[:2], "/d"], capture_output=True)
    letter = next((c for c in "XYWVUT" if not Path(f"{c}:\\").exists()), None)
    if letter:
        unplugged = home / "drive"
        lost_job = unplugged / "Elm Street Unplugged"
        lost_job.mkdir(parents=True)
        for n in range(900):
            (lost_job / f"report {n}.txt").write_text(f"Report {n}. Robin Lee on site.\n" * 30, encoding="utf-8")
        lost_db = home / "shared" / "projects" / "elm-street-unplugged.db"
        run = [sys.executable, str(Path(repo) / "analyze.py"), "run", f"{letter}:\\Elm Street Unplugged", "--project",
               "Elm Street Unplugged", "--not-a-copy"]

        def lost_rows() -> dict:
            con = sqlite3.connect(lost_db.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
            try:
                return dict(con.execute("SELECT status, COUNT(*) FROM files WHERE depth = 0 AND path NOT LIKE '<%' GROUP BY status"))
            except sqlite3.OperationalError:
                return {}   # the run has made the file but not its tables yet: nothing read so far
            finally:
                con.close()

        subprocess.run(["subst", f"{letter}:", str(unplugged)], check=True)
        try:
            running = subprocess.Popen(run, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            end = time.time() + 60
            while time.time() < end and not (lost_db.exists() and lost_rows().get("done", 0) > 60):
                time.sleep(0.05)
            subprocess.run(["subst", f"{letter}:", "/d"], check=True)
            said = running.communicate(timeout=120)[0]
            statuses = lost_rows()
            expect(not statuses.get("failed") and statuses.get("pending", 0) + statuses.get("running", 0) > 0,
                   f"a drive lost during a read leaves files waiting, not failed ({statuses})")
            expect("can't be reached" in said and "drive connected" in said, "and the run says why")
            subprocess.run(["subst", f"{letter}:", str(unplugged)], check=True)
            done = subprocess.run(run, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=180)
            statuses = lost_rows()
            expect(done.returncode == 0 and statuses.get("done") == 900, f"with the drive back, reading again finishes it ({statuses})")
        finally:
            subprocess.run(["subst", f"{letter}:", "/d"], capture_output=True)
        for path in lost_db.parent.glob("elm-street-unplugged*"):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    return db


def _window_itself(home: Path, db: Path, results: list) -> None:
    """check_window: the window, kept off screen: its pages, a search, a long job, a run it didn't start, closing."""
    import importlib.util
    import site
    import subprocess
    import tkinter as tk

    from analyzer import actions, pipeline, window

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    try:
        root = tk.Tk()
    except tk.TclError:
        print("(No screen: the window's own checks are skipped.)")
        return
    root.withdraw()
    app = window.App(root)
    asked, opened = [], []
    app.ask = lambda question: asked.append(question) or True
    app.tell = asked.append
    app.open_path = opened.append

    def pump(done, seconds: float = 60) -> bool:
        """Let the window run until `done()` is true (True) or the time is up (False)."""
        end = time.time() + seconds
        while time.time() < end:
            root.update()
            if done():
                return True
            time.sleep(0.02)
        return False

    def text(page) -> str:
        """What a page's results show."""
        return page.results.get("1.0", "end")

    def finished(key: str) -> None:
        """Let the window run until that page's command has ended."""
        pump(lambda: not app._page_busy(app.pages[key]))

    # A start checks its fields away from the window first (Page.start), so what a press starts is there a moment
    # later: these checks look once that moment has passed, as a person would.
    real_open = app.open

    def open_checked(key: str, values: dict | None = None, start: bool = False) -> None:
        """App.open, then wait until a started page has checked its fields (that happens away from the window)."""
        real_open(key, values, start)
        if start:
            pump(lambda: not app.pages[key].checking, 30)

    app.open = open_checked

    expect(app.look.family.startswith("JetBrains Mono") and window.FONT_FOLDER.joinpath("OFL.txt").exists(),
           f"the window uses the font that ships with it, with its licence ({app.look.family})")
    expect(app.job and app.job.name == "Window Test" and app.shown.action.key == "overview",
           "the window opens on the job's overview")
    finished("overview")
    expect("Window Test" in text(app.pages["overview"]) and "read completely: 2" in text(app.pages["overview"]),
           f"the overview fills itself, in plain words: {text(app.pages['overview'])[:300]!r}")
    for action in actions.ACTIONS:
        app.open(action.key)
    root.update()
    expect(len(app.pages) == len(actions.ACTIONS) and not app.long, "every page builds, and opening one starts nothing")
    expect(not [e for e in app.running if e[1].action.key != "overview"], "nothing but the overview started by itself")
    saved_lines = window.RESULT_LINES
    window.RESULT_LINES = 3
    document = app.pages["people"]
    document.add_lines(["first line", "second", "third", "fourth", "fifth", "sixth"])
    expect(text(document).startswith("first line") and document.cut == "first",
           "a long document keeps its start, and knows it was cut")
    log_page = app.pages["report"]
    log_page.add_lines(["first line", "second", "third", "fourth", "fifth", "sixth"])
    expect("sixth" in text(log_page) and "first line" not in text(log_page) and log_page.cut == "last",
           "a long job's output keeps its newest lines")
    window.RESULT_LINES = saved_lines
    document.clear()
    log_page.clear()
    long_line = "x" * 2_000_000
    app.pages["people"].add_lines([long_line])
    expect(len(text(app.pages["people"])) < 5000, "a line of a megabyte is cut, so the results box can't stall")
    app.pages["people"].clear()
    broken = app.pages["people"]
    real_add, oopsed = broken.add_lines, []
    real_oops = app._oops
    app._oops = lambda *details: oopsed.append(details[0])
    broken.add_lines = lambda _lines: 1 / 0
    app.open("people", start=True)
    pump(lambda: oopsed)
    broken.add_lines, app._oops = real_add, real_oops
    beat = app.beat
    pump(lambda: app.beat > beat, 5)
    expect(oopsed and app.beat > beat and not app._page_busy(broken), "an error while following a command leaves the "
                                                                      "window running, and it goes on following the rest")
    broken.start_button.set(enabled=True)
    expect(app.pages["read"].start_button.winfo_toplevel() is root and app.pages["read"].start_button.master.master
           is app.pages["read"].pinned, "a long form's start button stays in sight")
    expect(app.listing.get(0) == "THIS JOB", "the list on the left starts at its first heading")
    page = app.page("search")
    app.open("search")
    page.start()
    pump(lambda: not page.checking, 30)
    expect("Fill in: Words to look for." in page.banner.cget("text") and not app._page_busy(page),
           "an empty field is told on the page, and nothing starts")
    app.open("search", {"query": "culvert"}, start=True)
    finished("search")
    expect("minutes.txt" in text(page) and page.results.tag_ranges("link"), "a search shows results, with links to files")
    app.open("rule-add", {"text": "Use the newest drawing."}, start=True)
    finished("rule-add")
    expect(not app.pages["rule-add"].values()["text"], "a recorded note leaves its form, so it can't be recorded twice")
    app.open("read-file", {"file": "minutes.txt"}, start=True)
    finished("read-file")
    expect("36 inch RCP" in text(app.pages["read-file"]), "a file's text can be read")
    app.open("read-file", {"file": "no such file"}, start=True)
    finished("read-file")
    said = app.pages["read-file"].banner.cget("text")
    expect(said.startswith("PROBLEM:") and ".py" not in said and "error:" not in said,
           f"a problem is told on the page ({said[:70]})")
    reports = home / "reports"
    app.open("report", {"--to": str(reports)}, start=True)
    expect(app.long is not None and "Write the reports" in app.progress.cget("text"), "a long job shows at the bottom")
    app.open("intel", start=True)
    expect("Wait for" in app.pages["intel"].banner.cget("text") and not app._page_busy(app.pages["intel"]),
           "only one long job at a time")
    pump(lambda: not app.long, 120)
    expect((reports / "REPORT.md").exists() and app.pages["report"].folder_button.winfo_manager(),
           "reports are written, and their folder is offered")
    app.open("restore", {"--backup": "1"}, start=True)
    expect(asked and "Replace the job's database" in asked[-1], "putting back a backup asks first")
    pump(lambda: not app.long, 60)
    survey = app.page("survey")
    job_folder = home / "Elm Street job"
    app.open("survey", {"source": str(job_folder)}, start=True)
    app.long[1].stop_now()
    pump(lambda: not app.long, 20)
    expect(survey.banner.cget("text").startswith("NOTE: Stopped"), "a command stopped by hand isn't called a problem")

    # What's installed, with nothing really installed: every command is a stand-in.
    python = str(actions.console_python())
    state = {"python": (False, "3.8.10"), "modules": [("ezdxf", "drawings")],
             "programs": [{"name": "7z", "title": "7-Zip", "reads": "archives", "without": "they aren't opened",
                           "path": "Z:\\7z.exe", "found": False, "winget": "7zip.7zip", "source": "https://7-zip.org"},
                          {"name": "oda", "title": "ODA File Converter", "reads": "drawings", "without": "less is read",
                           "path": "Z:\\oda.exe", "found": False, "winget": None, "source": "https://example.com/oda (free)"}]}
    saved = (actions.setup_state, actions.pip_command, actions.winget_command, actions.NEW_CONSOLE, window.webbrowser.open,
             window.file_dialogs.askdirectory, tools.LOCATIONS_FILE, dict(tools.TOOLS))
    links = []
    marker = home / "installed.txt"
    actions.setup_state = lambda: state
    actions.pip_command = lambda: [python, "-c", "print('packages installed')"]
    actions.winget_command = lambda _program: [python, "-c", f"open(r'{marker}', 'w').close()"]
    actions.NEW_CONSOLE = actions.NO_WINDOW
    window.webbrowser.open = links.append
    tools.LOCATIONS_FILE = home / "programs.json"
    try:
        setup = app.pages["install"]
        app.open("install")
        setup.refresh()
        root.update()
        shown = " ".join(w.cget("text") for w in setup.top.inside.winfo_children() if isinstance(w, tk.Label))
        expect("can't read the files" in shown, "what's missing is explained")
        app.ask = lambda question: asked.append(question) or False
        setup._install_packages()
        setup._install_program(state["programs"][0])
        pump(lambda: False, 1)
        expect(not marker.exists() and not app.long and "pypi.org" in asked[-2] and "licence" in asked[-1],
               "a no installs nothing: each install is asked first")
        app.ask = lambda question: asked.append(question) or True
        saved_site, saved_path = site.getusersitepackages, list(sys.path)
        folder = home / "new user site"
        (folder / "elm_street_package").mkdir(parents=True)
        (folder / "elm_street_package" / "__init__.py").write_text("HERE = True\n", encoding="utf-8")
        site.getusersitepackages = lambda: str(folder)
        setup._install_packages()
        expect(app.long is not None, "a yes installs the packages, in the background")
        raw_words = []
        pump(lambda: raw_words.append("packages installed" in app.progress.cget("text")) or not app.long, 30)
        expect(not any(raw_words), "the bar says what's happening in plain words, not pip's")
        found = importlib.util.find_spec("elm_street_package")
        site.getusersitepackages = saved_site
        sys.path[:] = saved_path
        expect(found is not None, "and the window can use them at once, with no restart")
        expect("packages installed" in text(app.pages["check"]), "and shows how it went")
        setup._install_program(state["programs"][0])
        expect(app.installers, "a yes opens a program's own installer")
        pump(lambda: marker.exists() and not app.installers, 20)
        expect(marker.exists() and not app.installers, "and the page looks again when it closes")
        actions.winget_command = lambda _program: None
        setup._install_program(state["programs"][0])
        expect("winget isn't available" in setup.message, "without winget it says where to get the program")
        setup._get(state["programs"][1])
        expect(links == ["https://example.com/oda"], "a program winget doesn't have opens its page")
        # The ArtCraft apps come from the ArtCraft Launcher, which keeps them up to date (winget's are far behind).
        import analyze

        artcraft = [name for name, program in tools.PROGRAMS.items() if program.launcher]
        expect(sorted(artcraft) == ["cadcraft", "gridcraft", "pdfcraft", "wordcraft"]
               and not any(tools.PROGRAMS[name].winget for name in artcraft)
               and all("ArtCraft Launcher" in analyze.install_command(name) for name in artcraft),
               "the ArtCraft apps are installed with the ArtCraft Launcher, never winget")
        cad = {"name": "cadcraft", "title": "CADCraft", "reads": "drawings", "without": ".dwg isn't read",
               "path": "Z:\\cadcraft-cli.exe", "found": False, "winget": None, "source": tools.ARTCRAFT, "launcher": True}
        state["programs"].append(cad)
        state["launcher"] = str(home / "ArtCraft Launcher" / "artcraft-launcher.exe")
        setup.refresh()
        root.update()
        setup._get(cad)
        expect(opened and opened[-1] == state["launcher"] and "ArtCraft Launcher" in setup.message,
               "with the launcher installed, an ArtCraft app's button opens it, to install and update the app there")
        state["launcher"] = ""
        setup.refresh()
        setup._get(cad)
        expect(links[-1] == "https://getartcraft.com", "without it, the button opens the page the launcher comes from")
        state["programs"].remove(cad)
        folder = home / "apps" / "7-Zip"
        folder.mkdir(parents=True)
        (folder / "7z.exe").write_bytes(b"")
        window.file_dialogs.askdirectory = lambda **_options: str(folder)
        setup._elsewhere(state["programs"][0])
        expect(tools.saved_locations().get("7z") == str(folder / "7z.exe") and "Using" in setup.message,
               "a program in another folder is found there, and remembered")
        window.file_dialogs.askdirectory = lambda **_options: str(home)
        setup._elsewhere(state["programs"][0])
        expect("isn't in that folder" in setup.message, "a wrong folder is told")
    finally:
        (actions.setup_state, actions.pip_command, actions.winget_command, actions.NEW_CONSOLE, window.webbrowser.open,
         window.file_dialogs.askdirectory, tools.LOCATIONS_FILE) = saved[:7]
        tools.TOOLS.clear()
        tools.TOOLS.update(saved[7])
    lock = pipeline.run_lock_file(db)
    lock.write_text(str(os.getpid()), encoding="ascii")
    app._poll_now()
    pump(lambda: app.other_run, 10)
    expect(app.other_run and app.stop_button.enabled, "a run the window didn't start is seen, and can be stopped")
    app.stop_pressed()
    stop_file = pipeline.stop_request_file(db)
    pump(stop_file.exists, 20)
    expect(stop_file.exists(), "Stop asks the run to stop, as `analyze.py stop` does")
    stop_file.unlink(missing_ok=True)
    lock.unlink()
    app._poll_now()
    pump(lambda: not app.other_run, 10)
    expect(not app.other_run, "and the bar clears when it's over")
    app.other_run = True
    app.stop_button.set(text="Stop", enabled=True)
    here_now = app.job
    app.select_job(None)
    expect(not app.stop_button.enabled and app.progress.cget("text") == "Nothing running.",
           "choosing another job takes the first one's bar and Stop away")
    app.select_job(here_now)
    # "Stop now" on a run that would be started again ends what would start it, not only the run.
    starter = "import subprocess, sys, time; subprocess.call([sys.executable, '-c', 'import time; print(1, flush=True); time.sleep(60)'])"
    parent = subprocess.Popen([sys.executable, "-c", starter], stdout=subprocess.PIPE)
    parent.stdout.readline()
    lock.write_text(f"{os.getpid()} {pipeline.process_started(os.getpid())} {parent.pid} {pipeline.process_started(parent.pid)}",
                    encoding="ascii")
    ended = actions.end_run(db)
    expect(ended and parent.wait(20) != 0, "\"Stop now\" ends the process that would start the read again")
    parent.stdout.close()
    lock.unlink()
    expect(not actions.end_run(db), "and does nothing when no read is going on")
    lock.write_text(str(os.getpid()), encoding="ascii")
    app.ask = lambda _question: False
    app.close()
    expect(not app.closed, "closing during a run asks first")
    app.ask = lambda _question: app.close() or False
    app.close()
    expect(not app.closed, "pressing close again while it asks changes nothing")
    lock.unlink()
    app.other_run = True    # what the last look saw: the run has ended since, so closing needn't ask
    app.ask = lambda _question: (_ for _ in ()).throw(AssertionError("it asked"))
    app.close()
    expect(app.closed, "and closes otherwise")
    background = []
    root.tk.createcommand("bgerror", lambda *found: background.append(found))
    for _ in range(40):
        root.update()
        time.sleep(0.02)
    expect(not background and not root.tk.call("after", "info"), f"closing cancels what was scheduled ({background[:2]})")


def _find_git() -> str | None:
    """The git program to run: the one on PATH, else the newest copy bundled with GitHub Desktop (a PC with only
    GitHub Desktop has none on PATH). None when there is no git at all."""
    found = shutil.which("git")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA")
    if local:
        bundled = sorted((Path(local) / "GitHubDesktop").glob("app-*/resources/app/git/cmd/git.exe"),
                         key=lambda p: [int(x) if x.isdigit() else 0 for x in re.split(r"\D+", p.parts[-6])], reverse=True)
        if bundled:
            return str(bundled[0])
    return None


def check_no_job_data() -> bool:
    """The repository holds no job data: every file git tracks is searched for the names of the jobs on this PC (each
    database's job name and file name, and the last folder name of its job folder), read without changing anything
    from the real shared folder (not the test one). Nothing to compare against on a PC without jobs."""
    import sqlite3
    import subprocess

    real = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Documents" / projectdb.FOLDER_NAME / "projects"
    names = set()
    for db in sorted(real.glob("*.db")) if real.is_dir() else []:
        names.add(db.stem.replace("-", " "))
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                for key in ("project_name", "source_root"):
                    row = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
                    if row and row[0]:
                        names.add(Path(row[0]).name if key == "source_root" else row[0])
            finally:
                con.close()
        except sqlite3.Error:
            continue
    names = {n.strip() for n in names if len(n.strip()) >= 4}
    git = _find_git()
    if git is None:
        # A guard that can't look must not pass: say so plainly and let the other checks go on.
        print(f"\n{'Result':6} No job data in the repository ({len(names)} job names on this PC)")
        print(f"{'FAIL':6} git was not found (not on PATH, and no GitHub Desktop copy), so the tracked files could not be "
              "searched for job names; put git's folder on PATH and run again")
        return False
    try:
        listed = subprocess.run([git, "ls-files", "-z"], cwd=Path(__file__).parent, capture_output=True)
    except OSError as error:
        print(f"\n{'Result':6} No job data in the repository ({len(names)} job names on this PC)")
        print(f"{'FAIL':6} git could not be run ({error}), so the tracked files could not be searched for job names")
        return False
    if listed.returncode != 0:
        print(f"\n{'Result':6} No job data in the repository ({len(names)} job names on this PC)")
        print(f"{'FAIL':6} git ls-files failed (is this folder a git checkout?): "
              f"{listed.stderr.decode('utf-8', 'replace').strip()[:200]}")
        return False
    tracked = listed.stdout
    hits = []
    for rel in filter(None, tracked.decode("utf-8", "replace").split("\0")):
        try:
            text = (Path(__file__).parent / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue   # binary files (the fixture database) hold made-up data only
        for name in names:
            if re.search(r"(?<![A-Za-z0-9])" + re.escape(name).replace(r"\ ", r"[\s_-]+") + r"(?![A-Za-z0-9])", text, re.I):
                hits.append(f"{rel}: {name}")
    print(f"\n{'Result':6} No job data in the repository ({len(names)} job names on this PC)")
    print(f"{'ok' if not hits else 'FAIL':6} no tracked file names a job on this PC" + (f": {hits[:10]}" if hits else ""))
    return not hits


def check_kept_scans() -> bool:
    """A build reads only what it has to (scan.py), and the result is the same as a full build's, table by table, after
    each kind of change: nothing, a new file with a new person also named in an old file, a changed file, a removed
    file, a build cut short, and scanning code that changed."""
    import sqlite3
    import subprocess

    from analyzer.intel import Intel

    tables = ("intel_mentions", "intel_entities", "intel_entity_files", "intel_events", "intel_threads",
              "intel_thread_messages", "intel_versions", "intel_series", "intel_edges", "intel_stories",
              "intel_story_steps", "intel_checks")
    src = HOME / "kept-scans-job"
    db = HOME / "kept-scans-shared" / "projects" / "kept-scans.db"
    src.mkdir(parents=True)
    spec = ("Section 31 23 16: fill shall be placed in lifts of eight inches and compacted to ninety five percent of "
            "the maximum density before the next lift is placed on the prepared subgrade at the site. ")
    (src / "Report A.txt").write_text("Prepared by Robin Lee, P.E.\nRFI 12 about MH-3 at 12+50 for $12,500.00 on "
                                      "2026-03-04.\n", encoding="utf-8")
    (src / "Report B.txt").write_text("Field note: Dana Reyes checked the grade at 14+00.\n", encoding="utf-8")
    (src / "Report C.txt").write_text("Robin Lee reviewed sheet C-104.\n", encoding="utf-8")
    (src / "Report D.txt").write_text("No names in this one, only the toe of slope.\n", encoding="utf-8")
    (src / "Spec rev 1.txt").write_text(spec * 3, encoding="utf-8")
    (src / "Spec rev 2.txt").write_text(spec * 3 + "Going forward, lifts shall be six inches.\n", encoding="utf-8")

    def edit(name: str, text: str | None = None, when: float | None = None) -> None:
        """Change a job file from another process: in this one the read-only guard refuses (rightly). No text removes
        the file."""
        subprocess.run([sys.executable, "-c",
                        "import os, sys\n"
                        "path, text, when = sys.argv[1:4]\n"
                        "if text == '-': os.remove(path)\n"
                        "else:\n"
                        "    open(path, 'w', encoding='utf-8').write(text)\n"
                        "    if when: os.utime(path, (float(when), float(when)))\n",
                        str(src / name), "-" if text is None else text, str(when or "")], check=True)

    def read_job() -> None:
        """Read what's new in the job folder, without building the connections."""
        store = Store(db, "Kept scans")
        Runner(src, store, workers=1, backup_every_hours=0).run()
        store.close()

    def build() -> tuple[dict, dict]:
        """(the build's counts, every connection table's rows)."""
        store = Store(db)
        try:
            stats = Intel(store).build()
            rows = {t: sorted(repr(sorted(dict(r).items())) for r in store.query(f"SELECT * FROM {t}")) for t in tables}
            return stats, rows
        finally:
            store.close()

    def same_as_full(rows: dict) -> bool:
        """These rows match a build with nothing kept. Keeps the kept scans out of it: what a full build leaves is as
        good as what was there, so the next step starts from a real state either way."""
        store = Store(db)
        store.query("DELETE FROM intel_scan")
        store.set_meta("intel_scan_names", "")
        store.commit()
        store.close()
        return build()[1] == rows

    results: list[tuple[bool, str]] = []
    read_job()
    first, rows = build()
    results.append((first["files_read"] == first["files"] == first["names_rescanned"] == 6,
                    f"the first build reads every file ({first['files_read']} of {first['files']})"))
    again, rows = build()
    results.append((again["files_read"] == 0 and again["names_rescanned"] == 0 and same_as_full(rows),
                    "nothing changed: no file is read, and the result is a full build's"))

    edit("Letter.txt", "Please review.\n\nSincerely,\nDana Reyes, P.E.\n")
    read_job()
    added, rows = build()
    results.append((added["files_read"] == 1 and added["names_rescanned"] == 2,
                    "a new file naming a new person: it is read, plus the one old file that names them, not the "
                    f"others ({added['files_read']} scanned, {added['names_rescanned']} searched for names)"))
    store = Store(db)
    linked = store.query("SELECT count(*) n FROM intel_entity_files WHERE entity_id = 'person:dana-reyes'")[0]["n"]
    store.close()
    results.append((linked == 2, f"...and the person is linked to the old file too ({linked} files)"))
    results.append((same_as_full(rows), "...the same result as a full build"))

    later = time.time() + 120
    edit("Report C.txt", "Robin Lee reviewed sheet C-105 at MH-4.\n", later)
    read_job()
    changed, rows = build()
    results.append((changed["files_read"] == 1 and changed["names_rescanned"] == 1 and same_as_full(rows),
                    "a changed file: only it is read, and the result is a full build's"))

    edit("Letter.txt")
    read_job()
    removed, rows = build()
    results.append((removed["files_read"] == 0 and same_as_full(rows),
                    "a removed file, and with it a person's strong evidence: the result is a full build's"))

    store = Store(db)
    store.query("UPDATE intel_scan SET hits = NULL WHERE file_id IN (SELECT id FROM files WHERE name = 'Report A.txt')")
    store.commit()
    store.close()
    cut, rows = build()
    results.append((cut["files_read"] == 0 and cut["names_rescanned"] == 1 and same_as_full(rows),
                    "a build cut short between the two passes: the file left without a name scan gets one"))

    # Whatever happens to the job, in any order: random days of work, the same ones every time (seed), each compared
    # with a full build.
    import random

    dice = random.Random(12)
    names = ("Robin Lee", "Dana Reyes", "Pat Quinn, P.E.", "Lee Ann Park, P.E.", "Acme Paving Inc.", "J. Smith")
    words = ("RFI 12", "CO 4", "MH-3", "C-104", "12+50", "$4,200.00", "2026-05-01", "Going forward, use 4000 psi.")
    rounds_ok = True
    for day in range(10):
        made = [p.name for p in src.iterdir() if p.name.startswith("Note ")]
        move = dice.choice(("add", "add", "edit", "remove"))
        target = dice.choice(made) if made and move != "add" else f"Note {day}.txt"
        if move == "remove" and made:
            edit(target)
        else:
            text = " ".join(dice.sample(words, 3)) + f" Prepared by {dice.choice(names)}. Sincerely,\n{dice.choice(names)}\n"
            edit(target, text, time.time() + 200 + day)
        read_job()
        _, rows = build()
        if not same_as_full(rows):
            rounds_ok = False
            print(f"FAIL   day {day}: {move} {target} doesn't match a full build")
    results.append((rounds_ok, "10 random days of adding, editing and removing: each matches a full build"))

    store = Store(db)
    store.set_meta("intel_scan_code", "older code")
    store.close()
    other, _ = build()
    results.append((other["files_read"] == other["files"], "other scanning code: every file is read again"))
    with sqlite3.connect(db) as con:
        kept = con.execute("SELECT count(*) FROM intel_scan").fetchone()[0]
    con.close()
    results.append((kept == other["files"], f"one kept scan per file ({kept})"))
    print(f"\n{'Result':6} Connections read only what changed")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_edge_cases() -> bool:
    """Cases a review of the code found. Names with accents, hyphens and apostrophes; numbers with typed dashes or no
    space; versions marked by letters or underscores; a copy keeps its text when its original is edited; half an emoji
    doesn't stop a run; a change left by --no-intel is rebuilt; a new name is found beside a PDF's bullet and across an
    email's subject and body; the same dates pick the latest by the title block; a huge sheet of dates takes seconds.
    A second review: brackets, cleanouts, structures and stations read right; a new name doesn't search every email; a
    stopped run isn't finished; a removed copy, an empty file, half an emoji in details, a drive lost during the walk
    and a drive not connected yet at sign-in are each handled. A last round: a removed copy, a moved one and an
    attachment keep their own text; details stored before the text stay; a sign-in update waits for the run lock;
    `check` names scheduled updates that lost their Python or folder; a --db inside the job folder is refused; User
    Knowledge with new dates doesn't rebuild the connections."""
    import contextlib
    import sqlite3
    import subprocess

    from analyzer import drawing_history, signals
    from analyzer import intel as intel_module
    from analyzer.intel import Intel, _slug
    from analyzer.scan import Section, Doc, scan_file
    from analyzer.intel import _versions
    from analyzer.scan import _sketch, _threes
    from analyzer.store import EMPTY_SHA256

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    names = {n for t in ("Prepared by Inés Muñoz, P.E.", "Prepared by Sean O’Brien, P.E.", "Liam O'Brien, P.E.",
                         "Mary-Jane Smith-Lee, P.E.", "Regards,\nAnne McDonald\n") for _, n, _, _ in signals.find_people(t)}
    expect({"Inés Muñoz", "Sean O’Brien", "Liam O'Brien", "Mary-Jane Smith-Lee", "Anne McDonald"} <= names, f"names: {names}")
    expect(signals.clean_person("Muñoz, Inés") == "Inés Muñoz", "a header's 'Last, First' keeps its accents")
    expect(not signals.find_people("the Storm Drain inlet was set"), "two capitalized words alone are still no person")
    expect(_slug("Inés Muñoz") == "ines-munoz", "an id doesn't lose accented letters")
    stations = [v for _, v, _, _ in signals.find_stations("STA12+50 STA.13+50.25 14+00")]
    expect(stations == ["12+50", "13+50", "14+00"], f"a station with no space after STA ({stations})")
    expect([v for _, v, _, _ in signals.find_structures("HW 102.5, MH 4 ft dia, MH-3 and CB 12")] == ["MH-3", "CB-12"],
           "a measurement isn't a structure ('HW 102.5', 'MH 4 ft dia')")
    expect([v for _, v, _, _ in signals.find_money("$85 m of pipe, $85M and $2.5 million")] == ["85.00", "85000000.00", "2500000.00"],
           "'$85 m of pipe' isn't 85 million")
    expect([v for _, v, _, _ in signals.find_docrefs("RFI 1234-012, RFI 1234-013 and RFI 12")] == ["RFI 1234-012", "RFI 1234-013", "RFI 12"],
           "a job's own RFI numbering stays whole")
    block = "[block TITLE] ENGINEER = ACME ENGINEERING\n[block TITLE] APPROVED BY = CITY OF RALEIGH\n[block TITLE] DRAWN BY = ROBIN LEE\n"
    expect([n for _, n, _, _ in signals.find_people(block)] == ["Robin Lee"], "a firm or agency in a title block isn't a person")
    expect([v for _, v, *_ in signals.find_dates("build 2024.1.3, ver 2024.10.1.7, 2024.10.15, P/N 11-12-13, on 11-12-13")] == ["2024-10-15", "2013-11-12"],
           "a version or a part number isn't a date ('2024.1.3', 'P/N 11-12-13'); a dotted date with its zeros is")
    expect([v for _, v, _, _ in signals.find_money("credit ($1,200) and $1,200")] == ["-1200.00", "1200.00"], "'($1,200)' is negative")
    expect([v for _, v, _, _ in signals.find_docrefs("CLEANOUT CO 4 at the lateral")] == [] and
           [v for _, v, _, _ in signals.find_docrefs("per CO 4 the amount rose")] == ["CO 4"], "a cleanout isn't a change order")
    expect([v for _, v, _, _ in signals.find_docrefs("Approved CO 4 for the sewer upgrade, $12,500")] == ["CO 4"]
           and [v for _, v, _, _ in signals.find_docrefs("CO #4 for sanitary sewer relocation")] == ["CO 4"]
           and [v for _, v, _, _ in signals.find_docrefs("install CO-4 on the lateral")] == [],
           "...but on a sewer job a change order with '#', money or 'approved' is one")
    def values(find, *texts: str) -> list[str]:
        """What a finder makes of each of these texts, in one list."""
        return [m[1] for t in texts for m in find(t)]

    expect(values(signals.find_money, "$1.255 million", "$1.2 billion", "$2.5 million", "$5 Main") ==
           ["1255000.00", "1200000000.00", "2500000.00", "5.00"], "millions with three decimals, and billions")
    expect(values(signals.find_docrefs, "RFI 10-3-2026", "RFI 10-03-26", "CO 10-3-2026", "Transmittal No. 1-12-2026",
                  "Submittal 10-03-2026") == [], "a date after 'RFI' isn't its number")
    expect(values(signals.find_docrefs, "Submittal 03-30-00", "RFI 12 - 10-3-2026", "Invoice # 10-03-2026") ==
           ["Submittal 03-30-00", "RFI 12", "Invoice 10-03-2026"], "...but a spec section, or an invoice's own number, is")
    expect(values(signals.find_people, "DRAWN BY =\nELM STREET\nSCALE = 1", "DRAWN BY:\nGRADING PLAN\n",
                  "Payment Certificate AIA Document G702", "Black Corrugated PE pipe, 12 inch") == [],
           "an empty title-block field, a form of the AIA and polyethylene pipe aren't people")
    expect(values(signals.find_people, "DRAWN BY:\nJ. SMITH\n", "John Smith PE\nPipe schedule", "Robin Lee, AIA, architect")
           == ["J. Smith", "John Smith", "Robin Lee"], "...and the names beside them still are")
    expect(values(signals.find_places, "Sheet 12\nMain Street Drainage", "at 123 N. Oak Ave.") ==
           ["Main Street", "123 N. Oak Avenue"], "a sheet number over a street's name isn't its house number")
    began = time.monotonic()
    changes = signals.find_changes("from now on use class III pipe and no longer class II\n" * 20_000)
    expect(len(changes) == 20_000 and time.monotonic() - began < 10, "a long specification's changes are found in seconds")
    memo = "Use class III pipe at the crossing of Elm Street from now on, and call the inspector the day before the first load"
    longer = memo + " arrives. The gate at the north end stays shut at night."
    texts = {"a": memo, "b": longer, "c": "Lunch on Friday is at noon in the trailer, bring your own chair and tell Robin Lee"}
    found = _versions({k: _sketch(t) for k, t in texts.items()}, lambda fid: [],
                      {k: {"name": f"Pipe memo {n}.txt", "date": ""} for k, n in zip("abc", ("draft", "final", "copy"))},
                      {k: _threes(t) for k, t in texts.items()})
    expect([sorted(m["id"] for m in g["members"]) for g in found] == [["a", "b"]],
           f"a memo and its version of over 30 words are one document ({found})")
    amounts = [v for t in ("Change Order #4 will cover the upgrade ($12,500.00).", "| CO 4 | ($1,200) |",
                           "Deduct item 3 ($450.00)", "ORIGINAL\t($300)", "Total: ($75)")
               for _, v, _, _ in signals.find_money(t)]
    expect(amounts == ["12500.00", "-1200.00", "-450.00", "-300.00", "-75.00"],
           f"an amount in brackets in a sentence is positive; in a table cell or after 'deduct' it's negative ({amounts})")
    found = [v for _, v, _, _ in signals.find_structures(
        "MH-3's rim is 101.50, label \"MH-5\", CB-2's grate, MH 4 in the street; MH 48\" pipe, CB 12 in pipe, MH 6' deep")]
    expect(found == ["MH-3", "MH-5", "CB-2", "MH-4"],
           f"a structure before 's, in quotes, or before 'in' that isn't inches is found; a size isn't ({found})")
    stations = [v for _, v, _, _ in signals.find_stations("VISTA12+50 COSTA1+00 STA12+50 Sta.3+00")]
    expect(stations == ["12+50", "3+00"], f"a word ending in 'sta' isn't a station label ({stations})")
    expect(signals.clean_person("Drain Pipe PE liner") == "" and signals.clean_person("Pat Pipe") == "", "a material isn't a person")
    from analyzer.kinds import kind_of
    from analyzer.drawing_history import series_key
    expect(kind_of("C-101 GRADING.dwl") == "ignored" and kind_of("C-101 GRADING.dwl2") == "ignored", "AutoCAD's lock files are ignored")
    expect(series_key("New Culvert.dwg", None) != series_key("Old Culvert.dwg", None) and series_key("Culvert old.dwg", None) == series_key("Culvert.dwg", None),
           "'New' and 'Old' at the start are part of the name; at the end they're a version")
    doc = Doc("x", "a.txt", "a.txt", "text", 0, None, None, None, None, sections=[Section("Text", "MH–3 on Sheet C–104, RFI – 12")])
    found = {m[1] for m in scan_file(doc)["mentions"]}
    expect({"MH-3", "C-104", "RFI 12"} <= found, f"typed dashes count as hyphens ({sorted(found)})")
    keys = {drawing_history.series_key(n, None) for n in ("C-104.dwg", "C-104 Rev B.dwg", "C-104 Rev C.dwg", "C-104_rev2.dwg")}
    expect(keys == {"c 104"}, f"revisions by letter or after an underscore are one series ({keys})")
    expect(drawing_history.series_key("Reverse curve.dwg", None) == "reverse curve", "...and 'Reverse' isn't a revision")
    keys = [drawing_history.series_key(n, None) for n in (
        "Parcel 100200.dwg", "Parcel 100300.dwg", "330500 Pipe.pdf", "321216 Paving.pdf", "033000 Concrete.pdf",
        "Base 031226.dwg", "Base 260312.dwg", "Base_122598 rev2.dwg")]
    expect(keys == ["parcel 100200", "parcel 100300", "330500 pipe", "321216 paving", "033000 concrete", "base", "base", "base"],
           f"six digits are taken out of a name only when they are a date ({keys})")
    with contextlib.closing(sqlite3.connect(":memory:")) as empty:
        empty.executescript(projectdb.SCHEMA_FILE.read_text(encoding="utf-8"))
        plans = [" ".join(r[3] for r in empty.execute("EXPLAIN QUERY PLAN " + sql)) for sql in (
            "UPDATE files SET parent_id = 'a' WHERE parent_id = 'b'",
            "SELECT id FROM files WHERE +status = 'duplicate' AND root_id != 'a' AND duplicate_of IN ('b', 'c')",
            "SELECT 1 FROM text_parts WHERE block_id = 1")]
    expect(all(ix in p for ix, p in zip(("files_parent", "files_duplicate", "text_parts_block"), plans)),
           f"a file's contents, its copies and a text block's parts are found by index ({plans})")
    started = time.time()
    signals.find_dates("10/3/2026\n" * 100_000)
    expect(time.time() - started < 20, f"100,000 dates take seconds ({time.time() - started:.1f} s)")

    src = HOME / "edge-cases-job"
    db = HOME / "edge-cases-shared" / "projects" / "edge-cases.db"
    src.mkdir(parents=True)
    spec = "Section 31 23 16 about MH-3: fill shall be placed in lifts of eight inches at the site every day.\n"
    (src / "Spec.txt").write_text(spec, encoding="utf-8")
    (src / "Spec copy.txt").write_text(spec, encoding="utf-8")
    (src / "Bullets.txt").write_text("Dana Reyes checked the grade.\n", encoding="utf-8")
    (src / "Mail.eml").write_bytes(eml_full("J. Smith <jsmith@example.com>", "R. Lee <rlee@example.com>",
                                            "Fri, 03 Oct 2026 14:05:00 -0500", "for Dana", "Reyes, see RFI 12."))

    def edit(name: str, text: str, when: float) -> None:
        """Change a job file from another process (the read-only guard refuses this one)."""
        subprocess.run([sys.executable, "-c", "import os, sys\nopen(sys.argv[1], 'w', encoding='utf-8').write(sys.argv[2])\n"
                        "os.utime(sys.argv[1], (float(sys.argv[3]), float(sys.argv[3])))\n", str(src / name), text, str(when)],
                       check=True)

    def read(build: bool = True, stop: bool = False) -> Runner:
        """Read the job (and build the connections). `stop`: the run stops by itself at its first file, as for a
        limit, before reading anything."""
        store = Store(db, "Edge cases")
        runner = Runner(src, store, workers=2, backup_every_hours=0)
        if stop:
            first = runner._process_one
            runner._process_one = lambda row: (runner._stop_if("stopped by the self-test"), first(row))
        runner.run()
        if build:
            Intel(store).build()
        store.close()
        return runner

    read()
    edit("Spec.txt", "Section 31 23 16 about MH-4 now.\n", time.time() + 120)
    read()
    store = Store(db)
    copy = store.query("SELECT id, status FROM files WHERE name = 'Spec copy.txt'")[0]
    expect(copy["status"] == "pending" or "MH-3" in store.full_text(copy["id"]),
           f"a copy doesn't take its original's new text ({copy['status']})")
    store.close()
    read()
    store = Store(db)
    copy = store.query("SELECT id, status FROM files WHERE name = 'Spec copy.txt'")[0]
    expect("MH-3" in store.full_text(copy["id"]), "...it keeps its own text once read")
    store.put_text(copy["id"], [("Text", "half an emoji \ud83d here")])
    store.commit()
    expect("half an emoji" in store.full_text(copy["id"]), "half an emoji is stored without stopping anything")
    store.close()

    edit("Letter.txt", "Sincerely,\nDana Reyes, P.E.\n", time.time() + 200)
    read(build=False)   # as --no-intel leaves it
    store = Store(db)
    stale = intel_module.up_to_date(store)
    stats = Intel(store).build()
    linked = {r["name"] for r in store.query(
        "SELECT f.name FROM intel_entity_files e JOIN files f ON f.id = e.file_id WHERE e.entity_id = 'person:dana-reyes' AND e.count > 0")}
    store.close()
    expect(not stale, "a change left by a run with --no-intel isn't called up to date")
    expect({"Bullets.txt", "Mail.eml"} <= linked, f"a new name is found beside a PDF's bullet and across an email's subject ({linked})")
    expect(stats["files_read"] <= 2, f"...still reading only what's new ({stats['files_read']})")
    # A new name an email doesn't hold, not even across its subject and body: the email isn't searched again (every
    # email was, for each new name, which on a mail-heavy job was most of the job).
    edit("Quinn letter.txt", "Please review the grades.\n\nSincerely,\nPat Quinn, P.E.\n", time.time() + 250)
    read(build=False)
    store = Store(db)
    stats = Intel(store).build()
    store.close()
    # Searched: the new letter, and Bullets.txt (its PDF bullet hides words from the index); not Mail.eml.
    expect(stats["names_rescanned"] == 2, f"a new name searches only the files that may hold it, not every email "
                                          f"({stats['names_rescanned']} searched)")

    # A run stopped between a file's removal and its addition: the next one pairs them, since a stopped run (here
    # stopped by itself, as for a limit, with a file still to read) leaves last_run_finished as it was.
    def gone(name: str) -> None:
        """Delete a file of the test job from another process (this one guards the folder against writes)."""
        subprocess.run([sys.executable, "-c", "import os, sys\nos.remove(sys.argv[1])\n", str(src / name)], check=True)

    words = " ".join(f"word{i} of the agreed drainage report for the north outfall" for i in range(8))
    edit("Report.txt", words, time.time() + 300)
    read(build=False)
    store = Store(db)
    finished = store.get_meta("last_run_finished")
    store.close()
    gone("Report.txt")
    edit("Stop here.txt", "A file for the stopped run to leave unread.\n", time.time() + 300)
    stopped = read(build=False, stop=True)
    store = Store(db)
    kept_finish = store.get_meta("last_run_finished")
    status_line = io.StringIO()
    store.close()
    import analyze

    with contextlib.redirect_stdout(status_line):
        analyze.main(["status", "--db", str(db)])
    expect(stopped.interrupted and kept_finish == finished and "running or stopped" in status_line.getvalue(),
           "a stopped run doesn't count as finished, and status says the last run was stopped")
    edit("Report moved.txt", words, time.time() + 300)
    read(build=False)
    store = Store(db)
    pair = store.query("SELECT change, old_path FROM file_changes WHERE path = 'Report moved.txt'")
    expect(any(r["change"] == "moved" and r["old_path"] == "Report.txt" for r in pair),
           f"a move split across a stopped run is still found ({[dict(r) for r in pair]})")
    moved_on = store.get_meta("last_run_finished") > finished
    store.close()
    expect(moved_on, "...and the run that finished moves last_run_finished on")

    # One name, two documents: not a move.
    other = " ".join(f"unrelated{i} minutes of the safety meeting held on the east site" for i in range(8))
    subprocess.run([sys.executable, "-c", "import os, sys\nos.makedirs(sys.argv[1], exist_ok=True)\n", str(src / "One")], check=True)
    edit("One/notes.txt", words, time.time() + 300)
    read(build=False)
    gone("One/notes.txt")
    subprocess.run([sys.executable, "-c", "import os, sys\nos.makedirs(sys.argv[1], exist_ok=True)\n", str(src / "Two")], check=True)
    edit("Two/notes.txt", other, time.time() + 300)
    read(build=False)
    store = Store(db)
    pair = store.query("SELECT change FROM file_changes WHERE path = 'Two\\notes.txt'")
    expect(pair and all(r["change"] == "added" for r in pair), f"two documents that share a name aren't a move ({[dict(r) for r in pair]})")
    store.close()

    # A copy no longer in the job folder isn't read again when its original changes (it would fail, for good); nor is
    # the old place of a moved copy, nor an email's attachment (it comes only with its email, which didn't change).
    # Each keeps the text it had, not its original's new one.
    weir = "The pond outlet weir is set at 98.50 per the agreed design.\n"
    edit("Kept.txt", weir, time.time() + 400)
    read(build=False)
    edit("Removed copy.txt", weir, time.time() + 400)
    edit("Moved copy.txt", weir, time.time() + 400)
    note = EmailMessage()
    note["From"], note["To"], note["Subject"] = "Robin Lee <rlee@example.com>", "J. Smith <jsmith@example.com>", "Weir"
    note["Date"] = "Mon, 06 Oct 2026 09:00:00 -0500"
    note.set_content("The weir note is attached.")
    note.add_attachment(weir.encode("utf-8"), maintype="text", subtype="plain", filename="Weir note.txt")
    edit("Weir.eml", note.as_string(), time.time() + 400)
    read(build=False)
    gone("Removed copy.txt")
    read(build=False)   # one run each: a removal and a move of the same content in one run would be one move
    store = Store(db)
    last_change = store.query("SELECT max(seen) AS seen FROM file_changes")[0]["seen"]
    run_end = store.get_meta("last_run_finished")
    store.close()
    expect(run_end > last_change, "a run finishes after the last change it recorded (to the millisecond), so the next "
                                  f"one doesn't pair that removal with a move again ({last_change}, {run_end})")
    subprocess.run([sys.executable, "-c", "import os, sys\nos.makedirs(os.path.dirname(sys.argv[2]), exist_ok=True)\n"
                    "os.rename(sys.argv[1], sys.argv[2])\n", str(src / "Moved copy.txt"),
                    str(src / "Moved away" / "Moved copy.txt")], check=True)
    read(build=False)
    edit("Kept.txt", "The pond outlet weir is set at 99.00 now.\n", time.time() + 500)
    read(build=False)
    store = Store(db)
    copies = {r["path"]: (r["status"], r["duplicate_of"], store.full_text(r["id"]), r["id"]) for r in store.query(
        "SELECT id, path, status, duplicate_of FROM files WHERE path IN ('Removed copy.txt', 'Moved copy.txt', "
        "'Moved away\\Moved copy.txt', 'Weir.eml::Weir note.txt')")}
    found = {projectdb.part_text(store.db, h["part_id"])[0] for h in projectdb.search_text(store.db, "98.50", 50)}
    store.close()
    removed, old_place, attached = (copies.get(p, ("?", "?", "", "?")) for p in (
        "Removed copy.txt", "Moved copy.txt", "Weir.eml::Weir note.txt"))
    expect(removed[0] == "done" and not removed[1] and "98.50" in removed[2] and "99.00" not in removed[2],
           f"a removed copy of a changed file isn't read again, and keeps its own text ({removed[:2]})")
    expect(old_place[0] == "duplicate" and not old_place[1] and "98.50" in old_place[2],
           f"...the old place of a moved copy keeps its text, and stays a duplicate of its new place ({old_place[:2]})")
    expect("98.50" in copies.get("Moved away\\Moved copy.txt", ("", "", ""))[2],
           "...the new place of a moved copy is read itself")
    expect(attached[0] == "done" and not attached[1] and "98.50" in attached[2] and "99.00" not in attached[2],
           f"an email's attachment that was a copy of a changed file keeps its own text ({attached[:2]})")

    # A file inside another one, read again from the same content: copies of what was inside it set their text aside
    # first. What comes back is pointed at again, with nothing kept twice; what doesn't leaves its copies their text.
    inlet = "The inlet grate is cast iron, type C, per the city detail.\n"
    for name in ("Inlet A.eml", "Inlet B.eml"):
        mail = EmailMessage()
        mail["From"], mail["To"], mail["Subject"] = "Robin Lee <rlee@example.com>", "J. Smith <jsmith@example.com>", name
        mail["Date"] = "Tue, 07 Oct 2026 09:00:00 -0500"
        mail.set_content(f"{name}: the inlet note is attached.")
        mail.add_attachment(inlet.encode("utf-8"), maintype="text", subtype="plain", filename="Inlet note.txt")
        edit(name, mail.as_string(), time.time() + 600)
    read(build=False)

    def inlet_rows(store):
        """The two same-content attachments' rows: (the one read, its duplicate)."""
        rows = {r["path"]: r for r in store.query(
            "SELECT id, path, status, duplicate_of, root_id FROM files WHERE path LIKE 'Inlet _.eml::Inlet note.txt'")}
        first, second = rows.get("Inlet A.eml::Inlet note.txt"), rows.get("Inlet B.eml::Inlet note.txt")
        return (first, second) if second and second["duplicate_of"] else (second, first)

    store = Store(db)
    original, copy = inlet_rows(store)
    store.db.execute("UPDATE files SET status = 'pending' WHERE id = ?", (original["root_id"],))
    store.db.commit()
    store.close()
    read(build=False)   # the email holding the original is read again: the same attachment comes back
    store = Store(db)
    _, again = inlet_rows(store)
    kept_parts = store.query("SELECT count(*) AS n FROM text_parts WHERE file_id = ?", (again["id"],))[0]["n"]
    kept_marks = store.query("SELECT count(*) AS n FROM props WHERE file_id = ? AND key LIKE 'kept.%'", (again["id"],))[0]["n"]
    expect(again["status"] == "duplicate" and again["duplicate_of"] and not kept_parts and not kept_marks
           and "cast iron" in store.full_text(again["id"]),
           "a copy of a file inside a file read again points at it again when it comes back, keeping nothing twice")
    # The email read again no longer gives that attachment (a reader that leaves it out, say).
    original, copy = inlet_rows(store)
    store.reset_children(original["root_id"])
    store.db.execute("UPDATE files SET status = 'done' WHERE id = ?", (original["root_id"],))
    store.db.commit()
    waiting = store.full_text(copy["id"])
    back, alone = store.settle_kept_copies()
    settled = store.query("SELECT status, duplicate_of FROM files WHERE id = ?", (copy["id"],))[0]
    found_inlet = {projectdb.part_text(store.db, h["part_id"])[0] for h in projectdb.search_text(store.db, "cast iron", 50)}
    store.close()
    expect("cast iron" in waiting and alone == 1 and settled["status"] == "done" and not settled["duplicate_of"]
           and copy["id"] in found_inlet,
           f"...and when it doesn't come back, its copy inside another file keeps its own text, and is still found "
           f"({settled['status']}, {back}, {alone})")
    expect({removed[3], attached[3]} <= found, "...and is still found by searching its words")

    # Empty files: no reader runs, no failure counts; two different empty files aren't a move.
    for name in ("Empty.dwg", "Empty.txt"):
        edit(name, "", time.time() + 400)
    read(build=False)
    store = Store(db)
    empty = store.query("SELECT name, status, sha256, summary, reader FROM files WHERE name LIKE 'Empty.%'")
    store.close()
    expect(len(empty) == 2 and all(r["status"] == "no_reader" and "empty file" in (r["summary"] or "")
                                   and r["sha256"] == EMPTY_SHA256 and not r["reader"] for r in empty),
           f"an empty file gets 'no_reader' (empty file) without a reader ({[dict(r) for r in empty]})")
    gone("Empty.dwg")
    edit("Other empty.txt", "", time.time() + 400)
    read(build=False)
    store = Store(db)
    pair = store.query("SELECT change FROM file_changes WHERE path = 'Other empty.txt'")
    store.close()
    expect([r["change"] for r in pair] == ["added"], f"two empty files aren't a move ({[dict(r) for r in pair]})")

    # Details stored before a file's text stay (storing text forgot them); a file read again still loses the old ones.
    store = Store(db)
    some = store.query("SELECT id FROM files WHERE name = 'Kept.txt'")[0]["id"]
    store.set_props(some, {"title_block": {"title": "GRADING PLAN"}})
    store.put_text(some, [("Text", "The grading plan, sheet C-104.")])
    store.commit()
    kept = store.props(some).get("title_block.title") == "GRADING PLAN" and "C-104" in store.full_text(some)
    store.reset_children(some)   # what a file being read again starts with (pipeline.Runner._process_top)
    expect(kept and not store.props(some) and not store.full_text(some),
           "details stored before the text stay; reading a file again forgets its old details and text")
    store.close()

    # Half an emoji in a file's details, summary or author, or a part's label, is stored without stopping anything.
    store = Store(db)
    some = store.query("SELECT id FROM files WHERE name = 'Kept.txt'")[0]["id"]
    try:
        store.set_props(some, {"title_block": {"title \ud83d": "PLAN \ud83d"}, "list": ["a \ud83d"]})
        store.put_text(some, [("Sheet \ud83d", "text")])   # after the details: storing text keeps them
        store.update(some, summary="summary \ud83d", author="Robin \ud83d Lee")
        store.commit()
        cleaned = store.props(some).get("title_block.title ?") == "PLAN ?" and "Sheet ?" in store.full_text(some)
    except (UnicodeEncodeError, sqlite3.Error) as error:
        cleaned = f"{type(error).__name__}: {error}"
    finally:
        store.close()
    expect(cleaned is True, f"half an emoji in details, a summary, an author or a label is cleaned ({cleaned})")

    # A drive lost during the walk: nothing is marked removed, and the run stops saying why.
    lost = HOME / "lost-walk-job"
    away = HOME / "lost-walk-away"
    for folder in ("A", "B"):
        (lost / folder).mkdir(parents=True)
        (lost / folder / "note.txt").write_text(f"Field note from {folder}.\n", encoding="utf-8")
    lost_db = HOME / "lost-walk-shared" / "projects" / "lost-walk.db"
    store = Store(lost_db, "Lost walk")
    Runner(lost, store, workers=1, backup_every_hours=0).run()
    store.close()
    store = Store(lost_db)
    runner = Runner(lost, store, workers=1, backup_every_hours=0)
    walk = runner._walk

    def unplugged(on_error):
        """The walk, with the job folder taken away (from another process) after its first folder."""
        for n, step in enumerate(walk(on_error)):
            yield step
            if n == 0:
                subprocess.run([sys.executable, "-c", "import os, sys\nos.rename(sys.argv[1], sys.argv[2])\n",
                                str(lost), str(away)], check=True)

    runner._walk = unplugged
    runner.run()
    removed = store.query("SELECT count(*) AS n FROM file_changes WHERE change = 'removed'")[0]["n"]
    gone_props = store.query("SELECT count(*) AS n FROM props WHERE key = 'gone'")[0]["n"]
    store.close()
    subprocess.run([sys.executable, "-c", "import os, sys\nos.rename(sys.argv[1], sys.argv[2])\n", str(away), str(lost)],
                   check=True)
    expect(runner.interrupted and "can't be reached" in (runner.stop_reason or "") and removed == 0 and gone_props == 0,
           f"a drive lost during the walk marks nothing removed and stops the run ({runner.stop_reason}, {removed})")

    # A job folder on a drive Windows hasn't connected yet (a sign-in update): waited for, then read.
    later = HOME / "later-drive"
    threading.Timer(0.3, lambda: later.mkdir()).start()
    with contextlib.redirect_stdout(io.StringIO()) as said:
        came = analyze.wait_for_folder(later, wait=5, every=0.1)
        never = analyze.wait_for_folder(HOME / "never-there", wait=0.3, every=0.1)
    expect(came and not never and said.getvalue().count("waiting up to") == 2,
           "with nobody at the console, a missing job folder is waited for (saying so once) before 'Not found'")

    # The job's run lock held by another command (compact, intel, merge...) when a sign-in update starts: waited for.
    from analyzer.pipeline import RunLocked, release_run_lock, run_lock_file

    lock_db = HOME / "lock-wait" / "job.db"
    lock_db.parent.mkdir(parents=True)

    def holder(seconds: float) -> subprocess.Popen:
        """Another process holding the job's run lock for `seconds` (its lock is free once it has ended)."""
        held = subprocess.Popen([sys.executable, "-c", "import sys, time\nsys.path.insert(0, sys.argv[1])\n"
                                 "from pathlib import Path\nfrom analyzer.pipeline import take_run_lock\n"
                                 "take_run_lock(Path(sys.argv[2]))\nprint('held', flush=True)\n"
                                 "time.sleep(float(sys.argv[3]))\n", str(Path(__file__).parent), str(lock_db),
                                 str(seconds)], stdout=subprocess.PIPE, text=True)
        held.stdout.readline()   # it has the lock
        return held

    first = holder(1)
    with contextlib.redirect_stdout(io.StringIO()) as said:
        try:
            analyze.wait_for_run_lock(lock_db, wait=20, every=0.2)
            taken = run_lock_file(lock_db).read_text(encoding="ascii").split()[:1] == [str(os.getpid())]
        except RunLocked as error:
            taken = f"still held by {error}"
        release_run_lock(lock_db)
        second = holder(10)
        try:
            analyze.wait_for_run_lock(lock_db, wait=0.5, every=0.1)
            gave_up = False
        except RunLocked:
            gave_up = True
    first.wait()
    second.kill()
    second.wait()
    expect(taken is True and gave_up and said.getvalue().count("waiting up to") == 2,
           f"with nobody at the console, the job's run lock held by another command is waited for (saying so once), "
           f"then given up ({taken}, {gave_up})")

    # Scheduled updates made with a Python or a Project Analyzer folder that's gone: `check` names them.
    def task(name: str, python: str, script: str, trigger: str) -> str:
        """One task as `schtasks /Query /XML ONE` lists it."""
        return (f"<!-- \\{name} -->\n<Task version=\"1.2\" xmlns=\"http://schemas.microsoft.com/windows/2004/02/mit/task\">"
                f"<Triggers>{trigger}</Triggers><Actions Context=\"Author\"><Exec><Command>{python}</Command><Arguments>"
                f"\"{script}\" update --db \"C:\\Knowledge\\projects\\elm-street-drainage.db\"</Arguments></Exec>"
                "</Actions></Task>\n")

    here, there = str(Path(__file__).parent / "analyze.py"), str(HOME / "Old Python" / "pythonw.exe")
    daily = "<CalendarTrigger><StartBoundary>2026-11-04T02:00:00</StartBoundary></CalendarTrigger>"
    listing = ("<Tasks>\n" + task(analyze.SCHEDULE_PREFIX + "elm-street-drainage", f'"{there}"', here, daily)
               + task(analyze.SCHEDULE_PREFIX + "oak-avenue", sys.executable, str(HOME / "moved" / "analyze.py"),
                      "<LogonTrigger><Delay>PT5M</Delay></LogonTrigger>")
               + task(analyze.SCHEDULE_PREFIX + "pine-road", sys.executable, here, daily)
               + task("Someone else's task", there, here, daily) + "</Tasks>")
    notes = analyze.stale_schedules(listing)
    expect(len(notes) == 2 and there in notes[0] and '--db "C:\\Knowledge\\projects\\elm-street-drainage.db" --at 02:00'
           in notes[0] and str(HOME / "moved" / "analyze.py") in notes[1] and "--at-logon" in notes[1],
           f"`check` names each scheduled update whose Python or analyze.py is gone, with how to make it again ({notes})")
    started = time.time()
    asked = analyze.schedule_notes()
    expect(isinstance(asked, list) and time.time() - started < 30, "...asking Task Scheduler is quick and harmless")

    # A database given with --db inside the job's folder: refused before a lock, a -wal or a backup is written there.
    import sqlite3 as sqlite

    inside = HOME / "db-inside-job"
    inside.mkdir()
    (inside / "Plan.txt").write_text("The plan.\n", encoding="utf-8")
    kept_db = inside / "elm.db"
    con = sqlite.connect(kept_db)
    con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    con.execute("INSERT INTO meta VALUES ('source_root', ?)", (str(inside),))
    con.commit()
    con.close()
    other_job = HOME / "db-inside-also"
    other_job.mkdir()
    import kb as kb_module

    argv = sys.argv
    with contextlib.redirect_stdout(io.StringIO()) as said:
        codes = [analyze.main(["compact", "--db", str(kept_db)]),
                 analyze.main(["run", str(other_job), "--db", str(inside / "also.db"), "--also", str(inside),
                               "--no-restart", "--no-intel"])]
        sys.argv = ["kb.py", "status", "--db", str(kept_db)]
        try:
            codes.append(kb_module.main())
        finally:
            sys.argv = argv
    left = sorted(p.name for p in inside.iterdir())
    expect(codes == [1, 1, 1] and said.getvalue().count("must not be inside the job's folder") == 3
           and left == ["Plan.txt", "elm.db"],
           f"a --db inside the job's folder (its own, or an --also one) is refused before anything is written there "
           f"({codes}, {left})")

    # User Knowledge files that only got new dates don't make the next run build the connections again.
    knowledge = HOME / "edge-user-knowledge"
    knowledge.mkdir()
    (knowledge / "Guideline.txt").write_text("Pipes are 12 inch at least.\n", encoding="utf-8")
    store = Store(db)
    Runner(knowledge, store, workers=1, user_knowledge=True).run()
    before = store.get_meta("dates_changed")
    subprocess.run([sys.executable, "-c", "import os, sys\nos.utime(sys.argv[1], (2e9, 2e9))\n",
                    str(knowledge / "Guideline.txt")], check=True)
    redated = Runner(knowledge, store, workers=1, user_knowledge=True)
    redated.run()
    after = store.get_meta("dates_changed")
    store.close()
    expect(getattr(redated, "dates_moved", False) and after == before,
           f"User Knowledge with only new dates doesn't make the connections be built again ({before}, {after})")

    # Two sheets with one modified date, as a copy tool leaves them: the title block's date says which is the latest.
    from analyzer import series

    store = Store(db)
    for name, day in (("C-300.dwg", "2026-04-14"), ("C-300 rev 1.dwg", "2026-01-02")):
        store.query("INSERT INTO files (id, root_id, depth, path, name, ext, kind, status, mtime) "
                    "VALUES (?, ?, 0, ?, ?, '.dwg', 'cad', 'done', '2026-05-01T10:00:00+00:00')", (name, name, name, name))
        store.query("INSERT INTO props (file_id, key, value) VALUES (?, 'title_block.date', ?)", (name, day))
    store.commit()
    series.build(store)
    latest = store.query("SELECT path FROM intel_series WHERE key = 'c 300' AND latest = 1")
    store.close()
    expect([r["path"] for r in latest] == ["C-300.dwg"], f"one modified date: the title block picks the latest ({latest})")
    print(f"\n{'Result':6} Edge cases from the code review")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def _tables_hash(db: Path) -> dict[str, str]:
    """A hash per connection table, the references and what was learned from them, whatever the order of the rows.
    Rows are compared whole, so a list inside one that changes order counts as different."""
    import sqlite3

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name != 'intel_scan' "
                                           "AND (name LIKE 'intel%' OR name = 'refs')")]
        result = {t: hashlib.sha256("\n".join(sorted(repr(r) for r in con.execute(f"SELECT * FROM {t}"))).encode(
            "utf-8", "replace")).hexdigest() for t in names}
        for key in ("reference_roots", "original_roots"):
            result[key] = repr(con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone())
        return result
    finally:
        con.close()


def check_same_every_run() -> bool:
    """The same job gives the same answers every time. Python orders a set of text differently in each process, so
    anything that walks one can change a list, or which entries make its top 8. Here the real commands run in two
    processes with different seeds on one job (every kind of file), and everything they make is compared. Reading
    with 1 worker and with 4 gives the same result too. Which of two identical files counts as the original is the one
    thing that may differ between readings: it goes to whichever is read first, and stays with it."""
    import sqlite3
    import subprocess

    from analyzer.intel import Intel

    results: list[tuple[bool, str]] = []
    place = HOME / "same-every-run"
    made = []
    for seed in ("1", "2"):
        shutil.rmtree(place, ignore_errors=True)
        place.mkdir(parents=True)
        db, reports = place / "job.db", place / "reports"
        source, target = sqlite3.connect(DB), sqlite3.connect(db)
        source.backup(target)
        source.close()
        target.close()
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONIOENCODING="utf-8")
        for command in (["analyze.py", "references", "--db", str(db)], ["analyze.py", "intel", "--db", str(db)],
                        ["kb.py", "report", "--db", str(db), "--to", str(reports)]):
            done = subprocess.run([sys.executable, "-B", *command], cwd=Path(__file__).parent, env=env, capture_output=True,
                                  text=True, encoding="utf-8", errors="replace")
            if done.returncode:
                results.append((False, f"{' '.join(command[:2])} failed: {(done.stderr or done.stdout)[-200:]}"))
        # Every report says when it was made; nothing else in it may change.
        made.append((_tables_hash(db), {
            str(p.relative_to(reports)): hashlib.sha256(re.sub(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z", b"",
                                                               p.read_bytes())).hexdigest()
            for p in reports.rglob("*") if p.is_file()}))
    (tables_a, files_a), (tables_b, files_b) = made
    different = [t for t in tables_a if tables_a[t] != tables_b.get(t)]
    results.append((len(tables_a) >= 12 and not different,
                    f"two runs of the same job: {len(tables_a)} tables the same" + (f", not {different}" if different else "")))
    different = [f for f in files_a if files_a[f] != files_b.get(f)]
    results.append((len(files_a) >= 10 and not different and set(files_a) == set(files_b),
                    f"...and {len(files_a)} report files the same" + (f", not {different[:6]}" if different else "")))

    src = HOME / "same-every-run-job"
    src.mkdir(parents=True)
    for i in range(12):
        (src / f"Report {i}.txt").write_text(
            f"Prepared by Robin Lee, P.E.\nRFI {i} about MH-{i} at {i}+50 on 2026-03-{i + 1:02d}.\nDana Reyes called.\n",
            encoding="utf-8")
    read = []
    for workers in (1, 4):
        db = HOME / f"same-every-run-{workers}" / "projects" / "job.db"
        store = Store(db, "Same every run")
        Runner(src, store, workers=workers, backup_every_hours=0).run()
        Intel(store).build()
        listed = [tuple(r) for r in store.query("SELECT path, status, reader, chars FROM files ORDER BY path")]
        store.close()
        read.append((listed, _tables_hash(db)))
    results.append((read[0] == read[1], "read with 1 worker or 4: the same files and the same connections"))
    print(f"\n{'Result':6} The same job gives the same answers every time")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_release_files() -> bool:
    """The release zip works and can be published: a folder of only release_files.txt's paths runs both commands with
    no import error (a module or the schema left out of the list would fail there, not on the user's PC), and
    CHANGELOG.md has the section for this version that the release workflow refuses to go without."""
    import subprocess

    from analyzer import __version__

    repo = Path(__file__).parent
    paths = [line.strip() for line in (repo / "release_files.txt").read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.startswith("#")]
    checks = [(all((repo / p).exists() for p in paths), "every path in release_files.txt exists"),
              (not any(p.endswith(".db") or "fixture" in p or "test" in p for p in paths), "no tests or fixtures in it"),
              (re.search(rf"^## v{re.escape(__version__)} ", (repo / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)
               is not None, f"CHANGELOG.md has a section for v{__version__}")]
    with tempfile.TemporaryDirectory() as tmp:
        for p in paths:
            source, target = repo / p, Path(tmp) / p
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
            elif source.exists():
                shutil.copy2(source, target)
        for script in ("analyze.py", "kb.py", "Project Analyzer.pyw"):
            done = subprocess.run([sys.executable, script, "--version"], cwd=tmp, capture_output=True, text=True)
            checks.append((done.returncode == 0 and __version__ in done.stdout, f"{script} runs from the release files"))
        fonts = "from analyzer import window; print(window.load_bundled_fonts())"
        done = subprocess.run([sys.executable, "-c", fonts], cwd=tmp, capture_output=True, text=True)
        checks.append(((Path(tmp) / "analyzer" / "window.ico").exists(), "the release files hold the window's logo"))
        link = subprocess.run([sys.executable, "control.py", "windows"], cwd=tmp, capture_output=True, text=True)
        checks.append((link.returncode == 0, f"control.py runs from the release files {link.stderr[-160:]}"))
        hello = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
        server = subprocess.run([sys.executable, "connector.py"], cwd=tmp, input=hello, capture_output=True, text=True,
                                timeout=60)
        checks.append(('"project-analyzer"' in server.stdout,
                       f"connector.py runs from the release files {server.stderr[-160:]}"))
        checks.append((done.stdout.strip() == "3" and (Path(tmp) / "analyzer" / "fonts" / "OFL.txt").exists(),
                       f"the release files hold the window's fonts and their licence, and they load {done.stderr[-200:]}"))
        check_schema = "from analyzer import projectdb; projectdb.SCHEMA_FILE.read_text(encoding='utf-8')"
        done = subprocess.run([sys.executable, "-c", check_schema], cwd=tmp, capture_output=True, text=True)
        checks.append((done.returncode == 0, "the release files hold the database layout" + (
            f": {done.stderr[-200:]}" if done.returncode else "")))
    print(f"\n{'Result':6} The release zip's files")
    for ok, label in checks:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in checks)


def _write_attempt(path: str) -> str:
    """In a reader process (check_readonly): try to create a file; 'refused' when the protection stops it."""
    from analyzer import readonly

    try:
        open(path, "w").close()
    except readonly.SourceWriteRefused:
        return "refused"
    return "written"


def check_program_finding() -> bool:
    """The programs are found wherever and in whatever version their installers put them: the ArtCraft Launcher's
    Program Files\\ArtCraft\\<app> and the earlier Program Files\\<app>, a version folder inside, several versions
    side by side (the newest wins, 27.10 after 27.9), and the launcher in either of its folders. Made-up install
    folders in the test's temporary folder; no program is run."""
    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    root = HOME / "programs"
    shutil.rmtree(root, ignore_errors=True)
    program_files, x86, local = root / "Program Files", root / "Program Files (x86)", root / "Local"

    def make(path: Path, age: int = 0) -> Path:
        """An empty stand-in program file, `age` seconds old."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        os.utime(path, (time.time() - age, time.time() - age))
        return path

    cad = make(program_files / "ArtCraft" / "CADCraft" / "cadcraft-cli.exe")
    pdf = make(program_files / "PdfCraft" / "pdfcraft-cli.exe")
    make(program_files / "ArtCraft" / "WordCraft" / "0.15.2" / "wordcraft-cli.exe", age=3600)
    word = make(program_files / "ArtCraft" / "WordCraft" / "0.16.0" / "wordcraft-cli.exe")
    make(program_files / "ODA" / "ODAFileConverter 27.9.0" / "ODAFileConverter.exe")
    oda = make(program_files / "ODA" / "ODAFileConverter 27.10.0" / "ODAFileConverter.exe", age=3600)
    grid = make(x86 / "ArtCraft" / "GridCraft" / "gridcraft-cli.exe")
    pandoc = make(local / "Pandoc" / "pandoc.exe")
    launcher = make(local / "Programs" / "ArtCraft" / "Launcher" / "artcraft-launcher.exe")
    saved = (tools.PROGRAM_FILES, tools.LOCAL_PROGRAMS, tools.LOCATIONS_FILE, os.environ.get("ProgramFiles(x86)"),
             tools._registered_folders, tools._app_path_folders)
    tools.PROGRAM_FILES, tools.LOCAL_PROGRAMS, tools.LOCATIONS_FILE = program_files, local, root / "none.json"
    tools._registered_folders = lambda title: []   # this computer's real installs stay out of the test
    app_paths: dict[str, Path] = {}                # Windows' App Paths, made up: program name -> its folder
    tools._app_path_folders = lambda names: [app_paths[n] for n in names if n in app_paths]
    os.environ["ProgramFiles(x86)"] = str(x86)
    try:
        expect(tools.find("cadcraft") == cad, "an ArtCraft app in Program Files\\ArtCraft\\<app> (the launcher's)")
        expect(tools.find("pdfcraft") == pdf, "an ArtCraft app in Program Files\\<app> (earlier, winget)")
        expect(tools.find("wordcraft") == word, "a version folder inside: the newest version of two")
        expect(tools.find("gridcraft") == grid, "a 32-bit install in Program Files (x86)")
        expect(tools.find("oda") == oda, "two versions side by side: 27.10.0 is newer than 27.9.0")
        expect(tools.find("pandoc") == pandoc, "a program installed for the user only (%LOCALAPPDATA%)")
        expect(tools.find("tesseract") == program_files / "Tesseract-OCR" / "tesseract.exe"
               and not tools.find("tesseract").exists(), "a missing program reports its usual place")
        expect(tools.artcraft_launcher() == launcher, "the launcher in %LOCALAPPDATA%\\Programs\\ArtCraft\\Launcher")
        launcher.unlink()
        older = make(local / "Programs" / "ArtCraft Launcher" / "artcraft-launcher.exe")
        expect(tools.artcraft_launcher() == older, "and in the earlier ...\\ArtCraft Launcher")
        # The ArtCraft Launcher lets the person choose the folder (F:\cadcraft\CADCraft); Apps & features then has no
        # folder for the app, only Windows' App Paths has, under its window program's name, cadcraft.exe.
        own = make(root / "F" / "cadcraft" / "CADCraft" / "cadcraft-cli.exe")
        app_paths["cadcraft.exe"] = own.parent
        expect(tools.find("cadcraft") == own,
               "an ArtCraft app in a folder of the person's choosing, through Windows' App Paths (before older copies)")
        own_launcher = make(root / "F" / "artcraft" / "artcraft-launcher.exe")
        app_paths["artcraft-launcher.exe"] = own_launcher.parent
        expect(tools.artcraft_launcher() == own_launcher,
               "the launcher in a folder of the person's choosing, not its update helper in %LOCALAPPDATA%")
        lo = make(root / "D" / "LibreOffice" / "program" / "soffice.com")
        app_paths["soffice.exe"] = lo.parent
        expect(tools.find("soffice") == lo, "LibreOffice through App Paths: its console form beside soffice.exe")
        # Every program the code asks for by name is one tools.TOOLS knows. readers.py once asked for "libreoffice"
        # (the key is "soffice"): the KeyError was swallowed, and no old .xls got its workbook format.
        asked: dict[str, str] = {}
        repo = Path(__file__).resolve().parent
        for source in [*sorted((repo / "analyzer").glob("*.py")), repo / "analyze.py", repo / "kb.py"]:
            for name in re.findall(r"""tools\.(?:available|run|find)\(\s*["']([^"']+)["']""",
                                   source.read_text(encoding="utf-8")):
                asked.setdefault(name, source.name)
        unknown = {name: where for name, where in asked.items() if name not in tools.TOOLS}
        expect(asked and not unknown, f"every program asked for by name is in tools.TOOLS ({unknown or len(asked)})")
    finally:
        tools.PROGRAM_FILES, tools.LOCAL_PROGRAMS, tools.LOCATIONS_FILE = saved[:3]
        tools._registered_folders, tools._app_path_folders = saved[4:6]
        if saved[3] is None:
            os.environ.pop("ProgramFiles(x86)", None)
        else:
            os.environ["ProgramFiles(x86)"] = saved[3]
        shutil.rmtree(root, ignore_errors=True)
    print(f"\n{'Result':6} Finding the programs, any version")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def _network_write_attempt(path: str) -> str:
    """In a reader process (check_network_guard): try to create a file on a network path; 'refused' when the guard
    stops it (it is installed when the process imports the analyzer, before any job folder is protected)."""
    from analyzer import readonly

    try:
        open(path, "w").close()
    except readonly.SourceWriteRefused:
        return "refused"
    except OSError:
        return "not refused (the network path just wasn't there)"
    return "written"


def check_network_guard() -> bool:
    """Nothing is ever written to a network drive, whatever the command: always on, not only for the job folder.

    Safe by design: the network places tried are a share on a server that doesn't exist and a drive letter that isn't
    there (made to look like a network drive by standing in for Windows' answer), so even a guard that failed could
    write nothing anywhere."""
    from concurrent.futures import ProcessPoolExecutor

    import sqlite3

    from analyzer import pipeline, readonly

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    def refused(action, label: str) -> None:
        """Passes only when `action` is refused as a write to a network drive (SourceWriteRefused)."""
        try:
            action()
            expect(False, label)
        except readonly.SourceWriteRefused:
            expect(True, label)
        except Exception as error:  # noqa: BLE001 - anything but a refusal fails the line, with what it was
            expect(False, f"{label} ({type(error).__name__}: {error})")

    unc = r"\\no-such-server-selftest\share\Job"
    letter = next(c for c in "QWJKYUTSHGFEB" if not os.path.exists(f"{c}:\\"))
    mapped = f"{letter}:\\Projects\\Job"
    real_type = readonly._drive_type
    readonly._drive_type = lambda d: readonly._DRIVE_REMOTE if d.lower() == f"{letter.lower()}:" else real_type(d)
    try:
        expect(readonly.network_location(unc + r"\a.txt") == r"\\no-such-server-selftest\share",
               "a \\\\server\\share path is a network location")
        expect(readonly.network_location("\\\\?\\UNC\\no-such-server-selftest\\share\\a.txt")
               == r"\\no-such-server-selftest\share", "so is the same written \\\\?\\UNC\\...")
        expect(readonly.network_location(mapped + r"\a.txt") == f"{letter}:", "a network drive letter is one")
        expect(readonly.network_location(f"file:///{letter}:/Projects/a.db?mode=ro") == f"{letter}:",
               "a SQLite file: URI on a network drive is one")
        expect(readonly.network_location(r"\\.\pipe\selftest") is None, "a named pipe isn't a network location")
        expect(readonly.network_location(TEMP / "x.txt") is None, "the temporary folder on this computer isn't one")
        expect(readonly._sqlite_target("file:////srv/share/a.db?mode=ro&immutable=1") == (r"\\srv\share\a.db", True)
               and readonly._sqlite_target("file:////srv/share/a.db?mode=ro") == (r"\\srv\share\a.db", False),
               "only an immutable open of a database writes nothing (a read-only one can still make its -shm)")
        for place, name in ((unc, "a \\\\server path"), (mapped, "a network drive letter")):
            refused(lambda: open(place + r"\new.txt", "w"), f"creating a file on {name} is refused")
            refused(lambda: open(place + r"\old.txt", "a"), f"writing to a file on {name} is refused")
            refused(lambda: os.remove(place + r"\old.txt"), f"deleting a file on {name} is refused")
            refused(lambda: os.rename(place + r"\a.txt", place + r"\b.txt"), f"renaming on {name} is refused")
            refused(lambda: os.mkdir(place + r"\New"), f"creating a folder on {name} is refused")
            refused(lambda: os.rmdir(place + r"\Old"), f"removing a folder on {name} is refused")
            refused(lambda: shutil.rmtree(place), f"deleting a whole folder on {name} is refused")
            refused(lambda: os.utime(place + r"\a.txt"), f"re-dating a file on {name} is refused")
            refused(lambda: shutil.copyfile(__file__, place + r"\copy.py"), f"copying onto {name} is refused")
            refused(lambda: shutil.move(place + r"\a.txt", str(TEMP)), f"moving a file away from {name} is refused")
            refused(lambda: sqlite3.connect(place + r"\x.db"), f"opening a database on {name} is refused")
        refused(lambda: sqlite3.connect(f"file:///{letter}:/Projects/x.db?mode=ro", uri=True),
                "a read-only (not immutable) database open on a network drive is refused")
        refused(lambda: tools.run("7z", ["l", unc + r"\a.7z"]), "giving a program a network path is refused")
        refused(lambda: readonly.check_tool_args(["--headless", f"-env:UserInstallation=file:///{letter}:/p"]),
                "an option's value on a network drive is refused")
        refused(lambda: readonly.check_tool_args(["x"], cwd=mapped), "running a program in a network folder is refused")
        refused(lambda: os.system("rem " + unc + r"\a.txt"), "a command line naming a network share is refused")
        before = os.environ.get("PROJECT_ANALYZER_TEMP")
        os.environ["PROJECT_ANALYZER_TEMP"] = mapped + r"\temp"
        try:
            refused(readonly.temp_root, "a temporary folder on a network drive is refused")
        finally:
            os.environ["PROJECT_ANALYZER_TEMP"] = before if before is not None else ""
            if before is None:
                os.environ.pop("PROJECT_ANALYZER_TEMP")
        with ProcessPoolExecutor(max_workers=1, initializer=pipeline._reader_start, initargs=([], "")) as readers:
            said = readers.submit(_network_write_attempt, unc + r"\from a reader.txt").result()
        expect(said == "refused", f"a reader process can't write to a network drive either ({said})")
        local = TEMP / "network-guard-local.txt"
        TEMP.mkdir(parents=True, exist_ok=True)
        local.write_text("local", encoding="utf-8")
        expect(local.read_text(encoding="utf-8") == "local", "writing on this computer still works")
        local.unlink()
    finally:
        readonly._drive_type = real_type
    # The drives mapped on this computer right now: each is a network location (only asked, nothing is written).
    mapped_now = [c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if readonly._drive_type(f"{c.lower()}:") == readonly._DRIVE_REMOTE]
    expect(all(readonly.network_location(f"{c}:\\x") == f"{c}:" for c in mapped_now),
           f"every network drive mapped here is one ({', '.join(mapped_now) or 'none mapped'})")
    print(f"\n{'Result':6} Never writing to a network drive")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_readonly() -> bool:
    """The job folder is only read. Run last: everything else has run by now."""
    from analyzer import readonly

    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    def refused(action, label: str) -> None:
        """Passes only when `action` is refused as a write into the job folder (or a bad id), not merely failed."""
        try:
            action()
            expect(False, label)
        except (readonly.SourceWriteRefused, tools.ToolError, ValueError) as error:
            expect(isinstance(error, (readonly.SourceWriteRefused, ValueError)), label)

    import sqlite3

    readme = SRC / "Misc" / "readme.txt"
    refused(lambda: open(SRC / "new file.txt", "w"), "creating a file in the job folder is refused")
    # The reader processes (pipeline._reader_start) are protected the same way.
    from concurrent.futures import ProcessPoolExecutor

    from analyzer import pipeline

    with ProcessPoolExecutor(max_workers=1, initializer=pipeline._reader_start,
                             initargs=(readonly.protected_roots(), "")) as readers:
        expect(readers.submit(_write_attempt, str(SRC / "from a reader.txt")).result() == "refused"
               and not (SRC / "from a reader.txt").exists(),
               "a reader process can't write in the job folder either")
    refused(lambda: open(readme, "a"), "writing to a file in the job folder is refused")
    refused(lambda: os.remove(readme), "deleting a file in the job folder is refused")
    refused(lambda: os.rename(readme, SRC / "Misc" / "renamed.txt"), "renaming in the job folder is refused")
    refused(lambda: os.utime(readme), "changing a file's dates in the job folder is refused")
    refused(lambda: shutil.rmtree(SRC / "Misc"), "deleting a folder of the job folder is refused")
    refused(lambda: os.mkdir(SRC / "New"), "creating a folder in the job folder is refused")
    refused(lambda: sqlite3.connect(str(SRC / "x.db")), "opening a database in the job folder is refused")
    refused(lambda: tools.run("7z", ["l", str(SRC / "Archives" / "drawings.7z")]),
            "giving a program a path in the job folder is refused")
    refused(lambda: readonly.check_id("..\\..\\Job"), "a damaged file id can't become a path")
    with open(readme, encoding="utf-8") as f:
        expect("Springfield" in f.read(), "reading the job folder still works")
    after = snapshot(SRC)
    changed = [k for k in set(BEFORE) | set(after) if BEFORE.get(k) != after.get(k)]
    expect(BEFORE and not changed, f"the job folder is byte-for-byte unchanged ({len(BEFORE)} files; changed: {changed[:5]})")
    left = [p.name for p in TEMP.glob("*")] if TEMP.exists() else []
    expect(not left, f"the temporary folder is empty after the runs ({left})")
    store = Store(DB)
    try:
        expect(store.get_meta("source_unchanged") == "yes", f"the run recorded 'Source unchanged: yes' "
                                                            f"({store.get_meta('source_unchanged')})")
    finally:
        store.close()
    kept = sorted(p.name for p in (SHARED / "projects").iterdir() if not p.name.startswith("old-job"))
    expect(all(n.startswith("elm-street-drainage") and n.split(".", 1)[-1] in ("db", "db-wal", "db-shm") for n in kept
               if n != "elm-street-drainage"), f"nothing is kept but the project databases ({kept})")
    job_dir = SHARED / "projects" / "elm-street-drainage"
    expect(sorted(p.name for p in job_dir.iterdir()) == ["User Knowledge"],
           "the job's folder in the shared folder holds only the user's User Knowledge folder")
    expect(sorted(p.name for p in ROOT.iterdir()) == ["source"], "nothing was written next to the job folder")
    print(f"\n{'Result':6} Read-only job folder")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_real_settings() -> bool:
    """The person's own Project Analyzer settings were left alone: their window.json doesn't remember a test job, their
    plug-ins list names no test plug-in, and no test window left a link file there for control.py to find. Run last.
    Their own open window may still write its files during the run; only the test's folder or process is looked for."""
    results: list[tuple[bool, str]] = []
    for path in REAL_FILES:
        now = mentions_home(path)
        if REAL_BEFORE[path]:
            results.append((True, f"{path.name} already named the test's folder before this run (an older "
                                  f"self-test's doing); pick the job again in the window to put it right"))
        else:
            results.append((not now, f"the real {path.name} names nothing of the test's ({path})"))
    link = REAL_SETTINGS / f"window-link-{os.getpid()}.json"
    results.append((not link.exists(), f"no test window left a link file in the real settings folder ({link.name})"))
    print(f"\n{'Result':6} The person's own settings")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def main() -> int:
    """Build the test folder, run the same steps as `analyze.py run` on it, write the reports on request, run every
    check group, then (if present) the Outlook samples. Returns 0 when everything passed, else 1."""
    from argparse import Namespace

    from analyze import ask_copy_status, resolve_references
    from analyzer import readonly
    from analyzer.intel import Intel
    from analyzer.report import write_all

    print("Building test files...")
    build()
    BEFORE.update(snapshot(SRC))
    store = Store(DB, PROJECT)
    setup_logging(store)
    runner = Runner(SRC, store, workers=4)
    # No --original / --not-a-copy, as a user who doesn't say: when stdin isn't a console nobody is asked and the
    # folder is "assumed to be a copy". Run from an interactive console, the question IS asked.
    ask_copy_status(store, Namespace(original=None, not_a_copy=False))
    runner.run()
    resolve_references(store)
    Intel(store).build()
    changed = readonly.changed_files(store, SRC)
    store.set_meta("source_unchanged", "yes" if not changed else f"{len(changed)} files changed")
    write_all(store, REPORTS)
    store.close()
    passed = check()
    passed &= check_readers()
    passed &= check_detectors()
    passed &= check_intel()
    passed &= check_people()
    passed &= check_insights()
    passed &= check_references()
    passed &= check_knowledge()
    passed &= check_transfer()  # after check_knowledge: it uses that knowledge base as the manager's
    passed &= check_user_knowledge()  # after the checks that count the job's files, people and timeline
    passed &= check_shared_folder()
    passed &= check_install()
    passed &= check_window()
    passed &= check_connector()
    passed &= check_plugins()
    passed &= check_safety()
    passed &= check_network_guard()
    passed &= check_program_finding()
    passed &= check_suite_contract()
    passed &= check_changes()
    passed &= check_drawings()
    passed &= check_reader_details()
    passed &= check_updates()
    passed &= check_survey_formats()
    passed &= check_series()
    passed &= check_outlook()
    passed &= check_online_only()
    passed &= check_files_field()
    passed &= check_job_folders()
    passed &= check_document_dates()
    passed &= check_new_computer()
    passed &= check_kept_scans()
    passed &= check_edge_cases()
    passed &= check_same_every_run()
    passed &= check_no_job_data()
    passed &= check_release_files()

    if OUTLOOK_SRC.exists():
        print(f"\nOutlook samples found in {OUTLOOK_SRC}; testing them too.")
        store = Store(OUTLOOK_DB, "Outlook samples")
        setup_logging(store)
        runner = Runner(OUTLOOK_SRC, store, workers=4)
        runner.run()
        store.close()
        passed &= check(OUTLOOK_DB, OUTLOOK_EXPECT, copies=False)
    else:
        print(f"\n(Outlook samples not found in {OUTLOOK_SRC}; skipped. See README.)")
    passed &= check_readonly()
    passed &= check_real_settings()
    print("\nALL PASSED" if passed else "\nSOME CHECKS FAILED")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
