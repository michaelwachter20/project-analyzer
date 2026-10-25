"""Build a folder with one of every kind of file (and the awkward cases), run the analyzer on it, check the results.

    python selftest.py            builds _work/selftest/source, writes _work/selftest/out, prints a pass/fail table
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

ROOT = Path(__file__).parent / "_work" / "selftest"
SRC = ROOT / "source"
OUT = ROOT / "out"

MINUTES = ["Meeting minutes: drainage design review, Oct 3 2026. Attendees: J. Smith (PE), R. Lee.",
           "Decision: upsize culvert to 36 inch RCP."]


def word_doc(folder: Path, stem: str, lines: list[str], formats: list[str]) -> None:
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
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Date"], msg["Subject"] = sender, to, when, subject
    if message_id:
        msg["Message-ID"] = message_id
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    msg.set_content(body)
    return msg.as_bytes()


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
    labels, and one person written several ways (J. Smith, John Smith, jsmith@example.com)."""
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
    os.utime(reports / "Drainage Report FINAL.pdf", (_dt(2026, 11, 3).timestamp(),) * 2)
    os.utime(v3, (_dt(2026, 11, 20).timestamp(),) * 2)

    commands = []
    for i, text in enumerate(("SHEET C-104", "MH-3 RIM 101.50 STA 12+50", "STORM SEWER PLAN - ELM STREET")):
        commands += ["--cmd", "text " + json.dumps({"at": [0, i * 10], "text": text, "height": 2.5})]
    tools.run("cadcraft", ["run", *commands, "--save", str(cad_dir / "storm plan.dxf")])


def build_copied(project: Path) -> None:
    """A project copied from somewhere else, whose files still point at the original locations: xrefs saved with the
    original folder's full path (that folder is then deleted, as on a copied drive), paths on a P: drive in an email,
    a Word link to file:///P:/..., a relative link, a server path in a data shortcut, paths inside a binary sheet set,
    a plot style (a program file, ignored), and a name that matches two files."""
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
    sheet_set = b"AcSmSheetSet\x00\x01\x02" + "P:\\Jobs\\1234 Elm St\\CAD\\Site.dwg".encode("utf-16-le") + b"\x00\x00\x07" \
        + "P:\\Jobs\\1234 Elm St\\CAD\\Sheets\\C-104.dwg".encode("utf-16-le") + b"\x00\x00" + bytes(range(256))
    (project / "Sheets.dst").write_bytes(sheet_set)


def build() -> None:
    shutil.rmtree(long_path(ROOT), ignore_errors=True)
    for folder in ("Documents", "Drawings", "Email", "Photos", "Archives", "Misc"):
        (SRC / folder).mkdir(parents=True)
    docs, cad, mailf, photos, arch, misc = (SRC / f for f in ("Documents", "Drawings", "Email", "Photos", "Archives", "Misc"))

    word_doc(docs, "minutes", MINUTES, [".docx", ".pdf", ".rtf", ".odt"])
    shutil.copy(docs / "minutes.pdf", misc / "minutes copy.pdf")  # duplicate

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
    exif[271], exif[272] = "Apple", "iPhone 15"
    exif.get_ifd(0x8769)[36867] = "2026:09:14 10:22:00"
    img.save(photos / "IMG_0412.jpg", exif=exif)
    Image.new("RGB", (32, 32), "red").save(photos / "icon.png")

    # A scanned PDF: an image-only page.
    tools.run("pdfcraft", ["batch", str(ROOT / "page.png"), "--steps", "convert", "--out-dir", str(ROOT / "scan")])
    shutil.move(str(ROOT / "scan" / "page.pdf"), docs / "scanned letter.pdf")

    # Email: an .eml with a PDF attachment, and an mbox with two messages.
    pdf_bytes = (docs / "minutes.pdf").read_bytes()
    (mailf / "RE culvert.eml").write_bytes(eml_bytes("RE: culvert size", "Agreed, 36 inch. See minutes attached.",
                                                     ("minutes.pdf", pdf_bytes)))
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
    tools.run("7z", ["a", str(arch / "secret.7z"), str(docs / "points.csv"), "-psecret", "-mhe=on", "-bd"])

    # Text and odd cases.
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

    # A path longer than Windows' old 260-character limit.
    deep = SRC / "Misc" / ("Very long folder name for testing paths " * 2).strip() / ("Another long nested folder name " * 3).strip()
    target = Path(long_path(deep))
    target.mkdir(parents=True)
    (target / "long path file with a long name too.txt").write_text("Found the file with the very long path.")
    shutil.rmtree(ROOT / "scan", ignore_errors=True)
    (ROOT / "page.png").unlink()
    build_connected(SRC / "Project")
    build_copied(SRC / "Project")


