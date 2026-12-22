"""External programs the analyzer drives: the ArtCraft CLIs, 7-Zip, LibreOffice, pandoc and Tesseract.

Every handler that needs an outside program calls `run()` here, so there is exactly one place that knows where the
programs are installed, how they are started, how long they may take and how their failures are reported.

    wordcraft  Word / RTF / ODT: `info` (JSON), `text`, `convert --markup`        (extract.handle_word)
    pdfcraft   PDF: `info`, `text`, `batch --steps ocr`, `audit`; images: `batch --steps convert,ocr`
                                                                                  (extract.handle_pdf / handle_image)
    gridcraft  spreadsheets: `info --json`, `cat --sheet NAME --csv`               (extract.handle_sheet)
    cadcraft   drawings: `info`, `convert` (to PNG picture and to DXF), `run --cmd "xref {}"`   (extract.handle_cad)
    oda        ODA File Converter: DWG to DXF keeping Civil 3D objects (as proxies with their pictures)   (drawings.py)
    7z         every archive that isn't a plain .zip/.kmz                          (extract._un7zip)
    soffice    LibreOffice headless: old .doc/.ppt/.vsd/.pub converted to a readable format   (readers.py)
    pandoc     Word/ODT/RTF to Markdown, with tracked changes and comments        (readers._read_word)
    tesseract  OCR of a scanned PDF page PdfCraft couldn't read                    (readers._ocr_tesseract)

Design choices:
- Each program is found (find) in, first to last: the folder the user gave `analyze.py install` (saved in
  %LOCALAPPDATA%\\Project Analyzer\\programs.json), its usual folder under "Program Files" (the ProgramFiles
  environment variable, normally C:\\Program Files) or %LOCALAPPDATA%, and the folder Windows recorded when it was
  installed (Apps & features: InstallLocation, or the folder of its icon). Programs are not looked up on PATH, so a
  different program with the same name can't be picked up. `analyze.py check` lists which ones are present.
- A program that is missing, exits with a non-zero code, or runs past its timeout raises ToolError. Handlers either
  let it through (the file's status becomes `failed`), turn it into PasswordProtected when the message mentions a
  password (extract._check_password), or record it as a warning and carry on (status `partial`).
- Programs never get a keyboard (stdin is closed), so one that would stop to ask a question fails instead of hanging
  the run forever.
- Read-only job folder: run() refuses any argument or working folder inside the job folder (readonly.check_tool_args);
  programs only ever get a temporary copy, and run in a temporary folder.

To add a program: add it to PROGRAMS, then call `run("name", [...])` from a handler.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from . import readonly

# Where Windows installs 64-bit programs; falls back to the usual folder if the variable isn't set (e.g. not Windows).
PROGRAM_FILES = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))

LOCAL_PROGRAMS = Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else None

# Folders the user gave `analyze.py install` for programs installed somewhere else: {"7z": "D:\\Apps\\7-Zip\\7z.exe"}
LOCATIONS_FILE = LOCAL_PROGRAMS / "Project Analyzer" / "programs.json" if LOCAL_PROGRAMS else None


@dataclass(frozen=True)
class Program:
    """One external program: where it usually is, and what `analyze.py check` / `install` (and the README's Setup
    table) say about it."""
    title: str
    folder: str         # its usual folder's name under Program Files (or %LOCALAPPDATA%); may end in * (newest wins)
    exe: str            # its command-line executable inside that folder
    registered: str     # how its name starts in Apps & features
    reads: str          # what the analyzer reads with it
    without: str        # what happens when it's missing
    winget: str | None  # its winget package id; None when winget doesn't have it, or shouldn't install it
    source: str         # where to get it by hand
    launcher: bool = False   # an ArtCraft app: installed and kept up to date with the ArtCraft Launcher
    app_path: str = ""       # the name its installer records under Windows' App Paths, when not `exe`'s own


# Most needed first. LibreOffice and 7-Zip are the only readers for their files; a drawing needs ODA File Converter or
# CADCraft, a Word file pandoc or WordCraft, a scan PdfCraft or Tesseract, and with both the second is there for what the
# first can't read.
# The ArtCraft apps come from the ArtCraft Launcher, not winget: winget's ArtCraft packages are far behind (CADCraft 0.7
# there against 0.17 from the launcher, in November 2026), and the launcher keeps them up to date. It puts them in
# Program Files\ArtCraft\<app> (earlier, and winget, Program Files\<app>); find looks in both, for any version.
ARTCRAFT = "the ArtCraft Launcher, https://getartcraft.com"
PROGRAMS = {
    "cadcraft": Program("CADCraft", "CADCraft", "cadcraft-cli.exe", "CADCraft",
                        "drawings, when ODA File Converter isn't installed or can't read one",
                        "without ODA File Converter too, .dwg drawings aren't read (.dxf still is)",
                        None, ARTCRAFT, launcher=True, app_path="cadcraft.exe"),
    "pandoc": Program("pandoc", "Pandoc", "pandoc.exe", "Pandoc",
                      "Word, ODT and RTF, with tracked changes and comments",
                      "WordCraft reads them instead (and without either, they aren't read)", "JohnMacFarlane.Pandoc",
                      "https://pandoc.org"),
    # soffice.com is the console form of LibreOffice: it waits for the conversion and returns its exit code.
    "soffice": Program("LibreOffice", "LibreOffice", "program\\soffice.com", "LibreOffice",
                       "old formats: .doc, .ppt, .pps, .vsd, .pub", "those old formats aren't read",
                       "TheDocumentFoundation.LibreOffice", "https://www.libreoffice.org", app_path="soffice.exe"),
    "7z": Program("7-Zip", "7-Zip", "7z.exe", "7-Zip",
                  "archives other than .zip (.7z, .rar, .tar, .gz ...)", "those archives aren't opened",
                  "7zip.7zip", "https://7-zip.org", app_path="7zFM.exe"),
    "tesseract": Program("Tesseract OCR", "Tesseract-OCR", "tesseract.exe", "Tesseract-OCR",
                         "scanned PDF pages PdfCraft couldn't read", "those pages stay without text",
                         "UB-Mannheim.TesseractOCR", "https://github.com/UB-Mannheim/tesseract/wiki"),
    "pdfcraft": Program("PdfCraft", "PdfCraft", "pdfcraft-cli.exe", "PdfCraft",
                        "OCR of scanned PDFs and of photos, the fake-redaction check, PDFs pdfplumber can't open",
                        "scanned pages go to Tesseract; photos get no OCR; no fake-redaction check",
                        None, ARTCRAFT, launcher=True, app_path="pdfcraft.exe"),
    "wordcraft": Program("WordCraft", "WordCraft", "wordcraft-cli.exe", "WordCraft",
                         "Word files pandoc can't read", "those Word files aren't read",
                         None, ARTCRAFT, launcher=True, app_path="wordcraft.exe"),
    "gridcraft": Program("GridCraft", "GridCraft", "gridcraft-cli.exe", "GridCraft",
                         "spreadsheets markitdown can't read", "those spreadsheets aren't read",
                         None, ARTCRAFT, launcher=True, app_path="gridcraft.exe"),
    # Installs into "ODA\ODAFileConverter <version>"; the newest installed version is used.
    "oda": Program("ODA File Converter", "ODA\\ODAFileConverter *", "ODAFileConverter.exe", "ODAFileConverter",
                   "drawings with their Civil 3D objects: surfaces, alignments, points, profiles, sections and their "
                   "labels, as Civil 3D saved them for programs without Civil 3D",
                   "drawings are read with CADCraft, which leaves every Civil 3D object out", None,
                   "https://www.opendesign.com/guestfiles/oda_file_converter (free)"),
}


# The Python modules the analyzer needs and what for. Here, not in analyze.py, so the window can list what's missing on a
# new computer, where analyze.py can't start yet: it imports them.
MODULES = (("zstandard", "database compression"), ("ezdxf", "drawings"), ("pdfplumber", "PDF text and tables"),
           ("pypdfium2", "fast PDF text (drawing sheets)"),
           ("markitdown", "Excel and PowerPoint"), ("openpyxl", "Excel formats, tab by tab"), ("extract_msg", ".msg emails"),
           ("pypff", ".pst/.ost mailboxes"), ("PIL", "image details"), ("pillow_heif", "iPhone photos (.heic)"))


def saved_locations() -> dict:
    """The program locations the user gave `analyze.py install` ({} when there are none or the file is unreadable)."""
    try:
        data = json.loads(LOCATIONS_FILE.read_text(encoding="utf-8")) if LOCATIONS_FILE else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def exe_in(name: str, folder: str | Path) -> Path | None:
    """The program's executable in `folder` (its install folder; for LibreOffice also its `program` folder), or None."""
    exe = PureWindowsPath(PROGRAMS[name].exe)
    folder = Path(str(folder).strip().strip('"'))
    for candidate in (folder / exe, folder / exe.name, folder):
        if candidate.name.lower() == exe.name.lower() and candidate.is_file():
            return candidate
    return None


