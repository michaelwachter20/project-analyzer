"""References from one file to another, and where those files really are in the folder being analysed.

The folder being analysed is usually a copy of a project that lived somewhere else (another drive, a server share).
Its files don't know that: a drawing's xrefs, a spreadsheet's external links, a document's hyperlinks and paths typed
into emails still point at the original location (P:\\Jobs\\1234\\CAD\\Base.dwg). This module

  1. collects those references while each file is extracted (pipeline.py calls the finders below), and
  2. resolves every one to a path relative to the top folder being analysed: through the original location the user
     gave, through original locations it works out itself (when P:\\Jobs\\1234\\CAD\\Base.dwg turns up in the copy as
     CAD\\Base.dwg, then P:\\Jobs\\1234 is this folder), by matching the end of the path, or by file name;
  3. reports what it couldn't find, so the user can be told.

The files themselves are never changed (the source is read-only); the corrected paths are in the analysis output:
REFERENCES.md, references.csv and relink_map.csv, written on request (`kb.py report`).

Where it sits
-------------
Collecting (during `analyze.py run`, from pipeline.py):
    - `ooxml_links(file)` for Word/Excel/PowerPoint/Visio files -> kinds 'hyperlink', 'linked workbook',
      'linked image', 'linked object', 'template', 'link';
    - `find_paths(text)` on every section of extracted text (not the analyzer's own generated sections) and on every
      mailbox message -> kind 'path in text';
    - `binary_paths(file)` for files no tool reads (sheet sets .dst, shortcuts, unknown types) -> 'path inside file';
    - drawings' xrefs and underlays come from extract.py / dxftext.py -> 'xref', 'linked image', '... underlay'.
  pipeline.py normalizes each one with `to_windows` and stores it in the `refs` table (store.py): file_id, root_id,
  kind, raw (as written), normalized (Windows form), location (xref name, section title...).
Resolving (after a complete run, and on `analyze.py references` / `analyze.py intel`): `resolve_all` ->
  `Resolver.run` fills in refs.status, target_path, target_id, expected_path, method, candidates, and saves the
  original locations it used in the meta table as 'reference_roots'.
Reporting: `write_reports` writes the three files; `missing_targets` feeds analyze.py's console summary,
  report.py's REPORT.md section and insights.py's 'missing file' checks. The other suite tools read the results
  straight from the database (refs, meta 'reference_roots'; docs/suite-knowledge.md, "Copied job folders"): Civil 3D
  MCP's and TBC MCP's `locate` translate a path written in a file this way. (shared.py, which once copied them out,
  is gone.)

Statuses (refs.status)
----------------------
    found          found in the folder (method says how)
    found by name  only the file name matched, at a different place than written; worth checking
    ambiguous      several files match; `candidates` lists up to 10
    missing        not in the folder; `expected_path` says where it should be, when that can be worked out
    support        a program / system / per-user support file (fonts, plot styles...), not a project file; ignored
    ignored        nothing usable (empty path, or a picture embedded in an email: "cid:image001.png@...")

How a reference is resolved (`Resolver.resolve`, first match wins)
-----------------------------------------------------------------
    1. relative path (..\\Survey\\x.txt): joined to the referencing file's folder;
    2. absolute path already inside the analysed folder: made relative;
    3. absolute path under an original location (the user's, or one learned from the files): translated to the
       folder it landed in inside the copy;
    4. the longest path ending (at least folder + file name) that matches exactly one file -> found;
       several -> ambiguous, unless they are really one file (Resolver._one_of: identical copies, or only one of
       them outside a backup/old folder) -> found;
    5. the file name alone: one match -> found by name (only when no expected location is known, or the folder it
       would be in isn't in the copy at all, as with a ProjectWise working folder that was never copied); several ->
       ambiguous (or found by name when they are really one file, as in step 4);
    6. otherwise missing; a "weak" original location (seen once) may still say where it should be.

Learning original locations (`Resolver.learn_roots`): every absolute reference whose ending (2+ parts) matches exactly
one file in the copy is a vote for "original prefix <-> folder in the copy" (P:\\Jobs\\1234 <-> Project). Two or more
votes make it a learned original location; one vote makes it a weak one, used only for expected locations. A
user-given original folder always counts, and is placed where the votes show it landed (often one level down).

Known limits
------------
- Only files directly in the analysed folder (depth 0) can be targets; a file inside a zip or email can't.
- In text, a path runs to the LAST thing that looks like a file extension on the same line within the final folder
  level, so "C:\\a\\b.txt or c.pdf" is read as one path ending "b.txt or c.pdf" (names may contain spaces).
- Relative references are grouped by their written form in relink_map.csv and in the missing list, so the same
  '..\\x.dwg' written in files in two different folders shares one row (the first one's result).
- Original locations are tried in order (user's first, then by votes) and the first prefix that matches is used,
  not the longest.
- The path-ending index keeps at most 50 files per ending, so "N files have this name" stops at 50.

How to extend
-------------
- A new reference kind from an extractor: call job.add_ref(kind, raw, where) in extract.py (pipeline.py stores and
  normalizes it). If a missing target of that kind means the referencing file is incomplete (like an xref), add the
  kind to `structural` in insights.py so its 'missing file' check is 'high'.
- A new program/support location or extension to ignore: add to SUPPORT_DIRS / SUPPORT_EXTS.
- A new way to find a target: add a step in `Resolver.resolve` returning `found(...)` with its own method text, and a
  case in selftest.py's check_references.
"""

