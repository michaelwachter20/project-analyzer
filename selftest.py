"""Build a folder with one of every kind of file (and the awkward cases), run the analyzer on it, check the results.

    python selftest.py            builds _work/selftest/source, writes _work/selftest/out, prints a pass/fail table

What it proves
--------------
The whole pipeline, end to end, on files made fresh each time: extraction of every file type (step 1), references
between copied files (references.py), the automatic connections (intel.py / insights.py), the knowledge base
(knowledge.py, views.py) and the suite's shared project knowledge (shared.py). It needs the external tools that
`analyze.py check` lists (WordCraft, PdfCraft, GridCraft, CADCraft, 7-Zip) and Pillow, because it uses them to MAKE
the test files too.

How to run
----------
    python selftest.py
Exit code 0 and "ALL PASSED" when every check passes, else 1 and "SOME CHECKS FAILED". Each group prints a table of
"ok" / "FAIL" lines. Everything is written under _work\\selftest\\ (deleted and rebuilt at the start of every run):
    source\\     the test project folder (built by `build`)
    out\\        the analysis output
    shared-kb\\  a stand-in for the suite's shared knowledge folder (the real one in Documents is never touched)
Only one self-test should run at a time, since they share these folders. If someone runs it from an interactive
console, `analyze.ask_copy_status` asks whether the files are copies (answer Y, or just press Enter; answering N
makes the copied-folder checks fail). Optional: real Outlook files in _work\\samples\\outlook\\ (see README
"Testing") are extracted into _work\\samples\\out_selftest\\ and checked against OUTLOOK_EXPECT.

The test folder (`build`)
-------------------------
    Documents\\  minutes in four formats, a spreadsheet with a formula, a CSV, a slide deck with notes, a scanned PDF
    Drawings\\   a DWG and a DXF (samples made by CADCraft)
    Email\\      an .eml with a PDF attachment, an mbox with two messages
    Photos\\     a phone photo of a page (with camera details and date), a tiny icon
    Archives\\   a zip holding a docx, an email and a nested zip; a 7z; a password-protected 7z
    Misc\\       text, HTML, JSON, an unknown extension that is text, binary junk, a fake video, OS litter (Thumbs.db,
                an Office lock file), a Unicode file name, a damaged docx, and a path longer than 260 characters
    Project\\    `build_connected` (files that refer to each other, planted problems) and `build_copied` (a project
                copied from elsewhere whose references still point at the original location)

The checks (each returns True when all its lines pass; all groups run even if an earlier one fails)
--------------------------------------------------------------------------------------------------
    check             every file in EXPECT has the expected status, and its content.txt contains the expected text;
                      each set of identical copies has at least one extracted copy
    check_intel       people and their aliases, organizations, document numbers, structures, stations, sheets, places,
                      timeline events, email threads, document versions, amounts, intel reports written
    check_insights    connections (who emails whom, attachments, replies, versions), story lines, the planted problems
                      found as checks, the interactive pages with their data
    check_references  every planted reference in the copied project: found / missing / ambiguous / support, where it
                      was found or should be, the original location worked out, the reports
    check_knowledge   knowledge base rules (sources required, duplicates, corrections, conflicts, questions), views,
                      and the shared project sync in both directions
    check_transfer    export, import of a full package on "another computer", merging a manager's knowledge into an
                      employee's (packages and the imported analysis in a temporary folder outside the repository)
`main` runs them in that order after building everything. Only check_knowledge and check_transfer write (the
knowledge base, the shared-kb folders); check_references' last step re-resolves the references with a stated original folder, which
rewrites the refs table but gives the same results, so the order of the others doesn't change their outcome.

How to extend
-------------
- A new file type: create a sample in `build` (in the right folder) and add (path fragment, status, text) to EXPECT.
- A new planted situation: add files in `build_connected` or `build_copied` (say what it plants in the docstring), then
  an `expect(...)` line in the matching check_* group with a label saying what it proves.
- A new check group: write `check_<name>() -> bool` in the same style (collect (ok, label), print the table, return
  all ok) and add `passed &= check_<name>()` in `main`.
"""

from __future__ import annotations

import io
import json
import re
from collections import Counter
import shutil
import sys
import tempfile
import zipfile
from email.message import EmailMessage
from pathlib import Path

from analyzer import tools
from analyzer.pipeline import Runner, long_path, setup_logging
from analyzer.report import write_inventory, write_report

# Inside the repository's _work folder (git-ignored test data). ROOT is deleted and rebuilt by every run.
ROOT = Path(__file__).parent / "_work" / "selftest"
SRC = ROOT / "source"
OUT = ROOT / "out"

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


