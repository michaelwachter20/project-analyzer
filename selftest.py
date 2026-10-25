"""Build a folder with one of every kind of file (and the awkward cases), run the analyzer on it, check the results.

    python selftest.py            builds _work/selftest/source, writes _work/selftest/out, prints a pass/fail table
"""

from __future__ import annotations

import io
import json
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


def main() -> int:
    print("Building test files...")
    build()
    setup_logging(OUT)
    runner = Runner(SRC, OUT, workers=4)
    runner.run()
    write_inventory(runner.store, OUT)
    print(write_report(runner.store, OUT))
    runner.store.close()
    passed = check()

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
