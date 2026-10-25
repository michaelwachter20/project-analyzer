"""External programs the analyzer drives: the ArtCraft CLIs and 7-Zip."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

PROGRAM_FILES = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))

TOOLS = {
    "wordcraft": PROGRAM_FILES / "WordCraft" / "wordcraft-cli.exe",
    "pdfcraft": PROGRAM_FILES / "PdfCraft" / "pdfcraft-cli.exe",
    "gridcraft": PROGRAM_FILES / "GridCraft" / "gridcraft-cli.exe",
    "cadcraft": PROGRAM_FILES / "CADCraft" / "cadcraft-cli.exe",
    "7z": PROGRAM_FILES / "7-Zip" / "7z.exe",
}

# Keep console windows from flashing up for every call on Windows.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ToolError(Exception):
    """A tool ran but failed, timed out, or isn't installed."""

    def __init__(self, tool: str, message: str):
        super().__init__(f"{tool}: {message}")
        self.tool = tool
        self.message = message

    @property
    def password_protected(self) -> bool:
        text = self.message.lower()
        return "password" in text or "encrypt" in text


@dataclass
class ToolResult:
    stdout: str
    stderr: str


def available(tool: str) -> bool:
    return TOOLS[tool].exists()


def run(tool: str, args: list[str], timeout: float = 180, cwd: str | None = None) -> ToolResult:
    exe = TOOLS[tool]
    if not exe.exists():
        raise ToolError(tool, f"not installed ({exe})")
    try:
        proc = subprocess.run(
            [str(exe), *args],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            cwd=cwd,
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        raise ToolError(tool, f"timed out after {int(timeout)} s") from None
    stdout = proc.stdout.decode("utf-8", errors="replace")
    stderr = proc.stderr.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        detail = (stderr.strip() or stdout.strip() or f"exit code {proc.returncode}")[:2000]
        raise ToolError(tool, detail)
    return ToolResult(stdout, stderr)