def pptx_bytes() -> bytes:
    """A minimal PowerPoint file built by hand (no tool needed): one slide whose text is split across two runs
    ("Paving starts " + "May 4", which the reader must join), speaker notes ("Owner asked about weekend work", the text
    EXPECT looks for) and an author (Dana Ortiz) in the document properties."""
    a = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    slide = f'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" {a}><p:cSld><p:spTree>' \
            '<p:sp><p:txBody><a:p><a:r><a:t>Phase 2 schedule</a:t></a:r></a:p>' \
            '<a:p><a:r><a:t>Paving starts </a:t></a:r><a:r><a:t>May 4</a:t></a:r></a:p></p:txBody></p:sp>' \
            '</p:spTree></p:cSld></p:sld>'
    notes = f'<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" {a}><p:cSld><p:spTree>' \
            '<p:sp><p:txBody><a:p><a:r><a:t>Owner asked about weekend work</a:t></a:r></a:p></p:txBody></p:sp>' \
            '</p:spTree></p:cSld></p:notes>'
    core = '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" ' \
           'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>Dana Ortiz</dc:creator></cp:coreProperties>'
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
        rlee@example.com, Dana Ortiz at acmepaving.com (-> the organization Acme Paving).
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
        "jsmith@example.com", "Dana Ortiz <dortiz@acmepaving.com>", "Wed, 07 Oct 2026 08:15:00 -0500",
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
        "Dana Ortiz <dortiz@acmepaving.com>", "John Smith <jsmith@example.com>", "Thu, 08 Oct 2026 11:00:00 -0500",
        "Pricing", "John,\n\nOur number for Change Order #4 is $14,200.00, not the earlier figure.\n\nDana Ortiz\n"))
    (mail_dir / "Project kickoff.eml").write_bytes(eml_full(
        "Dana Ortiz <dortiz@acmepaving.com>", "John Smith <jsmith@example.com>", "Thu, 15 Jan 2026 09:00:00 -0600",
        "Project kickoff", "John,\n\nKickoff meeting at the City offices next week.\n\nDana Ortiz\n"))
    v3 = reports / "Drainage Report v3.txt"
    v3.write_text("\n\n".join(REPORT_FINAL + ["Revised after approval: the outlet riprap apron is extended 10 feet."]),
                  encoding="utf-8")
    import os
    from datetime import datetime as _dt
    # Set the files' modified dates (access and modified time, hence the pair): FINAL on 2026-11-03, v3 later.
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


# (path fragment, expected status, text that must appear in content.txt or None)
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
    ("Drawings\\floorplan.dwg", "done", "Layers"),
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
]


# Real Outlook files from open-source test suites (not committed; see README "Testing" for where they come from).
OUTLOOK_SRC = Path(__file__).parent / "_work" / "samples" / "outlook"
OUTLOOK_OUT = Path(__file__).parent / "_work" / "samples" / "out_selftest"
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


def check(out: Path = OUT, expect: list = EXPECT, copies: bool = True) -> bool:
    """Step 1 results: each (fragment, status, text) in `expect` against the files table of `out`, printed as a table.

    out:    the analysis output folder to check (OUT, or OUTLOOK_OUT for the Outlook samples).
    expect: EXPECT or OUTLOOK_EXPECT.
    copies: also check the sets of identical copies (only meaningful for the built test folder).
    A line fails when the file is missing, has another status, or (status "done") its content.txt lacks the text;
    the stored error is shown for failures. Returns True when every line passed.
    """
    # A Runner is created only to open <out>\analysis.db (its constructor opens the store; the source isn't used).
    runner_store = Runner(SRC, out).store
    rows = {r["path"]: r for r in runner_store.query("SELECT * FROM files")}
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
            content = out / "files" / match["id"][:2] / match["id"] / "content.txt"
            body = content.read_text(encoding="utf-8") if content.exists() else ""
            if text.lower() not in body.lower():
                good, note = False, f"(text '{text}' not found)"
        if not good and match["error"]:
            note += f" error: {match['error'][:150]}"
        ok_all &= good
        print(f"{'ok' if good else 'FAIL':6} {match['status']:10} {status:10} {fragment} {note}")

    # Copies of the same file run in parallel, so which copy is read first varies; one of each set must be read.
    # Each group is every stored path ending with that name (the Office lock file "~$minutes.docx" excluded); at
    # least one must be "done" and the rest "duplicate".
    for group in (("minutes.pdf",), ("bracket.dxf",), ("minutes.docx",)) if copies else ():
        statuses = [r["status"] for p, r in rows.items() if p.endswith(group[0]) and "~$" not in p]
        good = "done" in statuses and set(statuses) <= {"done", "duplicate"}
        ok_all &= good
        print(f"{'ok' if good else 'FAIL':6} {'copies':10} {'1+ done':10} every copy of {group[0]}: {statuses}")
    runner_store.close()
    return ok_all