def save_location(name: str, exe: Path) -> None:
    """Remember where the user installed a program (LOCATIONS_FILE, outside every job and repository)."""
    locations = saved_locations()
    locations[name] = str(exe)
    LOCATIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    LOCATIONS_FILE.write_text(json.dumps(locations, indent=2) + "\n", encoding="utf-8")


def _registered_folders(title: str) -> list[Path]:
    """Folders Windows recorded for installed programs whose name starts with `title` (the Uninstall keys behind Apps
    & features): InstallLocation, and the folder of DisplayIcon. Only read; empty where there's no registry."""
    try:
        import winreg
    except ImportError:
        return []
    folders = []
    uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive, key in ((winreg.HKEY_LOCAL_MACHINE, uninstall),
                      (winreg.HKEY_LOCAL_MACHINE, uninstall.replace("SOFTWARE", "SOFTWARE\\WOW6432Node")),
                      (winreg.HKEY_CURRENT_USER, uninstall)):
        try:
            root = winreg.OpenKey(hive, key)
        except OSError:
            continue
        with root:
            for index in range(winreg.QueryInfoKey(root)[0]):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, index)) as entry:
                        if not str(winreg.QueryValueEx(entry, "DisplayName")[0]).lower().startswith(title.lower()):
                            continue
                        for value in ("InstallLocation", "DisplayIcon"):
                            try:
                                text = str(winreg.QueryValueEx(entry, value)[0]).split(",")[0].strip().strip('"')
                            except OSError:
                                continue
                            if text:
                                folders.append(Path(text) if value == "InstallLocation" else Path(text).parent)
                except OSError:
                    continue
    return folders


