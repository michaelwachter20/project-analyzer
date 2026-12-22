"""The desktop window: pick a job, read it, watch the progress, search it and see the results, without a command line.

Opened by double-clicking `Project Analyzer.pyw`. This file only draws: what can be done, how it's started and how its
messages read are in actions.py, which holds no window code. Each Action is one page (`Page`), built from its fields,
so a new command needs no window code. Only "What's installed" (`SetupPage`) has a page of its own.

How it stays responsive: every command is a background process (actions.Task) whose output `_tick` picks up four times a
second, and anything else that may take a moment (reading the job's state, filling a Pick list) runs on a thread
(`App.in_background`). Nothing here waits. Closing the window leaves a run going; its progress is read back from the
database when the window opens again.

What it never does: start `run` or `update` by itself (only a person pressing the button does), open a job's own files
(a drawing opened in its program would leave lock files in the job folder, and would start AutoCAD), or write anything
but its settings and the commands' output files in %LOCALAPPDATA%\\Project Analyzer. It never imports analyze.py or
kb.py and never changes a database: the read-only guard (readonly.protect) lasts for a whole process, so it lives in
each command's own process, never in this one.

Beside it: tray.py (X hides the window by the clock; `start_tray`), control.py (a person and the command line on one
window: `start_link`, the `_link_*` methods answer control.py's requests on the window's thread), plugins.py (the
plug-ins' pages, listed with the Actions).

When something goes wrong: a .pyw has no console, so a crash would leave nothing behind. `watch_over` keeps a record in
window-problems.txt in the output folder: a native crash through `faulthandler`, an error on the main thread or any
other through the exception hooks, and a window that stops responding with what each thread was doing at that moment.
`Project Analyzer.pyw` adds the exit code of a window that ended any other way than by closing it.

The look is The Monospace Web by Oskar Wickström (MIT, owickstrom.github.io/the-monospace-web), in dark mode: one
monospace font on a grid of its own character size, black and white, thick white borders that thicken on focus, uppercase
bold headings and buttons, a shift on press, "[x]" ticks, "▶" and "▼" for what's folded away. Windows' own controls can't
look like that, so the ones here (`Button`, `Tick`, `Choice`, the `boxed` fields) are drawn with plain tkinter parts. Its
font, JetBrains Mono (SIL Open Font License, analyzer\\fonts\\OFL.txt), ships with the program in analyzer\\fonts and is
loaded for this window only, so it works on every computer with nothing installed. Should those files be missing, it
falls back to Cascadia Mono, then Consolas.
"""

from __future__ import annotations

import collections
import ctypes
import faulthandler
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.filedialog as file_dialogs
import tkinter.font as tkfont
import traceback
import webbrowser
from pathlib import Path
from tkinter import ttk

from . import __version__, actions, control, plugins, tools
from .actions import Action, Field

TEXT, TEXT_ALT, BACK, BACK_ALT = "#ffffff", "#aaaaaa", "#000000", "#111111"
BORDER, BORDER_FOCUS = 2, 3
TICK_MS = 250          # how often the running commands' output is picked up
RUNNING_MARK = "> "    # before a page's name in the list on the left while its command runs (App._mark_running)
LINK_MS = 40           # how often requests from the command line are looked for (control.py)
POLL_MS = 5000         # how often the chosen job's state is looked at
RESULT_LINES = 100_000 # a page keeps this many lines of results; the whole output stays in the command's file
STOP_NOW_AFTER = actions.STOP_NOW_AFTER
BAR_CELLS = 24
# Every window's root, for good. Tcl ends the whole process, with no Python error at all ("Tcl_AsyncDelete: async handler
# deleted by the wrong thread"), when its interpreter is freed on another thread than the one that made it. A closed
# window is only ever freed by the garbage collector, which runs on whichever thread happens to trigger it: a background
# look here, or a reader's thread in a test that opened a window earlier. Never freeing it rules that out. It costs one
# closed window's memory until the process ends, and a process has only one, except in the tests.
ROOTS: list = []
HANG_SECONDS = 15      # a window that hasn't run for this long is noted as not responding
LONGEST_LINE = 4000    # of a line of results: tkinter's text box stalls on a line of a megabyte
# (normal, medium, bold) in the page's weights 500, 600 and 800; bold is also asked for by weight.
FONT_CHOICES = (("JetBrains Mono Medium", "JetBrains Mono SemiBold", "JetBrains Mono ExtraBold"),
                ("JetBrains Mono", "JetBrains Mono", "JetBrains Mono"),
                ("Cascadia Mono", "Cascadia Mono SemiBold", "Cascadia Mono"),
                ("Consolas", "Consolas", "Consolas"))
FONT_FOLDER = Path(__file__).parent / "fonts"
ICON = Path(__file__).with_name("window.ico")
APP_ID = "ProjectAnalyzer.Window"
FONT_SIZE = 10
# The window's size on a screen at 100%. Everything scales with the display, and shrinks to fit a small screen.
WANTED_SIZE, SMALLEST_SIZE = (1180, 820), (520, 420)
SIDE_LIST_WIDTH = 38   # characters of the list on the left
SMALLEST_PAGE = 46     # characters a page needs beside that list; with less, the list folds behind a Menu button


def display_scale(root: tk.Misc) -> float:
    """How much bigger than 100% the display is: 1.5 at 150%. PROJECT_ANALYZER_SCALE forces it, through the same setting
    Windows' own scaling reaches tkinter by, which is how every scale is tested without changing the display."""
    forced = os.environ.get("PROJECT_ANALYZER_SCALE")
    if forced:
        root.tk.call("tk", "scaling", float(forced) * 96 / 72)
    return root.winfo_fpixels("1i") / 96


def work_area(root: tk.Misc) -> tuple[int, int, int, int]:
    """(left, top, width, height) of the screen without the taskbar. PROJECT_ANALYZER_SCREEN ("1366x768") stands in for
    another screen, for the tests."""
    forced = os.environ.get("PROJECT_ANALYZER_SCREEN")
    if forced:
        width, height = forced.split("x")
        return 0, 0, int(width), int(height) - 40
    rect = (ctypes.c_long * 4)()
    if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):   # 48: SPI_GETWORKAREA
        return rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight() - 60


def fit_window(area: tuple[int, int, int, int], scale: float) -> tuple[int, int, int, int, int, int]:
    """Where the window opens: (width, height, x, y, smallest width, smallest height), in the middle of the work area, as
    big as it wants to be and never bigger than the screen, whatever the screen and the scale.

    >>> fit_window((0, 0, 1920, 1040), 1.0)
    (1180, 820, 370, 94, 520, 420)
    >>> fit_window((0, 0, 1366, 728), 2.0)
    (1366, 664, 0, 0, 1040, 664)
    """
    left, top, area_width, area_height = area
    title_bar = round(32 * scale)
    width = min(round(WANTED_SIZE[0] * scale), area_width)
    height = min(round(WANTED_SIZE[1] * scale), area_height - title_bar)
    smallest = (min(round(SMALLEST_SIZE[0] * scale), area_width), min(round(SMALLEST_SIZE[1] * scale), area_height - title_bar))
    return width, height, left + (area_width - width) // 2, top + (area_height - title_bar - height) // 2, *smallest


def load_bundled_fonts() -> int:
    """Make the fonts that ship in analyzer\\fonts available to this window only: nothing is installed in Windows, and
    they go when the window closes. Returns how many were added; none when the folder isn't there."""
    added = 0
    for path in sorted(FONT_FOLDER.glob("*.ttf")) if FONT_FOLDER.is_dir() else []:
        added += bool(ctypes.windll.gdi32.AddFontResourceExW(str(path), 0x10, 0))   # 0x10: FR_PRIVATE
    return added


class Look:
    """The fonts and the character grid everything is measured in: `ch` wide and `line` high, as on the web page."""

    def __init__(self, root: tk.Misc):
        """Measure the screen's scale, set the border widths from it (module globals), load the bundled fonts and pick
        the first font family installed from FONT_CHOICES."""
        global BORDER, BORDER_FOCUS
        self.scale = display_scale(root)
        BORDER = max(2, round(2 * self.scale))
        BORDER_FOCUS = BORDER + max(1, round(self.scale))
        load_bundled_fonts()
        families = set(tkfont.families(root))
        normal, medium, bold = next((c for c in FONT_CHOICES if c[0] in families), FONT_CHOICES[-1])
        self.family = normal
        self.normal = tkfont.Font(root, family=normal, size=FONT_SIZE)
        self.medium = tkfont.Font(root, family=medium, size=FONT_SIZE)
        self.bold = tkfont.Font(root, family=bold, size=FONT_SIZE, weight="bold")
        self.title = tkfont.Font(root, family=bold, size=FONT_SIZE * 2, weight="bold")
        self.ch = self.normal.measure("0")
        self.line = self.normal.metrics("linespace")


def boxed(widget_class, parent, look: Look, **options) -> tk.Widget:
    """An Entry or Text with the page's border, thicker on focus. The padding gives back the extra pixel so nothing
    moves."""
    widget = widget_class(parent, bg=BACK, fg=TEXT, insertbackground=TEXT, selectbackground=TEXT, selectforeground=BACK,
                          relief="flat", bd=0, highlightthickness=BORDER, highlightbackground=TEXT, highlightcolor=TEXT,
                          font=look.normal, **options)
    widget.bind("<FocusIn>", lambda _e: widget.configure(highlightthickness=BORDER_FOCUS))
    widget.bind("<FocusOut>", lambda _e: widget.configure(highlightthickness=BORDER))
    return widget


