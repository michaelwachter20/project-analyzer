"""Copy the contract files into the sibling MCP checkouts that are present, and print their SHA-256.

    python schema/sync_copies.py            copy, then print what was copied
    python schema/sync_copies.py --check    copy nothing; list the copies that differ (exit code 1 if any)

A developer tool: no program of the suite uses it at runtime, and each MCP ships its own copy (docs/suite-knowledge.md,
"Each tool works alone"). The MCP repositories are expected next to this one (..\\civil3d-mcp-unified, ..\\tbc-mcp);
one that isn't there is skipped. Each MCP's tests compare its copies with the SHA-256 recorded in its own tests, so
after a change here, paste the printed hashes there too.
"""
from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SIBLINGS = HERE.parent.parent
# Contract file -> where each MCP keeps its copy (relative to its repository).
COPIES = {
    "project-db.sql": {"civil3d-mcp-unified": "src/tools/project-db.sql", "tbc-mcp": "mcp_server/project-db.sql"},
    "fixture.db": {"civil3d-mcp-unified": "tests/fixtures/fixture.db", "tbc-mcp": "tests/fixtures/fixture.db"},
    "fixture-practices.json": {"civil3d-mcp-unified": "tests/fixtures/fixture-practices.json",
                               "tbc-mcp": "tests/fixtures/fixture-practices.json"},
}


def sha256(path: Path) -> str:
    """SHA-256 of the file, with CRLF read as LF for text files (Git may check them out either way)."""
    data = path.read_bytes()
    if path.suffix != ".db":
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def main(argv: list[str]) -> int:
    """Copy each contract file to the MCP checkouts beside this repository (or, with --check in `argv`, only list
    the copies that differ), printing each file's SHA-256 and what happened to each copy. A checkout that isn't there
    is skipped.

    Returns:
        The exit code: 1 when --check found a copy that differs, else 0.
    """
    check = "--check" in argv
    differ = 0
    for name, targets in COPIES.items():
        source = HERE / name
        print(f"{name}  {sha256(source)}")
        for repo, rel in targets.items():
            target = SIBLINGS / repo / rel
            if not (SIBLINGS / repo).is_dir():
                print(f"    {repo}: not checked out here, skipped")
                continue
            same = target.exists() and sha256(target) == sha256(source)
            if same:
                print(f"    {repo}: up to date")
            elif check:
                differ += 1
                print(f"    {repo}: DIFFERS ({rel})")
            else:
                shutil.copyfile(source, target)
                print(f"    {repo}: copied to {rel}")
    return 1 if differ else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