APP_PATHS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"


def _app_path_folders(names: tuple[str, ...]) -> list[Path]:
    """Folders Windows' App Paths records for these program names (HKCU, the person's own, then HKLM). An installer
    that lets the person choose the folder records its program here even when Apps & features gets no folder: the
    ArtCraft Launcher's apps, installed in F:\\cadcraft\\CADCraft, were found nowhere else. Only read."""
    try:
        import winreg
    except ImportError:
        return []
    folders = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for name in names:
            try:
                with winreg.OpenKey(hive, rf"{APP_PATHS}\{name}") as key:
                    value = str(winreg.QueryValueEx(key, "")[0]).strip().strip('"')
            except OSError:
                continue
            if value:
                folders.append(Path(os.path.expandvars(value)).parent)
    return list(dict.fromkeys(folders))


LAUNCHER_EXE = "artcraft-launcher.exe"
# The folder the ArtCraft Launcher puts its apps in (Program Files\ArtCraft\CADCraft), and earlier ones put them next
# to each other (Program Files\CADCraft): both are looked in, and the launcher's own folder name may change too.
ARTCRAFT_FOLDER = "ArtCraft"


def _bases() -> list[Path]:
    """Where programs are installed: Program Files (64- and 32-bit), and for the user %LOCALAPPDATA%\\Programs and
    %LOCALAPPDATA% itself."""
    found = [PROGRAM_FILES, Path(os.environ["ProgramFiles(x86)"]) if os.environ.get("ProgramFiles(x86)") else None,
             LOCAL_PROGRAMS / "Programs" if LOCAL_PROGRAMS else None, LOCAL_PROGRAMS]
    return [base for i, base in enumerate(found) if base and base not in found[:i]]


def _version_key(path: Path) -> tuple:
    """Sorts copies of one program oldest first: by the version numbers in its folder names ("ODAFileConverter
    27.9.0", "CADCraft\\0.18.1"), then by the file's modified time (an updater replaces the file in place)."""
    numbers = [int(n) for part in path.parent.parts[-3:] for n in re.findall(r"\d+", part)]
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0
    return numbers, mtime