# (path fragment, expected status, text that must appear in content.txt or None)
EXPECT = [
    ("Documents\\minutes.docx", "done", "culvert"),
    ("Documents\\minutes.pdf", "done", "culvert"),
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
    for group in (("minutes.pdf",), ("bracket.dxf",), ("minutes.docx",)) if copies else ():
        statuses = [r["status"] for p, r in rows.items() if p.endswith(group[0]) and "~$" not in p]
        good = "done" in statuses and set(statuses) <= {"done", "duplicate"}
        ok_all &= good
        print(f"{'ok' if good else 'FAIL':6} {'copies':10} {'1+ done':10} every copy of {group[0]}: {statuses}")
    runner_store.close()
    return ok_all


def check_knowledge() -> bool:
    """Step 2 on the self-test's output: summaries, facts, corrections, contradictions, questions, views."""
    from analyzer.knowledge import Knowledge, KnowledgeError
    from analyzer.views import build_views

    results: list[tuple[bool, str]] = []

    def expect(ok: bool, label: str) -> None:
        results.append((bool(ok), label))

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

        c3d = ROOT / "shared-kb"
        shutil.rmtree(c3d, ignore_errors=True)
        project_json = c3d / "projects" / "elm-street-drainage.json"
        project_json.parent.mkdir(parents=True)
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
        expect(not any("C-STRM" in n["note"] and n["id"] != "note-9" for n in data["notes"]),
               "facts that came from the shared project aren't sent back as duplicates")
        index = (kb.dir / "INDEX.md").read_text(encoding="utf-8")
        expect("*Civil 3D project note note-1*" in index and "*TBC project note note-2*" in index,
               "reports show which tool each shared note came from")
    finally:
        kb.close()

    print(f"\n{'Result':6} Knowledge base")
    for ok, label in results:
        print(f"{'ok' if ok else 'FAIL':6} {label}")
    return all(ok for ok, _ in results)


def check_intel() -> bool:
    """Phase 1 intelligence on the self-test output: entities and aliases, timeline, threads, versions, amounts."""
    from analyzer.intel import find
    from analyzer.store import Store

    store = Store(OUT / "analysis.db")
    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    def entity(kind: str, name: str):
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
    """Phase 2 on the self-test output: connections, story lines, checks, and the interactive pages."""
    from analyzer.store import Store

    store = Store(OUT / "analysis.db")
    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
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
    """References in copied files: found relative to the top folder, or reported missing with where they should be."""
    from analyzer.store import Store

    store = Store(OUT / "analysis.db")
    results: list[tuple[bool, str]] = []

    def expect(ok, label: str) -> None:
        results.append((bool(ok), label))

    def ref(file_end: str, contains: str) -> dict | None:
        rows = store.query("SELECT r.*, f.path AS file_path FROM refs r JOIN files f ON f.id = r.file_id")
        return next((dict(r) for r in rows if r["file_path"].endswith(file_end) and contains.lower() in r["normalized"].lower()), None)

    try:
        expect("copy" in (store.get_meta("copy_status") or ""), f"the folder is treated as a copy ({store.get_meta('copy_status')})")
        roots = json.loads(store.get_meta("reference_roots", "[]"))
        expect(["p:\\jobs\\1234 elm st", "Project"] in roots,
               f"the original location P:\\Jobs\\1234 Elm St is worked out to be the Project folder ({roots})")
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


def main() -> int:
    print("Building test files...")
    build()
    setup_logging(OUT)
    runner = Runner(SRC, OUT, workers=4)
    from argparse import Namespace

    from analyze import ask_copy_status, resolve_references
    from analyzer.intel import Intel

    ask_copy_status(runner.store, Namespace(original=None, not_a_copy=False))  # no one to ask: assumed a copy
    runner.run()
    resolve_references(runner.store, OUT)
    Intel(runner.store, OUT).build()
    write_inventory(runner.store, OUT)
    print(write_report(runner.store, OUT))
    runner.store.close()
    passed = check()
    passed &= check_intel()
    passed &= check_insights()
    passed &= check_references()
    passed &= check_knowledge()

    if OUTLOOK_SRC.exists():
        print(f"\nOutlook samples found in {OUTLOOK_SRC}; testing them too.")
        shutil.rmtree(long_path(OUTLOOK_OUT), ignore_errors=True)
        setup_logging(OUTLOOK_OUT)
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
