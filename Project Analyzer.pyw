"""Double-click this file to open Project Analyzer's window (analyzer/window.py).

With the .pyw ending Windows opens it without a console window. So nothing printed would be seen, and anything that
stops it from opening is shown in a message box.

Windows opens it with the Python launcher's default, which can be an older Python than the one Project Analyzer is
installed for, on a PC that has both. So an older Python doesn't stop here: it looks for Python 3.12 or newer and starts
this file again with that one. For the same reason this file avoids anything an old Python can't read.

The window runs as a second process, and this one waits for it: a window that dies can't report how it died, but this
one can note its exit code and tell the person. Closing the window normally ends both.

`--version` prints the version without opening anything, for the self-test. `--window` is the window itself.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
NEEDED = (3, 12)
NO_WINDOW = 0x08000000   # subprocess.CREATE_NO_WINDOW, which an old Python may not have

sys.path.insert(0, str(HERE.parent))


def tell(message):
    """A Windows message box, which needs nothing but Windows."""
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, message, "Project Analyzer", 0x10)


def best_python(listing):
    """The path of the newest Python of at least NEEDED in the Python launcher's list (`py -0p`), else None.

    >>> best_python(" -3.8-64   C:\\\\P38\\\\python.exe\\n -3.12-64 * C:\\\\P312\\\\python.exe\\n -3.13-64  C:\\\\P313\\\\python.exe")
    'C:\\\\P313\\\\python.exe'
    >>> best_python(" -3.8-64   C:\\\\P38\\\\python.exe") is None
    True
    """
    found = []
    for line in listing.splitlines():
        match = re.match(r"\s*-V?:?(\d+)\.(\d+)\S*\s+\*?\s*(.+\S)\s*$", line)
        if match and (int(match.group(1)), int(match.group(2))) >= NEEDED:
            found.append((int(match.group(1)), int(match.group(2)), match.group(3)))
    return max(found)[2] if found else None


def newer_python():
    """A Python of at least NEEDED on this PC, its windowless form when it has one, or None."""
    launcher = shutil.which("py")
    if not launcher:
        return None
    try:
        listing = subprocess.run([launcher, "-0p"], capture_output=True, universal_newlines=True, timeout=20,
                                 creationflags=NO_WINDOW, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    python = best_python(listing or "")
    if not python:
        return None
    windowless = Path(python).with_name("pythonw.exe")
    return str(windowless if windowless.exists() else python)


def installed_for():
    """The windowless Python the packages were last found installed for, when it isn't this one and is still there,
    else None. Packages go in a folder of each Python's own, and a double-click runs the launcher's newest: after a
    newer Python is installed, the window would otherwise open with every package missing (the window notes its own
    Python once it finds them all, window.remember_python)."""
    import json
    import os

    folder = os.environ.get("PROJECT_ANALYZER_SETTINGS") or os.path.join(os.environ.get("LOCALAPPDATA", ""),
                                                                          "Project Analyzer")
    try:
        with open(os.path.join(folder, "window.json"), encoding="utf-8") as f:
            python = json.load(f).get("python") or ""
    except (OSError, ValueError, AttributeError):
        return None
    windowless = Path(python).with_name("pythonw.exe") if python else None
    if not windowless or not windowless.exists():
        return None
    if os.path.normcase(str(windowless)) == os.path.normcase(str(Path(sys.executable).with_name("pythonw.exe"))):
        return None
    return str(windowless)


def watch(command):
    """Run the window and wait for it. Any exit but a normal close is noted and told, since the window can't do that
    itself: a crash deep in Tcl or Windows, or something ending it from outside. Returns its exit code."""
    code = subprocess.call(command)
    if code:
        from analyzer import actions

        actions.note_problem("the window ended by itself with exit code {} (0x{:08X})".format(code, code & 0xFFFFFFFF))
        tell("Project Analyzer's window closed unexpectedly (code {}). Anything that was reading goes on without it, and "
             "nothing read is lost. Open it again to follow it.\n\nDetails: {}".format(
                 code, actions.LOG_FOLDER / actions.PROBLEM_FILE_NAME))
    return code


def main():
    if "--version" in sys.argv:
        from analyzer import __version__

        print(__version__)
        return 0
    if sys.version_info < NEEDED:
        python = newer_python()
        if python:
            subprocess.Popen([python, str(HERE)])
            return 0
        tell("Project Analyzer needs Python 3.12 or newer, and this is Python {}.{}.\n\n"
             "Get it from https://www.python.org/downloads/, then open this again.".format(*sys.version_info[:2]))
        return 1
    if "--window" not in sys.argv:
        return watch([installed_for() or sys.executable, str(HERE), "--window"])
    try:
        from analyzer.window import main as open_window
    except ImportError as error:
        tell("Project Analyzer's window can't open: {}\n\nInstall Python again from "
             "https://www.python.org/downloads/ with \"tcl/tk\" ticked.".format(error))
        return 1
    return open_window()


if __name__ == "__main__":
    sys.exit(main())