from __future__ import annotations

import csv
import json
import logging
import ntpath
import re
import urllib.parse
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from . import projectdb
from .links import Linker
from .store import Store, now

log = logging.getLogger("analyzer")

# Office Open XML formats (zip packages with .rels relationship files) that `ooxml_links` can read; pipeline.py only
# calls it for these extensions. The old binary .doc/.xls aren't zips and aren't scanned for links.
OOXML_EXTS = {".docx", ".docm", ".dotx", ".dotm", ".xlsx", ".xlsm", ".xltx", ".xltm", ".pptx", ".pptm", ".ppsx",
              ".potx", ".vsdx", ".vsdm"}
# Program, system and per-user support files (fonts, plot styles, plotter configs...) aren't project files.
# Compared with the last extension (ntpath.splitext).
SUPPORT_EXTS = {".shx", ".ttf", ".otf", ".ctb", ".stb", ".pc3", ".pmp", ".lin", ".pat", ".fmp", ".arx", ".dll", ".exe",
                ".cuix", ".mnr", ".lsp", ".fas", ".vlx", ".dvb", ".pgp"}
# Folders (lowercase, matched anywhere in the path) where software keeps its own files. Note this also catches a
# project folder that happens to be named e.g. "Autodesk" or "Fonts".
SUPPORT_DIRS = ("\\program files", "\\program files (x86)", "\\windows\\", "\\appdata\\", "\\programdata\\",
                "\\autodesk\\", "\\trimble\\", "\\fonts\\")
# `binary_paths` reads at most the first 64 MB of a file: enough for sheet sets and shortcuts, while a huge unknown
# file (a video, a disk image) neither fills memory nor takes minutes to scan.
MAX_BINARY_SCAN = 64 * 1024 * 1024
# A file extension: a dot and 1-6 letters or digits (".pdf", ".dwg", ".xlsx").
FILE_EXT = r"\.[A-Za-z0-9]{1,6}"
# One folder or file name: any characters Windows allows in a name (so spaces and dots too), but not separators,
# the characters Windows forbids (: * ? " < > |) or line breaks / tabs, which end a path written in text.
_SEG = r"[^\\/:*?\"<>|\r\n\t]+"

# C:\folder\file.ext, \\server\share\folder\file.ext, file:///C:/folder/file.ext. Spaces inside names are allowed; the
# path ends at the last thing that looks like a file extension.
# The three alternatives, in order:
#   1. file: URL - "file:" + 2 or 3 slashes ({{2,3}} is {2,3} in an f-string), a drive "C:" or a host name, then
#      "/part" pieces without spaces or quotes (URLs write spaces as %20), ending in an extension;
#   2. drive path - not preceded by a letter, digit or slash (so it doesn't start in the middle of another path),
#      "C:\" or "C:/", folders, and a final name ending in an extension;
#   3. UNC path - "\\server\share" (the share name may contain spaces), folders, and a final name with an extension.
# (?![\w]) after the extension: the extension must end there, so "x.pdfs" doesn't match as "x.pdf".
_PATHS = re.compile(
    rf"(?i)(?:file:/{{2,3}}(?:[A-Za-z]:|[\w.$-]+)(?:/[^\s\"'<>|]+)+{FILE_EXT}(?![\w])"
    rf"|(?<![\w\\/])[A-Za-z]:[\\/](?:{_SEG}[\\/])*{_SEG}?{FILE_EXT}(?![\w])"
    rf"|(?<![\w\\/])\\\\[\w.$-]+\\[\w.$ -]+(?:\\{_SEG})*\\{_SEG}?{FILE_EXT}(?![\w]))")


# --- finding references ------------------------------------------------------------------------------------------------


def find_paths(text: str) -> list[str]:
    """Absolute file paths written in text.

    Finds drive paths (C:\\x\\y.pdf, C:/x/y.pdf), UNC paths (\\\\server\\share\\y.pdf) and file: URLs, as written
    (not normalized; see `to_windows`). Only paths ending in a file extension count, so bare folders are not
    references. Trailing punctuation from the sentence ('.', ',', ')', quotes...) is cut off.
    Returns the paths in the order found; the same path written twice is returned twice (callers de-duplicate).
    Example: 'see P:\\Jobs\\1234 Elm St\\Survey\\Field Notes 1012.txt and' -> ['P:\\Jobs\\1234 Elm St\\Survey\\Field
    Notes 1012.txt'].
    """
    found = []
    for m in _PATHS.finditer(text):
        value = m.group(0).rstrip(".,;:)]}'\"")
        # Re-check: cutting punctuation could leave something that no longer ends in an extension.
        if re.search(rf"{FILE_EXT}$", value):
            found.append(value)
    return found