def _installed_copies(program: Program) -> list[Path]:
    """Every copy of `program`'s executable in the usual places, whatever version it is: its folder under each base
    (and, for an ArtCraft app, under the ArtCraft folder), the folder name followed by anything (a version: "Pandoc",
    "Pandoc 3.6", "ODAFileConverter 27.9.0"), and one folder level below that (a version folder inside it). Only
    looked at, never run."""
    exe = PureWindowsPath(program.exe)
    folder = PureWindowsPath(program.folder.rstrip("*").rstrip())
    parents = []
    for base in _bases():
        parents.append(base / folder.parent)
        if program.launcher:
            parents += [base / ARTCRAFT_FOLDER / folder.parent, *(p for p in base.glob(ARTCRAFT_FOLDER + "*")
                                                                  if p.is_dir())]
    found = []
    for parent in dict.fromkeys(parents):
        try:
            folders = [f for f in parent.glob(folder.name + "*") if f.is_dir()]
        except OSError:
            continue
        for f in folders:
            found += [c for c in (f / exe, *f.glob("*/" + exe.as_posix())) if c.is_file()]
    return sorted(set(found), key=_version_key)


def artcraft_launcher() -> Path | None:
    """The ArtCraft Launcher, which installs the ArtCraft apps and keeps them up to date, or None when it isn't
    installed. It installs for the user (%LOCALAPPDATA%\\Programs\\ArtCraft\\Launcher, earlier ...\\ArtCraft
    Launcher), and Apps & features records no folder for it, so every ArtCraft folder is looked in, one or two levels
    deep. First, where Windows' App Paths says it is: installed in a folder of the person's choosing (F:\\artcraft),
    the copy in %LOCALAPPDATA%\\ArtCraft Launcher is only its update helper."""
    for folder in _app_path_folders((LAUNCHER_EXE,)):
        if (folder / LAUNCHER_EXE).is_file():
            return folder / LAUNCHER_EXE
    places = []
    for base in _bases():
        for top in (p for p in base.glob(ARTCRAFT_FOLDER + "*") if p.is_dir()):
            places += [top, *(p for p in top.iterdir() if p.is_dir())]
    for folder in places + _registered_folders("ArtCraft Launcher"):
        if (folder / LAUNCHER_EXE).is_file():
            return folder / LAUNCHER_EXE
    return None


def find(name: str) -> Path:
    """Where the program is: the saved location, where Windows' App Paths says its installer put it (a folder of the
    person's choosing), the newest copy in its usual folders (any version: the ArtCraft apps update themselves all the
    time), then the folder Apps & features recorded. When it isn't anywhere, its usual place (so a missing program
    reports where it was looked for)."""
    program = PROGRAMS[name]
    saved = saved_locations().get(name)
    if saved and Path(saved).is_file():
        return Path(saved)
    names = tuple(dict.fromkeys(n for n in (program.app_path, PureWindowsPath(program.exe).name) if n))
    for folder in _app_path_folders(names):
        found = exe_in(name, folder)
        if found:
            return found
    copies = _installed_copies(program)
    if copies:
        return copies[-1]
    for folder in _registered_folders(program.registered):
        found = exe_in(name, folder)
        if found:
            return found
    usual_folder = program.folder.rstrip("*").rstrip() + (" <version>" if program.folder.endswith("*") else "")
    return (PROGRAM_FILES / ARTCRAFT_FOLDER if program.launcher else PROGRAM_FILES) / usual_folder / program.exe


# Tool name (as used in run("name", ...)) -> full path of its command-line executable.
TOOLS = {name: find(name) for name in PROGRAMS}

# Keep console windows from flashing up for every call on Windows.
# (CREATE_NO_WINDOW only exists in Python on Windows; elsewhere the flag is 0, meaning "no special flags".)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _hidden() -> subprocess.STARTUPINFO | None:
    """Start a program with its windows hidden (SW_HIDE): ODA File Converter, a window program, then never shows its
    window while it converts. Console programs are unaffected. None off Windows."""
    if not hasattr(subprocess, "STARTUPINFO"):
        return None
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0
    return info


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


