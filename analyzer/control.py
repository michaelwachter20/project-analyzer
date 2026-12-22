"""Working on the window together: a person at the screen, and an AI or a script at the command line, on one window.

    python control.py open-window                        open the window, if it isn't open
    python control.py state                              what it's showing and doing, and any question it's asking
    python control.py open search query=culvert          go to a page, filling fields in
    python control.py start                              press the page's start button
    python control.py wait                               until it's finished, or a question needs an answer
    python control.py results --tail 40                  what the page shows
    python control.py answer yes                         answer the question on screen
    python control.py history                            what the person and the command line each did
    python control.py press "Open the folder"            press any button on screen, by its words
    python control.py picture window.png                 a picture of the window
    python control.py layout                             anything on screen that's cut off or doesn't fit

The rest are in `python control.py --help`. Everything goes through the window's own buttons and pages, so what a person
sees is what happens: the same questions, the same checks, the same refusals while another program works on the job. The
window shows what the command line did, and `history` shows the other way round, so each can see what the other did.

How it works: the open window listens on this computer only (127.0.0.1), on a port Windows picks, and writes the port and
a random token to a file in %LOCALAPPDATA%\\Project Analyzer, which only this Windows user can read. A request without
the token is refused. Requests wait in a queue for the window's own thread, because tkinter can only be used from there.
A request that starts something is answered first and done just after, so a question on screen can't hold up the answer.

Both sides are here: `Link` is the window's (window.App.start_link makes one; App.answer_link hands each request to an
App._link_<command> method), `send` and `main` the command line's (the repo's control.py calls main). It changes no
job and no database itself: everything it does is something the window's own pages do.

This file uses only the standard library, so it works before the Python packages are installed.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import actions, tools

LINK_PREFIX = "window-link-"
WAIT_FOR_WINDOW = 25      # seconds a request waits for the window before saying it's busy
LONGEST_REQUEST = 4_000_000
MOST_CONNECTIONS = 8


def link_folder() -> Path:
    """Where the open windows leave their port and token."""
    return actions.SETTINGS_FOLDER


class Link:
    """The window's side: listens on a thread, and hands each request to `handle` on the window's own thread when the
    window calls `pump`."""

    def __init__(self, handle):
        """Listen on 127.0.0.1 (a port Windows picks) with a new random token, and write port, token and process id to
        window-link-<pid>.json in the settings folder for control.py to find. `handle(command, args)` answers a request
        and is only ever called from pump()."""
        self.handle = handle
        self.token = secrets.token_hex(16)
        self.waiting: queue.Queue = queue.Queue()
        self.seats = threading.BoundedSemaphore(MOST_CONNECTIONS)
        self.closed = False
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.file = link_folder() / f"{LINK_PREFIX}{os.getpid()}.json"
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps({"port": self.port, "token": self.token, "pid": os.getpid(),
                                         "started": actions.process_started(os.getpid())}), encoding="utf-8")
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        """Take connections until the window closes. Each gets its own thread, so a slow one holds nothing up, but no
        more than MOST_CONNECTIONS at once: 127.0.0.1 can be reached by every program on the computer, token or not,
        and each connection may hold LONGEST_REQUEST bytes."""
        while not self.closed:
            try:
                connection, _address = self.socket.accept()
            except OSError:
                return
            if not self.seats.acquire(blocking=False):
                connection.close()
                continue
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection: socket.socket) -> None:
        """One request and its answer, a line of JSON each way. Whatever was sent, it gets an answer or the connection
        closes: nothing a stranger sends can end this thread with an error."""
        with connection:
            try:
                connection.settimeout(WAIT_FOR_WINDOW + 5)
                data = b""
                while not data.endswith(b"\n") and len(data) < LONGEST_REQUEST:
                    part = connection.recv(65536)
                    if not part:
                        return
                    data += part
                request = json.loads(data)
                if not isinstance(request, dict) or not isinstance(request.get("token"), str) \
                        or not secrets.compare_digest(request["token"].encode("utf-8"), self.token.encode("ascii")):
                    answer = {"ok": False, "error": "refused: wrong token"}
                else:
                    reply: queue.Queue = queue.Queue()
                    given_up = threading.Event()
                    self.waiting.put((request, reply, given_up))
                    try:
                        answer = reply.get(timeout=WAIT_FOR_WINDOW)
                    except queue.Empty:
                        # Told it's busy, so it mustn't be done later behind its sender's back: a stale
                        # "answer yes" would answer the next question, whatever that is.
                        given_up.set()
                        answer = {"ok": False, "error": "the window is busy: a menu may be open, or a window of Windows' own"}
                connection.sendall(json.dumps(answer).encode("utf-8") + b"\n")
            except (OSError, ValueError, TypeError, RecursionError):
                pass
            finally:
                self.seats.release()

    def pump(self) -> None:
        """Answer what's waiting. On the window's own thread. A request its sender gave up on is dropped."""
        while True:
            try:
                request, reply, given_up = self.waiting.get_nowait()
            except queue.Empty:
                return
            if given_up.is_set():
                continue
            try:
                args = request.get("args") or {}
                if not isinstance(args, dict):
                    raise ValueError("args is an object")
                answer = self.handle(str(request.get("command", "")), args)
            except Exception as error:  # noqa: BLE001 - a bad request is told to whoever sent it, and the window goes on
                answer = {"ok": False, "error": f"{type(error).__name__}: {error}"}
            reply.put(answer)

    def close(self) -> None:
        """Stop listening, and take the file away."""
        self.closed = True
        try:
            self.socket.close()
        except OSError:
            pass
        self.file.unlink(missing_ok=True)


def open_windows() -> list[dict]:
    """The windows open on this computer, the newest first. A file left by one that's gone is removed."""
    def newest(path: Path) -> float:
        """A link file's modified time, for the order; 0 when it has just gone."""
        try:
            return path.stat().st_mtime
        except OSError:   # a window that closed just now took its file away
            return 0.0

    found = []
    for path in sorted(link_folder().glob(f"{LINK_PREFIX}*.json"), key=newest, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            # With when it started: Windows gives a closed window's process id to another program.
            alive = actions.run_lock_alive([str(int(data["pid"])), str(data.get("started", ""))])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if alive:
            found.append(data)
        else:
            path.unlink(missing_ok=True)
    return found


def send(command: str, pid: int | None = None, **args) -> dict:
    """Send one request to an open window (`pid`, or the newest), and return its answer."""
    windows = [w for w in open_windows() if pid is None or w["pid"] == pid]
    if not windows:
        return {"ok": False, "error": "no window is open: `python control.py open-window` opens one"}
    window = windows[0]
    try:
        with socket.create_connection(("127.0.0.1", window["port"]), timeout=5) as connection:
            connection.settimeout(WAIT_FOR_WINDOW + 10)
            connection.sendall(json.dumps({"token": window["token"], "command": command, "args": args}).encode("utf-8") + b"\n")
            data = b""
            while not data.endswith(b"\n"):
                part = connection.recv(1 << 20)
                if not part:
                    break
                data += part
        return json.loads(data)
    except (OSError, ValueError) as error:
        return {"ok": False, "error": f"the window didn't answer: {error}"}


def values_from(pairs: list[str]) -> dict:
    """`name=value` words -> the values of a page's fields. A name given again adds a line, for fields of several
    (`also=P:\\Jobs\\north also=S:\\Survey`). A backslash is only ever a backslash: `D:\\new survey` is a folder,
    not a line break. For a few lines of text, the window turns a typed `\\n` into a new line in its text fields.

    >>> values_from(["source=D:\\\\new survey", "also=P:\\\\north", "also=S:\\\\b"])
    {'source': 'D:\\\\new survey', 'also': 'P:\\\\north\\nS:\\\\b'}
    """
    values: dict = {}
    for pair in pairs:
        name, _, value = pair.partition("=")
        values[name] = f"{values[name]}\n{value}" if name in values else value
    return values


def open_window() -> dict:
    """Open the window unless one is open, and wait until it answers."""
    if open_windows():
        return {"ok": True, "said": "a window is open already"}
    exe = Path(sys.executable)
    quiet = exe.with_name("pythonw.exe")
    start_file = str(actions.REPO / "Project Analyzer.pyw")
    if tools.private_view() and "PROJECT_ANALYZER_SETTINGS" not in os.environ:
        # From inside a packaged app, through File Explorer: the person's real window, the same as a double-click.
        subprocess.Popen(["explorer.exe", start_file])
    else:
        subprocess.Popen([str(quiet if quiet.exists() else exe), start_file], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=actions.REPO)
    end = time.time() + 30
    while time.time() < end:
        if send("state").get("ok"):
            return {"ok": True, "said": "the window is open"}
        time.sleep(0.3)
    return {"ok": False, "error": "the window didn't open within 30 seconds"}


def wait_until_idle(seconds: float, pid: int | None) -> dict:
    """Wait until what the page started has finished, or the window asks a question. Exit code 2 for a question."""
    end = time.time() + seconds
    state: dict = {}
    while time.time() < end:
        state = send("state", pid)
        if not state.get("ok"):
            return state
        if state.get("question"):
            return {"ok": True, "waiting_for_answer": state["question"], "code": 2}
        if not state.get("busy"):
            return {"ok": True, "banner": state.get("banner", ""), "page": state.get("page", "")}
        time.sleep(0.4)
    return {"ok": False, "error": f"still running after {seconds:.0f} s", "state": state.get("progress", "")}


def picture(path: str, pid: int | None) -> dict:
    """A picture of the window: it comes to the front, and its place on the screen is copied. Needs Pillow."""
    place = send("front", pid)
    if not place.get("ok"):
        return place
    try:
        from PIL import ImageGrab
    except ImportError:
        return {"ok": False, "error": "a picture needs the Python packages"}
    time.sleep(0.4)
    x, y, width, height = place["rect"]
    ImageGrab.grab(bbox=(x, y, x + width, y + height), all_screens=True).save(path)
    return {"ok": True, "picture": path}


def build_parser() -> argparse.ArgumentParser:
    """Every command of control.py."""
    parser = argparse.ArgumentParser(description="Work on the open Project Analyzer window from the command line.")
    parser.add_argument("--window", type=int, help="which window, by its process id (default: the newest)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("open-window", help="open the window, if it isn't open")
    sub.add_parser("windows", help="the windows open on this computer")
    sub.add_parser("state", help="what the window is showing and doing, and any question it's asking")
    sub.add_parser("pages", help="every page, with its key")
    p = sub.add_parser("fields", help="what a page has to fill in")
    p.add_argument("key", nargs="?", help="the page's key (default: the page shown)")
    sub.add_parser("jobs", help="the jobs in the list")
    p = sub.add_parser("job", help="choose a job, by its name")
    p.add_argument("name")
    p = sub.add_parser("open", help="go to a page, filling fields in: open search query=culvert (a name given again "
                                    "adds a line)")
    p.add_argument("key")
    p.add_argument("values", nargs="*", metavar="NAME=VALUE")
    p = sub.add_parser("fill", help="fill fields of the page shown")
    p.add_argument("values", nargs="*", metavar="NAME=VALUE")
    sub.add_parser("start", help="press the page's start button")
    p = sub.add_parser("wait", help="wait until it has finished, or a question needs an answer (exit code 2)")
    p.add_argument("--seconds", type=float, default=600)
    p = sub.add_parser("results", help="what the page shows")
    p.add_argument("--tail", type=int, default=0, help="only the last lines")
    p = sub.add_parser("answer", help="answer the question on screen")
    p.add_argument("answer", help="yes or no; for a Pick list, the row's value")
    p = sub.add_parser("press", help="press a button on screen, by its words")
    p.add_argument("words")
    sub.add_parser("stop", help="press Stop")
    p = sub.add_parser("where", help="where something is on the screen (x, y, width, height), by its words")
    p.add_argument("words")
    p = sub.add_parser("size", help="make the window this size")
    p.add_argument("width", type=int)
    p.add_argument("height", type=int)
    sub.add_parser("front", help="bring the window to the front")
    p = sub.add_parser("picture", help="a picture of the window")
    p.add_argument("file")
    sub.add_parser("layout", help="anything on screen that's cut off or doesn't fit")
    sub.add_parser("history", help="what the person and the command line each did")
    sub.add_parser("close", help="close the window for good (its X button only hides it to the tray)")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run one command. Prints its answer as JSON, or the text of `results`. Exit code 0, 1 for a problem, 2 for a
    question that needs an answer."""
    a = build_parser().parse_args(argv)
    pid = a.window
    if a.command == "open-window":
        answer = open_window()
    elif a.command == "windows":
        answer = {"ok": True, "windows": [w["pid"] for w in open_windows()]}
    elif a.command == "wait":
        answer = wait_until_idle(a.seconds, pid)
    elif a.command == "picture":
        answer = picture(a.file, pid)
    elif a.command in ("open", "fill"):
        answer = send(a.command, pid, key=getattr(a, "key", ""), values=values_from(a.values))
    else:
        fields = {k: v for k, v in vars(a).items() if k not in ("command", "window")}
        answer = send(a.command, pid, **fields)
    try:   # sent to a file or another program, the text goes as UTF-8, so a name like Muñoz isn't turned into "?"
        if not sys.stdout.isatty():
            sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(errors="replace")   # a console that can't show a character shows "?" rather than failing
    except (AttributeError, ValueError):
        pass
    if a.command == "results" and answer.get("ok"):
        print(answer["text"])
    else:
        print(json.dumps(answer, indent=1, ensure_ascii=False))
    if not answer.get("ok"):
        return 1
    return answer.get("code", 0)