class Button(tk.Frame):
    """The page's button: uppercase, a white border, a darker grey on hover, thicker on focus, and it moves down and
    right by 2 pixels while pressed."""

    def __init__(self, parent, look: Look, text: str, command):
        """A button showing `text` that calls `command` when clicked, or on Return or Space while it has the focus."""
        super().__init__(parent, bg=BACK, takefocus=1, highlightthickness=0)
        self.command, self.enabled, self.look = command, True, look
        self.box = tk.Frame(self, bg=TEXT)
        self.box.pack(padx=(0, BORDER), pady=(0, BORDER))
        self.label = tk.Label(self.box, text=text.upper(), bg=BACK, fg=TEXT, font=look.medium, padx=look.ch,
                              pady=look.line // 4, cursor="hand2")
        self.label.pack(padx=BORDER, pady=BORDER)
        self.label.bind("<ButtonPress-1>", self._press)
        self.label.bind("<ButtonRelease-1>", self._release)
        self.label.bind("<Enter>", lambda _e: self.enabled and self.label.configure(bg=BACK_ALT))
        self.label.bind("<Leave>", lambda _e: self.label.configure(bg=BACK))
        self.bind("<FocusIn>", lambda _e: self._border(BORDER_FOCUS))
        self.bind("<FocusOut>", lambda _e: self._border(BORDER))
        self.bind("<Return>", lambda _e: self.invoke())
        self.bind("<space>", lambda _e: self.invoke())

    def _border(self, thickness: int) -> None:
        """Set the border's thickness, keeping the button's size."""
        give = thickness - BORDER
        self.label.pack_configure(padx=thickness, pady=thickness)
        self.label.configure(padx=self.look.ch - give, pady=self.look.line // 4 - give)

    def _press(self, _event) -> None:
        """Move the button as the page's does, and take the focus."""
        if self.enabled:
            self.box.pack_configure(padx=(BORDER, 0), pady=(BORDER, 0))
            self.focus_set()

    def _release(self, event) -> None:
        """Move it back, and act when the mouse is still on it."""
        self.box.pack_configure(padx=(0, BORDER), pady=(0, BORDER))
        if 0 <= event.x < self.label.winfo_width() and 0 <= event.y < self.label.winfo_height():
            self.invoke()

    def invoke(self) -> None:
        """Do what the button does."""
        if self.enabled:
            self.command()

    def set(self, text: str | None = None, enabled: bool | None = None) -> None:
        """Change its words, or whether it can be pressed."""
        if text is not None:
            self.label.configure(text=text.upper())
        if enabled is not None:
            self.enabled = enabled
            self.box.configure(bg=TEXT if enabled else BACK_ALT)
            self.label.configure(fg=TEXT if enabled else BACK_ALT, cursor="hand2" if enabled else "arrow")


class Tick(tk.Label):
    """A tick box written in text: "[x] Read the files that failed again"."""

    def __init__(self, parent, look: Look, text: str, wrap: int = 0):
        """A clear tick box labelled `text` (wrapped at `wrap` pixels when given); a click or Space changes it."""
        super().__init__(parent, bg=BACK, fg=TEXT, font=look.medium, justify="left", anchor="w", takefocus=1,
                         cursor="hand2", wraplength=wrap, highlightthickness=BORDER, highlightbackground=BACK,
                         highlightcolor=TEXT)
        self.words, self.value = text, False
        self._show()
        self.bind("<Button-1>", lambda _e: (self.focus_set(), self.toggle()))
        self.bind("<space>", lambda _e: self.toggle())

    def _show(self) -> None:
        """Draw it as it stands."""
        self.configure(text=f"[{'x' if self.value else ' '}] {self.words}")

    def toggle(self) -> None:
        """Change it."""
        self.set(not self.value)

    def set(self, value) -> None:
        """Tick it or clear it."""
        self.value = bool(value)
        self._show()

    def get(self) -> bool:
        """True when ticked."""
        return self.value


class Ticks(tk.Frame):
    """A tick box for each of a field's choices, in columns: "[x] Tesseract (OCR)", ticked at first as the choices say
    (all of them, or the ones the plug-in's command uses by itself: its AI model isn't), with the plug-in's note
    under them ("* The AI model: ..."), and a button that ticks what the plug-in suggests ("Check this computer").

    Its value is what the command is given: "" while the boxes are as they were at first (left alone, the command makes
    its own choice), the ticked ones separated by commas, or actions.NONE_TICKED when none is, which the page refuses.
    A value filled in before the choices have come (control.py) is kept and shown when they do."""

    COLUMNS = 3

    def __init__(self, parent, look: Look, again=None, suggest: tuple = ()):
        """Empty until `show`; `again()` (when given) is what "look again" under the boxes does; `suggest` is (the
        button's words, what it does)."""
        super().__init__(parent, bg=BACK)
        self.look, self.boxes, self.wanted, self.first = look, {}, "", set()
        self.grid_frame = tk.Frame(self, bg=BACK)
        self.grid_frame.pack(fill="x")
        self.note = tk.Label(self, text="", bg=BACK, fg=TEXT_ALT, font=look.normal, anchor="w", justify="left",
                             wraplength=look.ch * 84)
        self.note.pack(fill="x")
        under = tk.Frame(self, bg=BACK)
        under.pack(fill="x", pady=(look.line // 4, 0))
        if suggest:
            self.suggest_button = Button(under, look, suggest[0], suggest[1])
            self.suggest_button.pack(side="left")
        if again:
            link = tk.Label(under, text="look again", bg=BACK, fg=TEXT_ALT, font=look.normal, cursor="hand2")
            link.pack(side="right")
            link.bind("<Button-1>", lambda _e: again())
        self.said = tk.Label(self, text="", bg=BACK, fg=TEXT, font=look.normal, anchor="w", justify="left",
                             wraplength=look.ch * 84)
        self.said.pack(fill="x")

    def waiting(self, words: str) -> None:
        """Say why there are no boxes (yet)."""
        for box in self.boxes.values():
            box.destroy()
        self.boxes = {}
        self.note.configure(text=words)
        self.said.configure(text="")

    def show(self, choices: list[tuple[str, str, bool]], note: str = "") -> None:
        """A box for each (value, label, ticked at first), ticked as the value filled in says (as at first, at
        first), and the note under them."""
        self.waiting(note if choices else "There are none to choose from on this computer.")
        self.first = {value for value, _label, on in choices if on}
        for n, (value, label, _on) in enumerate(choices):
            box = Tick(self.grid_frame, self.look, label, self.look.ch * 27)
            box.grid(row=n // self.COLUMNS, column=n % self.COLUMNS, sticky="w", padx=(0, self.look.ch * 2))
            self.boxes[value] = box
        self.set(self.wanted)

    def get(self) -> str:
        """The value (see the class)."""
        if not self.boxes:
            return self.wanted
        on = [value for value, box in self.boxes.items() if box.get()]
        return "" if set(on) == self.first else ",".join(on) if on else actions.NONE_TICKED

    def set(self, value) -> None:
        """Tick the boxes a value names: "" (or a tick's False, when a page's fields are cleared) ticks them as at
        first."""
        self.wanted = str(value) if isinstance(value, str) else ""
        names = set(actions.ticked(self.wanted)) if self.wanted else self.first
        for name, box in self.boxes.items():
            box.set(name in names)

    def suggested(self, tick: list[str], note: str) -> None:
        """Tick what was suggested, and only that, and say why."""
        for name, box in self.boxes.items():
            box.set(name in tick)
        self.said.configure(text=note)


class Choice(tk.Frame):
    """One value from a list, with the page's border; the list is a dark menu. (Windows' own drop-down stays white.)"""

    def __init__(self, parent, look: Look, values=(), on_change=None, width: int = 24):
        """A choice among `values` (empty at first), `width` characters wide; `on_change(value)` after each choice."""
        super().__init__(parent, bg=TEXT, takefocus=1)
        self.look, self.on_change, self.values, self.value = look, on_change, list(values), ""
        self.menu = tk.Menu(self, tearoff=0, bg=BACK, fg=TEXT, activebackground=TEXT, activeforeground=BACK, bd=0,
                            font=look.medium)
        self.shown = tk.Label(self, bg=BACK, fg=TEXT, font=look.medium, anchor="w", padx=look.ch // 2, width=width,
                              cursor="hand2")
        self.shown.pack(padx=BORDER, pady=BORDER)
        self.shown.bind("<Button-1>", self.open)
        self.bind("<space>", self.open)
        self.bind("<Return>", self.open)
        self.bind("<FocusIn>", lambda _e: self.shown.pack_configure(padx=BORDER_FOCUS, pady=BORDER_FOCUS))
        self.bind("<FocusOut>", lambda _e: self.shown.pack_configure(padx=BORDER, pady=BORDER))
        self._draw()

    def resize(self, width: int) -> None:
        """Make it this many characters wide."""
        self.shown.configure(width=width)
        self._draw()

    def _draw(self) -> None:
        """Show the value, cut to fit, with the mark that it opens."""
        width = int(self.shown.cget("width"))
        text = self.value if len(self.value) < width - 2 else self.value[:width - 4] + ".."
        self.shown.configure(text=f"{text:<{width - 2}} ▼")

    def open(self, _event=None) -> None:
        """Show the list under the field."""
        self.focus_set()
        self.menu.delete(0, "end")
        for value in self.values:
            self.menu.add_command(label=value or "(any)", command=lambda v=value: self.choose(v))
        try:
            self.menu.tk_popup(self.winfo_rootx(), self.winfo_rooty() + self.winfo_height())
        finally:
            self.menu.grab_release()

    def choose(self, value: str) -> None:
        """Take this value, and say so."""
        self.set(value)
        if self.on_change:
            self.on_change(value)

    def set(self, value: str) -> None:
        """Show this value."""
        self.value = value or ""
        self._draw()

    def get(self) -> str:
        """The value shown."""
        return self.value


class Scrolling(tk.Frame):
    """A column that scrolls with the mouse wheel when it doesn't fit: put things in `.inside`."""

    def __init__(self, parent):
        """A canvas holding `.inside`, with a scroll bar; the mouse wheel scrolls it only while the pointer is over it."""
        super().__init__(parent, bg=BACK)
        self.canvas = tk.Canvas(self, bg=BACK, highlightthickness=0, bd=0)
        bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview, style="Mono.Vertical.TScrollbar")
        self.canvas.configure(yscrollcommand=bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        self.inside = tk.Frame(self.canvas, bg=BACK)
        window = self.canvas.create_window(0, 0, anchor="nw", window=self.inside)
        self.inside.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(window, width=e.width))
        self.canvas.bind("<Enter>", lambda _e: self.canvas.bind_all("<MouseWheel>", self._wheel))
        self.canvas.bind("<Leave>", lambda _e: self.canvas.unbind_all("<MouseWheel>"))

    def _wheel(self, event) -> None:
        """Scroll, when there is something to scroll to."""
        if self.inside.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")


class Dialog(tk.Toplevel):
    """A small window of the page's look, above the main one, that has to be answered first."""

    def __init__(self, app: "App", title: str):
        """An empty dialog titled `title` over the main window; subclasses fill `.body`, and Escape or X closes it with
        no answer (None)."""
        super().__init__(app.root, bg=BACK)
        self.app, self.look = app, app.look
        self.title(title)
        if app.root.state() in ("normal", "zoomed"):
            # Tied to the main window, so it can't go behind it, where its grab would make the window look frozen.
            # Not beside a minimized one: it would never show, and could never be answered.
            self.transient(app.root)
        self.resizable(False, False)
        self.result = None
        self.body = tk.Frame(self, bg=BACK, padx=self.look.ch * 2, pady=self.look.line)
        self.body.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda _e: self.destroy())

    def show(self):
        """Put it in the middle of the main window, wait for an answer, and return it. The window behind goes on
        following its commands meanwhile."""
        self.update_idletasks()
        root = self.app.root
        self.geometry(f"+{root.winfo_rootx() + (root.winfo_width() - self.winfo_width()) // 2}"
                      f"+{root.winfo_rooty() + (root.winfo_height() - self.winfo_height()) // 3}")
        dark_title_bar(self)
        if self.winfo_viewable() or self.app.root.state() in ("normal", "zoomed"):
            self.wait_visibility()   # tkinter refuses the grab until the window is really on screen
            self.grab_set()
        # A dialog over another (an error while a question is open) gives the screen back to that one when it closes:
        # the command line can still answer it, and the window behind stays out of reach until it's answered.
        outer = self.app.dialog
        self.app.dialog = self
        self.wait_window()
        self.app.dialog = outer
        if outer is not None and outer.winfo_exists():
            try:
                outer.grab_set()
            except tk.TclError:
                pass
        return self.result

    def answer(self, value) -> None:
        """End with this answer."""
        self.result = value
        self.destroy()


class Question(Dialog):
    """A question to answer yes or no, or a message to acknowledge."""

    def __init__(self, app: "App", text: str, yes: str = "Yes", no: str = "No"):
        """`text` with a `yes` button (answer True) and a `no` button (False); no `no` button when it is "" (a message
        to acknowledge). `words` keeps the text for control.py's `state`."""
        super().__init__(app, "Project Analyzer")
        self.words = text
        tk.Label(self.body, text=text, bg=BACK, fg=TEXT, font=self.look.normal, justify="left",
                 wraplength=self.look.ch * min(60, app.columns - 10)).pack(anchor="w", pady=(0, self.look.line))
        row = tk.Frame(self.body, bg=BACK)
        row.pack(anchor="w")
        first = Button(row, self.look, yes, lambda: self.answer(True))
        first.pack(side="left", padx=(0, self.look.ch))
        if no:
            Button(row, self.look, no, lambda: self.answer(False)).pack(side="left")
        first.focus_set()


class Picker(Dialog):
    """Choose a file, a question, a rule or a fact of the job, or one of Outlook's folders (drawn as a tree,
    actions.folder_tree): type to narrow the list. The list comes from a thread, so typing stays quick on a big job (and
    while Outlook is asked)."""

    def __init__(self, app: "App", lookup: str, db: Path):
        """A list of what `lookup` names (actions.pick_rows: files, questions, rules, facts, Outlook folders) in the
        job's database `db`, read-only, with a box to narrow it; filled at once, away from the window."""
        super().__init__(app, "Pick")
        self.lookup, self.db, self.rows, self.wait_id = lookup, db, [], None
        tk.Label(self.body, text="TYPE TO NARROW THE LIST", bg=BACK, fg=TEXT, font=self.look.bold,
                 anchor="w").pack(fill="x")
        self.words = boxed(tk.Entry, self.body, self.look, width=12)
        self.words.pack(fill="x", pady=(0, self.look.line // 2), ipady=self.look.line // 4)
        self.words.bind("<KeyRelease>", lambda _e: self._soon())
        self.words.bind("<Return>", lambda _e: self._take())
        self.words.bind("<Down>", lambda _e: self.listing.focus_set())
        frame = tk.Frame(self.body, bg=TEXT, padx=BORDER, pady=BORDER)
        frame.pack(fill="both", expand=True)
        self.listing = tk.Listbox(frame, bg=BACK, fg=TEXT, selectbackground=TEXT, selectforeground=BACK, bd=0,
                                  width=min(90, app.columns - 12), height=min(18, app.rows - 14), highlightthickness=0,
                                  activestyle="none", font=self.look.normal)
        bar = ttk.Scrollbar(frame, orient="vertical", command=self.listing.yview, style="Mono.Vertical.TScrollbar")
        self.listing.configure(yscrollcommand=bar.set)
        self.listing.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        self.listing.bind("<Double-Button-1>", lambda _e: self._take())
        self.listing.bind("<Return>", lambda _e: self._take())
        row = tk.Frame(self.body, bg=BACK)
        row.pack(anchor="w", pady=(self.look.line // 2, 0))
        Button(row, self.look, "Use this one", self._take).pack(side="left", padx=(0, self.look.ch))
        Button(row, self.look, "Cancel", self.destroy).pack(side="left")
        self.words.focus_set()
        self._fill()

    def _soon(self) -> None:
        """Fill the list a moment after the typing pauses."""
        if self.wait_id:
            self.after_cancel(self.wait_id)
        self.wait_id = self.after(250, self._fill)

    def _fill(self) -> None:
        """Ask for the rows that match, away from the window."""
        words = self.words.get()
        self.app.in_background(lambda: actions.pick_rows(self.db, self.lookup, words), self._show_rows)

    def _show_rows(self, rows: list) -> None:
        """Show the rows found, unless the dialog has been closed meanwhile."""
        if not self.winfo_exists():
            return
        self.rows = rows
        self.listing.delete(0, "end")
        for _value, shown in rows:
            self.listing.insert("end", shown)
        if rows:
            self.listing.selection_set(0)

    def _take(self) -> None:
        """Answer with the row chosen. A row with nothing to fill in only says why the list is empty ("Outlook Classic
        is not running"): the dialog stays, so typing again asks again."""
        chosen = self.listing.curselection()
        if chosen and self.rows and self.rows[chosen[0]][0]:
            self.answer(self.rows[chosen[0]][0])


class Page(tk.Frame):
    """One Action: its title and explanation, its fields, its start button and its results."""

    def __init__(self, parent, app: "App", action: Action):
        """Build the page for `action`: the form (fields, "More options", the start button and message pinned under
        it) above a movable divider, the results below. Nothing starts until the button is pressed."""
        super().__init__(parent, bg=BACK)
        self.app, self.action, self.look = app, action, app.look
        self.inputs: dict = {}
        self.wraps: list = []            # the labels that wrap to the page's width
        self.deep_wraps: list = []       # those inside "More options", which has less room
        self.shortcuts: list = []        # the Overview's buttons to other pages
        self.shortcut_row = None
        self.more_open = False
        self.more_rows: list = []
        self.output_folder = ""
        self.cut = ""
        self.checking = False   # its fields are being checked, away from the window (start)
        self.menu = tk.Menu(self, tearoff=0, bg=BACK, fg=TEXT, activebackground=TEXT, activeforeground=BACK, bd=0,
                            font=self.look.medium)
        # The bar between the fields and the results is dragged to share the height. It was the 2-pixel line itself,
        # hard to catch with a mouse: now the handle is half a line tall, dark like the page (so the look is the same:
        # the thin line stays, drawn at the top of the results, and can be dragged too), with the up-and-down cursor.
        self.split = tk.PanedWindow(self, orient="vertical", bg=BACK, sashwidth=self.grab_height(), bd=0,
                                    sashrelief="flat", sashcursor="sb_v_double_arrow")
        self.split.pack(fill="both", expand=True)
        self.split.bind("<ButtonRelease-1>", self._bar_moved)    # the handle let go of
        # The start button and the message stay in sight under the fields, however long the form is.
        self.upper = tk.Frame(self.split, bg=BACK)
        self.pinned = tk.Frame(self.upper, bg=BACK)
        self.pinned.pack(side="bottom", fill="x")
        self.top = Scrolling(self.upper)
        self.top.pack(fill="both", expand=True)
        self.form = self.top.inside
        self.split.add(self.upper, stretch="never", minsize=self.look.line * 6)
        self._build_form()
        self._build_results()
        self.split.update_idletasks()
        self.bind("<Configure>", lambda e: self._fit(e.width, e.height))
        self.fitted = (0, 0)

    def _fit(self, width: int, height: int) -> None:
        """Fit the page to its space: words wrap to its width, and the fields get a share of its height that leaves the
        results room, however small the window is."""
        if width < 2 or (width, height) == self.fitted:
            return
        self.fitted = (width, height)
        ch, line = self.look.ch, self.look.line
        room = max(width - ch * 8, ch * 12)
        for label in self.wraps:
            label.configure(wraplength=room)
        for label in self.deep_wraps:
            label.configure(wraplength=max(room - ch * 3 - BORDER * 2, ch * 10))
        for words, button in self.shortcuts:
            button.label.configure(padx=ch if width > ch * 62 else ch // 2)
        if self.shortcut_row is not None:
            two_rows = width < ch * 60
            if two_rows and not self.shortcut_row.winfo_manager():
                self.shortcut_row.pack(fill="x", padx=ch * 2, pady=(line // 4, 0), before=self.banner)
            elif not two_rows and self.shortcut_row.winfo_manager():
                self.shortcut_row.pack_forget()
            for _words, button in self.shortcuts:
                button.pack_forget()
                button.pack(in_=self.shortcut_row if two_rows else self.button_row, side="left", padx=(0 if two_rows else ch, ch // 2))
        # On a very short window both halves shrink: seeing a little of each beats losing one.
        small = height < line * 11
        top_least, bottom_least = line * (3 if small else 6), line * (2 if small else 4)
        self.split.paneconfigure(self.upper, minsize=top_least)
        self.split.paneconfigure(self.lower, minsize=bottom_least)
        self._place_bar(height, top_least, bottom_least)

    def share(self) -> float:
        """The fields' share of the page's height, above the bar: half at first; once the person drags the bar, the
        share they left it at (`split_share` in window.json, the same on every page), kept as the window is resized."""
        try:
            value = float(self.app.saved.get("split_share", 0.5))
        except (TypeError, ValueError):
            value = 0.5
        return min(max(value, 0.15), 0.85)

    def _place_bar(self, height: int, top_least: int, bottom_least: int) -> None:
        """Put the bar at the page's share of `height`, each half kept at least its smallest size."""
        room = height - self.grab_height()
        top = max(top_least, min(round(room * self.share()), room - bottom_least))
        self.split.paneconfigure(self.upper, height=max(top, 1))
        # Placed again once the split itself has taken its new size: the page hears of a resize first, and the
        # split's own layout afterwards gave all the new height to the results (the fields' share fell from half to
        # a third when the window was made taller).
        self.after_idle(lambda: self.split.winfo_ismapped() and self.split.sash_place(0, 0, max(top, 0)))

    def _bar_moved(self, _event=None) -> None:
        """The person let go of the bar: its place, as a share of the height, is kept (window.json) and used on every
        page and every size of the window from now on."""
        room = self.split.winfo_height() - self.grab_height()
        if room <= 0:
            return
        share = round(min(max(self.split.sash_coord(0)[1] / room, 0.15), 0.85), 3)
        if share != self.app.saved.get("split_share"):
            self.app.saved["split_share"] = share
            actions.save_settings(self.app.saved)

    def refit(self) -> None:
        """Fit the page again once it's shown: the bar may have been moved on another page meanwhile."""
        self.fitted = (0, 0)
        self.after_idle(lambda: self._fit(self.winfo_width(), self.winfo_height()))

    def grab_height(self) -> int:
        """How tall the handle between the fields and the results is: half a line of text (about 10 pixels at
        Windows' usual size, more on a scaled screen), never less than three times the line's own width."""
        return max(self.look.line // 2, BORDER * 3)

    def _drag_bar(self, event) -> None:
        """The bar's line dragged: the handle follows the mouse, as when the handle itself is dragged."""
        y = event.y_root - self.split.winfo_rooty() - self.grab_height() // 2
        self.split.sash_place(0, 0, max(0, y))

    def _heading(self, parent, text: str) -> tk.Label:
        """An uppercase bold heading, as the web page's h2."""
        return tk.Label(parent, text=text.upper(), bg=BACK, fg=TEXT, font=self.look.bold, anchor="w")

    def _build_form(self) -> None:
        """The title, what it does, the fields ("More options" folded away), the start button and the message line."""
        ch, line = self.look.ch, self.look.line
        title = tk.Label(self.form, text=self.action.title.upper(), bg=BACK, fg=TEXT, font=self.look.title, anchor="w",
                         justify="left")
        title.pack(fill="x", padx=ch * 2, pady=(line // 2, 0))
        self.about = tk.Label(self.form, text=actions.what(self.action), bg=BACK, fg=TEXT_ALT, font=self.look.normal,
                              justify="left", anchor="w", wraplength=ch * 90)
        self.about.pack(fill="x", padx=ch * 2, pady=(line // 2, line // 2))
        self.wraps += [title, self.about]
        more = [f for f in self.action.fields if f.more]
        for field in self.action.fields:
            if not field.more:
                self._add_field(self.form, field)
        before_more = len(self.wraps)
        if more:
            self.more_box = tk.Frame(self.form, bg=TEXT, padx=BORDER, pady=BORDER)
            self.more_box.pack(fill="x", padx=ch * 2, pady=(line // 2, line))
            inner = tk.Frame(self.more_box, bg=BACK, padx=ch, pady=line // 2)
            inner.pack(fill="both", expand=True)
            self.more_title = tk.Label(inner, text="▶ More options", bg=BACK, fg=TEXT, font=self.look.medium, anchor="w",
                                       cursor="hand2", takefocus=1)
            self.more_title.pack(fill="x")
            self.more_title.bind("<Button-1>", lambda _e: self.toggle_more())
            self.more_title.bind("<space>", lambda _e: self.toggle_more())
            self.more_rows_frame = tk.Frame(inner, bg=BACK)
            for field in more:
                self._add_field(self.more_rows_frame, field, inset=False)
            self.deep_wraps, self.wraps[before_more:] = self.wraps[before_more:], []
        row = self.button_row = tk.Frame(self.pinned, bg=BACK)
        row.pack(fill="x", padx=ch * 2, pady=(line // 4, 0))
        self.start_button = Button(row, self.look, self.action.button, self.start)
        self.start_button.pack(side="left")
        self.folder_button = Button(row, self.look, "Open the folder", self._open_folder)
        self.details_button = Button(row, self.look, "Details", self._details)
        if self.action.key == "overview":
            self.shortcut_row = tk.Frame(self.pinned, bg=BACK)
            for key, words in (("update", "Read changes"), ("search", "Search"), ("report", "Reports")):
                # A child of the frame holding both rows: tkinter can only move a widget within its own parent.
                button = Button(self.pinned, self.look, words, lambda k=key: self.app.open(k))
                button.pack(in_=row, side="left", padx=(ch, 0))
                self.shortcuts.append((words, button))
        self.banner = tk.Label(self.pinned, text="", bg=BACK, fg=TEXT, font=self.look.medium, justify="left", anchor="w",
                               wraplength=ch * 90)
        self.banner.pack(fill="x", padx=ch * 2, pady=(line // 4, line // 4))
        self.wraps.append(self.banner)

    def _add_field(self, parent, field: Field, inset: bool = True) -> None:
        """A field: its label above it, its help under it, as the web page's forms."""
        ch, line = self.look.ch, self.look.line
        box = tk.Frame(parent, bg=BACK)
        box.pack(fill="x", padx=ch * 2 if inset else 0, pady=(0, line // 2))
        if field.kind == "tick":
            widget = Tick(box, self.look, field.label, ch * 86)
            widget.pack(anchor="w")
            self.inputs[field.key] = widget
            self.wraps.append(widget)
        else:
            mark = " *" if field.required else ""
            words = tk.Label(box, text=field.label + mark, bg=BACK, fg=TEXT, font=self.look.medium, anchor="w",
                             justify="left")
            words.pack(fill="x")
            self.wraps.append(words)
            row = tk.Frame(box, bg=BACK)
            row.pack(fill="x")
            self.inputs[field.key] = self._input(row, field)
        if field.help:
            words = tk.Label(box, text=field.help, bg=BACK, fg=TEXT_ALT, font=self.look.normal, justify="left", anchor="w",
                             wraplength=ch * 86)
            words.pack(fill="x")
            self.wraps.append(words)

    def _input(self, row, field: Field):
        """The input for a field's kind, with a Browse or Pick button where one helps."""
        if field.kind == "choice":
            widget = Choice(row, self.look, ("", *field.choices) if not field.default else field.choices)
            widget.pack(side="left")
            widget.set(field.default)
            return widget
        if field.kind == "ticks":
            widget = Ticks(row, self.look, again=(lambda: self._load_choices(field, widget)) if field.choices_from
                           else None,
                           suggest=(field.suggest_button, lambda: self._suggest(field, widget)) if field.suggest_from
                           else ())
            widget.pack(side="left", fill="x", expand=True)
            self._load_choices(field, widget)
            return widget
        several = field.kind in ("lines", "folders", "files", "long")
        if several:
            widget = boxed(tk.Text, row, self.look, height=4 if field.kind == "long" else 2, wrap="word", width=12)
            widget.pack(side="left", fill="x", expand=True)
        else:
            widget = boxed(tk.Entry, row, self.look, width=12)
            widget.pack(side="left", fill="x", expand=True, ipady=self.look.line // 4)
            if field.default and not field.default.startswith("@"):
                widget.insert(0, field.default)
        if field.kind in ("folder", "folders", "file", "files", "savefile"):
            Button(row, self.look, "Browse", lambda: self._browse(field, widget)).pack(side="left",
                                                                                      padx=(self.look.ch, 0))
        elif field.lookup:
            Button(row, self.look, "Pick", lambda: self._pick(field, widget)).pack(side="left", padx=(self.look.ch, 0))
        return widget

    def _load_choices(self, field: Field, widget: Ticks) -> None:
        """Give a ticks field its boxes: its own choices, or what its plug-in lists now (the PDF engines installed on
        this computer), asked on a thread because that can take a quarter of a minute."""
        if not field.choices_from:
            widget.show([(c, c, True) for c in field.choices])
            return
        widget.waiting("Looking at what's on this computer...")
        action = self.action

        def work():
            """On a thread: (the choices, why there are none)."""
            try:
                return plugins.fetch_choices(action, field), ""
            except Exception as error:  # noqa: BLE001 - said under the field; the command still runs with all
                return [], str(error)

        def then(found) -> None:
            listed, problem = found
            if problem:
                widget.waiting(f"They couldn't be listed: {problem}. Left like this, the command makes its own "
                               "choice.")
            else:
                widget.show(*listed)

        self.app.in_background(work, then)

    def _suggest(self, field: Field, widget: Ticks) -> None:
        """The ticks field's suggest button ("Check this computer"): ask the plug-in on a thread which boxes to tick
        (the PDF engines this computer runs well now), then tick those and say why the others aren't."""
        if not widget.boxes:
            return
        widget.said.configure(text="Looking at this computer...")
        action = self.action

        def work():
            """On a thread: (what to tick, the note), or (None, why it couldn't be had)."""
            try:
                return plugins.fetch_suggestion(action, field)
            except Exception as error:  # noqa: BLE001 - said under the field; nothing is changed
                return None, f"It couldn't be checked: {error}."

        def then(found) -> None:
            tick, note = found
            if tick is None:
                widget.said.configure(text=note)
            else:
                widget.suggested(tick, note)

        self.app.in_background(work, then)

    def _put(self, field: Field, widget, value: str) -> None:
        """Fill a field in; a field of several values gets one more line."""
        if isinstance(widget, tk.Text):
            if field.kind == "long":
                widget.delete("1.0", "end")
            elif widget.get("1.0", "end").strip():
                widget.insert("end", "\n")
            widget.insert("end", value)
        else:
            widget.delete(0, "end")
            widget.insert(0, value)

    def _browse(self, field: Field, widget) -> None:
        """Windows' own window for choosing a folder or a file (several files at once for a field that takes them, each
        on a line of its own)."""
        if field.kind == "files":
            for chosen in file_dialogs.askopenfilenames(parent=self, title=field.label) or ():
                self._put(field, widget, str(Path(chosen)))
            return
        if field.kind in ("folder", "folders"):
            chosen = file_dialogs.askdirectory(parent=self, title=field.label, mustexist=False)
        elif field.kind == "file":
            chosen = file_dialogs.askopenfilename(parent=self, title=field.label)
        else:
            chosen = file_dialogs.asksaveasfilename(parent=self, title=field.label)
        if chosen:
            self._put(field, widget, str(Path(chosen)))

    def _pick(self, field: Field, widget) -> None:
        """Choose a row of the job from a list."""
        if not self.app.job:
            self.say("problem", "Choose a job at the top first.")
            return
        chosen = Picker(self.app, field.lookup, self.app.job.db).show()
        if chosen:
            self._put(field, widget, chosen)

    def _build_results(self) -> None:
        """The results: selectable, with file ids as links, and a heading to copy them from."""
        bottom = self.lower = tk.Frame(self.split, bg=BACK)
        self.split.add(bottom, stretch="always", minsize=self.look.line * 4)
        # The bar's visible line, at the top of the results; dragging it moves the bar as the handle above it does.
        self.bar_line = tk.Frame(bottom, bg=TEXT, height=BORDER, cursor="sb_v_double_arrow")
        self.bar_line.pack(fill="x", side="top")
        self.bar_line.bind("<B1-Motion>", self._drag_bar)
        self.bar_line.bind("<ButtonRelease-1>", self._bar_moved)
        head = tk.Frame(bottom, bg=BACK)
        head.pack(fill="x", padx=self.look.ch * 2, pady=(self.look.line // 2, self.look.line // 4))
        self._heading(head, "Results").pack(side="left")
        self.stale = tk.Label(bottom, text="", bg=BACK, fg=TEXT, font=self.look.medium, anchor="w", justify="left")
        self.wraps.append(self.stale)
        copy = tk.Label(head, text="copy all", bg=BACK, fg=TEXT_ALT, font=self.look.normal, cursor="hand2")
        copy.pack(side="right")
        copy.bind("<Button-1>", lambda _e: self._copy())
        frame = self.result_box = tk.Frame(bottom, bg=BACK)
        frame.pack(fill="both", expand=True, padx=self.look.ch * 2, pady=(0, self.look.line // 2))
        self.results = tk.Text(frame, bg=BACK, fg=TEXT, selectbackground=TEXT, selectforeground=BACK, relief="flat", bd=0,
                               highlightthickness=BORDER, highlightbackground=TEXT, highlightcolor=TEXT,
                               wrap="word" if self.action.auto else "none",
                               font=self.look.normal, state="disabled", padx=self.look.ch, pady=self.look.line // 4,
                               height=6, cursor="arrow")
        down = ttk.Scrollbar(frame, orient="vertical", command=self.results.yview, style="Mono.Vertical.TScrollbar")
        across = ttk.Scrollbar(frame, orient="horizontal", command=self.results.xview,
                               style="Mono.Horizontal.TScrollbar")
        self.results.configure(yscrollcommand=down.set, xscrollcommand=across.set)
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        self.results.grid(row=0, column=0, sticky="nsew")
        down.grid(row=0, column=1, sticky="ns")
        across.grid(row=1, column=0, sticky="ew")
        self.results.tag_configure("link", underline=True)
        self.results.tag_bind("link", "<Button-1>", self._link)
        self.results.tag_bind("link", "<Enter>", lambda _e: self.results.configure(cursor="hand2"))
        self.results.tag_bind("link", "<Leave>", lambda _e: self.results.configure(cursor="arrow"))

    def toggle_more(self) -> None:
        """Open or fold "More options"."""
        self.more_open = not self.more_open
        self.more_title.configure(text=("▼" if self.more_open else "▶") + " More options")
        if self.more_open:
            self.more_rows_frame.pack(fill="x", pady=(self.look.line // 2, 0))
        else:
            self.more_rows_frame.forget()

    def values(self) -> dict:
        """What is filled in: {field key: text, or True for a tick}."""
        found = {}
        for key, widget in self.inputs.items():
            if isinstance(widget, tk.Text):
                found[key] = widget.get("1.0", "end").strip()
            else:
                found[key] = widget.get()
        return found

    def fill(self, key: str, value) -> None:
        """Set one field from outside (a link in the results, the job's folder)."""
        widget = self.inputs[key]
        if isinstance(widget, tk.Text):
            widget.delete("1.0", "end")
            widget.insert("end", value)
        elif isinstance(widget, tk.Entry):
            widget.delete(0, "end")
            widget.insert(0, value)
        else:
            widget.set(value)

    def job_changed(self, job) -> None:
        """Show the new job's folder where the field stands for it, and forget the last job's results."""
        for field in self.action.fields:
            if field.default == "@job folder":
                self.fill(field.key, job.folder if job else "")
        if self.action.job == "db":
            self.clear()

    def clear_fields(self) -> None:
        """Empty the fields, after a note was recorded: pressing the button again shouldn't record it twice."""
        for field in self.action.fields:
            self.fill(field.key, field.default if field.kind != "tick" else False)

    def clear(self) -> None:
        """Empty the results and the message."""
        self.results.configure(state="normal")
        self.results.delete("1.0", "end")
        self.results.configure(state="disabled")
        self.say("", "")
        self.cut = ""
        self.stale.configure(text="")
        self.stale.pack_forget()
        self.folder_button.pack_forget()
        self.details_button.pack_forget()

    def start(self) -> None:
        """The start button: check the fields, ask when it matters, and hand it to the App to run. Checking looks at
        the disk (is the folder there? which job has it?), which on a network drive that went away can take a minute,
        so it's done away from the window, and the rest follows here once it's known (_checked)."""
        if self.checking:
            return
        values = self.values()
        db = self.app.job.db if self.app.job else None
        action = self.action
        self.checking = True

        def check():
            """On a thread: (what's wrong with the fields, the database the command will use)."""
            try:
                return actions.problems(action, values, db), actions.database_for(action, values, db)
            except Exception as error:  # noqa: BLE001 - told on the page; the button works again
                return [f"It could not be checked: {error}"], None

        self.app.in_background(check, lambda found: self._checked(values, db, found))

    def _checked(self, values: dict, db: Path | None, found: tuple) -> None:
        """Start, now the checks that look at the disk are known: ask when it matters, then hand it to the App."""
        self.checking = False
        wrong, target = found
        if wrong:
            self.say("problem", "\n".join(wrong))
            return
        if (self.app.job.db if self.app.job else None) != db:
            self.say("note", "The job changed while this was being checked, so nothing was started. Check the job at "
                             "the top and start it again.")
            return
        why_not = self.app.why_not(self, values, target)
        if why_not:
            self.say("note", why_not)
            return
        if self.action.confirm:
            if not self.app.ask(self.action.confirm):
                return
            # The window goes on while the question is open: a read that ended may have chosen its own job, the
            # command line may have chosen another, or something else may have started. What was asked about is
            # what starts, or nothing does.
            now = self.app.job.db if self.app.job else None
            if now != db:
                self.say("note", "The job changed while the question was open, so nothing was started. Check the job "
                                 "at the top and start it again.")
                return
            why_not = self.app.why_not(self, values, target)
            if why_not:
                self.say("note", why_not)
                return
        self.clear()
        self.app.launch(self, values, db, target)

    def job_changed_outside(self) -> None:
        """Another program changed the job: what is shown stays, with a word that it may be out of date. Replacing it
        unasked would pull it out from under someone reading it."""
        if self.action.job == "db" and self.results.index("end-1c") != "1.0":
            self.stale.configure(text=f"The job changed at {time.strftime('%H:%M')}: this may be out of date. Press "
                                      f"{self.action.button} for the latest.")
            self.stale.pack(fill="x", padx=self.look.ch * 2, before=self.result_box)

    def say(self, kind: str, message: str) -> None:
        """The message line above the results: done, a note, or a problem."""
        prefix = {"problem": "PROBLEM: ", "note": "NOTE: "}.get(kind, "")
        self.banner.configure(text=prefix + message, fg=TEXT_ALT if kind == "done" else TEXT,
                              font=self.look.bold if kind == "problem" else self.look.medium)

    def add_lines(self, lines: list[str]) -> None:
        """Add command output to the results, in plain words, following the end if it was at the end already."""
        if not lines:
            return
        follow = self.results.yview()[1] >= 0.999
        self.results.configure(state="normal")
        for line in lines:
            if not self.action.long and int(self.results.index("end-1c").split(".")[0]) > RESULT_LINES:
                self.cut = "first"     # a document: what matters is its start, and one that's cut must say so
                break
            line = line[:LONGEST_LINE] + (" ..." if len(line) > LONGEST_LINE else "")
            words = actions.plain_line(line, self.action)
            if words is None:
                continue
            start = self.results.index("end-1c")
            self.results.insert("end", words + "\n")
            if actions.file_id_in(line) or actions.picture_in(line):
                self.results.tag_add("link", start, f"{start} lineend")
        extra = int(self.results.index("end-1c").split(".")[0]) - RESULT_LINES
        if self.action.long and extra > 0:
            self.results.delete("1.0", f"{extra}.0")   # a long job's output: what matters is the newest
            self.cut = "last"
        self.results.configure(state="disabled")
        if follow:
            self.results.see("end")

    def _copy(self) -> None:
        """Copy all the results."""
        self.clipboard_clear()
        self.clipboard_append(self.results.get("1.0", "end").rstrip())

    def _link(self, event) -> None:
        """A click on a line that names a file: what can be done with it."""
        line = self.results.get(f"@{event.x},{event.y} linestart", f"@{event.x},{event.y} lineend")
        picture = actions.picture_in(line)
        if picture:
            self.app.open_path(picture)
            return
        file_id = actions.file_id_in(line)
        if not file_id:
            return
        menu = self.menu
        menu.delete(0, "end")
        menu.add_command(label="Read its text", command=lambda: self.app.open("read-file", {"file": file_id}, True))
        menu.add_command(label="See it as a picture", command=lambda: self.app.open("show", {"file": file_id}, True))
        menu.add_command(label="Record that I read it", command=lambda: self.app.open("add-summary", {"--file": file_id}))
        menu.add_command(label="Use it as the source of a fact",
                         command=lambda: self.app.open("add-fact", {"--source": file_id}))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def show_folder_button(self, folder: str) -> None:
        """Offer the folder a command wrote into."""
        self.output_folder = folder
        self.folder_button.pack(side="left", padx=(self.look.ch, 0))

    def show_details_button(self, log: Path) -> None:
        """Offer the command's whole output, for a problem."""
        self.log = log
        self.details_button.pack(side="left", padx=(self.look.ch, 0))

    def _open_folder(self) -> None:
        """Open the reports folder in File Explorer."""
        self.app.open_path(self.output_folder)

    def _details(self) -> None:
        """Open the command's output file."""
        self.app.open_path(str(self.log))


class SetupPage(tk.Frame):
    """"What's installed": a table of what's there and what's missing, each with the way to get it. Everything is asked
    first, as `analyze.py install` does; nothing is installed without a yes."""

    def __init__(self, parent, app: "App", action: Action):
        """Build the page and look at once at what's installed (refresh)."""
        super().__init__(parent, bg=BACK)
        self.app, self.action, self.look = app, action, app.look
        self.top = Scrolling(self)
        self.top.pack(fill="both", expand=True)
        self.message = ""
        self.state = None
        self.private = None   # whether this window sees another app's private AppData (asked once: tools.private_view)
        self.laid_out_for = 0
        self.stack_up_to = 0  # a width at or below which the table was measured too wide: it's stacked there
        self.fitted = False   # the table's middle column was wrapped to the page's real width
        self.refresh()
        self.bind("<Configure>", self._fit)

    def job_changed(self, _job) -> None:
        """This page isn't about a job."""

    def job_changed_outside(self) -> None:
        """Nor is another program's change to the job."""

    def _fit(self, event) -> None:
        """Draw the table again when the page's width changes by more than a few characters, as a table or stacked."""
        if event.widget is self and (abs(event.width - self.laid_out_for) > self.look.ch * 3 or not self.fitted):
            self.after_idle(lambda: self.refresh(look_again=False))

    def _stacks(self) -> bool:
        """Whether this width gets the stacked table: narrow, or measured too narrow for the table (_fit_table)."""
        return self.columns_here < 104 or self.laid_out_for <= self.stack_up_to

    def _fit_table(self, table) -> None:
        """Wrap the table's middle column ("What it reads") to the room the other columns really leave. They're
        measured once drawn: their buttons, bold titles and Windows' display scaling make them wider than any count
        of characters, and a guess too small ran the table past the page's right edge, cut off. Where what's left is
        too narrow, the table is drawn stacked instead. Called once the page is drawn (after_idle): measuring lets Tk
        finish what's waiting, which may be drawing the page again, so a table drawn over meanwhile is left alone."""
        if not table.winfo_exists():
            return
        self.fitted = False
        if self.stacked:
            self.fitted = self.winfo_ismapped()
            return
        table.update_idletasks()
        if not table.winfo_exists():
            return
        ch = self.look.ch
        room = self.top.canvas.winfo_width()
        shown = room > 1
        if not shown:         # not on the screen yet: the width laid out for, less the scroll bar; again when shown
            room = self.laid_out_for - ch * 2
        others = sum(max((cell.winfo_reqwidth() for cell in table.grid_slaves(column=column)), default=0)
                     for column in (0, 1, 3))
        # The table's margins (ch * 2 each side), its five lines (BORDER), the middle cell's padding (ch each side).
        left = room - ch * 4 - BORDER * 5 - others - ch * 2
        if left < ch * 18:
            self.stack_up_to = self.laid_out_for
            self.after_idle(lambda: self.refresh(look_again=False))
            return
        for cell in table.grid_slaves(column=2):
            for label in cell.winfo_children():
                label.configure(wraplength=left)
        self.fitted = shown

    def refresh(self, look_again: bool = True) -> None:
        """Look at what's installed again, unless only the width changed, and draw the table."""
        ch, line = self.look.ch, self.look.line
        for child in self.top.inside.winfo_children():
            child.destroy()
        state = self.state = actions.setup_state() if look_again or self.state is None else self.state
        form = self.top.inside
        width = self.laid_out_for = self.winfo_width() if self.winfo_width() > 1 else self.app.columns * ch
        self.columns_here = max(width // ch, 24)
        room = max(width - ch * 8, ch * 14)
        tk.Label(form, text=self.action.title.upper(), bg=BACK, fg=TEXT, font=self.look.title, anchor="w",
                 justify="left", wraplength=room).pack(fill="x", padx=ch * 2, pady=(line // 2, 0))
        missing = [p for p in state["programs"] if not p["found"]]
        words = ("Everything Project Analyzer uses is installed." if not missing and not state["modules"] else
                 "Project Analyzer runs without these programs, but it can't read the files they read, and a later read "
                 "doesn't try those files again by itself. Install them before reading a big job.")
        if self.private is None:
            self.private = tools.private_view()
        if self.private:
            # Started from inside another app (the Claude app, say): what's installed here reaches only that app.
            words = tools.PRIVATE_VIEW_NOTE + "\n\n" + words
        tk.Label(form, text=words, bg=BACK, fg=TEXT_ALT, font=self.look.normal, justify="left", anchor="w",
                 wraplength=room).pack(fill="x", padx=ch * 2, pady=(line // 2, line))
        table = tk.Frame(form, bg=TEXT, padx=BORDER, pady=BORDER)
        table.pack(fill="x", padx=ch * 2)
        # Wide enough: a table. Else each thing is stacked in one column, its words wrapped to the width.
        self.stacked = self._stacks()
        self.what_width = room - ch * 2 if self.stacked else max(ch * 18, width - ch * 66)
        table.columnconfigure(0 if self.stacked else 2, weight=1)
        if not self.stacked:
            for column, title in enumerate(("Status", "Part", "What it reads", "")):
                self._cell(table, 0, column, title.upper(), self.look.bold)
        ok, version = state["python"]
        self._row(table, 1, ok, f"Python {version}", "Runs Project Analyzer" if ok else "Python 3.12 or newer is needed",
                  [] if ok else [("Get it", lambda: webbrowser.open("https://www.python.org/downloads/"))])
        names = ", ".join(m for m, _ in state["modules"])
        self._row(table, 2, not names, "Python packages", f"Missing: {names}" if names else "All there",
                  [("Install", self._install_packages)] if names else [])
        for row, program in enumerate(state["programs"], 3):
            buttons = []
            if not program["found"]:
                if program.get("launcher"):
                    words = "Open the launcher" if state.get("launcher") else "Get the launcher"
                    buttons.append((words, lambda p=program: self._get(p)))
                elif program["winget"]:
                    buttons.append(("Install", lambda p=program: self._install_program(p)))
                else:
                    buttons.append(("Get it", lambda p=program: self._get(p)))
                buttons.append(("It's elsewhere", lambda p=program: self._elsewhere(p)))
            what = program["reads"] if program["found"] else f"{program['reads']}. Without it {program['without']}."
            self._row(table, row, program["found"], program["title"], what, buttons)
        self.after_idle(lambda: self._fit_table(table))
        if any(p.get("launcher") for p in state["programs"]):
            tk.Label(form, text="CADCraft, PdfCraft, GridCraft and WordCraft are installed and kept up to date with the "
                                "ArtCraft Launcher.", bg=BACK, fg=TEXT_ALT, font=self.look.normal, justify="left",
                     anchor="w", wraplength=room).pack(fill="x", padx=ch * 2, pady=(line // 2, 0))
        row = tk.Frame(form, bg=BACK)
        row.pack(fill="x", padx=ch * 2, pady=(line, 0))
        Button(row, self.look, "Look again", self.refresh).pack(side="left")
        if state.get("launcher"):
            Button(row, self.look, "Open the ArtCraft Launcher", self._open_launcher).pack(side="left", padx=(ch, 0))
        tk.Label(form, text=self.message, bg=BACK, fg=TEXT, font=self.look.medium, justify="left", anchor="w",
                 wraplength=room).pack(fill="x", padx=ch * 2, pady=(line // 2, line))

    def _cell(self, table, row: int, column: int, text: str, font) -> tk.Frame:
        """One cell of a table with the web page's lines between cells: the white of the frame shows through the gaps."""
        cell = tk.Frame(table, bg=BACK, padx=self.look.ch, pady=self.look.line // 4)
        cell.grid(row=row, column=column, sticky="nsew", padx=(BORDER if column else 0, 0), pady=(BORDER if row else 0, 0))
        if text:
            tk.Label(cell, text=text, bg=BACK, fg=TEXT, font=font, justify="left", anchor="nw",
                     wraplength=self.what_width).pack(anchor="nw")
        return cell

    def _row(self, table, row: int, ok: bool, title: str, what: str, buttons: list) -> None:
        """One thing in the table."""
        if self.stacked:
            cell = self._cell(table, row, 0, f"{'[ok]' if ok else '[missing]'} {title}\n{what}", self.look.normal)
            for words, command in buttons:
                Button(cell, self.look, words, command).pack(side="left", padx=(0, self.look.ch // 2))
            return
        self._cell(table, row, 0, "[ok]" if ok else "[missing]", self.look.medium)
        self._cell(table, row, 1, title, self.look.medium)
        self._cell(table, row, 2, what, self.look.normal)
        cell = self._cell(table, row, 3, "", self.look.normal)
        for words, command in buttons:
            Button(cell, self.look, words, command).pack(side="left", padx=(0, self.look.ch // 2))

    def _install_packages(self) -> None:
        """Install the Python packages, after a yes; pip's output goes to a results page."""
        if self.app.ask("Install the Python packages from pypi.org with pip?"):
            self.app.run_plain("Installing the Python packages", actions.pip_command(), self._packages_installed)

    def _packages_installed(self) -> None:
        """The window can use them at once, with no restart: the jobs can be listed now. Unless they went to another
        Python, one they're all published for (analyzer/packages.py, which notes it): then the window says to open
        it again, which starts it with that Python."""
        actions.find_new_packages()
        noted = actions.settings().get("python") or ""
        if (noted and os.path.normcase(noted) != os.path.normcase(str(actions.console_python()))
                and actions.missing_modules()):
            self.app.saved["python"] = noted
            self.message = (f"The packages were installed for the Python in {Path(noted).parent}, which has them all; "
                            "this window runs on another. Close the window and open it again to use them.")
        self.refresh()
        self.app.refresh_jobs()
        remember_python(self.app)

    def _install_program(self, program: dict) -> None:
        """Open a program's own installer, after a yes. winget needs a window of its own: it shows the licence and asks
        the person, and nothing here answers for them."""
        command = actions.winget_command(program["winget"])
        if not command:
            self.message = f"winget isn't available on this computer. Get {program['title']} from {program['source']}."
            self.refresh()
        elif self.app.ask(f"Install {program['title']}? A window opens with its licence, then its own installer, where "
                          "you choose where it goes."):
            self.app.install_window(command, self.refresh)

    def _get(self, program: dict) -> None:
        """Where a program comes from: an ArtCraft app's is the ArtCraft Launcher, opened when it's installed (the app
        is installed and updated there); any other's is its page."""
        if program.get("launcher") and self.state and self.state.get("launcher"):
            self._open_launcher()
            self.message = (f"Install {program['title']} in the ArtCraft Launcher; it keeps it up to date there. Then "
                            "press Look again.")
            self.refresh(look_again=False)
            return
        link = re.search(r"https?://\S+", program["source"])
        if link:
            webbrowser.open(link.group(0))

    def _open_launcher(self) -> None:
        """Open the ArtCraft Launcher, where the ArtCraft apps are installed and updated."""
        launcher = self.state.get("launcher") if self.state else ""
        if launcher:
            self.app.open_path(launcher)

    def _elsewhere(self, program: dict) -> None:
        """A program installed in an unusual folder: find it there, and remember it."""
        chosen = file_dialogs.askdirectory(parent=self, title=f"The folder {program['title']} is in", mustexist=True)
        if chosen:
            found = actions.use_program_in(program["name"], chosen)
            self.message = f"Using {found}." if found else f"{program['title']} isn't in that folder."
            self.refresh()


class PluginsPage(SetupPage):
    """"Plug-ins": each installed plug-in, what state it's in, and buttons for what can be done with it. Each button
    opens the page that does it (`analyze.py plugins ...`) and starts it there, with its question, so the command
    line and Claude's connector reach the same things the same way. The plug-ins' own pages are listed below this
    page on the left."""

    def refresh(self, look_again: bool = True) -> None:
        """Look at the installed plug-ins again (cheap: their manifests), and draw the table."""
        ch, line = self.look.ch, self.look.line
        for child in self.top.inside.winfo_children():
            child.destroy()
        found = plugins.installed()
        form = self.top.inside
        width = self.laid_out_for = self.winfo_width() if self.winfo_width() > 1 else self.app.columns * ch
        self.columns_here = max(width // ch, 24)
        room = max(width - ch * 8, ch * 14)
        tk.Label(form, text=self.action.title.upper(), bg=BACK, fg=TEXT, font=self.look.title, anchor="w",
                 justify="left", wraplength=room).pack(fill="x", padx=ch * 2, pady=(line // 2, 0))
        words = (self.action.what + " A plug-in runs programs of its own on this computer: install only one you trust."
                 if found else "No plug-ins are installed. A plug-in adds pages of its own, here and in Claude; "
                 "Install a plug-in chooses the folder it's in.")
        tk.Label(form, text=words, bg=BACK, fg=TEXT_ALT, font=self.look.normal, justify="left", anchor="w",
                 wraplength=room).pack(fill="x", padx=ch * 2, pady=(line // 2, line))
        if found:
            table = tk.Frame(form, bg=TEXT, padx=BORDER, pady=BORDER)
            table.pack(fill="x", padx=ch * 2)
            self.stacked = self._stacks()
            self.what_width = room - ch * 2 if self.stacked else max(ch * 18, width - ch * 66)
            table.columnconfigure(0 if self.stacked else 2, weight=1)
            if not self.stacked:
                for column, title in enumerate(("Status", "Plug-in", "What it does", "")):
                    self._cell(table, 0, column, title.upper(), self.look.bold)
            for row, plugin in enumerate(found, 1):
                ok, what, buttons = self._describe(plugin)
                self._row(table, row, ok, f"{plugin.title} {plugin.version}" if plugin.version != "?" else plugin.name,
                          what, buttons)
            self.after_idle(lambda: self._fit_table(table))
        else:
            self.fitted = True
        row = tk.Frame(form, bg=BACK)
        row.pack(fill="x", padx=ch * 2, pady=(line, 0))
        Button(row, self.look, "Install a plug-in", lambda: self.app.open("plugin-install")).pack(side="left")
        Button(row, self.look, "Look again", self.refresh).pack(side="left", padx=(ch, 0))

    def _describe(self, plugin) -> tuple[bool, str, list]:
        """(fine?, what it does and its state, its buttons) for one plug-in's row."""
        def run(key: str):
            """A button's action: open the plug-in page `key` for this plug-in and start it (its own questions follow)."""
            return lambda: self.app.open(key, {"target": plugin.name}, start=True)

        if plugin.problem:
            return False, f"Can't be used: {plugin.problem}", [("Remove", run("plugin-remove"))]
        parts = [plugin.description] if plugin.description else []
        if plugin.pages:
            parts.append(f"Pages: {', '.join(page.title for page in plugin.pages)}.")
        if plugin.mcp_server:
            parts.append("Has a connector of its own for Claude.")
        if plugin.mail_source:
            parts.append("Reads Outlook folders linked to jobs.")
        if plugin.linked:
            parts.append(f"Used where it is: {plugin.folder}.")
        buttons = []
        if not plugin.ready:
            wanted = plugins.packages_wanted(plugin)
            parts.append("Not set up yet: its Python packages aren't installed"
                         + (f" ({', '.join(wanted)}, from pypi.org)." if wanted else "."))
            buttons.append(("Set it up", run("plugin-setup")))
        if not plugin.enabled:
            parts.append("Turned off.")
            buttons.append(("Turn it on", run("plugin-on")))
        else:
            buttons.append(("Turn it off", run("plugin-off")))
        if plugin.mcp_server and plugin.ready:
            buttons.append(("Use from Claude", run("plugin-claude")))
        buttons.append(("Remove", run("plugin-remove")))
        return plugin.enabled and plugin.ready, " ".join(parts), buttons


class App:
    """The window: the job at the top, the list of things to do on the left, the chosen page on the right, what is
    running at the bottom."""

    def __init__(self, root: tk.Tk):
        """Lay the window out to fit the screen, list the jobs (the last one chosen first), open "What's installed"
        when a Python module is missing or there is no job yet (else the Overview), and start the two timers: `_tick`
        (commands' output, threads' results) and `_poll` (the job's database changing). The tray icon and the
        control.py link are started by main(), not here."""
        ROOTS.append(root)
        self.root = root
        self.look = Look(root)
        self.pages: dict = {}
        self.running: list = []          # (page or None, Task, what to do when it ends)
        self.long = None                 # the (page, Task, ...) entry running one at a time
        self.installers: list = []       # (installer window's process, what to do when it ends)
        self.jobs: list = []
        self.job = None
        self.keys: list = []             # the action key of each row of the list on the left ("" = a heading)
        self.shown = None
        self.other_run = False           # a run of the chosen job the window didn't start
        self.other_line = ""
        self.stop_asked = 0.0
        self.progress_fraction = None
        self.bar_step = 0
        self.closed = False
        self.closing = False
        self.telling = False
        self.tray = None                 # the icon by the clock (start_tray), when Windows has one
        self.told_tray = False           # the "still open, by the clock" note was given
        self.beat = time.time()          # when the window last ran; watch_over looks at it from its own thread
        self.after_ids: dict = {}        # what is scheduled, so closing can cancel it
        self.known_files: frozenset | None = None   # the job databases last seen in the shared folder
        self.stamp = None                # how the chosen job's database last looked (actions.job_stamp)
        self.change_waiting = False      # it changed, and the Overview hasn't caught up yet
        self.last_auto = 0.0             # when the Overview last refreshed by itself
        self.results_queue: queue.Queue = queue.Queue()
        self.saved = actions.settings()
        self.dialog = None               # the question or list on screen, if any
        self.link = None                 # the command line's way in (start_link)
        self.remote = ""                 # what the command line is doing right now, for the history
        self.link_refused = ""           # the command line's `open` or `fill` that was refused, until one works
        self.history: collections.deque = collections.deque(maxlen=300)
        self.columns, self.rows = 100, 40
        self.side_shown, self.menu_open = True, False
        root.title(f"Project Analyzer {__version__}")
        root.configure(bg=BACK)
        if ICON.exists():
            root.iconbitmap(default=str(ICON))   # default=: the dialogs too
        width, height, x, y, least_width, least_height = fit_window(work_area(root), self.look.scale)
        self.columns, self.rows = width // self.look.ch, height // self.look.line
        root.geometry(f"{width}x{height}+{x}+{y}")
        root.minsize(least_width, least_height)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.report_callback_exception = self._oops
        self._style()
        self._build()
        self._adapt(width, height)
        root.bind("<Configure>", self._resized)
        self.refresh_jobs(self.saved.get("last_job"), wait=True)
        first_missing = actions.setup_state()["modules"]
        self.open("install" if first_missing or not self.jobs else "overview")
        self.after_ids["tick"] = root.after(TICK_MS, self._tick)
        self.after_ids["poll"] = root.after(POLL_MS // 5, self._poll)

    def _style(self) -> None:
        """Scroll bars of the page's look. ttk's "clam" theme is the one Windows doesn't draw itself."""
        style = ttk.Style(self.root)
        style.theme_use("clam")
        for name in ("Mono.Vertical.TScrollbar", "Mono.Horizontal.TScrollbar"):
            style.configure(name, background=TEXT, troughcolor=BACK, bordercolor=BACK, lightcolor=TEXT, darkcolor=TEXT,
                            arrowcolor=BACK, relief="flat", arrowsize=max(self.look.ch, 12))
            style.map(name, background=[("active", TEXT_ALT), ("disabled", BACK_ALT)],
                      arrowcolor=[("disabled", BACK_ALT)])

    def _build(self) -> None:
        """Lay the window out."""
        ch, line = self.look.ch, self.look.line
        top = tk.Frame(self.root, bg=BACK, padx=ch * 2, pady=line // 2)
        top.pack(fill="x")
        self.top = top
        self.menu_button = Button(top, self.look, "Menu", self.toggle_menu)
        self.big_title = tk.Label(top, text="PROJECT ANALYZER", bg=BACK, fg=TEXT, font=self.look.title)
        self.big_title.pack(side="left")
        self.version = tk.Label(top, text=f"v{__version__}", bg=BACK, fg=TEXT_ALT, font=self.look.normal)
        self.version.pack(side="left", padx=(ch, 0), anchor="s")
        self.new_button = Button(top, self.look, "New job", lambda: self.open("new-job"))
        self.new_button.pack(side="right")
        self.open_button = Button(top, self.look, "Open a database", self.open_database)
        self.open_button.pack(side="right", padx=(0, ch))
        self.job_choice = Choice(top, self.look, on_change=self._job_chosen, width=38)
        self.job_choice.pack(side="right", padx=(0, ch * 2))
        self.job_word = tk.Label(top, text="JOB", bg=BACK, fg=TEXT, font=self.look.bold)
        self.job_word.pack(side="right", padx=(0, ch))
        # The web page's <hr>: a double line.
        tk.Frame(self.root, bg=TEXT, height=BORDER).pack(fill="x")
        tk.Frame(self.root, bg=BACK, height=BORDER).pack(fill="x")
        tk.Frame(self.root, bg=TEXT, height=BORDER).pack(fill="x")
        foot = tk.Frame(self.root, bg=BACK, padx=ch * 2, pady=line // 3)
        foot.pack(side="bottom", fill="x")
        tk.Frame(self.root, bg=TEXT, height=BORDER).pack(side="bottom", fill="x")
        self.bar = tk.Label(foot, text="", bg=BACK, fg=TEXT, font=self.look.normal)
        self.bar.pack(side="left")
        self.progress = tk.Label(foot, text="Nothing running.", bg=BACK, fg=TEXT_ALT, font=self.look.normal, anchor="w",
                                 justify="left")
        self.progress.pack(side="left", fill="x", expand=True, padx=(ch, ch))
        self.stop_button = Button(foot, self.look, "Stop", self.stop_pressed)
        self.stop_button.pack(side="right")
        self.stop_button.set(enabled=False)
        middle = tk.Frame(self.root, bg=BACK)
        middle.pack(fill="both", expand=True)
        side = self.side = tk.Frame(middle, bg=BACK, padx=ch, pady=line // 2)
        side.pack(side="left", fill="y")
        self.listing = tk.Listbox(side, bg=BACK, fg=TEXT, selectbackground=TEXT, selectforeground=BACK, bd=0,
                                  width=SIDE_LIST_WIDTH,
                                  highlightthickness=0, activestyle="none", font=self.look.normal, exportselection=False)
        bar = ttk.Scrollbar(side, orient="vertical", command=self.listing.yview, style="Mono.Vertical.TScrollbar")
        self.listing.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.listing.pack(side="left", fill="both", expand=True)
        self.fill_listing()
        self.listing.bind("<<ListboxSelect>>", self._listed)
        self.side_line = tk.Frame(middle, bg=TEXT, width=BORDER)
        self.side_line.pack(side="left", fill="y")
        self.holder = tk.Frame(middle, bg=BACK)
        self.holder.pack(side="left", fill="both", expand=True)

    def fill_listing(self) -> None:
        """The list on the left: each group's heading and its pages, the plug-ins' pages under "Plug-ins". Filled again
        when a plug-in is installed, turned on or off, or removed. The plug-ins' own management (install, set up,
        on/off, remove, Claude) is reached from the Plug-ins page's buttons, so the list shows that page alone."""
        self.listing.delete(0, "end")
        self.keys = []
        self.marked = set()
        shown = plugins.all_actions()
        # The Outlook reader's pages only while it is installed, on and set up: without it they could only fail.
        reader = plugins.with_capability("mail_source") is not None
        for group in plugins.all_groups():
            listed = [action for action in shown if action.group == group
                      and not (group == plugins.GROUP and not action.program and action.key != "plugins")
                      and (reader or action.key not in actions.NEEDS_MAIL_READER)]
            if not listed:
                continue
            if self.keys:
                self.listing.insert("end", "")
                self.keys.append("")
            self.listing.insert("end", actions.group_title(group).upper())
            self.listing.itemconfigure("end", foreground=TEXT_ALT, selectforeground=TEXT_ALT, selectbackground=BACK)
            self.keys.append("")
            for action in listed:
                self.listing.insert("end", f"  {action.title}")
                self.keys.append(action.key)
        if self.shown is not None and self.shown.action.key in self.keys:
            self.listing.selection_set(self.keys.index(self.shown.action.key))
        self._mark_running()

    def _mark_running(self) -> None:
        """Mark each page whose command is running in the list on the left (RUNNING_MARK before its name, instead of
        two spaces), so it shows from any other page; and "Read the job folder" while another program reads the
        chosen job. Rows are rewritten only when what runs changes."""
        keys = {entry[0].action.key for entry in self.running if isinstance(entry[0], Page)}
        if self.other_run:
            keys.add("read")
        if keys == getattr(self, "marked", None):
            return
        self.marked = keys
        selected = set(self.listing.curselection())
        for row, key in enumerate(self.keys):
            action = plugins.by_key(key) if key else None
            if not action:
                continue
            text = f"{RUNNING_MARK}{action.title}" if key in keys else f"  {action.title}"
            if self.listing.get(row) != text:
                self.listing.delete(row)
                self.listing.insert(row, text)
                if row in selected:
                    self.listing.selection_set(row)

    # --- fitting the window ---

    def _resized(self, event) -> None:
        """The window changed size. Adapting once things settle keeps dragging its edge smooth."""
        if event.widget is self.root and not self.closed:
            if "adapt" in self.after_ids:
                self.root.after_cancel(self.after_ids["adapt"])
            self.after_ids["adapt"] = self.root.after(60, lambda: self._adapt(event.width, event.height))

    def _adapt(self, width: int, height: int) -> None:
        """Lay the window out for its size, in characters, so it works the same at any display scale and on any screen:
        what doesn't fit is shortened, then moved, never cut off. In order, as it gets narrower: the version goes, the job
        list and "Open a database" shorten, the title shrinks then goes, and the list of pages folds behind Menu."""
        ch = self.look.ch
        self.columns, self.rows = max(width // ch, 20), max(height // self.look.line, 10)
        columns = self.columns
        fold = columns < SIDE_LIST_WIDTH + SMALLEST_PAGE + 6
        self.look.title.configure(size=FONT_SIZE * 2 if columns >= 100 and self.rows >= 28 else
                                  round(FONT_SIZE * 1.3) if self.rows >= 16 else FONT_SIZE)
        short = max(self.look.line // 6, 1) if self.rows < 16 else self.look.line // 2
        self.top.configure(pady=short)
        title_columns = self.big_title.winfo_reqwidth() // ch + 1
        wide = columns >= 128
        self._pack_top(self.version, wide, side="left", padx=(ch, 0), anchor="s")
        self.open_button.set(text="Open a database" if columns >= 108 else "Open")
        self._pack_top(self.menu_button, fold, side="left", padx=(0, ch), before=self.big_title)
        fixed = (11 if fold else 0) + 11 + (19 if columns >= 108 else 8) + 8
        has_title = columns - fixed - 16 >= title_columns
        self._pack_top(self.big_title, has_title, side="left")
        has_word = columns - fixed - (title_columns if has_title else 0) >= 22
        self._pack_top(self.job_word, has_word, side="right", padx=(0, ch), before=self.job_choice)
        room = columns - fixed - (title_columns if has_title else 0) - (5 if has_word else 0) - (7 if wide else 0)
        self.job_choice.resize(max(10, min(38, room)))
        self._pack_top(self.bar, columns >= 74, side="left", before=self.progress)
        self.progress.configure(wraplength=max(width - ch * (40 if columns >= 74 else 14), ch * 12))
        if fold != (not self.side_shown):
            self._fold_list(fold)

    @staticmethod
    def _pack_top(widget, shown: bool, **options) -> None:
        """Show a widget of the bars, or take it away, if that's a change."""
        if shown and not widget.winfo_manager():
            widget.pack(**options)
        elif not shown and widget.winfo_manager():
            widget.pack_forget()

    def _fold_list(self, fold: bool) -> None:
        """Fold the list of pages behind the Menu button, or put it back beside the page."""
        self.side_shown = not fold
        self.menu_open = False
        if fold:
            self.side.pack_forget()
            self.side_line.pack_forget()
        else:
            self.side.pack(side="left", fill="y", before=self.holder)
            self.side_line.pack(side="left", fill="y", before=self.holder)
            self.holder.pack(side="left", fill="both", expand=True)

    def toggle_menu(self) -> None:
        """Show the list of pages in place of the page, or go back."""
        self.menu_open = not self.menu_open
        if self.menu_open:
            self.holder.pack_forget()
            self.side.pack(side="left", fill="both", expand=True)
        else:
            self.side.pack_forget()
            self.holder.pack(side="left", fill="both", expand=True)

    # --- the job ---

    def refresh_jobs(self, choose: str | None = None, wait: bool = False) -> None:
        """Read the list of jobs again, keeping the chosen one (or choosing `choose`, a database path). It opens every
        database, so it runs on a thread, except with `wait` when the window opens."""
        extra = list(self.saved.get("extra_jobs", []))
        if wait:
            self._jobs_read((choose, actions.list_jobs(extra)))
        else:
            self.in_background(lambda: (choose, actions.list_jobs(extra)), self._jobs_read)

    def _jobs_read(self, found: tuple) -> None:
        """Show the jobs found. When the chosen one has gone, say so and go to another."""
        choose, self.jobs = found
        wanted = str(choose or (self.job.db if self.job else "") or "")
        self.job_choice.values = [self._job_label(job) for job in self.jobs]
        # Compared as written, not resolve()d: that asks the disk, which a lost network drive can make take a minute.
        same = lambda a, b: os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))  # noqa: E731
        chosen = next((job for job in self.jobs if wanted and same(wanted, job.db)), None)
        if self.job and not chosen and not choose:
            self.progress.configure(text=f"The job {self.job.name} is no longer on this computer.", fg=TEXT)
        self.select_job(chosen or (self.jobs[0] if self.jobs else None))

    def _job_label(self, job) -> str:
        """A job's name in the list; two jobs of one name also show their file's name."""
        same = sum(1 for other in self.jobs if other.name == job.name)
        label = job.name if same < 2 else f"{job.name} ({job.db.name})"
        # A database that can't be opened is still listed, so its backup can be put back; the list says so.
        return f"{label} (can't be opened)" if job.note else label

    def _job_chosen(self, label: str) -> None:
        """A job was chosen from the list."""
        self.select_job(next((job for job in self.jobs if self._job_label(job) == label), None))

    def select_job(self, job) -> None:
        """Make `job` the chosen one. Nothing is started, except that the Overview shows what it knows."""
        same = (job.db if job else None) == (self.job.db if self.job else None)
        moved = same and job and self.job and job.folder != self.job.folder
        self.job = job
        self.job_choice.set(self._job_label(job) if job else "No jobs yet")
        if moved:
            # The same job, renamed or read from elsewhere by another program. What is on the pages stays.
            for page in self.pages.values():
                for field in getattr(page.action, "fields", ()):
                    if field.default == "@job folder":
                        page.fill(field.key, job.folder)
        if not same:
            if self.other_run and not self.long:
                self._other_run_over()   # the bar and Stop were about the job left; the next look finds this one's
            self.other_run, self.other_line = False, ""
            self.stamp, self.change_waiting = None, False
            for page in self.pages.values():
                page.job_changed(job)
            self.saved["last_job"] = str(job.db) if job else ""
            actions.save_settings(self.saved)
            if self.shown is not None:
                self._fill_page(self.shown)
            self._poll_now()

    def open_database(self) -> None:
        """Choose any job's database file, and remember it in the list."""
        chosen = file_dialogs.askopenfilename(parent=self.root, title="A job's database file",
                                              filetypes=[("Job databases", "*.db"), ("All files", "*.*")])
        if chosen:
            extra = self.saved.setdefault("extra_jobs", [])
            if chosen not in extra:
                extra.append(chosen)
            actions.save_settings(self.saved)
            self.refresh_jobs(chosen)

    # --- the pages ---

    def page(self, key: str):
        """The page of an action, built the first time it's wanted."""
        if key not in self.pages:
            kind = {"install": SetupPage, "plugins": PluginsPage}.get(key, Page)
            self.pages[key] = kind(self.holder, self, plugins.by_key(key))
            self.pages[key].job_changed(self.job)
        return self.pages[key]

    def open(self, key: str, values: dict | None = None, start: bool = False) -> None:
        """Show an action's page, with `values` filled in, started if `start`."""
        page = self.page(key)
        if self.menu_open:
            self.toggle_menu()
        if self.shown is not None:
            self.shown.pack_forget()
        self.shown = page
        self.note(f"opened {page.action.title}")
        page.pack(fill="both", expand=True)
        if isinstance(page, Page):
            page.refit()     # the bar's share may have changed on another page
        row = self.keys.index(key) if key in self.keys else None
        self.listing.selection_clear(0, "end")
        if row is not None:
            self.listing.selection_set(row)
            if self.listing.winfo_viewable():   # before it's on screen it thinks it's ten rows high, and scrolls
                self.listing.see(row)
        for field_key, value in (values or {}).items():
            page.fill(field_key, value)
        if start:
            page.start()
        else:
            self._fill_page(page)

    def _fill_page(self, page) -> None:
        """A page that fills itself by looking at the job: only commands that read (Action.auto)."""
        if isinstance(page, Page) and page.action.auto and self.job and not self._page_busy(page):
            page.start()

    def _listed(self, _event) -> None:
        """A row of the list on the left was chosen; a heading leaves the page as it is."""
        chosen = self.listing.curselection()
        key = self.keys[chosen[0]] if chosen else ""
        if key:
            self.open(key)
        elif self.shown is not None:
            self.listing.selection_clear(0, "end")
            shown = self.shown.action.key
            if shown in self.keys:
                self.listing.selection_set(self.keys.index(shown))

    def _page_busy(self, page) -> bool:
        """True while the page's command runs, or its fields are still being checked before it starts."""
        return getattr(page, "checking", False) or any(entry[0] is page for entry in self.running)

    # --- running commands ---

    def why_not(self, page: Page, values: dict, target: Path | None = None) -> str | None:
        """Why the page's command can't start now, in plain words, or None. One long job at a time, also counting what
        other programs are doing: two big ones side by side ran the 7 GB reference PC out of memory once. `target` is
        the database it works on, when Page.start has found it already, away from the window."""
        action = page.action
        if self._page_busy(page):
            return "This is still running."
        if action.long and self.long:
            return f"Wait for \"{self.long[1].title}\" to finish, or stop it, then try again."
        if not action.long:
            # A quick one goes on beside a run, unless it changes what the run is using (actions.CHANGES_UNDER_A_RUN).
            return actions.clash_quick(action, self.long[1].title if self.long else None)
        if target is None:
            target = actions.database_for(action, values, self.job.db if self.job else None)
        return actions.clash(action, target)

    def launch(self, page: Page, values: dict, db: Path | None = None, target: Path | None = None) -> None:
        """Start the page's command in the background (Page.start has asked why_not), on `db`: the job it was checked
        and asked about, whatever is chosen at the top by now. `target` is its database, when known already."""
        action = page.action
        if db is None and action.job == "db":
            db = self.job.db if self.job else None
        task = actions.Task(action.title, actions.command_line(action, actions.build_args(action, values, db)), action)
        try:
            task.start()
        except OSError as error:
            page.say("problem", f"It could not be started: {error}")
            return
        if target is None:
            target = actions.database_for(action, values, db)
        values = dict(values, **{"@chosen": self.job.db if self.job else None})   # where the person was (_finished)
        entry = (page, task, values, target)
        self.running.append(entry)
        self.note(f"started {action.title}")
        page.start_button.set(enabled=False)
        if action.key != "overview":
            page.say("", "Running...")
        if action.long:
            self.long = entry
            self.stop_asked = 0.0
            self._show_long()

    def run_plain(self, title: str, command: list[str], then) -> None:
        """Run a command that is no Action (pip) with its output on the "Full list of programs" page. Not beside a
        read (here or in another program): pip would replace the packages it has loaded, and Windows refuses that
        halfway. It can't be stopped either (_show_long): a package half-replaced is worse than waiting."""
        if self.long:
            self.tell(f"Wait for \"{self.long[1].title}\" to finish first.")
            return
        going = actions.runs_going() or actions.long_jobs_going()
        if going:
            self.tell("A job is being read right now, and installing would replace what it's using. Wait until it has "
                      "finished, then install.")
            return
        page = self.page("check")
        self.open("check")
        page.clear()
        task = actions.Task(title, command)
        task.start()
        entry = (page, task, {"then": then}, None)
        self.running.append(entry)
        self.long = entry
        self._show_long()

    def install_window(self, command: list[str], then) -> None:
        """Open a program's installer in a window of its own, and look again when it's finished."""
        self.installers.append((subprocess.Popen(command, creationflags=actions.NEW_CONSOLE), then))

    def in_background(self, work, then) -> None:
        """Run `work` on a thread and pass its result to `then` here, so nothing that may take a moment holds the window
        up. A failure gives `then` nothing to show rather than a window that stops."""
        def run():
            """On the thread: do the work and queue (then, result) for _tick; a failure is noted and queues nothing."""
            try:
                result = work()
            except Exception:  # noqa: BLE001 - a database being replaced, say: the next look gets it
                actions.note_problem("a look at the job failed:\n" + traceback.format_exc())
                return
            self.results_queue.put((then, result))
        threading.Thread(target=run, daemon=True).start()

    def _tick(self) -> None:
        """Pick up what the commands wrote and what the threads found. Four times a second, for as long as the window
        is open; everything here is quick. An error here is told once and the loop goes on: it alone keeps the window
        following its commands."""
        if self.closed:
            return
        self.beat = time.time()
        self.after_ids["tick"] = self.root.after(TICK_MS, self._tick)   # first: a question on screen mustn't stop this
        try:
            self._tick_once()
        except Exception:  # noqa: BLE001 - told by _oops; this loop has to go on
            details = sys.exc_info()
            self.root.after_idle(lambda: self._oops(*details))

    def _tick_once(self) -> None:
        """One round of _tick."""
        for entry in list(self.running):
            page, task = entry[0], entry[1]
            try:
                lines = task.new_lines()
                page.add_lines(lines)
                if entry is self.long and task.action:   # pip's own words stay in the results, not in the bar
                    self._follow(lines)
                elif entry is self.long:
                    self._bar(None)
                if not task.running and not lines:
                    self._finished(entry)
            except Exception:  # noqa: BLE001 - one command's trouble mustn't stop the others being followed
                # Ended as any other, so its page's start button and the bar don't stay as they were until a restart.
                try:
                    if entry in self.running:
                        self._finished(entry)
                except Exception:  # noqa: BLE001 - then at least it's taken off
                    if entry in self.running:
                        self.running.remove(entry)
                if entry is self.long:
                    self.long = None
                    self._show_long()
                raise
        for process, then in list(self.installers):
            if process.poll() is not None:
                self.installers.remove((process, then))
                then()
        while not self.results_queue.empty():
            then, result = self.results_queue.get_nowait()
            then(result)
        if self.long or self.other_run:
            self.bar_step += 1
            if not self.long:
                self._follow([self.other_line] if self.other_line else [])
        self._mark_running()

    def _follow(self, lines: list[str]) -> None:
        """Show how far the long job is, from its newest line of output."""
        fraction, words = None, ""
        for line in lines:
            fraction, words = actions.progress_text(line)
            if words and fraction is None:
                # A step that can't say how far it is (the backup at the end): the bar moves again rather than
                # standing full from the step before.
                self.progress_fraction = None
            if not words and line.strip():
                words = actions.plain_line(line) or ""
        if fraction is not None:
            self._bar(fraction)
            self.progress_fraction = fraction
        elif self.progress_fraction is None:
            self._bar(None)
        if words:
            # Room for the connections' steps (actions.progress_text): the label wraps a long line.
            self.progress.configure(text=f"{self._running_title()}: {words}"[:210], fg=TEXT)

    def _running_title(self) -> str:
        """What the bar at the bottom is following."""
        return self.long[1].title if self.long else f"Reading {self.job.name if self.job else 'the job'}"

    def _bar(self, fraction: float | None) -> None:
        """A bar of characters; with no way to tell how far, a block that moves."""
        if fraction is None:
            step = self.bar_step % (BAR_CELLS - 3)
            cells = "░" * step + "███" + "░" * (BAR_CELLS - 3 - step)
        else:
            full = round(fraction * BAR_CELLS)
            cells = "█" * full + "░" * (BAR_CELLS - full)
        self.bar.configure(text=f"[{cells}]")

    def _show_long(self) -> None:
        """Show the job that just started at the bottom."""
        self.progress_fraction = None
        self._bar(None)
        self.progress.configure(text=f"{self.long[1].title}...", fg=TEXT)
        # pip (no Action) can't be stopped: a package half-replaced is worse than waiting.
        stoppable = bool(self.long[1].action) and self.long[1].action.stop != "wait"
        self.stop_button.set(text="Stop", enabled=stoppable)

    def _finished(self, entry) -> None:
        """A command ended: say how, and do what follows it."""
        page, task, values, target = entry
        self.running.remove(entry)
        self.stamp = None      # what this command wrote isn't news: a look now starts afresh, so what comes next is
        self._poll_now()       # seen as new, however soon after it comes
        if isinstance(page, Page):
            page.start_button.set(enabled=True)
        action = task.action
        result = actions.outcome(action, task.code or 0, task.lines) if action else \
            actions.Outcome("done" if task.code == 0 else "problem",
                            "Finished." if task.code == 0 else "It didn't finish. The results above say why.")
        if task.stopped_by_hand:
            result = actions.Outcome("note", "Stopped. Nothing read is lost: start it again to go on.")
        self.note(f"{task.title} ended: {result.kind}" + (f": {result.message[:120]}" if result.kind != "done" else ""))
        if isinstance(page, Page) and not (action and action.key == "overview" and result.kind == "done"):
            page.say(result.kind, result.message)
        if result.kind == "problem":
            page.show_details_button(task.log)
        elif getattr(page, "cut", ""):
            page.say("note", f"This is long, so only the {page.cut} {RESULT_LINES:,} lines are shown here. "
                             "Details has all of it.")
            page.show_details_button(task.log)
        if entry is self.long:
            self.long = None
            self.bar.configure(text="")
            self.progress.configure(text=f"{task.title}: {'finished' if result.kind == 'done' else 'ended'}.",
                                    fg=TEXT_ALT)
            self.stop_button.set(text="Stop", enabled=False)
        if action and action.group == "Notes on the job" and result.kind == "done":
            page.clear_fields()
        if not action:
            values["then"]()
        elif action.after == "refresh":
            # Its job is chosen only if the person is still where they were when it started: someone reading another
            # job meanwhile keeps it, and what its pages show.
            now = self.job.db if self.job else None
            follow = target and (now is None or now == values.get("@chosen") or now == target)
            self.refresh_jobs(str(target) if follow else None)
        elif action.after == "plugins":
            # A plug-in came, went, was updated, or was turned on or off: its pages come or go on the left, and the
            # page shows it. A page built from what the plug-in was before is built anew when it's next opened.
            self.fill_listing()
            for key, old in list(self.pages.items()):
                if old.action.program and old is not self.shown and not self._page_busy(old) \
                        and plugins.by_key(key) != old.action:
                    self.pages.pop(key).destroy()
            if "plugins" in self.pages:
                self.pages["plugins"].refresh()
        elif action.after == "pictures":
            pictures = [line for line in map(actions.picture_in, task.lines) if line]
            if pictures:
                self.open_path(pictures[0])
        elif action.after == "folder" and result.kind == "done":
            page.show_folder_button(values.get("--to", ""))
        if action and action.long and self.shown is self.pages.get("overview"):
            self._fill_page(self.shown)

    def note(self, what: str) -> None:
        """Add to the history both sides can read (control.py), saying who did it."""
        who = "command line" if self.remote else "person"
        self.history.append({"time": time.strftime("%H:%M:%S"), "who": who, "what": what})

    def stop_pressed(self) -> None:
        """The Stop button: a run is asked and finishes the files in progress; one that only reads ends at once; a run
        that hasn't stopped after three minutes (building connections doesn't look at the request) can be ended, since
        a run goes on from where it stopped."""
        entry = self.long
        if not entry:
            if self.other_run and self.job:
                # A read another program started: asked first, and after three minutes ended through its run lock,
                # as the window's own.
                if self.stop_asked and time.time() - self.stop_asked >= STOP_NOW_AFTER:
                    db = self.job.db   # another job may be chosen while the question is open
                    if self.ask("End it now? Nothing read is lost: reading it again goes on from here."):
                        self._end_other_run(db)
                else:
                    self._ask_run_to_stop(self.job.db)
            return
        task = entry[1]
        how = task.action.stop if task.action else "kill"
        if how == "ask" and not self.stop_asked:
            if entry[3] and actions.job_running(entry[3]):
                self._ask_run_to_stop(entry[3])
            elif self.ask(f"Stop \"{task.title}\"? Nothing read is lost."):
                # Not reading yet (its first seconds, or the wait before it starts again): a request left now would be
                # cleared as an old one when the read begins, and the read would go on.
                task.stop_now()
            return
        if how == "ask":
            if self.ask("End it now? Nothing read is lost: reading it again goes on from here."):
                task.stop_now()
            return
        if how == "kill" and self.ask(f"Stop \"{task.title}\"?"):
            task.stop_now()

    def _ask_run_to_stop(self, db: Path) -> None:
        """Run `analyze.py stop` for the job; a run notices within 30 seconds and ends after the files in progress."""
        action = actions.BY_KEY["stop"]
        try:
            actions.Task("Stop", actions.command_line(action, actions.build_args(action, {}, db)), action).start()
        except OSError as error:
            self.tell(f"It could not be asked to stop: {error}")
            return
        self.stop_asked = time.time()
        self.stop_button.set(text="Stopping", enabled=False)
        self.progress.configure(text="Stopping: it finishes the files in progress first. Nothing read is lost.", fg=TEXT)
        self.after_ids["stop now"] = self.root.after(STOP_NOW_AFTER * 1000, self._offer_stop_now)

    def _offer_stop_now(self) -> None:
        """Still running a good while after being asked: offer to end it, the window's own or another program's."""
        # A second under: a timer left by an earlier stop mustn't offer it early, and this one's own mustn't miss.
        if (self.long or self.other_run) and self.stop_asked and time.time() - self.stop_asked >= STOP_NOW_AFTER - 1:
            self.stop_button.set(text="Stop now", enabled=True)

    def _end_other_run(self, db: Path) -> None:
        """End at once the read another program started, and whatever it started (actions.end_run)."""
        actions.end_run(db)
        self.stop_asked = 0.0
        self.stop_button.set(text="Stop", enabled=False)

    def _poll(self) -> None:
        """Look every few seconds at what other programs did: the AI's commands, an MCP's notes, a scheduled update, or
        a run still going from before the window was closed. Is a run reading the chosen job? Did its database change?
        Did a job come or go?"""
        if self.closed:
            return
        self._poll_now()
        self.after_ids["poll"] = self.root.after(POLL_MS, self._poll)

    def _poll_now(self) -> None:
        """One look, away from the window. Nothing is opened but the log's newest line while a run goes on. One look
        at a time: on a slow or lost drive they would pile up, and an older one arriving after a newer one would say
        the job changed when it didn't."""
        if getattr(self, "looking", False):
            return
        self.looking = True
        job = self.job

        def look() -> tuple | None:
            """On a thread, read-only: (job, a run going?, its latest log lines, the database's stamp, the job
            databases in the shared folder); None when the look failed."""
            try:
                running = bool(job) and actions.job_running(job.db)
                return (job, running, actions.latest_log(job.db) if running else [],
                        actions.job_stamp(job.db) if job else None, actions.job_files())
            except Exception:  # noqa: BLE001 - the next look tries again; this one only mustn't keep the next away
                actions.note_problem("a look at the job failed:\n" + traceback.format_exc())
                return None

        self.in_background(look, self._polled)

    def _polled(self, found: tuple | None) -> None:
        """Act on what the look found, if it's still about the chosen job."""
        self.looking = False
        if found is None:
            return
        job, running, lines, stamp, files = found
        if self.known_files is not None and files != self.known_files:
            self.refresh_jobs()
        self.known_files = files
        if (job.db if job else None) != (self.job.db if self.job else None):
            return
        if job:
            self._notice_change(stamp)
        if self.long:
            return
        if running and not self.other_run:
            self.other_run = True
            self.progress_fraction = None
            self.stop_asked = 0.0
            self.stop_button.set(text="Stop", enabled=True)
            self.progress.configure(text=f"Being read: {job.name}", fg=TEXT)
        elif not running and self.other_run:
            self._other_run_over()
        self.other_line = lines[-1] if running and lines else ""

    def _other_run_over(self) -> None:
        """The read another program started ended, or its job isn't the chosen one any more: the bar and Stop let go."""
        self.other_run = False
        self.stop_asked = 0.0
        self.bar.configure(text="")
        self.progress.configure(text="Nothing running.", fg=TEXT_ALT)
        self.stop_button.set(text="Stop", enabled=False)

    def _notice_change(self, stamp: tuple | None) -> None:
        """The chosen job's database, as it looks now. While this window's own commands run it's their doing, so nothing
        is said. A change from outside marks what the pages show as possibly out of date, and the Overview, which only
        reads, catches up by itself: when the job has gone quiet, and at most once a minute during a run, since each
        refresh starts a process."""
        if self.stamp is None or self.running:
            self.stamp = stamp
            return
        if stamp != self.stamp:
            self.stamp = stamp
            self.change_waiting = True
            self.refresh_jobs()   # another program may have renamed it, or moved its folder
            for page in self.pages.values():
                if page is not self.pages.get("overview") or self.shown is not page:
                    page.job_changed_outside()
            if time.time() - self.last_auto < 60:
                return
        if self.change_waiting and self.shown is self.pages.get("overview"):
            self.change_waiting = False
            self.last_auto = time.time()
            self._fill_page(self.shown)

    # --- small things ---

    def ask(self, question: str) -> bool:
        """A yes or no, from the person or from the command line (`control.py answer`), in the window for both to see."""
        self.show_window(only_if_hidden=True)   # a question over a window hidden in the tray would be seen by nobody
        self.note(f"the window asked: {question}")
        dialog = Question(self, question)
        said = bool(dialog.show())
        # Who answered is who pressed, not who raised the question: the person may answer one the command line asked.
        self.history.append({"time": time.strftime("%H:%M:%S"), "who": getattr(dialog, "answered_by", "person"),
                             "what": f"answered {'yes' if said else 'no'}"})
        return said

    def tell(self, message: str) -> None:
        """A message to acknowledge."""
        self.show_window(only_if_hidden=True)
        Question(self, message, "OK", "").show()

    def open_path(self, path: str) -> None:
        """Open a picture, a reports folder or an output file with what Windows opens it with. Never a job's own file."""
        def open_it():   # away from the window: a reports folder on a network drive that went away can take a minute
            """Ask Windows to open the path; None, or why it couldn't."""
            try:
                os.startfile(path)  # noqa: S606 - pictures in the temporary folder and folders the person chose
                return None
            except OSError as error:
                return f"Windows couldn't open {path}: {error.strerror or error}"

        self.in_background(open_it, lambda failed: failed and self.tell(failed))

    def close(self) -> None:
        """Close the window. A long job goes on without it, and says so first. Pressing close again while that's being
        asked changes nothing."""
        if self.closing:
            return
        self.closing = True
        # Looked at now: what the last look found can be seconds old, and a read that just ended needs no warning.
        if self.long or (self.job and actions.job_running(self.job.db)):
            title = self.long[1].title if self.long else "The read"
            if not self.ask(f"\"{title}\" keeps running without this window, and you can open the window again to "
                            "follow it. Close the window?"):
                self.closing = False
                return
        self.closed = True
        for scheduled in self.after_ids.values():
            self.root.after_cancel(scheduled)
        if self.link:
            self.link.close()
        if self.tray:
            self.tray.remove()   # before the process ends, or a dead icon stays by the clock
        self.root.destroy()

    # --- the icon by the clock (tray.py) ---

    def start_tray(self) -> None:
        """Put the window's icon in the notification area, and make X hide the window there instead of closing it.
        Without the icon (Windows wouldn't), X closes the window as before."""
        from . import tray

        self.tray = tray.Tray(ICON, "Project Analyzer", lambda: self._from_tray(self.show_window),
                              lambda: self._from_tray(self.close_from_tray)).start()
        if self.tray:
            self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)

    def _from_tray(self, work) -> None:
        """Run `work` on the window's own thread: the icon's clicks come on the icon's thread, and tkinter may only
        be used from this one (_tick picks it up)."""
        self.results_queue.put((lambda _result: work(), None))

    def hide_to_tray(self) -> None:
        """X: hide the window by the clock. Whatever runs goes on; the icon brings the window back or closes it. The
        first time, a note from the icon says where it went."""
        if self.closing or self.closed:
            return
        self.root.withdraw()
        self.note("hidden by the clock")
        if not self.told_tray and self.tray:
            self.told_tray = True
            self.tray.tell("Project Analyzer is still open",
                           "It's here by the clock. Click the icon to open it; right-click it to close it.")

    def show_window(self, only_if_hidden: bool = False) -> None:
        """Bring the window back from the clock (or forward), on top for a moment so it isn't behind other windows."""
        if self.closed:
            return
        hidden = self.root.state() == "withdrawn"
        if only_if_hidden and not hidden:
            return
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.update_idletasks()
        self.root.attributes("-topmost", False)
        try:
            self.root.focus_force()
        except tk.TclError:
            pass
        if hidden:
            self.note("opened from the clock")

    def close_from_tray(self) -> None:
        """Close, from the icon's menu: the window shows first, so the question about a read that's running is seen."""
        self.show_window()
        self.close()

    # --- the command line's way in (control.py) ---

    def start_link(self) -> None:
        """Let the command line work on this window: see analyzer/control.py."""
        self.link = control.Link(self.answer_link)
        self.after_ids["link"] = self.root.after(LINK_MS, self._link_tick)

    def _link_tick(self) -> None:
        """Answer what the command line asked. It reschedules first, so a question on screen doesn't stop the answers:
        that's how the command line can read it and answer it."""
        if self.closed:
            return
        self.after_ids["link"] = self.root.after(LINK_MS, self._link_tick)
        self.link.pump()

    def answer_link(self, command: str, args: dict) -> dict:
        """One request from the command line. The window says what was done, for the person watching."""
        act = getattr(self, f"_link_{command.replace('-', '_')}", None)
        if not act:
            return {"ok": False, "error": f"no such request: {command}"}
        outer, self.remote = self.remote, command   # a request inside another (a question's loop) gives it back
        try:
            answer = act(**args)
        finally:
            self.remote = outer
        if command not in ("state", "pages", "fields", "jobs", "results", "where", "layout", "history") \
                and not self.long and not self.other_run:
            self.progress.configure(text=f"From the command line: {command} {args.get('key') or args.get('words') or ''}"[:90],
                                    fg=TEXT)
        return {"ok": True, **(answer or {})}

    def _later(self, act) -> None:
        """Do something just after answering: it may put a question on screen, and that mustn't hold up the answer."""
        def run() -> None:
            """Do it as the command line's doing: the history credits the command line, not the person."""
            outer, self.remote = self.remote, "later"
            try:
                act()
            finally:
                self.remote = outer
        self.root.after(1, run)

    def _shown_page(self):
        """The page on screen, when it's an ordinary one."""
        return self.shown if isinstance(self.shown, Page) else None

    def _link_state(self) -> dict:
        """`control.py state`: the job, the page, whether anything runs, the question on screen, the page's messages,
        the window's size and scale."""
        page = self._shown_page()
        question = None
        if self.dialog is not None:
            question = getattr(self.dialog, "words", None) or "a Pick list is open"
            question = question if isinstance(question, str) else "a Pick list is open"
        return {"job": self.job.name if self.job else None, "job_folder": self.job.folder if self.job else None,
                "page": self.shown.action.key if self.shown else None, "title": self.shown.action.title if self.shown else None,
                "busy": bool(self.running) or bool(self.long) or any(getattr(p, "checking", False)
                                                                      for p in self.pages.values()),
                "running": [e[1].title for e in self.running],
                "other_run": self.other_run, "question": question, "banner": page.banner.cget("text") if page else "",
                "out_of_date": page.stale.cget("text") if page else "", "progress": self.progress.cget("text"),
                "stop_can_be_pressed": self.stop_button.enabled, "size": [self.root.winfo_width(), self.root.winfo_height()],
                "columns": self.columns, "scale": round(self.look.scale, 2), "font": self.look.family, "pid": os.getpid()}

    def _link_pages(self) -> dict:
        """`control.py pages`: every page in the list, plug-ins' included (key, title, group)."""
        return {"pages": [{"key": a.key, "title": a.title, "group": a.group} for a in plugins.all_actions() if a.group]}

    def _link_fields(self, key: str | None = None) -> dict:
        """`control.py fields`: a page's fields (the page shown when no key is given)."""
        action = (plugins.by_key(key) if key else self.shown.action) or actions.BY_KEY[key]
        inputs = getattr(self.pages.get(action.key), "inputs", {})

        def choices(field: Field) -> tuple:
            """A field's choices; a ticks field's as its page shows them, when they've come (the engines here)."""
            widget = inputs.get(field.key)
            return tuple(widget.boxes) if isinstance(widget, Ticks) and widget.boxes else field.choices

        return {"page": action.key, "what": actions.what(action), "button": action.button, "fields": [
            {"name": f.key, "label": f.label, "kind": f.kind, "required": f.required, "help": f.help,
             "choices": choices(f)} for f in action.fields]}

    def _link_jobs(self) -> dict:
        """`control.py jobs`: the jobs in the list and the one chosen."""
        return {"jobs": [{"name": j.name, "folder": j.folder, "note": j.note} for j in self.jobs],
                "chosen": self.job.name if self.job else None}

    def _link_job(self, name: str) -> dict:
        """`control.py job NAME`: choose a job (by its name, or its database's file), as a click in the list does;
        ValueError when there's none of that name, or more than one."""
        named = [j for j in self.jobs if str(j.db).lower() == name.lower()] or \
            [j for j in self.jobs if j.name.lower() == name.lower()]
        if not named:
            raise ValueError(f"no job named {name}; the jobs are {[j.name for j in self.jobs]}")
        if len(named) > 1:
            raise ValueError(f"{len(named)} jobs are named {name}; give the database's file: {[str(j.db) for j in named]}")
        found = named[0]
        self.select_job(found)
        return {"job": found.name}

    def _link_open(self, key: str, values: dict | None = None) -> dict:
        """`control.py open KEY name=value...`: go to a page, filling fields in; nothing starts."""
        self.link_refused = f"open {key}"   # until it has worked: _link_start
        action = plugins.by_key(key)
        if not action or not action.group:
            raise ValueError(f"no page called {key}: `control.py pages` lists them")
        self.open(key, self._fields_of(action, values or {}))
        self.link_refused = ""
        return {"page": key}

    def _link_fill(self, key: str = "", values: dict | None = None) -> dict:
        """`control.py fill name=value...`: fill fields of the page shown (`key` is not used)."""
        refused, self.link_refused = self.link_refused, "fill"
        for name, value in self._fields_of(self.shown.action, values or {}).items():
            self.shown.fill(name, value)
        self.link_refused = refused if refused.startswith("open") else ""   # still not on the page that was asked for
        return {"page": self.shown.action.key, "filled": sorted(values or {})}

    @staticmethod
    def _fields_of(action: Action, values: dict) -> dict:
        """The values for a page's fields, as a tick wants them; a name the page hasn't is refused, not ignored. An
        option's name may leave out its dashes (`limit=5`), as in the connector."""
        fields = {f.key: f for f in action.fields}
        bare = {f.key.lstrip("-"): f.key for f in action.fields}
        values = {name if name in fields else bare.get(name.lstrip("-"), name): v for name, v in values.items()}
        wrong = [name for name in values if name not in fields]
        if wrong:
            raise ValueError(f"{action.key} has no field {wrong}; it has {sorted(fields)}")

        def value(field: Field, text):
            """The typed text as the field takes it."""
            if field.kind == "tick":
                return str(text).lower() in ("1", "yes", "true", "on")
            # A few lines of prose, where a typed \n means a new line. Never a field of several (a name given again
            # adds a line there) or of paths: `Office\new` is a folder.
            if field.kind == "long":
                return str(text).replace("\\n", "\n")
            return text

        return {k: value(fields[k], v) for k, v in values.items()}

    def _link_start(self) -> dict:
        """`control.py start`: press the shown page's start button, just after answering (its questions may follow). Not
        after an `open` or `fill` that was refused: the page showing isn't the one, or as filled in, as was meant."""
        page = self._shown_page()
        if not page:
            raise ValueError("this page has no start button")
        if self.link_refused:
            raise ValueError(f"the last `{self.link_refused}` was refused, so \"{page.action.title}\" ({page.action.key}) "
                             "is still showing as it was; open the page you mean first")
        self._later(page.start)
        return {"pressed": page.action.button, "page": page.action.key}

    def _link_stop(self) -> dict:
        """`control.py stop`: press Stop, when it can be pressed."""
        if not self.stop_button.enabled:
            raise ValueError("Stop can't be pressed now")
        self._later(self.stop_pressed)
        return {"pressed": "Stop"}

    def _on_page(self, widget) -> bool:
        """True when a widget is laid out on what's showing: it and everything it's in, up to the window. Being laid out
        is what counts, not being drawn: a page that's taken away has no layout, and a minimized window still has one."""
        while widget is not self.root and not isinstance(widget, tk.Toplevel):
            if not widget.winfo_manager():
                return False
            widget = widget.master
        return True

    def _buttons(self, parent=None):
        """Every button on screen."""
        for child in (parent or self.root).winfo_children():
            if isinstance(child, Button) and self._on_page(child):
                yield child
            yield from self._buttons(child)

    def _link_press(self, words: str) -> dict:
        """`control.py press WORDS`: press the button on screen with these words (in the open dialog, when there is
        one); ValueError lists the buttons there are."""
        wanted = words.upper()
        where = self.dialog if self.dialog is not None else self.root
        found = [b for b in self._buttons(where) if b.label.cget("text") == wanted]
        if not found:
            raise ValueError(f"no button {words!r} on screen: {sorted({b.label.cget('text') for b in self._buttons(where)})}")
        self._later(found[0].invoke)
        return {"pressed": wanted}

    def _link_answer(self, answer: str) -> dict:
        """`control.py answer TEXT`: answer the question on screen (yes / y / ok is yes) or the Pick list (its value)."""
        if self.dialog is None:
            raise ValueError("nothing is being asked")
        if isinstance(self.dialog, Question):
            value = answer.lower() in ("yes", "y", "ok")
        else:
            value = answer
        dialog = self.dialog
        dialog.answered_by = "command line"   # for the history: a click leaves it to the person (ask)
        self._later(lambda: dialog.answer(value))
        return {"answered": answer}

    def _link_results(self, tail: int = 0) -> dict:
        """`control.py results`: what the shown page's results say (only the last `tail` lines when given)."""
        page = self._shown_page()
        if not page:
            raise ValueError("this page has no results")
        lines = page.results.get("1.0", "end").rstrip().splitlines()
        return {"text": "\n".join(lines[-tail:] if tail else lines), "lines": len(lines), "banner": page.banner.cget("text")}

    def _link_where(self, words: str) -> dict:
        """Where something is on the screen, for a mouse: a button, a field by its name, or a row of the list."""
        rect = lambda w: [w.winfo_rootx(), w.winfo_rooty(), w.winfo_width(), w.winfo_height()]  # noqa: E731
        wanted = words.upper()
        for button in self._buttons(self.dialog if self.dialog is not None else self.root):
            if button.label.cget("text") == wanted:
                return {"rect": rect(button.label)}
        page = self._shown_page()
        if page and words in page.inputs:
            return {"rect": rect(page.inputs[words])}
        if page and words == "results":
            return {"rect": rect(page.results)}
        if page and words == "sash":
            x, y = page.split.sash_coord(0)
            return {"rect": [page.split.winfo_rootx() + 80, page.split.winfo_rooty() + y, 40, page.grab_height()]}
        if page and words == "more":
            return {"rect": rect(page.more_title)}
        for label in self._labels(page) if page else ():
            if label.cget("text") == words:
                return {"rect": rect(label)}
        if words in self.keys and self.listing.winfo_viewable():
            row = self.keys.index(words)
            self.listing.see(row)
            self.root.update_idletasks()
            box = self.listing.bbox(row)
            if box:
                return {"rect": [self.listing.winfo_rootx() + box[0], self.listing.winfo_rooty() + box[1], box[2], box[3]]}
        raise ValueError(f"nothing called {words!r} on screen")

    def _labels(self, parent):
        """Every label on screen in a page."""
        for child in parent.winfo_children():
            if isinstance(child, tk.Label) and self._on_page(child):
                yield child
            yield from self._labels(child)

    def _link_size(self, width: int, height: int) -> dict:
        """`control.py size`: make the window this many pixels wide and high."""
        self.root.geometry(f"{width}x{height}")
        return {}

    def _link_front(self) -> dict:
        """`control.py front`: bring the window forward (back from the clock too); where it and any dialog are."""
        if self.root.state() == "withdrawn":
            self.note("opened from the clock")
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        # Only drawing: a full update() would run what's waiting (a started page's question) inside this request,
        # and its answer would wait for that question.
        self.root.update_idletasks()
        self.root.attributes("-topmost", False)
        window = self.dialog if self.dialog is not None else self.root
        return {"rect": [self.root.winfo_rootx(), self.root.winfo_rooty(), self.root.winfo_width(), self.root.winfo_height()],
                "dialog": bool(self.dialog) and [window.winfo_rootx(), window.winfo_rooty()]}

    def _link_layout(self) -> dict:
        """`control.py layout`: what doesn't fit on screen (layout_problems)."""
        return {"problems": layout_problems(self.root)}

    def _link_history(self) -> dict:
        """`control.py history`: who did what in the window lately, the person or the command line."""
        return {"history": list(self.history)}

    def _link_close(self) -> dict:
        """`control.py close`: close the window for good (App.close, with its question about a read that's running),
        not hide it by the clock."""
        self._later(self.close)
        return {}

    def _oops(self, *details) -> None:
        """Something in the window itself went wrong: note the details in a file, and say so in plain words."""
        actions.note_problem("".join(traceback.format_exception(*details)))
        if self.closed or self.telling:
            return
        self.telling = True
        try:
            self.tell("Something went wrong in the window. What is running goes on. The details are in "
                      f"{actions.LOG_FOLDER / actions.PROBLEM_FILE_NAME}.")
        except tk.TclError:
            pass
        finally:
            self.telling = False


def layout_problems(root: tk.Misc) -> list[str]:
    """What's on screen that doesn't fit: anything past the window's edge, and any words cut short. Things in a scrolling
    column may run past its bottom, and that's what it's for. Used by the tests at every scale, and by `control.py layout`."""
    found = []
    right, bottom = root.winfo_rootx() + root.winfo_width(), root.winfo_rooty() + root.winfo_height()

    def walk(widget, scrolled: bool) -> None:
        """Check every shown widget under `widget`; `scrolled`: inside a scrolling canvas, where the bottom may pass."""
        for child in widget.winfo_children():
            if isinstance(child, tk.Toplevel) or not child.winfo_viewable():
                continue
            x, y, width, height = child.winfo_rootx(), child.winfo_rooty(), child.winfo_width(), child.winfo_height()
            name = (child.cget("text")[:40] if isinstance(child, tk.Label) else "") or type(child).__name__
            if x + width > right + 1:
                found.append(f"past the right edge by {x + width - right}: {name}")
            if not scrolled and y + height > bottom + 1:
                found.append(f"past the bottom by {y + height - bottom}: {name}")
            if isinstance(child, tk.Label) and child.cget("text") and not child.cget("width") \
                    and child.winfo_reqwidth() > width + 1:
                found.append(f"words cut short by {child.winfo_reqwidth() - width}: {name}")
            if width < 3 and isinstance(child, (Button, tk.Entry, tk.Text, tk.Listbox)):
                found.append(f"squeezed to nothing: {name}")
            walk(child, scrolled or isinstance(child, tk.Canvas))

    walk(root, False)
    return found


def dark_title_bar(window: tk.Misc) -> None:
    """Ask Windows for the dark title bar. Older Windows ignore it."""
    try:
        window.update_idletasks()
        handle = ctypes.windll.user32.GetParent(window.winfo_id())
        on = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(handle, 20, ctypes.byref(on), ctypes.sizeof(on))  # 20: dark mode
    except (AttributeError, OSError):
        pass


def set_app_id() -> None:
    """Tell Windows this is an app of its own, before the window opens. Without it the taskbar shows Python's logo and
    groups the window with any other Python program."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
        pass


def keep_records() -> None:
    """Note what would otherwise vanish: a native crash (faulthandler, which needs a file kept open) and an error
    nothing caught, on any thread."""
    actions.LOG_FOLDER.mkdir(parents=True, exist_ok=True)
    faulthandler.enable(open(actions.LOG_FOLDER / actions.PROBLEM_FILE_NAME, "a", encoding="utf-8"), all_threads=True)

    def note(kind, error, trace) -> None:
        """An uncaught error, with its traceback, into window-problems.txt."""
        actions.note_problem("".join(traceback.format_exception(kind, error, trace)))

    sys.excepthook = note
    threading.excepthook = lambda found: note(found.exc_type, found.exc_value, found.exc_traceback)


def watch_over(app: App) -> None:
    """From a thread of its own, note a window that has stopped running, with what every thread was doing. That's how
    a hang can be told apart from a crash afterwards: Windows only says "not responding"."""
    def watch() -> None:
        """Every 2 s: note once when the window's heartbeat is older than HANG_SECONDS, and once when it beats again."""
        stopped = False
        while not app.closed:
            time.sleep(2)
            late = time.time() - app.beat
            if late > HANG_SECONDS and not stopped:
                stopped = True
                actions.note_problem(f"the window hasn't run for {late:.0f} s. What each thread is doing:")
                with open(actions.LOG_FOLDER / actions.PROBLEM_FILE_NAME, "a", encoding="utf-8") as f:
                    faulthandler.dump_traceback(file=f, all_threads=True)
            elif stopped and late < HANG_SECONDS:
                stopped = False
                actions.note_problem("the window is running again")

    threading.Thread(target=watch, daemon=True).start()


def main() -> int:
    """Open the window, sharp on a high-resolution screen, and wait until it's closed.

    It ends with os._exit, not by falling off the end, so nothing a thread is still doing can delay or upset the end."""
    keep_records()
    # One window: opened again while one is open (hidden by the clock, say), that one comes forward instead.
    if control.open_windows() and control.send("front").get("ok"):
        return 0
    set_app_id()
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    root = tk.Tk()
    root.withdraw()
    app = App(root)
    root.deiconify()
    dark_title_bar(root)
    watch_over(app)
    app.start_link()
    app.start_tray()
    remember_python(app)
    root.mainloop()
    os._exit(0)


def remember_python(app: App) -> None:
    """Note this Python for `Project Analyzer.pyw` once every package is there for it, so a double-click keeps using
    it after a newer Python is installed beside it (whose own package folder would be empty)."""
    if actions.setup_state()["modules"]:
        return
    python = str(actions.console_python())
    if app.saved.get("python") != python:
        app.saved["python"] = python
        actions.save_settings(app.saved, new_python=True)


if __name__ == "__main__":
    sys.exit(main())