def ooxml_links(path: Path) -> list[tuple[str, str]]:
    """External links stored in a Word/Excel/PowerPoint/Visio file: (kind, target). Web and mail links are skipped.

    Reads every relationship file (*.rels) in the zip package and keeps relationships marked TargetMode="External".
    kind comes from the relationship type: 'hyperlink', 'linked workbook' (Excel external link), 'linked image',
    'linked object' (OLE), 'template' (attached template), else 'link'. target is as stored, e.g.
    'file:///P:/Jobs/1234%20Elm%20St/Specs/Pipe%20Spec.pdf' or '../Survey/Field%20Notes%201012.txt'.
    Skipped: http(s), mailto, ftp, tel, news links and '#bookmark' links inside the document.
    A file that isn't a valid zip (damaged, or a renamed old-format file) gives [] instead of an error.
    """
    out = []
    try:
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if not name.endswith(".rels"):
                    continue
                xml = zf.read(name).decode("utf-8", errors="replace")
                # A simple tag scan instead of an XML parser: robust to damaged XML and enough for these flat tags.
                for m in re.finditer(r"<Relationship\b[^>]*>", xml):
                    tag = m.group(0)
                    if 'TargetMode="External"' not in tag:
                        continue
                    target = re.search(r'Target="([^"]*)"', tag)
                    # The type is a URL; its last part names the kind ('.../relationships/hyperlink').
                    kind = re.search(r'Type="[^"]*/([^"/]+)"', tag)
                    if not target:
                        continue
                    # Only &amp; is un-escaped; other XML entities in a path (rare) stay as written.
                    value = target.group(1).replace("&amp;", "&")
                    if re.match(r"(?i)^(https?|mailto|ftp|tel|news):", value) or value.startswith("#"):
                        continue
                    label = {"hyperlink": "hyperlink", "externalLinkPath": "linked workbook", "image": "linked image",
                             "oleObject": "linked object", "attachedTemplate": "template"}.get(kind.group(1) if kind else "", "link")
                    out.append((label, value))
    except (zipfile.BadZipFile, OSError, KeyError):
        pass
    return out


def binary_paths(path: Path) -> list[str]:
    """File paths stored inside a binary file (ASCII or UTF-16), for formats no tool reads (sheet sets, shortcuts...).

    Scans the first MAX_BINARY_SCAN bytes for runs of printable characters that start like a path ('X:\\' or
    '\\\\server'), in single-byte ASCII and in UTF-16 little-endian (each character followed by a zero byte, the form
    Windows programs use), then picks the real paths out of those runs with `find_paths`.
    Returns unique paths in the order first found; [] if the file can't be opened.
    """
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_BINARY_SCAN)
    except OSError:
        return []
    # ASCII: a drive ("C:\") or UNC start ("\\" + a host-name character), then 3-400 printable characters. 400 is well
    # past Windows' classic 260-character path limit, and keeps one long text run from becoming a huge string.
    strings = [m.group(0).decode("ascii", errors="replace")
               for m in re.finditer(rb"(?:[A-Za-z]:\\|\\\\[\w.$-])[\x20-\x7e]{3,400}", data)]
    # UTF-16LE: the same, with a zero byte after every character ("C\0:\0\\\0" or "\\\0\\\0").
    for m in re.finditer(rb"(?:[A-Za-z]\x00:\x00\\\x00|\\\x00\\\x00)(?:[\x20-\x7e]\x00){3,400}", data):
        strings.append(m.group(0).decode("utf-16-le", errors="replace"))
    found = []
    for s in strings:
        found += find_paths(s)
    # dict.fromkeys removes duplicates but keeps the first-seen order.
    return list(dict.fromkeys(found))


def is_support(path: str) -> bool:
    """True for a program / system / per-user support file that isn't part of the project: a font, plot style,
    plotter config, program file... (by extension, SUPPORT_EXTS) or anything under a software folder such as
    Program Files, AppData or Autodesk (SUPPORT_DIRS). Such references get status 'support' and are never reported
    missing. Case-insensitive; '/' is treated as '\\'."""
    low = path.lower().replace("/", "\\")
    return ntpath.splitext(low)[1] in SUPPORT_EXTS or any(d in low for d in SUPPORT_DIRS)


# --- normalizing ---------------------------------------------------------------------------------------------------------


def to_windows(raw: str) -> str:
    """'file:///P:/Jobs/1234%20Elm/x.pdf' -> 'P:\\Jobs\\1234 Elm\\x.pdf'; 'file://server/share/x' -> '\\\\server\\share\\x'.

    The normalized form stored in refs.normalized: backslashes, '%20'-style escapes decoded, '.' and '..' folded
    where possible (ntpath.normpath), surrounding quotes removed. Relative paths stay relative ('../Survey/x.txt' ->
    '..\\Survey\\x.txt'). An empty input gives ''.
    Outside file: URLs, %-escapes are decoded only when the text contains '%20', so a real '%' in a file name isn't
    mangled. file: URLs with 4 or more slashes before a server name aren't recognized as UNC paths (rare).
    """
    s = raw.strip().strip("\"'")
    if m := re.match(r"(?i)^file:(/*)(.*)$", s):
        slashes, rest = m.group(1), urllib.parse.unquote(m.group(2))
        # file:///C:/x -> 'C:/x' (drive); file://server/share -> '\\server/share' (exactly 2 slashes = host name);
        # anything else is kept as the rest.
        s = rest if re.match(r"^[A-Za-z]:", rest) else ("\\\\" + rest if len(slashes) == 2 else rest)
    else:
        s = urllib.parse.unquote(s) if "%20" in s else s
    s = s.replace("/", "\\")
    # UNC: normalize only what follows the leading '\\' so it can't be collapsed into a single backslash.
    if s.startswith("\\\\"):
        return "\\\\" + ntpath.normpath(s[2:])
    # normpath('') would give '.', so an empty string is returned as is.
    return ntpath.normpath(s) if s else s