def real_place(folder: Path) -> str:
    """Where Windows really opens a folder, which isn't always where its path says; "" when it can't be opened."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                     wintypes.DWORD, wintypes.HANDLE)
    kernel32.GetFinalPathNameByHandleW.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.CreateFileW(str(folder), 0, 7, None, 3, 0x02000000, None)   # 3: open; 0x02000000: a folder too
    if handle in (None, wintypes.HANDLE(-1).value):
        return ""
    try:
        place = ctypes.create_unicode_buffer(1024)
        kernel32.GetFinalPathNameByHandleW(handle, place, 1024, 0)
        return place.value
    finally:
        kernel32.CloseHandle(handle)


def private_view() -> bool:
    """True when this process sees a packaged Windows app's private copy of AppData, as everything started from the
    Claude desktop app does. What is installed from here with `pip --user`, say, is then invisible to the rest of the
    computer, a double-click and a scheduled task included, though from here it all seems to work.

    Windows' own "which package am I in" says nothing here, since these processes have no package identity. What is
    asked is where a new file really goes: a file that exists outside is read from outside, so the per-user Python
    folder, asked first, opens in the app's folder only until something installs it for real. A new file, made and
    removed here, always lands in the app's folder.

    Python from the Microsoft Store is a packaged app itself, so its own AppData always goes to its own package
    (...\\Packages\\PythonSoftwareFoundation.Python.3.12_...): what it installs, it sees, and so does every other start
    of it. Only a redirection into another app's package counts. Worked out once per process (it makes and removes a
    file to tell)."""
    global _PRIVATE_VIEW
    if _PRIVATE_VIEW is None:
        _PRIVATE_VIEW = _redirected_elsewhere()
    return _PRIVATE_VIEW


_PRIVATE_VIEW: bool | None = None


def _redirected_elsewhere() -> bool:
    """The work of private_view: whether a new file in AppData lands in a package other than this Python's own."""
    try:
        folder = Path(os.environ.get("APPDATA", "")) / "Python"
        if folder.is_dir() and _other_package(real_place(folder)):
            return True
        local = os.environ.get("LOCALAPPDATA")
        if not local or not Path(local).is_dir():
            return False
        probe = Path(local) / f"project-analyzer-where-{os.getpid()}-{time.time_ns()}.tmp"
        probe.write_bytes(b"")
        try:
            return _other_package(real_place(probe))
        finally:
            probe.unlink(missing_ok=True)
    except (AttributeError, OSError):
        return False


def _other_package(place: str) -> bool:
    """True when `place` (where Windows really put a file) is in an app package's folder that isn't this Python's own:
    '...\\AppData\\Local\\Packages\\Claude_pzs8sxrjxfjjc\\LocalCache\\...' is, under Store Python
    '...\\Packages\\PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0\\...' isn't.

    >>> _other_package(r"C:\\Users\\x\\AppData\\Local\\Packages\\Claude_pzs8sxrjxfjjc\\LocalCache\\Roaming\\Python")
    True
    >>> _other_package(r"C:\\Users\\x\\AppData\\Roaming\\Python")
    False
    """
    parts = place.replace("/", "\\").split("\\")
    lower = [p.lower() for p in parts]
    if "packages" not in lower or lower.index("packages") + 1 >= len(parts):
        return False
    package = lower[lower.index("packages") + 1]
    return package not in own_packages()


def own_packages() -> set[str]:
    """The package family names (lower case) this Python runs as: the one Windows says this process has (none for a
    python.org Python, nor for one started from the Claude app), and the one its own folder is in (Store Python lives in
    'C:\\Program Files\\WindowsApps\\PythonSoftwareFoundation.Python.3.12_3.12.10_x64__qbz5n2kfra8p0': name, version,
    platform, then the publisher after '__')."""
    found = set()
    try:
        import ctypes

        length = ctypes.c_uint32(0)
        kernel32 = ctypes.windll.kernel32
        # 122: ERROR_INSUFFICIENT_BUFFER, the answer when the process has a package (15700 when it has none).
        if kernel32.GetCurrentPackageFamilyName(ctypes.byref(length), None) == 122:
            name = ctypes.create_unicode_buffer(length.value)
            if kernel32.GetCurrentPackageFamilyName(ctypes.byref(length), name) == 0:
                found.add(name.value.lower())
    except (AttributeError, OSError):
        pass
    for folder in (sys.base_prefix, os.path.dirname(sys.executable)):
        for part in folder.replace("/", "\\").split("\\"):
            if "__" in part and "_" in part.split("__")[0]:
                name, publisher = part.split("_")[0], part.split("__")[-1]
                found.add(f"{name}_{publisher}".lower())
    return found


PRIVATE_VIEW_NOTE = ("NOTE: this is running inside a packaged app, which sees a private copy of AppData, so what shows here "
                     "may not be what the rest of Windows sees. Python packages installed from here reach only this app. "
                     "Double-click Project Analyzer.pyw and use What's installed, or use a Windows terminal.")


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
            startupinfo=_hidden(),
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
