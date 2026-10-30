"""Good practices: engineering and company practice shared by the whole suite, in <shared>\\practices.json.

docs/suite-knowledge.md ("practices.json") is the contract. A practice is true on every job, not tied to a program:
"Storm pipe minimum slope is 0.5%.", "Label structures MH-n, CB-n, FES-n.", "Survey jobs in NAD83 Illinois East".
Civil 3D MCP and TBC MCP add them while working (asking the user first); Project Analyzer adds one only when the user
tells it to (`kb.py practices add`), and lists the current ones in its overview.

    {"practices": [{"id": "practice-1", "practice": "...", "topics": [...], "source": "civil3d",
                    "added": "<toISOString>", "updated"?: ..., "retired"?: ...}]}

Rules kept here: ids never reused (removing sets "retired"); one line each; duplicate check (case-insensitive);
only entries whose "source" is project-analyzer are changed; unknown fields are kept; written atomically (temp file in
the same folder, then rename), UTF-8 without BOM, LF, 2-space indent; re-read right before writing; a file that doesn't
parse is never rewritten.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import projectdb

TOOL = projectdb.TOOL


class PracticeError(Exception):
    """Bad input, or a practices.json that can't be read (it is then left alone)."""


def path(shared: Path | None = None) -> Path:
    """<shared>\\practices.json (projectdb.shared_root unless `shared` is given)."""
    return (shared or projectdb.shared_root()) / "practices.json"


def load(shared: Path | None = None) -> dict:
    """The whole file ({"practices": []} when it doesn't exist). Raises PracticeError when it doesn't parse."""
    p = path(shared)
    if not p.exists():
        return {"practices": []}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise PracticeError(f"{p} can't be read ({error}); it was left as it is.") from error
    if not isinstance(data, dict) or not isinstance(data.get("practices", []), list):
        raise PracticeError(f"{p} isn't a practices file; it was left as it is.")
    data.setdefault("practices", [])
    return data


def current(shared: Path | None = None) -> list[dict]:
    """Practices not retired, in the order added ([] when the file is missing or unreadable)."""
    try:
        return [p for p in load(shared)["practices"] if isinstance(p, dict) and not p.get("retired")]
    except PracticeError:
        return []


def _save(data: dict, shared: Path | None = None) -> None:
    """Write the practices file all at once: to a temporary file beside it, then put in its place, so another tool
    reading it never sees half a file."""
    p = path(shared)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, p)


def add(text: str, topics=(), shared: Path | None = None) -> tuple[str, dict]:
    """Add a practice (source project-analyzer). Returns ("added", entry) or ("unchanged", existing) when the same
    practice exists (any tool's). Raises PracticeError for empty text or an unreadable file."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        raise PracticeError("The practice is empty.")
    data = load(shared)
    for p in data["practices"]:
        if isinstance(p, dict) and not p.get("retired") and str(p.get("practice", "")).lower() == text.lower():
            return "unchanged", p
    numbers = [int(m.group(1)) for p in data["practices"] if isinstance(p, dict)
               and (m := re.fullmatch(r"practice-(\d+)", str(p.get("id", ""))))]
    entry = {"id": f"practice-{max(numbers, default=0) + 1}", "practice": text,
             "topics": sorted({t.strip() for t in topics if t.strip()}, key=str.lower), "source": TOOL,
             "added": projectdb.js_now()}
    data["practices"].append(entry)
    _save(data, shared)
    return "added", entry


def retire(practice_id: str, shared: Path | None = None) -> dict:
    """Retire one of the analyzer's own practices (kept, hidden, id not reused). Raises PracticeError for an unknown
    id or another tool's practice."""
    data = load(shared)
    for p in data["practices"]:
        if isinstance(p, dict) and p.get("id") == practice_id and not p.get("retired"):
            if p.get("source") != TOOL:
                raise PracticeError(f"{practice_id} was added by {p.get('source')}; only that tool can change it.")
            p["retired"] = projectdb.js_now()
            _save(data, shared)
            return p
    raise PracticeError(f"No practice '{practice_id}'.")