def is_absolute(path: str) -> bool:
    """True for a normalized drive path ('C:\\...') or UNC path ('\\\\server\\...'); False for relative paths (and
    for 'C:file' without a backslash, which is relative to a drive's current folder)."""
    return bool(re.match(r"^[A-Za-z]:\\", path)) or path.startswith("\\\\")


# A folder holding kept copies rather than the working file: its name has the word "backup(s)", "old", "archive(d)",
# "superseded", "previous", "prev" or "bak" ("BACKUP", "_old", "2025 11 backups", "Old Area 2"), not inside a longer
# word ("Hold", "Bakersfield"). Case-insensitive.
BACKUP_FOLDER = re.compile(r"(?<![a-z])(backups?|old|archived?|superseded|previous|prev|bak)(?![a-z])", re.I)


def components(path: str) -> list[str]:
    """The folders and file name, without the drive or \\\\server\\share.

    'P:\\Jobs\\1234\\CAD\\Base.dwg' -> ['Jobs', '1234', 'CAD', 'Base.dwg'];
    '\\\\fileserver\\jobs\\CAD\\Base.dwg' -> ['CAD', 'Base.dwg'] (server AND share dropped);
    '..\\Survey\\x.txt' -> ['..', 'Survey', 'x.txt'] (relative paths keep every part).
    These are the parts compared against the path endings of the files in the copy.
    """
    if path.startswith("\\\\"):
        parts = path[2:].split("\\")
        return [p for p in parts[2:] if p]
    return [p for p in path[2:].split("\\") if p] if re.match(r"^[A-Za-z]:", path) else [p for p in path.split("\\") if p]


# --- resolving ------------------------------------------------------------------------------------------------------------