def check_knowledge() -> bool:
    """Step 2 on the self-test's output: summaries, facts, corrections, contradictions, questions, views.

    Starts from an empty <out>\\knowledge\\ and proves, in order:
      - the reading queue lists the extracted files but not archives / mailboxes; --order important starts with a
        file behind a 'high' check and lists the same files; a summarized file leaves the queue;
      - add_fact: the same statement from another file adds a source; no source, an unknown source or a bad date is
        rejected; a correction supersedes the old fact (kept, 4 facts in all); search ranks the current fact first;
      - views: overview with key facts and ../files/ links, timeline in date order, superseded fact struck out,
        contradictions and questions in ISSUES.md, answered questions kept with their answer;
      - shared project (in ROOT\\shared-kb, pre-filled with a Civil 3D note without `source` and a TBC note): the first
        sync keeps both notes and the existing folder, adds 3 notes of ours (the pointer + 2 current key facts) and the
        Drawings folder, pulls 2 facts, copies the reports with file:/// links and writes the copy/original-location
        fields; a second sync adds nothing; after a Civil 3D note changes, a new note appears and a key fact is
        corrected, the third sync supersedes the pulled fact, adds 1 fact, updates our note in place and leaves the
        TBC note alone; INDEX.md names the tool behind each shared note.
    Relies on what `main` built first: the extraction, the resolved references and the automatic connections.
    Returns True when every line passed.
    """
    from analyzer.knowledge import Knowledge, KnowledgeError
    from analyzer.views import build_views

    results: list[tuple[bool, str]] = []

    def expect(ok: bool, label: str) -> None:
        """Record one check: `ok` (anything truthy passes) and the label printed next to ok / FAIL."""
        results.append((bool(ok), label))

    # A fresh knowledge base each run (the extraction output itself is reused).
    shutil.rmtree(OUT / "knowledge", ignore_errors=True)
    kb = Knowledge(OUT)
    try:
        kb.init("Elm Street Drainage")
        queue = kb.reading_queue()
        expect(len(queue) > 15, f"reading queue lists the extracted files ({len(queue)})")
        expect(not any(q["kind"] in ("archive", "mailbox") for q in queue), "archives and mailboxes are read through their contents")
        important = kb.reading_queue("important")
        flagged = {f for c in kb.store.query("SELECT files FROM intel_checks WHERE severity = 'high'")
                   for f in json.loads(c["files"])}
        expect(important and important[0]["id"] in flagged and len(important) == len(queue),
               f"--order important puts files behind a 'needs attention' check first ({important[0]['path'] if important else None})")

        kb.add_summary("Documents\\minutes.docx", "Design review minutes: culvert upsized to 36-inch RCP.", people=["J. Smith"])
        expect("Documents\\minutes.docx" not in [q["path"] for q in kb.reading_queue()], "a summarized file leaves the queue")

        _, f1 = kb.add_fact("The culvert is upsized to 36-inch RCP.", ["Documents\\minutes.docx"],
                            ["culvert", "person:J. Smith"], "2026-10-03", key=True)
        action, _ = kb.add_fact("The culvert is upsized to 36-inch RCP.", ["Misc\\readme.txt"])
        expect(action == "source added", "the same fact from another file adds a source, not a duplicate")
        # Each of these must raise KnowledgeError; returning normally is a failure.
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
        # A dated fact that contradicts f1 (for the timeline order and the ISSUES.md contradiction), and a question.
        kb.add_fact("Photo dated 2026-09-14.", ["Photos\\IMG_0412.jpg"], date="2026-09-14", conflicts_with=[f1["id"]])
        kb.add_question("What does Change order 4 cover?", sources=["Email\\archive.mbox::000002 Change order 4"])
        expect(f2["id"] in kb.superseded_ids() and len(kb.facts()) == 4, "a correction supersedes; the old fact is kept")
        expect(kb.search("contractor")[0][2]["id"] == f3["id"], "search ranks the current fact first")
        # Saying the same fact again with a new topic adds the topic to it (no duplicate, nothing lost).
        action, again = kb.add_fact("The culvert is upsized to 36-inch RCP.", ["Misc\\readme.txt"], ["doc:Design minutes"])
        expect(action == "updated" and "doc:Design minutes" in again["topics"] and len(kb.facts()) == 4,
               "repeating a fact merges its new topics into the existing fact")
        # A removed preference's id is never given to a new one.
        kb.add_preference("Rule A")
        _, p2 = kb.add_preference("Rule B")
        kb.remove_preference(p2["id"])
        _, p3 = kb.add_preference("Rule C")
        expect(p3["id"] != p2["id"], f"preference ids aren't reused after a removal ({p2['id']} -> {p3['id']})")
        for p in kb.preferences():
            kb.remove_preference(p["id"])
        # Recording anything needs `kb.py init` first.
        hidden = kb.project_file.with_name("project.json.hidden")
        kb.project_file.rename(hidden)
        try:
            kb.add_fact("Should be refused.", ["Misc\\readme.txt"])
            expect(False, "recording without `kb.py init` is refused")
        except KnowledgeError:
            expect(True, "recording without `kb.py init` is refused")
        finally:
            hidden.rename(kb.project_file)

        build_views(kb)
        views = {name: (kb.dir / name).read_text(encoding="utf-8") for name in
                 ("OVERVIEW.md", "TIMELINE.md", "PEOPLE.md", "ISSUES.md", "INDEX.md")}
        expect("36-inch" in views["OVERVIEW.md"] and "../files/" in views["OVERVIEW.md"], "overview lists key facts with source links")
        expect(views["TIMELINE.md"].index("2026-09-14") < views["TIMELINE.md"].index("2026-10-03"), "timeline is in date order")
        expect("~~The contractor is Acme Paving.~~" in views["PEOPLE.md"], "people view shows the superseded fact struck out")
        expect("conflicts with" in views["ISSUES.md"] and "Change order 4" in views["ISSUES.md"], "issues view lists contradictions and questions")
        kb.answer_question("q-1", "Adds 40 ft of 8-inch pipe.")
        build_views(kb)
        expect("Adds 40 ft" in (kb.dir / "ISSUES.md").read_text(encoding="utf-8"), "answered questions are kept with their answer")

        # The suite's shared project knowledge (Civil 3D MCP, TBC MCP), in a test folder (never the real one).
        from analyzer import shared

        # kb_dir points shared.link at this folder, so neither CIVIL3D_KNOWLEDGE_DIR nor Documents is used.
        c3d = ROOT / "shared-kb"
        shutil.rmtree(c3d, ignore_errors=True)
        project_json = c3d / "projects" / "elm-street-drainage.json"
        project_json.parent.mkdir(parents=True)
        # What the other tools wrote before: a Civil 3D note (no "source", as civil3d-mcp-unified writes them) and a
        # TBC note, plus a folder of theirs. These must survive every sync unchanged.
        own = {"id": "note-1", "note": "Point group Hide holds the shots beyond the right-of-way.", "added": "2026-10-20T10:00:00Z"}
        tbc = {"id": "note-2", "note": "The TBC project uses the NAD83 Illinois East zone.", "added": "2026-10-21T08:00:00.000Z",
               "source": "tbc"}
        project_json.write_text(json.dumps({"name": "Elm Street Drainage", "folders": ["C:\\Jobs\\Elm"], "notes": [own, tbc]}),
                                encoding="utf-8")
        shared.link(kb, kb_dir=str(c3d))
        first = shared.sync(kb)
        data = json.loads(project_json.read_text(encoding="utf-8"))
        expect(data["notes"][:2] == [own, tbc] and "C:\\Jobs\\Elm" in data["folders"],
               "sync keeps the other tools' notes and folders untouched")
        ours = [n for n in data["notes"] if n.get("source") == "project-analyzer"]
        # 3 = the pointer note + the two current key facts (f1 and f3; f2 is superseded).
        expect(first["notes_added"] == 3 and len(ours) == 3 and any(f.endswith("Drawings") for f in data["folders"]),
               "key facts go out as notes marked source=project-analyzer, and the drawing folder is linked")
        pulled = [f for f in kb.facts() if f["sources"][0]["file"] == "shared:civil3d:note-1"]
        from_tbc = [f for f in kb.facts() if f["sources"][0]["file"] == "shared:tbc:note-2"]
        expect(first["facts_pulled"] == 2 and pulled and from_tbc and "from TBC" in from_tbc[0]["topics"],
               "Civil 3D's and TBC's notes come back as facts sourced to the tool that wrote them")
        analysis = c3d / "projects" / "elm-street-drainage" / "analysis"
        expect((analysis / "OVERVIEW.md").exists() and (analysis / "intel" / "ENTITIES.md").exists()
               and (analysis / "intel" / "CHECKS.md").exists(),
               "the reports, checks and automatic connections go to the shared files folder")
        page = (analysis / "intel" / "graph.html").read_text(encoding="utf-8") if (analysis / "intel" / "graph.html").exists() else ""
        expect('"file:///' in page and '"../files/' not in page,
               "the shared copy of graph.html links to the extracted files where they are")
        expect(data.get("project-analyzer_root") == str(SRC) and
               {"original": "p:\\jobs\\1234 elm st", "in_copy": "Project"} in data.get("project-analyzer_original_locations", [])
               and (analysis / "intel" / "relink_map.csv").exists() and (analysis / "intel" / "REFERENCES.md").exists(),
               "the shared project says where the copy is, where it came from, and shares the relink map")
        second = shared.sync(kb)
        expect(second["notes_added"] == 0 and second["facts_pulled"] == 0, "syncing again changes nothing")

        # Changes made "by the other tools" between syncs: Civil 3D's note-1 reworded and a new note-9 added (both
        # without source); and on our side a correction of key fact f3.
        data["notes"][0]["note"] = "Point group Hide holds the shots more than 10 ft beyond the right-of-way."
        data["notes"].append({"id": "note-9", "note": "Storm pipes go on layer C-STRM.", "added": "2026-10-26T09:00:00Z"})
        project_json.write_text(json.dumps(data), encoding="utf-8")
        kb.add_fact("The contractor is Acme Paving Incorporated.", ["Misc\\readme.txt"], key=True, supersedes=f3["id"])
        third = shared.sync(kb)
        data = json.loads(project_json.read_text(encoding="utf-8"))
        expect(third["facts_updated_by_others"] == 1 and third["facts_pulled"] == 1 and pulled[0]["id"] in kb.superseded_ids(),
               "a changed note supersedes its fact; a new note adds one")
        expect(third["notes_updated"] == 1 and any("Incorporated" in n["note"] and n.get("updated") for n in ours + data["notes"]
                                                   if n.get("source") == "project-analyzer"),
               "a corrected key fact updates our own note in place")
        expect(data["notes"][1] == tbc, "another tool's note is never rewritten")
        # (Pulled facts are never key, so they wouldn't be sent anyway; this checks the end result, not the
        # shared-sources rule in shared._push on its own.)
        expect(not any("C-STRM" in n["note"] and n["id"] != "note-9" for n in data["notes"]),
               "facts that came from the shared project aren't sent back as duplicates")
        index = (kb.dir / "INDEX.md").read_text(encoding="utf-8")
        expect("*Civil 3D project note note-1*" in index and "*TBC project note note-2*" in index,
               "reports show which tool each shared note came from")
        # Linking to a different shared project forgets which notes were pulled (their ids mean nothing there);
        # linking back to the same one again keeps the record.
        before = shared.link(kb, kb_dir=str(c3d))["pulled"]
        other = shared.link(kb, name="Some Other Job", kb_dir=str(c3d))
        expect(before and other["pulled"] == {}, "linking to another shared project starts a fresh pulled record")
    finally:
        kb.close()

    print(f"\n{'Result':6} Knowledge base")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_transfer() -> bool:
    """Moving knowledge to another computer and merging one person's knowledge into another's (transfer.py).

    Runs after check_knowledge, on its knowledge base (the "manager's"). Packages and the imported analysis go to a
    temporary folder outside the repository (transfer.py refuses the repository, _work included). Proves:
      - export: a knowledge package (file list, knowledge, shared notes and files, no database) and a full package
        (database and extracted files); a package inside the repository is refused;
      - import-package: a full package becomes a working analysis in a new folder, with the new project location,
        and its shared notes (same ids) and reference files land in "this computer's" shared folder (shared-kb-2);
        it gets its own knowledge-base id, and merging the original's package into it adds nothing; a non-empty
        folder and a knowledge package are refused;
      - merge, manager -> employee (the imported analysis with a fresh knowledge base of the employee's own, linked to
        shared-kb-3 whose note-1 is a different note): new facts added with their origin, the employee's duplicate
        fact gains the manager's sources, corrections and contradictions point at the right facts, the employee's
        own summary is kept and the manager's other one added, the employee's open question gets the manager's
        answer, preferences merged, shared notes merged (the clashing note-1 renumbered and the facts citing it
        re-pointed); merging the same package again, or the manager's analysis folder, adds nothing; merging an
        analysis folder into itself is refused; files are matched by id, path or fingerprint; kb.py's commands work.
    Returns True when every line passed.
    """
    import subprocess

    from analyzer import shared
    from analyzer.knowledge import Knowledge
    from analyzer.transfer import FileMatcher, TransferError, export_package, import_package, merge
    from analyzer.views import _link

    results: list[tuple[bool, str]] = []

    def expect(ok: bool, label: str) -> None:
        results.append((bool(ok), label))

    def refused(action, label: str) -> None:
        try:
            action()
            expect(False, label)
        except TransferError:
            expect(True, label)

    c3d = ROOT / "shared-kb"
    pkg_dir = Path(tempfile.mkdtemp(prefix="pa-transfer-"))
    kb = Knowledge(OUT)
    kbe = None
    try:
        # The manager's knowledge base: what check_knowledge left, linked back to the job, plus a summary, a rule and
        # a reference file in the job's shared files folder.
        shared.link(kb, "Elm Street Drainage", kb_dir=str(c3d))
        kb.add_summary("Misc\\readme.txt", "Readme for the job.")
        kb.add_preference("Manager rule: the 2019 folder is superseded.")
        standards = c3d / "projects" / "elm-street-drainage" / "Standards"
        standards.mkdir(parents=True, exist_ok=True)
        (standards / "layers.txt").write_text("C-STRM storm pipes", encoding="utf-8")
        manager_facts = kb.facts()
        manager_notes = json.loads((c3d / "projects" / "elm-street-drainage.json").read_text(encoding="utf-8"))["notes"]

        knowledge_zip, full_zip = pkg_dir / "manager.zip", pkg_dir / "full.zip"
        m = export_package(kb, knowledge_zip, by="Manager", note="handover")
        with zipfile.ZipFile(knowledge_zip) as z:
            names = set(z.namelist())
        expect(m["counts"]["facts"] == len(manager_facts) and m["shared_notes"] == len(manager_notes)
               and {"manifest.json", "inventory.json", "knowledge/facts.jsonl", "shared/project.json",
                    "shared/files/Standards/layers.txt"} <= names and "analysis.db" not in names,
               f"a knowledge package holds the knowledge, the file list and the shared notes ({m['size']:,} bytes)")
        export_package(kb, full_zip, full=True, by="Manager")
        with zipfile.ZipFile(full_zip) as z:
            names = set(z.namelist())
        expect("analysis.db" in names and any(n.startswith("files/") and n.endswith("content.txt") for n in names),
               "a full package also holds the database and the extracted files")
        refused(lambda: export_package(kb, Path(__file__).parent / "_work" / "x.zip"),
                "a package inside the analyzer's repository is refused")

        # On "another computer": the full package becomes a working analysis.
        dest = pkg_dir / "imported"
        shared2 = ROOT / "shared-kb-2"
        shutil.rmtree(shared2, ignore_errors=True)
        r = import_package(full_zip, dest, source=str(SRC), shared_dir=str(shared2))
        kbi = Knowledge(dest)
        try:
            config = kbi.project()["shared"]
            notes2 = json.loads((shared2 / "projects" / "elm-street-drainage.json").read_text(encoding="utf-8"))["notes"]
            expect(len(kbi.facts()) == len(manager_facts) and kbi.store.get_meta("source") == str(SRC.resolve())
                   and kbi.search("culvert"),
                   "an imported full package is a working analysis, pointed at the project folder on this computer")
            expect(kbi.identity() != kb.identity() and kbi.project()["imported"]["knowledge_id"] == kb.identity(),
                   "the imported knowledge base gets its own id (and remembers whose it was)")
            imported_again = merge(kbi, knowledge_zip)
            expect(not sum(n for k, n in imported_again.items() if k.endswith(" added")),
                   "merging the original's package into the imported copy finds everything already there")
            expect(Path(config["knowledge_dir"]) == shared2.resolve()
                   and [n["id"] for n in notes2] == [n["id"] for n in manager_notes]
                   and (shared2 / "projects" / "elm-street-drainage" / "Standards" / "layers.txt").exists(),
                   "its shared notes (same ids) and reference files go to this computer's shared folder")
        finally:
            kbi.close()
        refused(lambda: import_package(full_zip, dest), "importing into a folder that isn't empty is refused")
        refused(lambda: import_package(knowledge_zip, pkg_dir / "other"), "a knowledge package can't be imported (merge it)")

        # The employee: the same project with a knowledge base of their own, and a shared folder whose note-1 is a
        # different note from the manager's note-1.
        shutil.rmtree(dest / "knowledge")
        kbe = Knowledge(dest)
        kbe.init("Elm Street Drainage")
        shared3 = ROOT / "shared-kb-3"
        shutil.rmtree(shared3, ignore_errors=True)
        (shared3 / "projects").mkdir(parents=True)
        mine_note = {"id": "note-1", "note": "Employee's own Civil 3D note.", "added": "2026-10-24T09:00:00Z"}
        (shared3 / "projects" / "elm-street-drainage.json").write_text(
            json.dumps({"name": "Elm Street Drainage", "folders": [], "notes": [mine_note]}), encoding="utf-8")
        shared.link(kbe, kb_dir=str(shared3))
        _, e1 = kbe.add_fact("The culvert is upsized to 36-inch RCP.", ["Documents\\minutes.pdf"])
        kbe.add_summary("Documents\\minutes.docx", "Employee's own summary of the minutes.")
        kbe.add_question("What does Change order 4 cover?")
        kbe.add_preference("Employee rule.")

        counts = merge(kbe, knowledge_zip)
        facts = kbe.facts()
        by_text = {f["fact"]: f for f in facts}
        dup = next(f for f in facts if f["id"] == e1["id"])
        expect(counts.get("facts added") == len(manager_facts) - 1 and len(facts) == len(manager_facts)
               and by_text["The contractor is Acme Paving Inc."]["origin"]["by"] == "Manager",
               f"merging adds the manager's facts, marked as theirs ({counts.get('facts added')} added)")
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
        expect("Employee rule." in rules and rules["Manager rule: the 2019 folder is superseded."]["origin"]["by"] == "Manager",
               "preferences are merged, with where they came from")
        notes3 = json.loads((shared3 / "projects" / "elm-street-drainage.json").read_text(encoding="utf-8"))["notes"]
        hide = next((n for n in notes3 if n["note"].startswith("Point group Hide")), {})
        expect(notes3[0] == mine_note and hide.get("imported_from") == "Manager" and hide.get("id") != "note-1"
               and any(s["file"] == f"shared:civil3d:{hide.get('id')}" for f in facts for s in f["sources"]),
               f"shared notes are merged; a clashing note id is renumbered ({hide.get('id')}) and its facts re-pointed")

        again = merge(kbe, knowledge_zip)
        from_folder = merge(kbe, OUT, by="Manager")
        added = sum(n for c in (again, from_folder) for k, n in c.items() if k.endswith(" added"))
        expect(added == 0 and len(kbe.facts()) == len(manager_facts),
               "merging the same package again, or the manager's analysis folder, adds nothing")
        refused(lambda: merge(kbe, dest), "merging an analysis folder into itself is refused")
        expect(len(kbe.project()["merges"]) == 3, "every merge is recorded in project.json")

        # Matching files when the two analyses' ids differ (another folder layout): by path, else by content.
        pdf = kbe.store.query("SELECT sha256 FROM files WHERE path = ?", ("Documents\\minutes.pdf",))[0]["sha256"]
        fm = FileMatcher(kbe, {"zzz": {"path": "Documents\\minutes.docx"},
                               "yyy": {"path": "Elsewhere\\renamed.pdf", "sha256": pdf},
                               "xxx": {"path": "Gone.pdf", "sha256": "0" * 64}})
        by_sha = fm.match("yyy")
        expect(fm.match("zzz") == docx_id and by_sha
               and kbe.store.query("SELECT sha256 FROM files WHERE id = ?", (by_sha,))[0]["sha256"] == pdf
               and fm.match("xxx") is None,
               "files are matched by id, then path, then content fingerprint")
        missing = fm.source({"file": "xxx", "path": "Gone.pdf"}, {}, "Manager")
        expect(missing.get("missing_here") and _link(missing) == "Gone.pdf (not in this analysis)",
               "a source with no file here is kept and shown as not in this analysis")
    finally:
        kb.close()
        if kbe:
            kbe.close()

    # The command line, as a user runs it.
    status = subprocess.run([sys.executable, "-B", "kb.py", "status", "--out", str(pkg_dir / "imported")],
                            capture_output=True, text=True, cwd=Path(__file__).parent)
    expect(status.returncode == 0 and "merged" in status.stdout and "Manager" in status.stdout,
           "kb.py status lists the merges")
    cli = subprocess.run([sys.executable, "-B", "kb.py", "import-package", str(pkg_dir / "full.zip"),
                          "--out", str(pkg_dir / "imported")], capture_output=True, text=True, cwd=Path(__file__).parent)
    expect(cli.returncode == 1 and "isn't empty" in cli.stdout, "kb.py import-package reports a refusal as an error")
    shutil.rmtree(pkg_dir, ignore_errors=True)

    print(f"\n{'Result':6} Transfer and merge")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_intel() -> bool:
    """Phase 1 intelligence on the self-test output: entities and aliases, timeline, threads, versions, amounts.

    Proves (read-only, from the intel_* tables and <out>\\intel\\): John Smith, Robin Lee and Dana Ortiz are each one
    person whatever way they're written (build_connected); Acme Paving is tied to acmepaving.com; RFI 12, CO 4, MH-3,
    12+50, C-104 and the places are found in at least N files each, and no made-up "CO 2" appears; the timeline has
    the email, photo and in-document dates; the RFI 12 thread holds question, reply and forward in date order with
    its participants; the report versions are ordered v1, v2, v3, FINAL with v2's added text shown; the minutes in
    other formats are grouped as versions; amounts are normalized ($1.2M = 1200000.00); find('J. Smith') works; the
    intel report files exist. Returns True when every line passed.
    """
    from analyzer.intel import find
    from analyzer.store import Store

    store = Store(OUT / "analysis.db")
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
        dana = entity("person", "Dana Ortiz")
        expect(dana and "dortiz@acmepaving.com" in dana["aliases"], "Dana Ortiz is linked to her email address")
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
        expect({"John Smith", "Robin Lee", "Dana Ortiz"} <= set(participants),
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
            expect((OUT / "intel" / name).exists(), f"intel\\{name} is written")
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
    from analyzer.store import Store

    store = Store(OUT / "analysis.db")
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
        expect(main_story and "Dana Ortiz" in json.loads(main_story["people"]), "the story lists the people involved")

        checks = [dict(r) for r in store.query("SELECT * FROM intel_checks")]
        def has(kind, *words):
            """True when some check of this kind mentions every one of `words` in its title or detail."""
            return any(c["kind"] == kind and all(w in c["title"] + c["detail"] for w in words) for c in checks)
        expect(has("conflicting amounts", "CO 4", "12,500.00", "14,200.00") and
               any(c["severity"] == "high" and c["kind"] == "conflicting amounts" for c in checks),
               "two different amounts for CO 4 are flagged as needing attention")
        expect(has("no reply", "RFI 15"), "RFI 15, never answered, is flagged")
        expect(not has("no reply", "RFI 12"), "RFI 12, which was answered, isn't flagged")
        expect(has("missing document", "CO 4"), "CO 4, mentioned but with no document of its own, is flagged")
        expect(not has("missing document", "RFI 12"), "RFI 12, which has its own file, isn't flagged as missing")
        expect(has("date conflict", "IMG_0412.jpg", "2026-09-14", "2026-10-03"), "the photo showing a later date is flagged")
        expect(has("after final", "Drainage Report v3.txt", "Drainage Report FINAL.pdf"), "a version saved after FINAL is flagged")
        expect(has("quiet period", "2026-01-15"), "the long quiet period after the kickoff is flagged")

        for name in ("STORIES.md", "CHECKS.md", "graph.html", "timeline.html", "edges.csv", "stories.csv", "checks.csv"):
            expect((OUT / "intel" / name).exists(), f"intel\\{name} is written")
        for page, key in (("graph.html", "nodes"), ("timeline.html", "events")):
            html = (OUT / "intel" / page).read_text(encoding="utf-8")
            m = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)
            data = json.loads(m.group(1)) if m else {}
            expect(len(data.get(key, [])) > 5, f"{page} has its data embedded ({len(data.get(key, []))} {key})")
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
    from analyzer.store import Store

    store = Store(OUT / "analysis.db")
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
        roots = json.loads(store.get_meta("reference_roots", "[]"))
        expect(["p:\\jobs\\1234 elm st", "Project"] in roots,
               f"the original location P:\\Jobs\\1234 Elm St is worked out to be the Project folder ({roots})")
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
        relink = (OUT / "intel" / "relink_map.csv").read_text(encoding="utf-8-sig") if (OUT / "intel" / "relink_map.csv").exists() else ""
        expect("P:\\Jobs\\1234 Elm St\\Survey\\Field Notes 1012.txt,Project\\Survey\\Field Notes 1012.txt" in relink,
               "relink_map.csv maps each original path to its place in the folder")
        report = (OUT / "intel" / "REFERENCES.md").read_text(encoding="utf-8") if (OUT / "intel" / "REFERENCES.md").exists() else ""
        expect("Topo.dwg" in report and "Project\\CAD\\Topo.dwg" in report, "REFERENCES.md lists missing files and where they belong")
        expect("References between files" in (OUT / "REPORT.md").read_text(encoding="utf-8"), "REPORT.md summarizes the references")
        topo_refs = store.query("SELECT COUNT(*) n FROM refs WHERE normalized LIKE '%Topo.dwg'")[0]["n"]
        expect(topo_refs == 1, f"each reference is counted once, not again from the analyzer's own summary ({topo_refs})")

        # The user names the original folder, but it landed one level down (in Project\): the files' evidence wins.
        from analyzer.references import Resolver

        resolver = Resolver(store, store.get_meta("source"), ["P:\\Jobs\\1234 Elm St"])
        summary = resolver.run()
        c104 = store.query("SELECT expected_path FROM refs WHERE normalized LIKE '%C-104.dwg'")[0]["expected_path"]
        expect(("p:\\jobs\\1234 elm st", "Project") in summary["roots"] and c104 == "Project\\CAD\\Sheets\\C-104.dwg",
               f"a stated original folder is placed where the files show it landed ({c104})")
    finally:
        store.close()

    print(f"\n{'Result':6} References in copied files")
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
    from analyzer.intel import _sketch, base_name, version_rank
    from analyzer.pipeline import numbered

    sample = "one two three four five six seven eight nine ten eleven twelve"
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
        (version_rank("Report_final.pdf") == (3, 0) and base_name("Plan_2026-01-05_draft.pdf") == "plan",
         "underscores don't hide 'final', 'draft' or a date"),
        # The smallest fingerprint of this sample is the same number on every run and every computer.
        (min(_sketch(sample)) == 1695958785149, "version fingerprints are the same on every run"),
        (decode_text("Café ñandú".encode("utf-8")[:-1]) == "Café ñand", "a UTF-8 text cut mid-character stays UTF-8"),
        (numbered("image001.png", 2) == "image001 (2).png", "same-named attachments are numbered"),
    ]
    print(f"\n{'Result':6} Detectors and helpers")
    for ok, label in cases:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in cases)


