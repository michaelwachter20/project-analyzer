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
REFERENCES.md, references.csv and relink_map.csv in <out>\\intel\\.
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
from pathlib import Path, PurePosixPath

from .store import Store, now

log = logging.getLogger("analyzer")

OOXML_EXTS = {".docx", ".docm", ".dotx", ".dotm", ".xlsx", ".xlsm", ".xltx", ".xltm", ".pptx", ".pptm", ".ppsx",
              ".potx", ".vsdx", ".vsdm"}
# Program, system and per-user support files (fonts, plot styles, plotter configs...) aren't project files.
SUPPORT_EXTS = {".shx", ".ttf", ".otf", ".ctb", ".stb", ".pc3", ".pmp", ".lin", ".pat", ".fmp", ".arx", ".dll", ".exe",
                ".cuix", ".mnr", ".lsp", ".fas", ".vlx", ".dvb", ".pgp", ".xml.bak"}
SUPPORT_DIRS = ("\\program files", "\\program files (x86)", "\\windows\\", "\\appdata\\", "\\programdata\\",
                "\\autodesk\\", "\\trimble\\", "\\fonts\\")
MAX_BINARY_SCAN = 64 * 1024 * 1024
FILE_EXT = r"\.[A-Za-z0-9]{1,6}"
_SEG = r"[^\\/:*?\"<>|\r\n\t]+"

# C:\folder\file.ext, \\server\share\folder\file.ext, file:///C:/folder/file.ext. Spaces inside names are allowed; the
# path ends at the last thing that looks like a file extension.
_PATHS = re.compile(
    rf"(?i)(?:file:/{{2,3}}(?:[A-Za-z]:|[\w.$-]+)(?:/[^\s\"'<>|]+)+{FILE_EXT}(?![\w])"
    rf"|(?<![\w\\/])[A-Za-z]:[\\/](?:{_SEG}[\\/])*{_SEG}?{FILE_EXT}(?![\w])"
    rf"|(?<![\w\\/])\\\\[\w.$-]+\\[\w.$ -]+(?:\\{_SEG})*\\{_SEG}?{FILE_EXT}(?![\w]))")


# --- finding references ------------------------------------------------------------------------------------------------


def find_paths(text: str) -> list[str]:
    """Absolute file paths written in text."""
    found = []
    for m in _PATHS.finditer(text):
        value = m.group(0).rstrip(".,;:)]}'\"")
        if re.search(rf"{FILE_EXT}$", value):
            found.append(value)
    return found


def ooxml_links(path: Path) -> list[tuple[str, str]]:
    """External links stored in a Word/Excel/PowerPoint/Visio file: (kind, target). Web and mail links are skipped."""
    out = []
    try:
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if not name.endswith(".rels"):
                    continue
                xml = zf.read(name).decode("utf-8", errors="replace")
                for m in re.finditer(r"<Relationship\b[^>]*>", xml):
                    tag = m.group(0)
                    if 'TargetMode="External"' not in tag:
                        continue
                    target = re.search(r'Target="([^"]*)"', tag)
                    kind = re.search(r'Type="[^"]*/([^"/]+)"', tag)
                    if not target:
                        continue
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
    """File paths stored inside a binary file (ASCII or UTF-16), for formats no tool reads (sheet sets, shortcuts...)."""
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_BINARY_SCAN)
    except OSError:
        return []
    strings = [m.group(0).decode("ascii", errors="replace")
               for m in re.finditer(rb"(?:[A-Za-z]:\\|\\\\[\w.$-])[\x20-\x7e]{3,400}", data)]
    for m in re.finditer(rb"(?:[A-Za-z]\x00:\x00\\\x00|\\\x00\\\x00)(?:[\x20-\x7e]\x00){3,400}", data):
        strings.append(m.group(0).decode("utf-16-le", errors="replace"))
    found = []
    for s in strings:
        found += find_paths(s)
    return list(dict.fromkeys(found))


def is_support(path: str) -> bool:
    low = path.lower().replace("/", "\\")
    return ntpath.splitext(low)[1] in SUPPORT_EXTS or any(d in low for d in SUPPORT_DIRS)


# --- normalizing ---------------------------------------------------------------------------------------------------------


def to_windows(raw: str) -> str:
    """'file:///P:/Jobs/1234%20Elm/x.pdf' -> 'P:\\Jobs\\1234 Elm\\x.pdf'; 'file://server/share/x' -> '\\\\server\\share\\x'."""
    s = raw.strip().strip("\"'")
    if m := re.match(r"(?i)^file:(/*)(.*)$", s):
        slashes, rest = m.group(1), urllib.parse.unquote(m.group(2))
        s = rest if re.match(r"^[A-Za-z]:", rest) else ("\\\\" + rest if len(slashes) == 2 else rest)
    else:
        s = urllib.parse.unquote(s) if "%20" in s else s
    s = s.replace("/", "\\")
    if s.startswith("\\\\"):
        return "\\\\" + ntpath.normpath(s[2:])
    return ntpath.normpath(s) if s else s


