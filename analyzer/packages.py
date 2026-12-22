"""Installing Project Analyzer's Python packages (requirements.txt), for a Python they're all published for.

A Python newer than its packages can't have them: on a computer whose newest Python is 3.15, markitdown needs
onnxruntime, which has no packages for 3.15 yet, so `pip install -r requirements.txt` refused the whole list and
installed nothing, and the window opened with every package missing. So before installing, pip is asked whether the
whole list can be installed (`--dry-run`), first for the Python running Project Analyzer, then for each other
Python of at least NEEDED the Python launcher knows (`py -0p`), newest first. The first one that can have them all
gets them. When that isn't the one running, it's noted in the window's settings ("python" in window.json), and a
double-click opens the window with it from then on (Project Analyzer.pyw, installed_for).

When no Python here can have them all, the packages are installed one at a time for the one running, so one that
can't be installed doesn't stop the others, and the person is told which are missing and that Python 3.12 has them.

Only the standard library is used here: this runs before any package is installed.
`python -m analyzer.packages`, in Project Analyzer's folder, does it.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
REQUIREMENTS = REPO / "requirements.txt"
NEEDED = (3, 12)
SUGGESTED = "3.12"      # the version to install when no Python here can have every package
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def running_python() -> Path:
    """python.exe beside the running Python (which may be pythonw.exe when the window was started by a double click)."""
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return console if console.exists() else exe


def parse_launcher(listing: str) -> list[tuple[tuple[int, int], str]]:
    """The Pythons of at least NEEDED in the Python launcher's list (`py -0p`), newest first: [((major, minor), path)].

    >>> parse_launcher(" -V:3.15 *  C:/P315/python.exe\\n -V:3.12  F:/P312/python.exe\\n -3.11-64 C:/P311/python.exe")
    [((3, 15), 'C:/P315/python.exe'), ((3, 12), 'F:/P312/python.exe')]
    """
    found = []
    for line in listing.splitlines():
        match = re.match(r"\s*-V?:?(\d+)\.(\d+)\S*\s+\*?\s*(.+\S)\s*$", line)
        if match and (int(match.group(1)), int(match.group(2))) >= NEEDED:
            found.append(((int(match.group(1)), int(match.group(2))), match.group(3)))
    return sorted(found, key=lambda item: item[0], reverse=True)


def candidates(running: Path, running_version: tuple[int, int], listing: str) -> list[Path]:
    """The Pythons to try, in order: the one running (when it's new enough), then the launcher's, newest first, each
    once.

    >>> listing = " -V:3.15 *  C:/P315/python.exe\\n -V:3.13  D:/P313/python.exe\\n -V:3.12  F:/P312/python.exe"
    >>> [p.as_posix() for p in candidates(Path("C:/P315/python.exe"), (3, 15), listing)]
    ['C:/P315/python.exe', 'D:/P313/python.exe', 'F:/P312/python.exe']
    >>> [p.as_posix() for p in candidates(Path("C:/P311/python.exe"), (3, 11), listing)][0]
    'C:/P315/python.exe'
    """
    found = [running] if running_version >= NEEDED else []
    found += [Path(path) for _version, path in parse_launcher(listing)]
    unique, seen = [], set()
    for python in found:
        key = os.path.normcase(str(python))
        if key not in seen:
            seen.add(key)
            unique.append(python)
    return unique


def launcher_listing() -> str:
    """The Python launcher's list of Pythons (`py -0p`); "" without the launcher."""
    launcher = shutil.which("py")
    if not launcher:
        return ""
    try:
        done = subprocess.run([launcher, "-0p"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                              creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ""
    return getattr(done, "stdout", "") or ""


def requirements() -> list[str]:
    """requirements.txt's lines that name a package (comments and blank lines left out).

    >>> all(not line.startswith("#") and line for line in requirements())
    True
    """
    lines = [line.split("#")[0].strip() for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines()]
    return [line for line in lines if line]


def _pip(python: Path, *args: str) -> list[str]:
    """A pip command for `python`: per user (no administrator needed), without pip's own update notice."""
    return [str(python), "-m", "pip", "install", "--user", "--disable-pip-version-check", *args]


def _code(done) -> int:
    """A finished command's exit code (a stand-in for subprocess.run in the self-test may return nothing: 0)."""
    return getattr(done, "returncode", 0) or 0


def can_have_all(python: Path, run=None) -> tuple[bool, str]:
    """Whether pip can install every package for `python`, asked without installing (`--dry-run`): (yes, why not).
    A pip too old to know --dry-run gets the benefit of the doubt: the install itself will say."""
    run = run or subprocess.run
    try:
        done = run(_pip(python, "--dry-run", "--quiet", "-r", str(REQUIREMENTS)), capture_output=True, text=True,
                   stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except OSError as error:
        return False, str(error)
    said = (getattr(done, "stdout", "") or "") + (getattr(done, "stderr", "") or "")
    if _code(done) == 0 or "no such option" in said:
        return True, ""
    errors = [line.strip() for line in said.splitlines() if line.strip().startswith("ERROR")]
    reasons = [line.strip() for line in said.splitlines() if " depends on " in line or "from versions" in line]
    return False, " ".join([*errors[:1], *reasons[:1]]) or "pip couldn't install the list"


def version_of(python: Path, run=None) -> str:
    """A Python's version, like "3.12" ("" when it can't be asked)."""
    run = run or subprocess.run
    try:
        done = run([str(python), "-c", "import sys; print('%d.%d' % sys.version_info[:2])"], capture_output=True,
                   text=True, timeout=30, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (getattr(done, "stdout", "") or "").strip()


def note(python: Path) -> None:
    """Note `python` as the window's Python, so a double-click opens the window with it (Project Analyzer.pyw)."""
    from . import actions

    saved = actions.settings()
    saved["python"] = str(python)
    actions.save_settings(saved, new_python=True)


def install(say=print, run=None, listing: str | None = None) -> int:
    """Install the packages for the first Python that can have them all, or else one at a time for the one running
    (see the module's description). 0 when every package is installed, 1 when some couldn't be. `run` stands in
    for subprocess.run (looked up when called, so a stand-in put there later is used too)."""
    run = run or subprocess.run
    running = running_python()
    pythons = candidates(running, sys.version_info[:2], launcher_listing() if listing is None else listing)
    if not pythons:
        say(f"Project Analyzer needs Python {NEEDED[0]}.{NEEDED[1]} or newer, and none is installed. Get Python "
            f"{SUGGESTED} from https://www.python.org/downloads/ and install the packages again.")
        return 1
    for python in pythons:
        version = version_of(python, run) or "?"
        say(f"Checking that every package is published for Python {version} ({python})...")
        ok, why = can_have_all(python, run)
        if not ok:
            say(f"  Not for Python {version}: {why}")
            continue
        say(f"Installing the packages for Python {version}.")
        if _code(run(_pip(python, "-r", str(REQUIREMENTS)), stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)):
            say(f"pip couldn't install them for Python {version}; trying the next Python.")
            continue
        if os.path.normcase(str(python)) != os.path.normcase(str(running)):
            note(python)
            say(f"\nThe packages are installed for Python {version} ({python}), not for the Python running now "
                f"({sys.version.split()[0]}). Project Analyzer opens with Python {version} from now on: close its "
                "window and open it again.")
        else:
            say("\nThe packages are installed.")
        return 0
    say(f"\nNo Python on this computer can have every package. Installing them one at a time for Python "
        f"{sys.version.split()[0]}, so the others still are.")
    missing = [line for line in requirements()
               if _code(run(_pip(running, line), stdin=subprocess.DEVNULL, creationflags=NO_WINDOW))]
    if not missing:
        say("\nThe packages are installed.")
        return 0
    say(f"\nNot installed: {', '.join(missing)}. The files they read aren't read. Python {SUGGESTED} has them all: "
        f"get it from https://www.python.org/downloads/ (it can stay beside this one) and install the packages again.")
    return 1


if __name__ == "__main__":
    sys.exit(install(lambda text: print(text, flush=True)))
