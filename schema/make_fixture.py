"""Build schema/fixture.db: a small project database of a made-up job, for testing every suite tool's database code.

    python schema/make_fixture.py

Everything in it is invented ("Elm Street Drainage", John Smith, MH-3, sheet C-104): no real job data. The result is
the same on every run (fixed ids and times), so a changed fixture in Git always means a changed schema or content.

What it holds, so tests can check each read action of docs/suite-knowledge.md:
    files     a Word document, a 3-page PDF, a drawing, an email with an attachment inside it, a photo, a LandXML file,
              a point file, a duplicate and a failed file
    text      every readable file, compressed in blocks; the PDF in 3 parts (p.1-p.3), the drawing per layout
    props     title-block fields of C-104, the photo's date and camera, LandXML alignment details
    refs      the drawing's xref to the original location (found in the copy) and a missing image
    intel     people (John Smith alias J. Smith), structure MH-3, sheet C-104, RFI 12, events, a 'high' check, a story
    facts     analyzer facts (a key fact, a correction), a Civil 3D note, a TBC note and a retired TBC note
    the rest  summaries, an open and an answered question, a rule, linked folders of Civil 3D and TBC
Also writes schema/fixture-practices.json (two practices) for practices.json tests.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from analyzer import projectdb  # noqa: E402

HERE = Path(__file__).resolve().parent
T = "2026-10-20T12:00:00.000Z"  # every time in the fixture


def fid(n: int) -> str:
    """Fixed 16-hex file ids: 0000000000000001 ..."""
    return f"{n:016x}"


FILES = [
    # id, root, parent, depth, path, kind, size, status, reader, summary, doc_date, author, error
    (1, 1, None, 0, "Documents\\minutes.docx", "word", 18000, "done", "pandoc", "2 paragraphs", "2026-10-03", "J. Smith", None),
    (2, 2, None, 0, "Documents\\specs.pdf", "pdf", 240000, "done", "pdfplumber", "3 pages", "2026-09-01", "Acme Engineering", None),
    (3, 3, None, 0, "Drawings\\C-104.dwg", "cad", 980000, "done", "ezdxf", "2 layouts, 14 layers", "2026-10-10", None, None),
    (4, 4, None, 0, "Email\\RFI 12.msg", "email", 52000, "done", "extract-msg", "From John Smith, 1 attachment", "2026-10-05", "John Smith", None),
    (5, 4, 4, 1, "Email\\RFI 12.msg::sketch.pdf", "pdf", 31000, "done", "pdfplumber", "1 page", "2026-10-05", None, None),
    (6, 6, None, 0, "Photos\\IMG_0412.jpg", "image", 2400000, "done", "pillow", "4032x3024, taken 2026-09-14", "2026-09-14", None, None),
    (7, 7, None, 0, "Survey\\EG.xml", "landxml", 120000, "done", "landxml", "1 alignment, 1 surface", "2026-08-20", None, None),
    (8, 8, None, 0, "Survey\\points.csv", "points", 4000, "done", "points", "5 points (PNEZD)", None, None, None),
    (9, 9, None, 0, "Documents\\minutes copy.docx", "word", 18000, "duplicate", None, None, None, None, None),
    (10, 10, None, 0, "Misc\\damaged.xlsx", "excel", 900, "failed", None, None, None, None, "not a valid workbook"),
    # The user's own reference document for the job, from its User Knowledge folder (docs/suite-knowledge.md)
    (11, 11, None, 0, "<user knowledge>\\Guidelines\\Proposal guide.pdf", "pdf", 2048, "done", "pdfplumber", "2 pages",
     None, None, None),
]
# files.mtime of the user-knowledge document, as the analyzer writes it; the MCPs' tests give their test file this time
# and size, so it counts as read by the analyzer
USER_DOC_MTIME = "2026-10-20T12:00:00+00:00"

TEXT = {
    1: [(None, "# Drainage design review\n\nMeeting minutes, 2026-10-03. Attendees: John Smith (J. Smith), Robin Lee.\n\n"
               "- Decision: upsize the culvert at MH-3 to 36 inch RCP.\n- Robin Lee to issue RFI 12 on the outfall.")],
    2: [("p.1", "# Section 33 41 00 Storm drainage\n\nPipe: reinforced concrete, ASTM C76 Class III."),
        ("p.2", "Minimum cover 2 ft. Structures MH-3 and CB-12 per detail 4/C-501."),
        ("p.3", "| Item | Size | Material |\n|---|---|---|\n| Culvert | 36 in | RCP |\n| Lateral | 12 in | HDPE |")],
    3: [("Layout C-104", "SHEET C-104 STORM PLAN AND PROFILE\nMH-3 RIM 712.40 INV 704.15\nSTA 12+50 36\" RCP"),
        ("Model", "MATCH LINE STA 15+00\nEXISTING 24\" CMP TO BE REMOVED")],
    4: [(None, "From: John Smith\nTo: Robin Lee\nDate: 2026-10-05\nSubject: RFI 12 outfall elevation\n\n"
               "Please confirm the outfall invert at FES-1. See attached sketch.")],
    5: [(None, "Sketch: outfall at FES-1, invert 702.80, riprap apron 10 ft.")],
    6: [(None, "Photo taken 2026-09-14. Camera: Apple iPhone 15. Writing in the picture: MH-3")],
    7: [(None, "# LandXML: Elm Street\n\nAlignment ST-1: 12+00 to 18+75 (675.00 ft).\nSurface EG: 1,204 points, "
               "elevations 698.2 to 715.9 ft.")],
    8: [(None, "| Point | N | E | Z | Code |\n|---|---|---|---|---|\n| 101 | 5000.00 | 2000.00 | 712.40 | MH |\n"
               "| 102 | 5010.00 | 2025.00 | 711.90 | CB |")],
    11: [("p.1", "# Proposal guide\n\nEvery proposal for county work shows two alternatives, each with a cost estimate."),
         ("p.2", "Keep a 20 ft setback from the right of way. Scanned appendix: OCR by the analyzer.")],
}

PROPS = [
    (1, "doc.author", "J. Smith"), (1, "doc.title", "Drainage design review"),
    (3, "title_block.sheet", "C-104"), (3, "title_block.title", "STORM PLAN AND PROFILE"),
    (3, "title_block.date", "2026-10-10"), (3, "title_block.revision", "2"),
    (3, "cad.civil3d_objects", "alignments 1, pipe networks 1"),
    (6, "photo.taken", "2026-09-14T10:22:00"), (6, "photo.camera", "Apple iPhone 15"),
    (7, "landxml.units", "USSurveyFoot"), (7, "landxml.alignment.ST-1", "12+00 to 18+75, 675.00 ft"),
]

REFS = [
    (3, 3, "xref", "P:\\Jobs\\1234 Elm St\\CAD\\Topo.dwg", "P:\\Jobs\\1234 Elm St\\CAD\\Topo.dwg", "TOPO",
     "found", "Drawings\\Topo.dwg", None, None, "original location", None),
    (3, 3, "linked image", "P:\\Jobs\\1234 Elm St\\Images\\aerial.jpg", "P:\\Jobs\\1234 Elm St\\Images\\aerial.jpg",
     "AERIAL", "missing", None, None, "Images\\aerial.jpg", "original location", None),
]

ENTITIES = [
    ("person:john-smith", "person", "John Smith", ["J. Smith"], [1, 4], "2026-10-03", "2026-10-05"),
    ("person:robin-lee", "person", "Robin Lee", [], [1, 4], "2026-10-03", "2026-10-05"),
    ("structure:mh-3", "structure", "MH-3", [], [1, 2, 3, 6], "2026-09-14", "2026-10-10"),
    ("sheet:c-104", "sheet", "C-104", [], [3], "2026-10-10", "2026-10-10"),
    ("doc:rfi-12", "doc", "RFI 12", [], [1, 4], "2026-10-03", "2026-10-05"),
]

FACTS = [
    # id, fact, topics, date, key, supersedes, conflicts, sources, tool, retired
    ("fact-1", "The culvert at MH-3 is upsized to 36-inch RCP.", ["culvert", "structure:MH-3"], "2026-10-03", 1,
     None, [], [{"file": fid(1), "path": "Documents\\minutes.docx"}], "project-analyzer", None),
    ("fact-2", "The contractor is Acme Paving.", ["org:Acme Paving"], None, 0, None, [],
     [{"file": fid(2), "path": "Documents\\specs.pdf", "where": "p.1"}], "project-analyzer", None),
    ("fact-3", "The contractor is Acme Paving Inc.", ["org:Acme Paving"], None, 1, "fact-2", [],
     [{"file": fid(2), "path": "Documents\\specs.pdf", "where": "p.1"}], "project-analyzer", None),
    ("fact-4", "Storm pipes in this drawing are on layer C-STRM.", ["layers"], None, 0, None, [],
     [{"file": "drawing:C:\\Jobs\\Elm Street\\Drawings\\C-104.dwg", "path": "C-104.dwg"}], "civil3d", None),
    ("fact-5", "The TBC project uses the NAD83 Illinois East zone.", ["coordinate system"], None, 1, None, [],
     [{"file": "tbc:C:\\Jobs\\Elm Street\\TBC\\Elm.vce", "path": "Elm.vce"}], "tbc", None),
    ("fact-6", "Point 101 is a temporary benchmark.", ["survey"], None, 0, None, [],
     [{"file": "user", "path": "said by the user"}], "tbc", T),
]


def build(path: Path) -> None:
    """Write the made-up job's project database to `path` (see the module docstring for what it holds), replacing
    any earlier file and its -wal and -shm files. Ends in DELETE journal mode and vacuumed, so it is one
    self-contained file, the same on every run."""
    for p in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
        p.unlink(missing_ok=True)
    db = projectdb.connect(path, "Elm Street Drainage")
    with db:
        for key, value in {"project_id": "e1e5d0c0ffee", "created": T, "source_root": "C:\\Jobs\\Elm Street",
                           "copy_status": "copy of P:\\Jobs\\1234 Elm St",
                           "original_roots": json.dumps(["P:\\Jobs\\1234 Elm St"]),
                           "reference_roots": json.dumps([{"original": "p:\\jobs\\1234 elm st", "in_copy": ""}]),
                           "last_run_finished": T, "source_unchanged": "yes", "user_knowledge_read": T}.items():
            projectdb._set_meta(db, key, value)
        for n, root, parent, depth, path_, kind, size, status, reader, summary, doc_date, author, error in FILES:
            name = path_.split("::")[-1].split("\\")[-1]
            db.execute("INSERT INTO files(id, root_id, parent_id, depth, path, name, ext, kind, size, mtime, sha256, "
                       "status, duplicate_of, reader, summary, doc_date, author, error, finished) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (fid(n), fid(root), fid(parent) if parent else None, depth, path_, name,
                        "." + name.rsplit(".", 1)[-1].lower(), kind, size, USER_DOC_MTIME if n == 11 else T,
                        f"{n:064x}" if n != 9 else f"{1:064x}",
                        status, fid(1) if n == 9 else None, reader, summary, doc_date, author, error, T))
        for n, parts in TEXT.items():
            chars = projectdb.put_text(db, fid(n), parts)
            db.execute("UPDATE files SET chars = ? WHERE id = ?", (chars, fid(n)))
        db.executemany("INSERT INTO props VALUES (?, ?, ?)", [(fid(n), k, v) for n, k, v in PROPS])
        # (Topo.dwg itself isn't in the fixture's file list, so the found xref has no target_id.)
        db.executemany("INSERT INTO refs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       [(fid(a), fid(b), *rest) for a, b, *rest in REFS])
        for eid, etype, name, aliases, files, first, last in ENTITIES:
            db.execute("INSERT INTO intel_entities VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (eid, etype, name, json.dumps(aliases), len(files), len(files) * 2, first, last, "[]"))
            db.executemany("INSERT INTO intel_entity_files VALUES (?, ?, ?)", [(eid, fid(f), 2) for f in files])
            db.executemany("INSERT INTO intel_mentions VALUES (?, ?, ?, ?, ?, ?)",
                           [(fid(f), etype, name, name, None, f"... {name} ...") for f in files])
        db.executemany("INSERT INTO intel_events VALUES (?, ?, ?, ?, ?, ?, ?)", [
            ("2026-09-14", "day", "photo", "high", "Photo IMG_0412.jpg taken", fid(6), None),
            ("2026-10-03", "day", "meeting", "high", "Drainage design review", fid(1), None),
            ("2026-10-05", "day", "email", "high", "RFI 12 outfall elevation (John Smith to Robin Lee)", fid(4), None),
            ("2026-10-10", "day", "drawing", "medium", "C-104 revision 2", fid(3), "title block"),
        ])
        db.execute("INSERT INTO intel_threads VALUES (?, ?, ?, ?, ?, ?)",
                   ("t-1", "RFI 12 outfall elevation", "2026-10-05", "2026-10-05", 1, json.dumps(["John Smith", "Robin Lee"])))
        db.execute("INSERT INTO intel_thread_messages VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   ("t-1", 1, fid(4), "2026-10-05", "John Smith", json.dumps(["Robin Lee"]), "RFI 12 outfall elevation",
                    "Please confirm the outfall invert at FES-1."))
        db.execute("INSERT INTO intel_checks VALUES (?, ?, ?, ?, ?, ?, ?)",
                   ("check-1", "high", "missing file", "Image AERIAL of C-104.dwg is missing",
                    "Expected at Images\\aerial.jpg", json.dumps([]), json.dumps([fid(3)])))
        db.execute("INSERT INTO intel_checks VALUES (?, ?, ?, ?, ?, ?, ?)",
                   ("check-2", "medium", "no reply", "RFI 12 has no reply", "Asked 2026-10-05", json.dumps(["RFI 12"]),
                    json.dumps([fid(4)])))
        db.execute("INSERT INTO intel_stories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   ("story-1", "RFI 12", "doc:rfi-12", json.dumps(["RFI 12"]), "2026-10-03", "2026-10-05", 2,
                    json.dumps(["John Smith", "Robin Lee"]), json.dumps([])))
        db.executemany("INSERT INTO intel_story_steps VALUES (?, ?, ?, ?, ?, ?, ?)", [
            ("story-1", 1, "2026-10-03", fid(1), "meeting", "Robin Lee", "To issue RFI 12 on the outfall"),
            ("story-1", 2, "2026-10-05", fid(4), "email", "John Smith", "Asks for the outfall invert at FES-1"),
        ])
        db.execute("INSERT INTO intel_edges VALUES (?, ?, ?, ?, ?, ?, ?)",
                   ("person:john-smith", "person:robin-lee", "emailed", 1, "2026-10-05", "2026-10-05",
                    json.dumps([fid(4)])))
        for fact_id, text, topics, date, key, sup, conflicts, sources, tool, retired in FACTS:
            db.execute("INSERT INTO facts(id, fact, topics, date, key, supersedes, conflicts_with, sources, tool, "
                       "added, retired) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (fact_id, text, json.dumps(topics), date, key, sup, json.dumps(conflicts), json.dumps(sources),
                        tool, T, retired))
        db.execute("INSERT INTO summaries(file_id, summary, people, tool, added) VALUES (?, ?, ?, ?, ?)",
                   (fid(1), "Design review minutes: culvert at MH-3 upsized to 36-inch RCP; RFI 12 to be issued.",
                    json.dumps(["John Smith", "Robin Lee"]), "project-analyzer", T))
        db.execute("INSERT INTO questions(id, question, tool, added) VALUES ('q-1', ?, 'project-analyzer', ?)",
                   ("What is the outfall invert at FES-1?", T))
        db.execute("INSERT INTO questions(id, question, status, answer, answered, answered_by, tool, added) "
                   "VALUES ('q-2', ?, 'answered', ?, ?, 'civil3d', 'project-analyzer', ?)",
                   ("Which layer holds storm pipes?", "C-STRM", T, T))
        db.execute("INSERT INTO rules(id, rule, tool, added) VALUES ('rule-1', ?, 'project-analyzer', ?)",
                   ("The 2019 folder holds superseded drafts.", T))
        db.executemany("INSERT INTO folders VALUES (?, ?, ?)", [
            ("C:\\Jobs\\Elm Street\\Drawings", "civil3d", T), ("C:\\Jobs\\Elm Street\\TBC", "tbc", T)])
        db.execute("INSERT INTO log VALUES (?, 'info', 'Run finished: 10 files', NULL)", (T,))
    db.execute("PRAGMA journal_mode = DELETE")  # one self-contained file
    db.execute("VACUUM")
    db.close()


def main() -> None:
    """Build schema/fixture.db and schema/fixture-practices.json, and say so."""
    build(HERE / "fixture.db")
    practices = {"practices": [
        {"id": "practice-1", "practice": "Storm pipe minimum slope is 0.5%.", "topics": ["storm", "slope"],
         "source": "civil3d", "added": T},
        {"id": "practice-2", "practice": "Label structures MH-n, CB-n, FES-n.", "topics": ["labels"],
         "source": "tbc", "added": T},
    ]}
    (HERE / "fixture-practices.json").write_text(json.dumps(practices, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"Wrote {HERE / 'fixture.db'} and fixture-practices.json")


if __name__ == "__main__":
    main()