class Resolver:
    """Resolves every stored reference against the files of one analysis (see the module docstring for the steps).

    store:     the analysis database.
    source:    the analysed top folder as an absolute path (meta 'source'); references already inside it are made
               relative to it.
    originals: original folders the user named (`analyze.py run --original`, or the answer to the question), any
               form ('P:\\Jobs\\1234 Elm St', 'file:///P:/Jobs/...'); may be empty.

    Built once per resolution; `run()` does the work. Indexes are built in __init__ from the files table:
      by_path: lowercase relative path -> (relative path as stored, file id), for top-level files only;
      sha:     lowercase relative path -> SHA-256 (None when not hashed), to tell identical copies apart;
      suffix:  lowercase path ending of 1..n parts ('base.dwg', 'cad\\base.dwg', 'project\\cad\\base.dwg') -> up to
               50 relative paths of files that end that way.
    After learn_roots():
      roots:      [(original prefix, lowercase; folder in the copy, as stored, '' = the top folder)], in priority order;
      weak_roots: the same, for prefixes seen only once (used only to say where a missing file belongs).
    """

    def __init__(self, store: Store, source: str, originals: list[str] | None = None):
        """Build the indexes from the files table. `source`: the job folder as it is on this computer; `originals`:
        the folders the user said the files were copied from (meta original_roots). Only reads the database."""
        self.store = store
        self.source = ntpath.normpath(str(source)).rstrip("\\")
        # The job's extra folders (meta job_folders): (their path on this computer, the prefix of their files' paths).
        self.extra = [(ntpath.normpath(f["path"]).rstrip("\\"), projectdb.folder_prefix(f["name"]))
                      for f in projectdb.job_folders(store.get_meta("job_folders"))]
        self.user_roots = [to_windows(o).rstrip("\\") for o in (originals or []) if o]
        # Only top-level files of the job folder: a file inside an archive or email has no place on the drive a
        # reference could point to, and the user's own reference documents (user knowledge) aren't job files. Nor a
        # file no longer there: a reference to it is missing now, or points to where the file moved.
        rows = store.query(f"SELECT id, path, sha256 FROM files WHERE depth = 0 AND {projectdb.on_drive_only()} "
                           "AND id NOT IN (SELECT file_id FROM props WHERE key IN ('gone', 'moved_to'))")
        self.by_path = {r["path"].lower(): (r["path"], r["id"]) for r in rows}
        self.sha = {r["path"].lower(): r["sha256"] for r in rows}
        self.suffix: dict[str, list[str]] = defaultdict(list)
        for r in rows:
            comps = r["path"].split("\\")
            for k in range(1, len(comps) + 1):
                key = "\\".join(comps[-k:]).lower()
                # Capped at 50 per ending: common names (notes.txt, Thumbs.db...) could otherwise list thousands of
                # files; only the count (>1 = ambiguous) and the first 10 candidates are ever used.
                if len(self.suffix[key]) < 50:
                    self.suffix[key].append(r["path"])
        # Every folder that holds a file in the copy (lowercase, "" = the top folder), to tell an expected location in
        # a folder that was copied from one in a folder that never was.
        self.folders = {""}
        for r in rows:
            parts = r["path"].lower().split("\\")[:-1]
            self.folders.update("\\".join(parts[:k]) for k in range(1, len(parts) + 1))
        self.roots: list[tuple[str, str]] = []  # (original prefix, folder inside the copy: "" = top folder)
        self.weak_roots: list[tuple[str, str]] = []

    def _top_of(self, file_path: str) -> str:
        """The top-level file a stored path belongs to: 'Archives\\a.zip::inner/x.docx' -> 'Archives\\a.zip'.
        A relative reference in a file inside an archive or email is resolved from the folder of that container."""
        return file_path.split("::", 1)[0]

    def _one_of(self, hits: list[str]) -> tuple[str, str] | None:
        """When several files match a reference but they are really one file, (the one to use, why); else None.

        - All of them have the same content (same SHA-256): identical copies, so any one is right; the first is used.
        - Exactly one of them is outside a backup / old / archive / superseded folder (BACKUP_FOLDER): that one is
          the working copy the reference means, the others are kept copies of it.
        Only when every match is known (the suffix index keeps at most 50; a capped list is left ambiguous)."""
        if len(hits) >= 50:
            return None
        shas = {self.sha.get(h.lower()) for h in hits}
        if len(shas) == 1 and None not in shas:
            return hits[0], f"{len(hits)} identical copies match; the first is used"
        main = [h for h in hits if not any(BACKUP_FOLDER.search(part) for part in h.split("\\")[:-1])]
        if len(main) == 1:
            return main[0], f"{len(hits)} files match; the others are in backup or old folders"
        return None

    def _suffix_hit(self, path: str):
        """The longest ending of `path` that some file in the copy shares.

        Returns (k, paths): k = number of parts matched (file name = 1, folder + file = 2, ...), paths = up to 50
        relative paths of the files ending that way; (0, []) when not even the file name occurs.
        """
        comps = components(path)
        for k in range(len(comps), 0, -1):
            hits = self.suffix.get("\\".join(comps[-k:]).lower())
            if hits:
                return k, hits
        return 0, []

    def learn_roots(self, refs: list[dict]) -> None:
        """Work out the original location(s) from references whose end (folder + file) turns up in the copy.

        refs: rows of the refs table (dicts with at least "normalized").
        Sets self.roots and self.weak_roots (see the class docstring). Each absolute, non-support reference outside
        the analysed folder whose ending of 2+ parts matches exactly ONE file votes for the pair (what comes before
        that ending in the reference, what comes before it in the copy). Example: P:\\Jobs\\1234\\CAD\\Base.dwg and
        Project\\CAD\\Base.dwg share 'CAD\\Base.dwg', so the vote is ('p:\\jobs\\1234', 'Project').
        A file name alone (k = 1) never votes: names like 'Base.dwg' repeat across projects too easily.
        """
        votes: Counter = Counter()
        for ref in refs:
            path = ref["normalized"]
            if not path or not is_absolute(path) or is_support(path) or path.lower().startswith(self.source.lower() + "\\") \
                    or any(path.lower().startswith(folder.lower() + "\\") for folder, _ in self.extra):
                continue
            k, hits = self._suffix_hit(path)
            if k >= 2 and len(hits) == 1:
                comps = components(path)
                tail = comps[-k:]
                # Cut the matched ending off both paths; what remains is the original prefix and the copy's folder.
                orig_prefix = path[: len(path) - len("\\".join(tail))].rstrip("\\")
                copy_prefix = hits[0][: len(hits[0]) - len("\\".join(tail))].rstrip("\\")
                # P:\Jobs\1234\CAD <-> Project\CAD is the same root as P:\Jobs\1234 <-> Project
                # (Usually the longest-ending match already stops where the names differ, so this rarely does
                # anything; it matters when a matching folder isn't part of `components`, e.g. the share name of
                # \\server\share. `len(o_parts) > 1` keeps at least the drive / server.)
                o_parts, c_parts = orig_prefix.split("\\"), copy_prefix.split("\\") if copy_prefix else []
                while c_parts and len(o_parts) > 1 and o_parts[-1].lower() == c_parts[-1].lower():
                    o_parts.pop()
                    c_parts.pop()
                # Original prefix lowercased (compared case-insensitively later); the copy's folder keeps its case.
                votes[("\\".join(o_parts).lower(), "\\".join(c_parts))] += 1
        # Two or more independent references agreeing = a learned original location; strongest first.
        learned = [(o, c) for (o, c), n in votes.most_common() if n >= 2]
        learned_for = {o: c for o, c in reversed(learned)}  # the best-supported folder for each original location
        # The user says where the files came from; the files show where in this folder that landed (by default the
        # top folder, but a copy is often one level down, e.g. the job folder inside a drive's root).
        # Only an exact match of the user's folder with a learned prefix places it (case-insensitive); a user folder
        # that is a parent or child of a learned one maps to the top folder.
        user = [(r.lower(), learned_for.get(r.lower(), "")) for r in self.user_roots]
        self.roots = user + [r for r in learned if r[0] not in {u[0] for u in user}]
        # Seen only once: not enough to call it the project's original location, but enough to say where a missing
        # file from that same original folder should be (Site.dwg's xref Base.dwg was found, so its xref Topo.dwg,
        # saved next to it, belongs next to it in the copy too).
        known = {o for o, _ in self.roots}
        self.weak_roots = [(o, c) for (o, c), n in votes.items() if n == 1 and o not in known]

    def resolve(self, ref: dict) -> dict:
        """Where one reference's target is in the analysed folder.

        ref: a refs row joined with the referencing file's path (keys "raw", "normalized", "file_path").
        Returns {"status", "target_path" (relative path of the file found, or None), "target_id", "expected_path"
        (where it should be, relative, or None), "method" (how it was decided, in words), "candidates" (list of up to
        10 relative paths when ambiguous)}. Statuses and the order of the steps: see the module docstring.
        Note: a reference found by its path ending keeps any expected_path computed earlier (from an original
        location), so references.csv can show both where it was expected and where it was found.
        """
        raw, path = ref["raw"], ref["normalized"]
        base_dir = ntpath.dirname(self._top_of(ref["file_path"]))
        result = {"status": "missing", "target_path": None, "target_id": None, "expected_path": None, "method": None,
                  "candidates": []}
        # A picture embedded in an email or web page ("cid:image001.png@01D...") is part of that message, not a file.
        if not path or path.lower().startswith("cid:"):
            return {**result, "status": "ignored"}
        if is_support(path):
            return {**result, "status": "support"}

        def found(rel: str, method: str, status: str = "found") -> dict:
            """The result for a hit: `rel` must be a key of by_path (any case); its stored path and id are used."""
            hit = self.by_path.get(rel.lower())
            return {**result, "status": status, "target_path": hit[0], "target_id": hit[1], "method": method}

        # Step 1: relative to the referencing file's folder (or the top folder for a top-level file there).
        if not is_absolute(path):
            rel = ntpath.normpath(ntpath.join(base_dir, path)) if base_dir else ntpath.normpath(path)
            # A relative path climbing above the top folder points outside the copy: no expected location then.
            if not rel.startswith(".."):
                if rel.lower() in self.by_path:
                    return found(rel, "relative to the file")
                result["expected_path"] = rel
        else:
            low = path.lower()
            # Step 2: an absolute path into the analysed folder itself (e.g. a link made after the copy was taken), or
            # into one of the job's extra folders.
            inside = [(prefix + path[len(folder) + 1:]) for folder, prefix in self.extra
                      if low.startswith(folder.lower() + "\\")]
            if low.startswith(self.source.lower() + "\\") or inside:
                rel = inside[0] if inside else path[len(self.source) + 1:]
                if rel.lower() in self.by_path:
                    return found(rel, "already inside the folder")
                result["expected_path"] = rel
            # Step 3: translate an original location to its folder in the copy. Only the first matching root is
            # used (`break`), whether or not the file is there.
            for orig, copy_prefix in self.roots:
                if low == orig or low.startswith(orig + "\\"):
                    rest = path[len(orig):].lstrip("\\")
                    rel = ntpath.join(copy_prefix, rest) if copy_prefix else rest
                    if rel.lower() in self.by_path:
                        return found(rel, "original location mapped to this folder")
                    result["expected_path"] = result["expected_path"] or rel
                    break
        # Where the file should be is only known when that folder is in the copy: "..\\dms00123\\Gate.dwg" from a
        # drawing sent out of ProjectWise points to a working folder that was never copied, so a file of that name
        # elsewhere is the best lead (steps 4 and 5).
        place_known = bool(result["expected_path"]) and ntpath.dirname(result["expected_path"]).lower() in self.folders
        # Step 4: the path's ending (folder + file at least). Also used for relative paths that didn't resolve.
        k, hits = self._suffix_hit(path)
        if k >= 2 and len(hits) == 1:
            return found(hits[0], f"matched the last {k} parts of the path")
        # A file name alone (k == 1) follows step 5's rules: not when the expected location is known, and the result
        # is "found by name" (the match is somewhere other than written).
        if len(hits) > 1 and (k >= 2 or k == 1 and not place_known) and (one := self._one_of(hits)):
            return found(one[0], one[1], "found" if k >= 2 else "found by name")
        if k >= 2 and len(hits) > 1:
            return {**result, "status": "ambiguous", "candidates": hits[:10], "method": f"{len(hits)} files match the path's end"}
        # Step 5: the file name alone. Not trusted when we already know where the file should be: a same-named file
        # elsewhere is then more likely a different file, so the reference stays missing with its expected location.
        if k == 1 and len(hits) == 1 and not place_known:
            return found(hits[0], "same file name, found elsewhere in the folder", "found by name")
        if k == 1 and len(hits) > 1:
            return {**result, "status": "ambiguous", "candidates": hits[:10],
                    "method": f"{len(hits)} files have this name"}
        # Step 6: still missing with no expected location: try the weak (single-vote) original locations, the most
        # specific (longest) prefix first.
        if not result["expected_path"] and is_absolute(path):
            low = path.lower()
            for orig, copy_prefix in sorted(self.weak_roots, key=lambda r: -len(r[0])):
                if low.startswith(orig + "\\"):
                    rest = path[len(orig):].lstrip("\\")
                    result["expected_path"] = ntpath.join(copy_prefix, rest) if copy_prefix else rest
                    result["method"] = "expected location from another reference to the same original folder"
                    break
        return result

    def run(self) -> dict:
        """Resolve every reference in the refs table and store the results.

        Learns the original locations from all references first (so every reference benefits from all the evidence),
        then resolves each one and updates its row (status, target_path, target_id, expected_path, method,
        candidates as a JSON list). Saves meta 'reference_roots' (the contract's JSON list of
        {"original": prefix, "in_copy": folder}, see roots_for_meta) and 'references_resolved' (time). Safe to run
        again: every row is recomputed from scratch.
        Returns {"references": total, "<status>": count for each status seen, "roots": self.roots}.
        """
        refs = [dict(r) for r in self.store.query(
            "SELECT r.rowid AS rowid, r.*, f.path AS file_path FROM refs r JOIN files f ON f.id = r.file_id")]
        self.learn_roots(refs)
        counts: Counter = Counter()
        # Resolved first, then written in committed batches (Store.insert_many): resolving inside the write would hold
        # the database's write lock all along, and other programs' writes would wait.
        updates = []
        for ref in refs:
            res = self.resolve(ref)
            counts[res["status"]] += 1
            updates.append((res["status"], res["target_path"], res["target_id"], res["expected_path"], res["method"],
                            json.dumps(res["candidates"]), ref["rowid"]))
        self.store.insert_many("UPDATE refs SET status = ?, target_path = ?, target_id = ?, expected_path = ?, "
                               "method = ?, candidates = ? WHERE rowid = ?", updates)
        self.store.set_meta("reference_roots", json.dumps(roots_for_meta(self.roots)))
        self.store.set_meta("references_resolved", now())
        return {"references": len(refs), **counts, "roots": self.roots}


