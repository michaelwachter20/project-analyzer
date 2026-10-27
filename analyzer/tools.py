"""External programs the analyzer drives: the ArtCraft CLIs, 7-Zip, LibreOffice, pandoc and Tesseract.

Every handler that needs an outside program calls `run()` here, so there is exactly one place that knows where the
programs are installed, how they are started, how long they may take and how their failures are reported.

    wordcraft  Word / RTF / ODT: `info` (JSON), `text`, `convert --markup`        (extract.handle_word)
    pdfcraft   PDF: `info`, `text`, `batch --steps ocr`, `audit`; images: `batch --steps convert,ocr`
                                                                                  (extract.handle_pdf / handle_image)
    gridcraft  spreadsheets: `info --json`, `cat --sheet NAME --csv`               (extract.handle_sheet)
    cadcraft   drawings: `info`, `convert` (to PNG picture and to DXF), `run --cmd "xref {}"`   (extract.handle_cad)
    7z         every archive that isn't a plain .zip/.kmz                          (extract._un7zip)
    soffice    LibreOffice headless: old .doc/.ppt/.vsd/.pub converted to a readable format   (readers.py)
    pandoc     Word/ODT/RTF to Markdown, with tracked changes and comments        (readers._read_word)
    tesseract  OCR of a scanned PDF page PdfCraft couldn't read                    (readers._ocr_tesseract)

Design choices:
- The programs are found at fixed places under "Program Files" (the ProgramFiles environment variable, normally
  C:\\Program Files). They are not looked up on PATH, so a different program with the same name can't be picked up.
  `analyze.py check` lists which ones are present.
- A program that is missing, exits with a non-zero code, or runs past its timeout raises ToolError. Handlers either
  let it through (the file's status becomes `failed`), turn it into PasswordProtected when the message mentions a
  password (extract._check_password), or record it as a warning and carry on (status `partial`).
- Programs never get a keyboard (stdin is closed), so one that would stop to ask a question fails instead of hanging
  the run forever.
- Read-only job folder: run() refuses any argument or working folder inside the job folder (readonly.check_tool_args);
  programs only ever get a temporary copy, and run in a temporary folder.

To add a program: add its path to TOOLS, then call `run("name", [...])` from a handler.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import readonly

# Where Windows installs 64-bit programs; falls back to the usual folder if the variable isn't set (e.g. not Windows).
PROGRAM_FILES = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))

LOCAL_PROGRAMS = Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else None


def _first(*candidates: Path | None) -> Path:
    """The first candidate that exists, else the first one (so a missing program reports its usual place)."""
    real = [c for c in candidates if c is not None]
    return next((c for c in real if c.exists()), real[0])


# Tool name (as used in run("name", ...)) -> full path of its command-line executable.
TOOLS = {
    "wordcraft": PROGRAM_FILES / "WordCraft" / "wordcraft-cli.exe",
    "pdfcraft": PROGRAM_FILES / "PdfCraft" / "pdfcraft-cli.exe",
    "gridcraft": PROGRAM_FILES / "GridCraft" / "gridcraft-cli.exe",
    "cadcraft": PROGRAM_FILES / "CADCraft" / "cadcraft-cli.exe",
    "7z": PROGRAM_FILES / "7-Zip" / "7z.exe",
    # soffice.com is the console form of LibreOffice: it waits for the conversion and returns its exit code.
    "soffice": PROGRAM_FILES / "LibreOffice" / "program" / "soffice.com",
    # pandoc installs per user (winget / the MSI's default) or for everyone.
    "pandoc": _first(LOCAL_PROGRAMS / "Pandoc" / "pandoc.exe" if LOCAL_PROGRAMS else None,
                     PROGRAM_FILES / "Pandoc" / "pandoc.exe"),
    "tesseract": PROGRAM_FILES / "Tesseract-OCR" / "tesseract.exe",
}

# Keep console windows from flashing up for every call on Windows.
# (CREATE_NO_WINDOW only exists in Python on Windows; elsewhere the flag is 0, meaning "no special flags".)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ToolError(Exception):
    """A tool ran but failed, timed out, or isn't installed.

    str(error) is "tool: message" (e.g. "pdfcraft: timed out after 300 s"); `tool` and `message` are also kept
    separately so handlers can show just the message in a warning.
    """

    def __init__(self, tool: str, message: str):
        """`tool`: the TOOLS key that failed. `message`: what went wrong (the program's error output, already cut
        to at most 2000 characters by run(), or a short description such as "not installed (...)")."""
        super().__init__(f"{tool}: {message}")
        self.tool = tool
        self.message = message

    @property
    def password_protected(self) -> bool:
        """True when the tool's message suggests the file is password protected or encrypted.

        A plain text check, because the tools have no dedicated exit code for it: any message containing "password"
        or "encrypt" (any case) counts. extract._check_password uses this to raise PasswordProtected, which gives the
        file the status `password` instead of `failed`.
        """
        text = self.message.lower()
        return "password" in text or "encrypt" in text


@dataclass
class ToolResult:
    """What a successful run printed. Both are decoded as UTF-8; undecodable bytes become the replacement
    character (U+FFFD)."""

    stdout: str  # standard output: the text, JSON or listing the command produced
    stderr: str  # standard error: usually progress or warnings; ignored by most callers when the exit code was 0


def available(tool: str) -> bool:
    """True when the executable for `tool` (a key of TOOLS) exists at its expected place. Raises KeyError for an
    unknown tool name."""
    return TOOLS[tool].exists()


def run(tool: str, args: list[str], timeout: float = 180, cwd: str | None = None) -> ToolResult:
    """Run one of the TOOLS with `args` and return what it printed.

    Parameters:
        tool     a key of TOOLS, e.g. "pdfcraft".
        args     the command-line arguments, one list item each (no shell, so spaces in paths need no quoting).
        timeout  seconds before the program is killed. The default of 3 minutes suits quick commands; handlers pass
                 longer limits for slow ones (e.g. OCR scales with the page count, 7-Zip gets an hour).
        cwd      folder to run the program in (None = the system's temporary folder, never the job folder).

    Returns a ToolResult when the program exits with code 0.

    Raises ToolError when the program isn't installed, runs longer than `timeout` (subprocess.run then kills it), or
    exits with a non-zero code. In the last case the message is the program's error output (or, if empty, its normal
    output, or "exit code N"), cut to 2000 characters so a chatty tool can't flood the database's error column.

    Example:
        text = run("pdfcraft", ["text", str(job.local)], timeout=300).stdout
    """
    exe = TOOLS[tool]
    if not exe.exists():
        raise ToolError(tool, f"not installed ({exe})")
    if cwd is None:
        cwd = tempfile.gettempdir()
    readonly.check_tool_args(args, cwd)
    try:
        proc = subprocess.run(
            [str(exe), *args],
            capture_output=True,  # all output is kept in memory; fine for text, even of a long document
            stdin=subprocess.DEVNULL,  # no keyboard: a prompt (e.g. "enter password") fails instead of waiting
            timeout=timeout,
            cwd=cwd,
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        # "from None" hides the long subprocess traceback; the message says all that matters.
        raise ToolError(tool, f"timed out after {int(timeout)} s") from None
    stdout = proc.stdout.decode("utf-8", errors="replace")
    stderr = proc.stderr.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        # Note: some commands use a non-zero exit code to report findings rather than a crash (pdfcraft `audit`
        # does, see extract.handle_pdf); the caller decides what the message means.
        detail = (stderr.strip() or stdout.strip() or f"exit code {proc.returncode}")[:2000]
        raise ToolError(tool, detail)
    return ToolResult(stdout, stderr)