def main() -> int:
    """Build the test folder, run the same steps as `analyze.py run` on it, run every check group, then (if present)
    the Outlook samples. Returns 0 when everything passed, else 1."""
    print("Building test files...")
    build()
    setup_logging(OUT)
    runner = Runner(SRC, OUT, workers=4)
    from argparse import Namespace

    from analyze import ask_copy_status, resolve_references
    from analyzer.intel import Intel

    # No --original / --not-a-copy, as a user who doesn't say: when stdin isn't a console (an automated run) nobody is
    # asked and the folder is "assumed to be a copy". Run from an interactive console, the question IS asked.
    ask_copy_status(runner.store, Namespace(original=None, not_a_copy=False))  # unattended: assumed a copy
    runner.run()
    resolve_references(runner.store, OUT)
    Intel(runner.store, OUT).build()
    write_inventory(runner.store, OUT)
    print(write_report(runner.store, OUT))
    runner.store.close()
    # `&=` rather than `and`, so every group runs (and prints its table) even after one fails.
    passed = check()
    passed &= check_detectors()
    passed &= check_intel()
    passed &= check_insights()
    passed &= check_references()
    passed &= check_knowledge()
    passed &= check_transfer()  # after check_knowledge: it uses that knowledge base as the manager's

    if OUTLOOK_SRC.exists():
        print(f"\nOutlook samples found in {OUTLOOK_SRC}; testing them too.")
        shutil.rmtree(long_path(OUTLOOK_OUT), ignore_errors=True)
        setup_logging(OUTLOOK_OUT)
        # Extraction only (no references, connections or knowledge checks for these samples).
        runner = Runner(OUTLOOK_SRC, OUTLOOK_OUT, workers=4)
        runner.run()
        runner.store.close()
        passed &= check(OUTLOOK_OUT, OUTLOOK_EXPECT, copies=False)
    else:
        print(f"\n(Outlook samples not found in {OUTLOOK_SRC}; skipped. See README.)")
    print("\nALL PASSED" if passed else "\nSOME CHECKS FAILED")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