def roots_for_meta(roots) -> list[dict]:
    r"""The roots as meta 'reference_roots' stores them: the suite contract's list of objects (schema/project-db.sql,
    docs/suite-knowledge.md, "Copied job folders"), which Civil 3D MCP's and TBC MCP's `locate` read. Up to 0.3.4 the
    pairs themselves were stored, which neither MCP understood, so their fallback through the original folders never
    applied to a database the analyzer wrote.

    >>> roots_for_meta([("p:\\jobs\\1234 elm st", "Project")])
    [{'original': 'p:\\jobs\\1234 elm st', 'in_copy': 'Project'}]
    """
    return [{"original": original, "in_copy": in_copy} for original, in_copy in roots]


def roots_from_meta(text: str | None) -> list[tuple[str, str]]:
    r"""Meta 'reference_roots' back as (original prefix, folder in the copy) pairs, from the contract's objects or
    from the pairs a database written up to 0.3.4 holds. Anything else in the list is left out.

    >>> roots_from_meta('[{"original": "p:\\\\jobs\\\\1234 elm st", "in_copy": "Project"}, ["q:\\\\old", ""], 5]')
    [('p:\\jobs\\1234 elm st', 'Project'), ('q:\\old', '')]
    >>> roots_from_meta(None), roots_from_meta("not json")
    ([], [])
    """
    try:
        stored = json.loads(text or "[]")
    except ValueError:
        return []
    roots = []
    for item in stored if isinstance(stored, list) else []:
        if isinstance(item, dict) and isinstance(item.get("original"), str):
            roots.append((item["original"], str(item.get("in_copy") or "")))
        elif isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[0], str):
            roots.append((item[0], str(item[1] or "")))
    return roots