def is_absolute(path: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:\\", path)) or path.startswith("\\\\")


def components(path: str) -> list[str]:
    """The folders and file name, without the drive or \\\\server\\share."""
    if path.startswith("\\\\"):
        parts = path[2:].split("\\")
        return [p for p in parts[2:] if p]
    return [p for p in path[2:].split("\\") if p] if re.match(r"^[A-Za-z]:", path) else [p for p in path.split("\\") if p]


# --- resolving ------------------------------------------------------------------------------------------------------------


class Resolver:
    def __init__(self, store: Store, source: str, originals: list[str] | None = None):
        self.store = store
        self.source = ntpath.normpath(str(source)).rstrip("\\")
        self.user_roots = [to_windows(o).rstrip("\\") for o in (originals or []) if o]
        rows = store.query("SELECT id, path FROM files WHERE depth = 0")
        self.by_path = {r["path"].lower(): (r["path"], r["id"]) for r in rows}
        self.suffix: dict[str, list[str]] = defaultdict(list)
        for r in rows:
            comps = r["path"].split("\\")
            for k in range(1, len(comps) + 1):
                key = "\\".join(comps[-k:]).lower()
                if len(self.suffix[key]) < 50:
                    self.suffix[key].append(r["path"])
        self.roots: list[tuple[str, str]] = []  # (original prefix, folder inside the copy: "" = top folder)
        self.weak_roots: list[tuple[str, str]] = []

    def _top_of(self, file_path: str) -> str:
        return file_path.split("::", 1)[0]

    def _suffix_hit(self, path: str):
        comps = components(path)
        for k in range(len(comps), 0, -1):
            hits = self.suffix.get("\\".join(comps[-k:]).lower())
            if hits:
                return k, hits
        return 0, []

    def learn_roots(self, refs: list[dict]) -> None:
        """Work out the original location(s) from references whose end (folder + file) turns up in the copy."""
        votes: Counter = Counter()
        for ref in refs:
            path = ref["normalized"]
            if not path or not is_absolute(path) or is_support(path) or path.lower().startswith(self.source.lower() + "\\"):
                continue
            k, hits = self._suffix_hit(path)
            if k >= 2 and len(hits) == 1:
                comps = components(path)
                tail = comps[-k:]
                orig_prefix = path[: len(path) - len("\\".join(tail))].rstrip("\\")
                copy_prefix = hits[0][: len(hits[0]) - len("\\".join(tail))].rstrip("\\")
                # P:\Jobs\1234\CAD <-> Project\CAD is the same root as P:\Jobs\1234 <-> Project
                o_parts, c_parts = orig_prefix.split("\\"), copy_prefix.split("\\") if copy_prefix else []
                while c_parts and len(o_parts) > 1 and o_parts[-1].lower() == c_parts[-1].lower():
                    o_parts.pop()
                    c_parts.pop()
                votes[("\\".join(o_parts).lower(), "\\".join(c_parts))] += 1
        learned = [(o, c) for (o, c), n in votes.most_common() if n >= 2]
        learned_for = {o: c for o, c in reversed(learned)}  # the best-supported folder for each original location
        # The user says where the files came from; the files show where in this folder that landed (by default the
        # top folder, but a copy is often one level down, e.g. the job folder inside a drive's root).
        user = [(r.lower(), learned_for.get(r.lower(), "")) for r in self.user_roots]
        self.roots = user + [r for r in learned if r[0] not in {u[0] for u in user}]
        # Seen only once: not enough to call it the project's original location, but enough to say where a missing
        # file from that same original folder should be (Site.dwg's xref Base.dwg was found, so its xref Topo.dwg,
        # saved next to it, belongs next to it in the copy too).
        known = {o for o, _ in self.roots}
        self.weak_roots = [(o, c) for (o, c), n in votes.items() if n == 1 and o not in known]

    def resolve(self, ref: dict) -> dict:
        raw, path = ref["raw"], ref["normalized"]
        base_dir = ntpath.dirname(self._top_of(ref["file_path"]))
        result = {"status": "missing", "target_path": None, "target_id": None, "expected_path": None, "method": None,
                  "candidates": []}
        if not path:
            return {**result, "status": "ignored"}
        if is_support(path):
            return {**result, "status": "support"}

        def found(rel: str, method: str, status: str = "found") -> dict:
            hit = self.by_path.get(rel.lower())
            return {**result, "status": status, "target_path": hit[0], "target_id": hit[1], "method": method}

        if not is_absolute(path):
            rel = ntpath.normpath(ntpath.join(base_dir, path)) if base_dir else ntpath.normpath(path)
            if not rel.startswith(".."):
                if rel.lower() in self.by_path:
                    return found(rel, "relative to the file")
                result["expected_path"] = rel
        else:
            low = path.lower()
            if low.startswith(self.source.lower() + "\\"):
                rel = path[len(self.source) + 1:]
                if rel.lower() in self.by_path:
                    return found(rel, "already inside the folder")
                result["expected_path"] = rel
            for orig, copy_prefix in self.roots:
                if low == orig or low.startswith(orig + "\\"):
                    rest = path[len(orig):].lstrip("\\")
                    rel = ntpath.join(copy_prefix, rest) if copy_prefix else rest
                    if rel.lower() in self.by_path:
                        return found(rel, "original location mapped to this folder")
                    result["expected_path"] = result["expected_path"] or rel
                    break
        k, hits = self._suffix_hit(path)
        if k >= 2 and len(hits) == 1:
            return found(hits[0], f"matched the last {k} parts of the path")
        if k >= 2 and len(hits) > 1:
            return {**result, "status": "ambiguous", "candidates": hits[:10], "method": f"{len(hits)} files match the path's end"}
        if k == 1 and len(hits) == 1 and not result["expected_path"]:
            return found(hits[0], "same file name, found elsewhere in the folder", "found by name")
        if k == 1 and len(hits) > 1:
            return {**result, "status": "ambiguous", "candidates": hits[:10],
                    "method": f"{len(hits)} files have this name"}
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
        refs = [dict(r) for r in self.store.query(
            "SELECT r.rowid AS rowid, r.*, f.path AS file_path FROM refs r JOIN files f ON f.id = r.file_id")]
        self.learn_roots(refs)
        counts: Counter = Counter()
        with self.store.lock:
            for ref in refs:
                res = self.resolve(ref)
                counts[res["status"]] += 1
                self.store.db.execute(
                    "UPDATE refs SET status = ?, target_path = ?, target_id = ?, expected_path = ?, method = ?, "
                    "candidates = ? WHERE rowid = ?",
                    (res["status"], res["target_path"], res["target_id"], res["expected_path"], res["method"],
                     json.dumps(res["candidates"]), ref["rowid"]))
            self.store.db.commit()
        self.store.set_meta("reference_roots", json.dumps(self.roots))
        self.store.set_meta("references_resolved", now())
        return {"references": len(refs), **counts, "roots": self.roots}


def resolve_all(store: Store, source: str, originals: list[str] | None = None) -> dict:
    return Resolver(store, source, originals).run()


# --- reports --------------------------------------------------------------------------------------------------------------


def missing_targets(store: Store) -> list[dict]:
    """One entry per file that is referenced but couldn't be found, with everything that refers to it."""
    rows = store.query(
        "SELECT r.*, f.path AS file_path FROM refs r JOIN files f ON f.id = r.file_id "
        "WHERE r.status = 'missing' ORDER BY r.normalized")
    groups: dict[str, dict] = {}
    for r in rows:
        g = groups.setdefault(r["normalized"].lower(), {"original": r["normalized"], "expected": r["expected_path"],
                                                        "kinds": Counter(), "by": []})
        g["kinds"][r["kind"]] += 1
        g["expected"] = g["expected"] or r["expected_path"]
        g["by"].append({"file_id": r["file_id"], "path": r["file_path"], "kind": r["kind"], "where": r["location"]})
    out = list(groups.values())
    out.sort(key=lambda g: (-len(g["by"]), g["original"].lower()))
    return out


def write_reports(store: Store, out: Path) -> Path:
    d = out / "intel"
    d.mkdir(parents=True, exist_ok=True)
    copy = store.get_meta("copy_status", "assumed to be a copy (not confirmed)")
    roots = json.loads(store.get_meta("reference_roots", "[]") or "[]")
    counts = {r["status"]: r["n"] for r in store.query("SELECT status, COUNT(*) n FROM refs GROUP BY status")}
    missing = missing_targets(store)
    link = lambda fid, label: f"[{label.replace('[', '(').replace(']', ')')}]({PurePosixPath('..', 'files', fid[:2], fid, 'content.txt')})"  # noqa: E731
    lines = ["# References between files", "",
             f"*Worked out automatically on {now()}. The files themselves aren't changed; these are where the "
             "referenced files are inside the analysed folder.*", "",
             f"- Folder: {copy}",
             "- Original location(s) mapped to this folder: " + (
                 "; ".join(f"`{o}` → `{c or '(top folder)'}`" for o, c in roots) if roots else "none known"),
             f"- References: {sum(counts.values()):,} — found {counts.get('found', 0):,}, found by file name only "
             f"{counts.get('found by name', 0):,}, ambiguous {counts.get('ambiguous', 0):,}, **missing "
             f"{counts.get('missing', 0):,}**, program/support files ignored {counts.get('support', 0):,}", ""]
    lines += [f"## Missing ({len(missing)} files)", "",
              "Referenced, but not found anywhere in the folder. Each may still exist at its original location, or "
              "under another name.", ""]
    for g in missing:
        lines.append(f"### `{g['original']}`")
        lines.append("")
        if g["expected"]:
            lines.append(f"- Expected in this folder at: `{g['expected']}`")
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
    relink: dict[str, list] = {}
    for r in rows:
        if r["status"] in ("support", "ignored"):
            continue
        key = r["normalized"].lower()
        if key not in relink:
            relink[key] = [r["normalized"], r["target_path"] or "", r["status"], r["expected_path"] or "", 0]
        relink[key][4] += 1
    with open(d / "relink_map.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["path as written in the files", "relative path in this folder", "status", "expected at", "times referenced"])
        w.writerows(sorted(relink.values(), key=lambda v: v[0].lower()))
    return d / "REFERENCES.md"