def resolve_all(store: Store, source: str, originals: list[str] | None = None) -> dict:
    """Resolve every reference in the analysis (see `Resolver.run`, which this returns). Called by analyze.py's
    resolve_references with meta 'source_root' and the user's original folders (meta 'original_roots')."""
    return Resolver(store, source, originals).run()


# --- reports --------------------------------------------------------------------------------------------------------------


def target_key(ref) -> str:
    """Which file a reference points at, for grouping references to the same file (case-insensitive).

    An absolute path is its own key. A relative path ('..\\Survey\\notes.txt') means different files from different
    folders, so its key is where it resolves in the analysed folder (found or expected location), prefixed 'rel:'.
    """
    path = ref["normalized"] or ""
    if is_absolute(path):
        return path.lower()
    return "rel:" + (ref["expected_path"] or ref["target_path"] or path).lower()


def missing_targets(store: Store) -> list[dict]:
    """One entry per file that is referenced but couldn't be found, with everything that refers to it.

    Uses the statuses saved by the last resolution (references not resolved yet aren't 'missing').
    References are grouped by target (target_key): an absolute path by itself, case-insensitively; a relative path by
    where it points in the folder, so '..\\Base.dwg' written in two different folders is two different missing files.
    Returns a list, most-referenced first, then by path:
        [{"original": "P:\\Jobs\\...\\Topo.dwg" (as normalized in the group's first row),
          "expected": "Project\\CAD\\Topo.dwg" or None,
          "kinds": Counter({"xref": 1}),
          "by": [{"file_id", "path" (referencing file), "kind", "where"}]}]
    """
    rows = store.query(
        "SELECT r.*, f.path AS file_path FROM refs r JOIN files f ON f.id = r.file_id "
        "WHERE r.status = 'missing' ORDER BY r.normalized")
    groups: dict[str, dict] = {}
    for r in rows:
        g = groups.setdefault(target_key(r), {"original": r["normalized"], "expected": r["expected_path"],
                                              "kinds": Counter(), "by": []})
        g["kinds"][r["kind"]] += 1
        # The first non-empty expected location in the group wins.
        g["expected"] = g["expected"] or r["expected_path"]
        g["by"].append({"file_id": r["file_id"], "path": r["file_path"], "kind": r["kind"], "where": r["location"]})
    out = list(groups.values())
    out.sort(key=lambda g: (-len(g["by"]), g["original"].lower()))
    return out


def write_reports(store: Store, to_dir: Path) -> Path:
    """Write the reference reports into `to_dir` (on request: `kb.py report`) and return the path of REFERENCES.md.

    REFERENCES.md     for people: copy status, original locations used, counts per status, every missing file with
                      where it belongs and which files refer to it (linked to the files themselves, at most 15),
                      and a "check these" list of ambiguous and name-only matches.
    references.csv    every reference, one row each: file, kind, where, as written, status, found at, expected at,
                      how, other matches. UTF-8 with BOM so Excel opens accents correctly.
    relink_map.csv    one row per distinct path written in the files (case-insensitive, support/ignored left out):
                      path as written, relative path in this folder, status, expected at, times referenced. The
                      first reference (by referencing file path) decides the row's result. (The other tools read the
                      same information from the refs table: docs/suite-knowledge.md, Copied job folders.)
    All three are overwritten each time. Paths inside are relative to the analysed top folder.
    """
    d = to_dir
    d.mkdir(parents=True, exist_ok=True)
    linker = Linker(store)
    # Written by analyze.py's ask_copy_status; the default covers analyses made before that question existed.
    copy = store.get_meta("copy_status", "assumed to be a copy (not confirmed)")
    roots = roots_from_meta(store.get_meta("reference_roots", "[]"))
    counts = {r["status"]: r["n"] for r in store.query("SELECT status, COUNT(*) n FROM refs GROUP BY status")}
    missing = missing_targets(store)
    # A Markdown link to the file in the job folder (links.Linker; the label is its path).
    link = lambda fid, label: linker.md(fid)  # noqa: E731
    lines = ["# References between files", "",
             f"*Worked out automatically on {now()}. The files themselves aren't changed; these are where the "
             "referenced files are inside the analysed folder.*", "",
             f"- Folder: {copy}",
             "- Original location(s) mapped to this folder: " + (
                 "; ".join(f"`{o}` → `{c or '(top folder)'}`" for o, c in roots) if roots else "none known"),
             # The total includes references not resolved yet (status NULL), if any.
             f"- References: {sum(counts.values()):,} — found {counts.get('found', 0):,}, found by file name only "
             f"{counts.get('found by name', 0):,}, ambiguous {counts.get('ambiguous', 0):,}, **missing "
             f"{counts.get('missing', 0):,}**, program/support files ignored {counts.get('support', 0):,}", ""]
    # "(N files)" counts distinct missing targets, while the line above counts references.
    lines += [f"## Missing ({len(missing)} files)", "",
              "Referenced, but not found anywhere in the folder. Each may still exist at its original location, or "
              "under another name.", ""]
    for g in missing:
        lines.append(f"### `{g['original']}`")
        lines.append("")
        if g["expected"]:
            lines.append(f"- Expected in this folder at: `{g['expected']}`")
        # At most 15 referencing files per missing target, then "...", to keep the page readable.
        lines.append("- Referenced by: " + "; ".join(
            f"{link(b['file_id'], b['path'])} ({b['kind']}{', ' + b['where'] if b['where'] else ''})" for b in g["by"][:15])
            + (" ..." if len(g["by"]) > 15 else ""))
        lines.append("")
    if not missing:
        lines.append("(none)")
    amb = store.query("SELECT r.*, f.path AS file_path FROM refs r JOIN files f ON f.id = r.file_id "
                      "WHERE r.status IN ('ambiguous', 'found by name') ORDER BY r.status, r.normalized")
    if amb:
        lines += ["", "## Check these (matched by name only, or more than one match)", ""]
        for r in amb:
            # Name-only match: where it was found; ambiguous: the first 5 candidates.
            where = r["target_path"] or ", ".join(json.loads(r["candidates"] or "[]")[:5])
            lines.append(f"- `{r['normalized']}` ({r['kind']} in {link(r['file_id'], r['file_path'])}): {r['status']}: {where}")
    (d / "REFERENCES.md").write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")

    rows = store.query("SELECT r.*, f.path AS file_path FROM refs r JOIN files f ON f.id = r.file_id ORDER BY f.path")
    with open(d / "references.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["file", "kind", "where", "as written", "status", "found at (relative)", "expected at (relative)",
                    "how", "other matches"])
        for r in rows:
            w.writerow([r["file_path"], r["kind"], r["location"], r["raw"], r["status"], r["target_path"],
                        r["expected_path"], r["method"], "; ".join(json.loads(r["candidates"] or "[]"))])
    # lowercase normalized path -> [as written, found at, status, expected at, times referenced]
    relink: dict[str, list] = {}
    for r in rows:
        if r["status"] in ("support", "ignored"):
            continue
        key = target_key(r)  # relative paths from different folders stay separate rows
        if key not in relink:
            relink[key] = [r["normalized"], r["target_path"] or "", r["status"], r["expected_path"] or "", 0]
        relink[key][4] += 1
    with open(d / "relink_map.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["path as written in the files", "relative path in this folder", "status", "expected at", "times referenced"])
        w.writerows(sorted(relink.values(), key=lambda v: v[0].lower()))
    return d / "REFERENCES.md"
