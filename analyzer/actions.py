"""What the window can do, in plain words: every command of analyze.py and kb.py as an Action, and how to start one.

The window (window.py) is a thin layer: it never reads a file or changes a database itself. Each thing a person can
do here is an Action: its title and explanation in plain words, the fields to fill in, and the command it runs. The
command runs as its own background process, for four reasons:

  - the window never freezes, whatever the command does;
  - `readonly.protect` guards a job's folders for the rest of a process, which a window that opens many jobs can't have;
  - the window stays small on a PC of 7 GB, and a crash in a reader can't take it down;
  - a run keeps going when the window is closed. Its output goes to a file, not a pipe, because a closed pipe would end
    it with an error, and its progress can be read again from the database (`latest_log`).

This file holds no window code, so the self-test can check all of it without a screen, and it imports only the standard
library at the start (`tools` and `readonly` need nothing else): on a new computer the Python packages aren't installed
yet, and this is what offers to install them. `analyzer.projectdb` needs zstandard, so it is imported only where it's
used, and a job list without it is empty.

How the pieces fit:

    ACTIONS                  every Action, in the order the window lists them
    build_args               the filled-in fields -> the command's arguments
    problems                 what is wrong with the filled-in fields, in plain words, before anything starts
    Task                     one command running in the background, its output read from its file
    outcome, plain           the end of a command and its messages, without any command-line words
    list_jobs, job_running   the jobs on this computer, and whether one is being read (only reads)
    job_stamp, job_files     whether a job or the list of jobs changed, with nothing opened
    clash                    why a long job mustn't start beside another program's run
    pick_rows                the lists the window offers for choosing a file, a question, a rule or a fact (only reads)
    setup_state              what is installed, and what's missing

Nothing here starts a command by itself. `run` and `update` start only when a person presses their button.

Who uses it: window.py (each Action is a page), connector.py (each group of Actions is a tool for Claude), control.py
(through the window), plugins.py (a plug-in's pages are Actions too, kept out of ACTIONS).

To add a command or an option: add it to analyze.py or kb.py, then to ACTIONS here. selftest.check_window fails while a
command or an option of either program can't be reached from here, and proves each Action's arguments are accepted by
the real command line.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import memory, readonly, tools

REPO = Path(__file__).resolve().parent.parent
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
BREAKAWAY = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
# Output files of the commands the window started, outside every job and repository. Only the newest are kept.
KEEP_LOGS = 30
KEEP_LINES = 2000      # of a command's output, to say how it ended; a long run's whole output stays in its file
SETTINGS_FOLDER = Path(os.environ.get("PROJECT_ANALYZER_SETTINGS") or
                       Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "Project Analyzer")
SETTINGS_FILE = SETTINGS_FOLDER / "window.json"
LOG_FOLDER = SETTINGS_FOLDER / "window logs"
# A note for each long job running now, from any window or connector: one long job at a time holds across programs.
LONG_FOLDER = SETTINGS_FOLDER / "long jobs"
# Where the window notes what went wrong: a .pyw has no console, so anything else would vanish without a trace.
PROBLEM_FILE_NAME = "window-problems.txt"
STOP_NOW_AFTER = 180   # seconds after asking a read to stop before it may be ended at once (window, connector)
# Tells a command someone is following it (analyze.WATCHED_VARIABLE): a missing job folder is said at once, not waited
# for as a sign-in update does.
WATCHED_VARIABLE = "PROJECT_ANALYZER_WATCHED"


@dataclass(frozen=True)
class Field:
    """One thing to fill in on an Action's page.

    option    the command's option ("--workers"), or "" for its plain value, then `name` says which
    label     what the page calls it
    kind      text, long (a few lines of text), number, decimal, time (HH:MM), tick, choice, ticks (a tick box for each
              of its choices: the ones ticked, separated by commas; empty = the ones the command uses by itself),
              lines (several, one per line; the option is repeated), words (split at the spaces), folder, folders
              (several, one per line), file, files (several, one per line, each one that exists: with no option they
              are the command's own values, "read A.pdf B.pdf"), savefile, pick (one row of `lookup`)
    help      a line under it, in plain words
    required  the Action can't start without it
    default   what the command does when it is left alone; not passed on. "@job folder" fills in the job's folder.
    choices   the values of a choice, or of ticks
    choices_from  for a plug-in's ticks: the words of its own command that lists them now (plugins.fetch_choices), so
              a page can offer only what this computer has: "engines --names" -> the PDF engines installed here
    suggest_from  for a plug-in's ticks: its command that says which to tick (plugins.fetch_suggestion), behind a
              button called `suggest_button`: "engines --suggest", "Check this computer"
    more      shown only under "More options"
    lookup    the list a Pick button offers (pick_rows): files, questions, rules, facts, outlook_folders
    name      the key of a plain value (option "")
    """

    option: str
    label: str
    kind: str = "text"
    help: str = ""
    required: bool = False
    default: str = ""
    choices: tuple[str, ...] = ()
    more: bool = False
    lookup: str = ""
    name: str = ""
    choices_from: tuple[str, ...] = ()
    suggest_from: tuple[str, ...] = ()
    suggest_button: str = ""

    @property
    def key(self) -> str:
        """What the field's value is called in the `values` of build_args."""
        return self.option or self.name


@dataclass(frozen=True)
class Action:
    """One thing a person can do: a page of the window, running one command.

    key       its name inside the window
    group     where the window lists it ("" = only from a button)
    title     what the page and the list call it
    what      what it does, in a sentence or two
    script    "analyze" or "kb"
    command   the script's command
    fields    what to fill in
    fixed     options always passed, for a command that does several things ("--list")
    verb      the first plain value, for the commands whose first word says what to do ("add")
    job       "db": it works on the job chosen at the top; "none": it needs none
    long      one at a time, followed in the bar at the bottom (memory: two of these must not run side by side)
    stop      how a long one stops: "ask" (the run ends at its next safe moment), "kill" (it only reads, so it's ended
              at once), "wait" (it must finish: its work isn't safe to break off)
    confirm   a question to ask before starting, when it can't be taken back easily
    ai_confirm  a question only an AI (the connector) must have the person answer first: what the person does in the
              window themselves is their own choice. Linking an Outlook folder is one: it opens that folder's mail
              to Claude
    button    the words on its start button
    after     what happens once it finishes: "refresh" (the job list), "pictures", "folder" (offers the folder written)
    auto      the page fills itself when it opens. Only for commands that read, never `run` or `update`.
    program   a plug-in's page: what runs it instead of a script of this repo (its own Python and module;
              plugins.py). Empty for the analyzer's own pages.
    """

    key: str
    group: str
    title: str
    what: str
    script: str
    command: str
    fields: tuple[Field, ...] = ()
    fixed: tuple[str, ...] = ()
    verb: str = ""
    job: str = "db"
    long: bool = False
    stop: str = "kill"
    confirm: str = ""
    ai_confirm: str = ""
    button: str = "Start"
    after: str = ""
    auto: bool = False
    program: tuple[str, ...] = ()


# How the window groups them, top to bottom. "Plug-ins" holds the plug-ins' own pages too (plugins.py); a plug-in's
# page may ask for another group (the Outlook reader's pages go under "Outlook").
GROUPS = ("This job", "Read a job", "Outlook", "Find things", "Notes on the job", "Reports and sharing", "Keep it safe", "Set up",
          "Plug-ins")
# A group's heading in the window when it differs from its key. The key stays "Outlook" because a plug-in's manifest
# names its group by key; the heading says which plug-in these pages work through.
GROUP_TITLES = {"Outlook": "Outlook Classic Reader"}


def group_title(group: str) -> str:
    """The heading the window shows for `group` (GROUP_TITLES, else the group itself)."""
    return GROUP_TITLES.get(group, group)

# Asked before every first read: references inside copied files point at where the files came from.
_COPIES = (
    Field("--not-a-copy", "These files aren't copies: this is the live project folder", "tick"),
    Field("--original", "Where they were copied from, if you know", "folders",
          help="One folder per line, for example P:\\Jobs\\1234 Elm St. It doesn't have to exist on this computer."),
)
# "Files read at once" as the command does it anyway on this PC (memory.default_workers), so leaving it as it is passes
# nothing and a number typed in passes that.
WORKERS = str(memory.default_workers())
_KINDS_HELP = ("One per line, for example cad (drawings), pdf, sheet (Excel), word, slides, email, mailbox, archive, "
               "image, text.")
_RUN_MORE = (
    Field("--also", "Other folders of the same job", "folders", more=True,
          help="One per line. They are read with the job folder from now on."),
    Field("--remove-folder", "Stop reading these other folders", "lines", more=True,
          help="Their names, one per line. What is known about their files stays."),
    Field("--skip", "Leave these folders out", "lines", more=True,
          help="One per line, inside the job folder, for example Office\\Old projects. Remembered."),
    Field("--moved", "The job folder moved here (the old one is still there)", "tick", more=True),
    Field("--retry-failed", "Read the files that failed again", "tick", more=True,
          help="After installing something that was missing, for example."),
    Field("--reread", "Read these kinds of file again, even if unchanged", "lines", more=True, help=_KINDS_HELP),
    Field("--later", "Leave these kinds of file for later", "lines", more=True, help=_KINDS_HELP),
    Field("--download-online-files", "Also read files kept only online in OneDrive (they are downloaded)", "tick",
          more=True),
    Field("--backup-to", "Also keep the backups in this folder", "folder", more=True,
          help="Another drive is best. Remembered."),
    Field("--workers", "Files read at once", "number", default=WORKERS, more=True),
    Field("--max-depth", "How deep to open files inside files", "number", default="6", more=True),
    Field("--max-copy-gb", "Most GB copied to the temporary folder at once", "decimal", default="10", more=True),
    Field("--no-intel", "Don't work out the connections at the end", "tick", more=True),
    Field("--no-limits", "Don't stop by itself on low disk space or many failures", "tick", more=True),
    Field("--no-restart", "Don't start again by itself after a crash", "tick", more=True),
    Field("--verbose", "Write more details", "tick", more=True),
)
_DETAILS = (Field("--max-depth", "How deep to open files inside files", "number", default="6", more=True),
            Field("--verbose", "Write more details", "tick", more=True))
_FILE = Field("", "The file", "pick", required=True, lookup="files", name="file",
              help="Press Pick to choose it, or type its path as the job has it.")
_DATE_HELP = "Written as 2026-10-03."


def _limit(default: int) -> Field:
    """The field for how many results a search shows."""
    return Field("--limit", "Show at most", "number", default=str(default), more=True)


ACTIONS = (
    # This job
    Action("overview", "This job", "Overview", "What is in this job: its folder, the last read, the files by what "
           "happened to them, backups and the latest messages.", "analyze", "status", auto=True, button="Refresh"),
    Action("progress", "This job", "Reading and notes so far", "How much of the job has been read by a person, and "
           "the facts, questions and rules recorded.", "kb", "status", button="Show"),
    Action("rename", "This job", "Rename this job", "Changes the name the job is shown under. Its database stays "
           "where it is.", "kb", "init", (Field("--name", "The new name", required=True),), button="Rename",
           after="refresh"),
    # Read a job
    Action("new-job", "Read a job", "Start a new job", "Reads a job folder into a new job. The folder is only read: "
           "nothing in it is changed. You can stop any time and go on later.", "analyze", "run",
           (Field("--project", "The job's name", required=True, help="For example Elm Street Drainage."),
            Field("", "The job folder", "folder", required=True, name="source"), *_COPIES, *_RUN_MORE),
           job="none", long=True, stop="ask", button="Start reading", after="refresh"),
    Action("new-empty-job", "Read a job", "Start a job without a folder", "Makes a job that has no job folder yet, "
           "for your own documents or notes.", "kb", "init",
           (Field("--project", "The job's name", required=True),), job="none", button="Make the job", after="refresh"),
    Action("survey", "Read a job", "Count what's in a folder", "Counts the files in a folder and estimates how long "
           "reading them will take. Only names and sizes are looked at.", "analyze", "survey",
           (Field("", "The folder", "folder", required=True, name="source"),
            Field("--workers", "Files read at once", "number", default=WORKERS, more=True)),
           job="none", long=True, button="Count"),
    Action("read", "Read a job", "Read the job folder", "Reads everything in the job folder that is new or changed. "
           "It goes on from where it stopped. You can stop any time.", "analyze", "run",
           (Field("", "The job folder", "folder", required=True, default="@job folder", name="source"), *_COPIES,
            *_RUN_MORE), long=True, stop="ask", button="Start reading", after="refresh"),
    Action("update", "Read a job", "Read new and changed files", "Goes back to the job folder and reads only what is "
           "new or changed. Files that were removed are noted; what is known about them stays.", "analyze", "update",
           (*_COPIES, *_RUN_MORE), long=True, stop="ask", button="Start reading", after="refresh"),
    Action("knowledge", "Read a job", "Read my own documents", "Reads the job's User Knowledge folder: your own "
           "guidelines, requirements and standards for this job.", "analyze", "knowledge",
           (Field("--workers", "Files read at once", "number", default=WORKERS, more=True), *_DETAILS), long=True,
           stop="ask", button="Start reading"),
    Action("references", "Read a job", "Check links between files", "Looks again at the references between files "
           "(drawings to their xrefs, links in documents) and which of them can be found.", "analyze", "references",
           _COPIES, long=True, stop="wait", button="Check"),
    Action("intel", "Read a job", "Work out the connections again", "Rebuilds people, the timeline, threads, versions, "
           "story lines and checks from what has been read. A read does this at its end by itself.", "analyze",
           "intel", long=True, stop="wait", button="Start"),
    Action("verify-source", "Read a job", "Prove the job folder is unchanged", "Reads every file of the job folder "
           "again and compares it with the fingerprint taken when it was read.", "analyze", "verify-source",
           long=True, button="Check"),
    # Find things
    Action("outlook-link", "Outlook", "Match an Outlook folder to this job", "Links an Outlook folder to this job and "
           "reads all of it now and with each update, through the Outlook Classic Reader plug-in. Each subfolder is a "
           "part of the job, also ones made later.",
           "analyze", "outlook",
           (Field("--link", "The Outlook folder", "pick", required=True, lookup="outlook_folders",
                  help="Pick lists Outlook Classic's folders through the Outlook Classic Reader (Outlook Classic must "
                       "be open), or type one: Inbox/Projects/1234 Elm St."),
            Field("--only-this-folder", "Only this folder, not its subfolders", "tick", more=True),
            Field("--link-only", "Link it now, read it later", "tick", more=True),
            Field("--no-intel", "Don't work out the connections at the end", "tick", more=True), *_DETAILS),
           long=True, stop="wait", button="Link and read it",
           ai_confirm="Link this Outlook folder to the job? Its mail is read into the job, and Claude may read it."),
    Action("outlook-sync", "Outlook", "Read this job's Outlook folders", "Reads what's new in the Outlook folders "
           "linked to this job, through the Outlook Classic Reader plug-in, from Outlook Classic, which must be open. "
           "Nothing in Outlook changes.", "analyze",
           "outlook", (Field("--no-intel", "Don't work out the connections at the end", "tick", more=True), *_DETAILS),
           fixed=("--sync",), long=True, stop="wait", button="Read them"),
    Action("outlook-list", "Outlook", "See the job's Outlook folders", "This job's Outlook folders, part by part: "
           "emails, dates, who writes most, what each is about.", "analyze", "outlook", fixed=("--list",),
           button="Show"),
    Action("outlook-unlink", "Outlook", "Stop using an Outlook folder", "Takes an Outlook folder off the job. Its "
           "emails stay in the job.", "analyze", "outlook",
           (Field("--unlink", "The Outlook folder", required=True),), button="Take it off"),
    Action("outlook-sync-all", "Outlook", "Read every job's Outlook folders", "Reads what's new in the linked Outlook "
           "folders of every job at once, through the Outlook Classic Reader plug-in, from Outlook Classic, which must "
           "be open.", "analyze", "outlook",
           fixed=("--sync", "--all-jobs"), job="none", long=True, stop="wait", button="Read them all"),
    Action("outlook-list-all", "Outlook", "Outlook folders of every job", "Which Outlook folder goes with which job.",
           "analyze", "outlook", fixed=("--list", "--all-jobs"), job="none", button="Show"),
    Action("outlook", "Outlook", "Add emails saved from Outlook", "Reads the emails saved from one Outlook folder "
           "into the job, all at once: the first time, for mail already filed. Drag them from Outlook into an empty "
           "folder first, not one in the job folder. Outlook isn't touched.", "analyze", "outlook",
           (Field("", "The folder the emails were saved in", "folder", required=True, name="drop"),
            Field("--folder", "The Outlook folder they came from", "pick", lookup="outlook_folders",
                  help="Pick, or type one. Empty: the job's only one."),
            Field("--no-intel", "Don't work out the connections at the end", "tick", more=True), *_DETAILS),
           long=True, stop="wait", button="Add the emails",
           confirm="Each email's file is deleted from the folder you chose once it is stored. Go on?"),
    Action("search", "Find things", "Search everything", "Searches the facts, the summaries and the text of every "
           "file.", "kb", "search", (Field("", "Words to look for", required=True, name="query"), _limit(20)),
           button="Search"),
    Action("find", "Find things", "Everything about a name", "All that was found about a person, organization, place, "
           "RFI, sheet or structure.", "analyze", "find",
           (Field("", "The name", required=True, name="query", help="For example J. Smith or RFI 12."), _limit(5)),
           button="Find"),
    Action("latest", "Find things", "Latest version of a file", "The latest version of a file, with the older ones.",
           "kb", "latest",
           (Field("", "The file's name", required=True, name="name", help="For example C-101."),
            Field("--near", "Words about where it is", help="For example phase 2 area b."), _limit(5)), button="Find"),
    Action("people", "Find things", "Who worked on the job", "Who worked on the job and when: emails sent, documents "
           "last saved, days named in the files.", "kb", "people",
           (Field("--name", "Only names containing"),
            Field("--csv", "Save everyone to a spreadsheet file instead", "savefile", more=True), _limit(60)),
           button="Show"),
    Action("changes", "Find things", "Changed requirements", "Sentences in emails and documents that change how the "
           "work must be done, newest first. They are found by their wording: read each one.", "kb", "changes",
           (Field("", "Only sentences with these words", "words", name="words"),
            Field("--since", "Only since this date", help=_DATE_HELP), _limit(50)), button="Show"),
    Action("whats-new", "Find things", "What's new in the job", "Files added, changed, removed or moved since earlier "
           "reads, newest first.", "kb", "whats-new",
           (Field("--since", "Only since this date", help=_DATE_HELP),
            Field("--change", "Only files that were", "choice", choices=("added", "changed", "removed", "moved",
                                                                         "restored")),
            Field("--full", "Also show the lines added and removed", "tick"), _limit(100)), button="Show"),
    Action("sections", "Find things", "Section views", "How the job's section views are annotated: what repeats, "
           "where, on which layer.", "kb", "sections",
           (Field("--name", "Only drawings with this in their path"),
            Field("--station", "One station, in full", help="For example 12+50."), _limit(40)), button="Show"),
    Action("next", "Find things", "What to read next", "The files nobody has read yet, folder by folder or the most "
           "important first.", "kb", "next",
           (Field("--order", "Order", "choice", default="folder", choices=("folder", "important")),
            Field("--count", "How many files", "number", default="20"),
            Field("--budget", "Stop at this many characters", "number", default="0", more=True)), button="Show"),
    Action("read-file", "Find things", "Read a file's text", "A file's text as it was read, page by page.", "kb",
           "read", (_FILE, Field("--part", "Only this part", help="For example p.3.")), button="Show"),
    Action("show", "Find things", "See a drawing or photo", "Draws a drawing, a PDF page or a photo as a picture and "
           "opens it. The job's file isn't opened. A very big drawing can take several minutes.", "analyze", "show",
           (_FILE, Field("--page", "PDF page", "number", default="1"),
            Field("--layout", "Drawings: only this layout", help="Empty for every layout.")), long=True,
           button="Draw it", after="pictures"),
    # Notes on the job
    Action("add-summary", "Notes on the job", "Record that I read a file", "Notes a file as read, with a short "
           "summary.", "kb", "add-summary",
           (Field("--file", "The file", "pick", required=True, lookup="files"),
            Field("--summary", "Summary", "long", required=True),
            Field("--point", "Key points", "lines", help="One per line."),
            Field("--person", "People", "lines", help="One per line."),
            Field("--date", "Dates", "lines", help="One per line, written as 2026-10-03.")), button="Record"),
    Action("add-fact", "Notes on the job", "Add a fact", "Records one checked fact. Every fact says where it came "
           "from.", "kb", "add-fact",
           (Field("--fact", "The fact", "long", required=True),
            Field("--source", "Where it came from", "lines", required=True, lookup="files",
                  help="One per line: Pick a file (add @p.3 for a page), or write user if you know it yourself."),
            Field("--topic", "Topics", "lines", more=True,
                  help="One per line, for example person:J. Smith, doc:RFI 12, or a subject."),
            Field("--date", "The date it is about", more=True, help="Written as 2026, 2026-10 or 2026-10-03."),
            Field("--confidence", "How sure", "choice", default="high", choices=("high", "medium", "low"), more=True),
            Field("--key", "One of the facts that matter most", "tick", more=True),
            Field("--supersedes", "It corrects or replaces this fact", "pick", lookup="facts", more=True),
            Field("--conflicts-with", "Another source says otherwise in these facts", "lines", lookup="facts",
                  more=True, help="One per line.")), button="Record"),
    Action("add-question", "Notes on the job", "Add a question", "Something the files don't settle.", "kb",
           "add-question",
           (Field("--question", "The question", "long", required=True),
            Field("--topic", "Topics", "lines", more=True, help="One per line."),
            Field("--source", "Files it came up in", "lines", lookup="files", more=True, help="One per line.")),
           button="Record"),
    Action("answer", "Notes on the job", "Answer a question", "Answers an open question.", "kb", "answer",
           (Field("--id", "The question", "pick", required=True, lookup="questions"),
            Field("--answer", "The answer", "long", required=True)), button="Record"),
    Action("rules", "Notes on the job", "Rules for this job", "Standing rules for whoever reads this job.", "kb",
           "preference", verb="list", button="Show"),
    Action("rule-add", "Notes on the job", "Add a rule for this job", "For example: the 2019 folder holds superseded "
           "drafts.", "kb", "preference", (Field("", "The rule", "long", required=True, name="text"),), verb="add",
           button="Record"),
    Action("rule-remove", "Notes on the job", "Remove a rule for this job", "The rule stops applying; its record "
           "stays.", "kb", "preference", (Field("", "The rule", "pick", required=True, lookup="rules", name="text"),),
           verb="remove", button="Remove"),
    Action("practices", "Notes on the job", "Good practices, every job", "Practices that hold on every job, shared "
           "with Civil 3D MCP and TBC MCP.", "kb", "practices", verb="list", job="none", button="Show"),
    Action("practice-add", "Notes on the job", "Add a good practice", "For example: storm pipe minimum slope is 0.5%.",
           "kb", "practices",
           (Field("", "The practice", "long", required=True, name="text"),
            Field("--topic", "Topics", "lines", more=True, help="One per line.")), verb="add", job="none",
           button="Record"),
    Action("practice-remove", "Notes on the job", "Remove a good practice", "Only practices recorded here can be "
           "removed.", "kb", "practices",
           (Field("", "The practice", required=True, name="text", help="Its number, for example practice-3."),),
           verb="remove", job="none", button="Remove"),
    Action("import-notes", "Notes on the job", "Add many notes from a file", "Adds summaries, facts and questions "
           "from a file made for this, one entry per line.", "kb", "import",
           (Field("", "The file", "file", required=True, name="file"),), button="Add them"),
    # Reports and sharing
    Action("report", "Reports and sharing", "Write the reports", "Writes every report into a folder you choose, "
           "outside the job folder: the overview, timeline, people, checks and two interactive pages.", "analyze",
           "report", (Field("--to", "The folder for the reports", "folder", required=True),), long=True,
           button="Write them", after="folder"),
    Action("export", "Reports and sharing", "Make a copy to hand over", "Writes a copy of the job's database to carry "
           "to another computer or give to someone on the job.", "kb", "export",
           (Field("--to", "The file to write", "savefile", required=True),
            Field("--no-text", "Leave the files' text out (much smaller)", "tick"),
            Field("--by", "Who it is from", help="Empty for your Windows name."),
            Field("--note", "A note to go with it")), long=True, stop="wait", button="Make the copy"),
    Action("merge", "Reports and sharing", "Add someone's knowledge", "Adds what a colleague knows about this job, "
           "from a copy they handed over or another database of the job, without duplicates.", "kb", "merge",
           (Field("", "Their copy", "file", required=True, name="source"),
            Field("--by", "Whose knowledge it is", help="Empty for who made the copy.")), long=True, stop="wait",
           button="Add it", confirm="Add this knowledge to the job? It can't be taken out again as one piece."),
    Action("import-package", "Reports and sharing", "Set up a job from a copy", "Sets up a job on this computer from "
           "a copy someone handed over.", "kb", "import-package",
           (Field("", "The copy", "file", required=True, name="package"),
            Field("--source", "Where the job's files are on this computer", "folder"),
            Field("--project", "The job's name here", help="Empty for the name in the copy.")),
           job="none", long=True, stop="wait", button="Set it up", after="refresh"),
    # Keep it safe
    Action("backup", "Keep it safe", "Back up now", "Makes a checked copy of the job's database. The newest three "
           "are kept. A read also makes them by itself.", "analyze", "backup",
           (Field("--backup-to", "Also keep them in this folder", "folder", help="Another drive is best. Remembered."),),
           long=True, stop="wait", button="Back up"),
    Action("backups", "Keep it safe", "See the backups", "The job's backups, newest first, with their numbers.",
           "analyze", "restore", fixed=("--no-check",), button="Show"),
    Action("backups-check", "Keep it safe", "Check the backups", "Checks every backup is sound. On a big job this takes "
           "minutes for each one; a backup is always checked before it is put back.", "analyze", "restore", long=True,
           button="Check"),
    Action("restore", "Keep it safe", "Put back a backup", "Replaces the job's database with a backup. The one it "
           "replaces is kept beside it. See the backups first for their numbers.", "analyze", "restore",
           (Field("--backup", "The backup's number", "number", required=True, help="1 is the newest."),),
           fixed=("--yes",), long=True, stop="wait", button="Put it back",
           confirm="Replace the job's database with this backup? Close Civil 3D MCP and TBC MCP first."),
    Action("compact", "Keep it safe", "Free up space", "Gives back the space of text that was replaced. A backup is "
           "made first. It can't be done during a read.", "analyze", "compact", long=True, stop="wait",
           button="Free up space", confirm="This can take a while on a big job, and the job must not be in use. Go on?"),
    # Set up
    Action("install", "Set up", "What's installed", "What Project Analyzer uses to read files, and what is missing.",
           "analyze", "install", job="none"),
    Action("check", "Set up", "Full list of programs", "Every program and package, where it was found, and what it "
           "is for.", "analyze", "check", job="none", button="Show"),
    Action("claude", "Set up", "Use it from Claude", "Adds Project Analyzer to the Claude app and Claude Code, so "
           "Claude can do everything this window can. If Claude is open, it's added once Claude is closed.", "analyze",
           "claude", job="none", button="Add it"),
    Action("claude-remove", "Set up", "Stop using it from Claude", "Takes Project Analyzer away from the Claude app "
           "and Claude Code.", "analyze", "claude", fixed=("--remove",), job="none", button="Take it away",
           confirm="Take Project Analyzer away from Claude? Claude can't use it again until it's added back."),
    Action("schedule-daily", "Set up", "Read this job every day", "Windows reads this job's new and changed files "
           "every day at this time, while you are signed in.", "analyze", "schedule",
           (Field("--at", "Time of day", "time", default="02:00", help="Written as 02:00."),), button="Set it up",
           confirm="Windows will start reading this job by itself every day. Go on?"),
    Action("schedule-logon", "Set up", "Read this job when I sign in", "Windows reads this job's new and changed files "
           "each time you sign in, at low priority so the computer stays quick.", "analyze", "schedule",
           (Field("--delay", "Minutes after signing in", "number", default="5"),), fixed=("--at-logon",),
           button="Set it up", confirm="Windows will start reading this job by itself each time you sign in. Go on?"),
    Action("schedule-remove", "Set up", "Stop reading this job by itself", "Takes away the daily or sign-in read.",
           "analyze", "schedule", fixed=("--remove",), button="Take it away"),
    # Plug-ins (plugins.py): the window shows "plugins" as a page of its own, with a button for each of the others.
    Action("plugins", "Plug-ins", "Plug-ins", "Programs of their own that add pages to Project Analyzer, here and in "
           "Claude. Their pages are in the list on the left, under headings of their own.", "analyze", "plugins", verb="list", job="none", button="Show"),
    Action("plugin-install", "Plug-ins", "Install a plug-in", "Installs the plug-in in a folder you choose. A plug-in "
           "runs programs of its own on this computer: install only one you trust.", "analyze", "plugins",
           (Field("", "The plug-in's folder", "folder", required=True, name="target"),
            Field("--link", "Use it where it is, a developer's own copy", "tick", more=True)),
           verb="install", job="none", button="Install", after="plugins",
           confirm="Install this plug-in? It runs programs of its own on this computer. Install only one you trust."),
    Action("plugin-setup", "Plug-ins", "Set up a plug-in", "Downloads and installs the Python packages a plug-in needs, "
           "from pypi.org, into a Python of its own.", "analyze", "plugins",
           (Field("", "The plug-in", required=True, name="target", help="Its name, as the list shows it."),),
           fixed=("--yes",), verb="setup", job="none", long=True, stop="wait", button="Set it up", after="plugins",
           confirm="Download and install this plug-in's Python packages from pypi.org? The list of plug-ins shows "
                   "which."),
    Action("plugin-off", "Plug-ins", "Turn a plug-in off", "Its pages and tools go away until it's turned on again.",
           "analyze", "plugins", (Field("", "The plug-in", required=True, name="target"),), verb="off", job="none",
           button="Turn it off", after="plugins"),
    Action("plugin-on", "Plug-ins", "Turn a plug-in on", "Its pages and tools come back.", "analyze", "plugins",
           (Field("", "The plug-in", required=True, name="target"),), verb="on", job="none", button="Turn it on",
           after="plugins"),
    Action("plugin-remove", "Plug-ins", "Remove a plug-in", "Takes a plug-in away. Its copy goes to the Recycle Bin.",
           "analyze", "plugins", (Field("", "The plug-in", required=True, name="target"),), verb="remove",
           job="none", button="Remove", after="plugins", confirm="Remove this plug-in? Its copy goes to the Recycle "
                                                                 "Bin."),
    Action("plugin-claude", "Plug-ins", "Use a plug-in from Claude", "Adds a plug-in's own connector to the Claude app "
           "and Claude Code. If Claude is open, it's added once Claude has quit.", "analyze", "plugins",
           (Field("", "The plug-in", required=True, name="target"),), verb="claude", job="none", button="Add it"),
    Action("plugin-claude-remove", "Plug-ins", "Stop using a plug-in from Claude", "Takes a plug-in's connector away "
           "from the Claude app and Claude Code.", "analyze", "plugins",
           (Field("", "The plug-in", required=True, name="target"),), fixed=("--remove",), verb="claude", job="none",
           button="Take it away", confirm="Take this plug-in's connector away from Claude?"),
    # Only from the Stop button at the bottom of the window.
    Action("stop", "", "Stop", "Asks the read of this job to stop.", "analyze", "stop", button="Stop"),
)
BY_KEY = {action.key: action for action in ACTIONS}

# kb.py report writes the same reports as analyze.py report (both call report.write_all), so one page serves both.
SAME_COMMAND = {("kb", "report"): ("analyze", "report")}
# The options no page shows, and why: the job is chosen at the top of the window.
CHOSEN_AT_THE_TOP = {"--db", "--project"}

# What a file's status means, for the Overview. The words are analyze.py's (README, Statuses).
STATUS_WORDS = {"done": "read completely", "partial": "read, with a warning", "failed": "could not be read",
                "password": "protected by a password", "no_reader": "listed only: nothing reads this kind of file",
                "duplicate": "same as a file already read", "ignored": "left out: system leftovers",
                "online": "kept only online, not opened", "pending": "waiting to be read", "running": "being read",
                "gone": "no longer in the job folder (what was read is kept)"}


# --- what a page says it does ------------------------------------------------------------------------------------------

# A sentence a page's description has only while a plug-in gives what it speaks of: an update reads the job's linked
# Outlook folders only through a plug-in offering `mail_source` (Outlook Classic Reader), so without one it isn't said.
WHAT_WITH = {
    "update": ("mail_source", " Then, through the Outlook Classic Reader plug-in, it reads the new emails in the Outlook "
                              "folders linked to this job, when Outlook Classic is open (closed, they wait for the next "
                              "time)."),
}


def what(action: Action) -> str:
    """A page's description as it stands now: `action.what`, with its WHAT_WITH sentence when a plug-in offering that
    capability is installed, set up and on (plugins.with_capability). Used wherever a page is described: the window,
    its link (control.py) and Claude's connector."""
    extra = WHAT_WITH.get(action.key)
    if extra:
        from . import plugins   # here, not at the top: plugins.py imports this module

        if plugins.with_capability(extra[0]):
            return action.what + extra[1]
    return action.what


# --- the filled-in fields -> the command's arguments -------------------------------------------------------------------


# The kinds of field that hold a path, which "Copy as path" in Windows gives in double quotes.
PATH_KINDS = ("folder", "folders", "file", "files", "savefile")


def field_text(kind: str, value) -> str:
    """One value as its command takes it: without the quotes around a path. Anything else keeps its own (a fact that
    ends with 'the pipe is 36"').

    >>> field_text("folder", ' "P:/Jobs/1234 Elm St" '), field_text("text", 'The pipe is 36"')
    ('P:/Jobs/1234 Elm St', 'The pipe is 36"')
    """
    text = str(value or "").strip()
    return text.strip('"') if kind in PATH_KINDS else text


def _list(text: str, kind: str = "files") -> list[str]:
    """The non-empty lines of a field that takes several values."""
    return [field_text(kind, line) for line in (text or "").splitlines() if line.strip()]


# What a ticks field holds when every box was cleared: not empty, which means the command's own choice.
NONE_TICKED = "(none)"


def ticked(text: str) -> list[str]:
    """The names a ticks field holds, however they were written (commas, spaces or one per line).

    >>> ticked("tesseract, windows-ocr onnxtr")
    ['tesseract', 'windows-ocr', 'onnxtr']
    """
    return [name for name in re.split(r"[,\s]+", text or "") if name]


def _given(field: Field, values: dict) -> bool:
    """True when the field holds something other than what the command does anyway."""
    value = values.get(field.key)
    if field.kind == "tick":
        return bool(value)
    text = str(value or "").strip()
    return bool(text) and text != field.default


def build_args(action: Action, values: dict, db: Path | str | None = None) -> list[str]:
    """The arguments of `action`'s command for the values filled in ({field key: text, or True for a tick}): options
    first, then "--" and the plain values. `db` is the job chosen at the top.

    A value goes after "=" and plain values after "--", so one starting with a dash ("-12") can't be taken for an
    option, and every part is its own argument, so no quoting or shell comes into it.

    >>> build_args(BY_KEY["people"], {"--name": "Lee"}, "C:/Elm.db")
    ['people', '--db=C:/Elm.db', '--name=Lee']
    >>> build_args(BY_KEY["search"], {"query": "-12 culvert"}, "C:/Elm.db")
    ['search', '--db=C:/Elm.db', '--', '-12 culvert']
    """
    args = [action.command]
    if action.job == "db":
        args.append(f"--db={db}")
    args += action.fixed
    plain_values = [action.verb] if action.verb else []
    for field in action.fields:
        if not _given(field, values):
            continue
        value = values[field.key]
        if field.kind == "tick":
            args.append(field.option)
        elif field.kind == "ticks":
            args.append(f"{field.option}={','.join(ticked(value))}")
        elif field.kind == "files" and not field.option:
            plain_values += _list(value)      # each file a value of its own, in the order given
        elif field.kind in ("lines", "folders", "files"):
            args += [f"{field.option}={line}" for line in _list(value, field.kind)]
        elif not field.option:
            plain_values += value.split() if field.kind == "words" else [field_text(field.kind, value)]
        else:
            args.append(f"{field.option}={field_text(field.kind, value)}")
    return args + (["--", *plain_values] if plain_values else [])


def command_line(action: Action, args: list[str]) -> list[str]:
    """The whole command: this Python (the console one: `pythonw` gives a reader's programs windows of their own), the
    script, the arguments; for a plug-in's page, its own Python and module."""
    if action.program:
        return [*action.program, *args]
    return [str(console_python()), str(REPO / f"{action.script}.py"), *args]


def console_python() -> Path:
    """python.exe beside the running Python, which may be pythonw.exe when the window was started by a double click."""
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return console if console.exists() else exe


def database_for(action: Action, values: dict, db: Path | None) -> Path | None:
    """The database the started command works on, which the Stop button and the job list need. A new job's isn't chosen
    at the top: it comes from the name, or is the job that already has this folder, as `analyze.py run` decides."""
    if action.job == "db":
        return db
    name = values.get("--project")
    if not name:
        return None
    try:
        from . import projectdb

        source = field_text("folder", values.get("source"))
        return (projectdb.job_for_folder(Path(source)) if source else None) \
            or projectdb.db_path(name)
    except (ImportError, ValueError):
        return None


def problems(action: Action, values: dict, db: Path | str | None = None) -> list[str]:
    """What stops `action` from starting, in plain words; empty when it can start."""
    found = []
    if action.job == "db" and not db:
        found.append("Choose a job at the top first.")
    if action.program and not Path(action.program[0]).is_file():
        found.append("This plug-in isn't set up yet: its packages aren't installed. Set it up on the Plug-ins page.")
    for field in action.fields:
        value = field_text(field.kind, values.get(field.key))
        if field.kind == "tick":
            continue
        if not value:
            if field.required:
                found.append(f"Fill in: {field.label}.")
        elif field.kind == "number" and not value.isdigit():
            found.append(f"{field.label}: write a whole number.")
        elif field.kind == "decimal" and not re.fullmatch(r"\d+(\.\d+)?", value):
            found.append(f"{field.label}: write a number.")
        elif field.kind == "time" and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
            found.append(f"{field.label}: write a time like 02:00.")
        elif field.kind == "choice" and value not in field.choices:
            found.append(f"{field.label}: choose one from the list.")
        elif field.kind == "ticks" and value == NONE_TICKED:
            found.append(f"{field.label}: tick at least one.")
        elif field.kind == "ticks" and field.choices and set(ticked(value)) - set(field.choices):
            found.append(f"{field.label}: {', '.join(sorted(set(ticked(value)) - set(field.choices)))} isn't one of "
                         f"{', '.join(field.choices)}.")
        elif field.kind == "folder" and field.required and field.key in ("source", "drop") and not Path(value).is_dir():
            found.append(f"There is no folder {value}. Is the drive connected?")
        elif field.kind == "file" and not Path(value).is_file():
            found.append(f"There is no file {value}.")
        elif field.kind == "files":
            found += [f"There is no file {name}." for name in _list(value) if not Path(name).is_file()]
    return found


# --- plain words ------------------------------------------------------------------------------------------------------


def _titles() -> dict:
    """{(script, command): the title of its first page}, and the same for the command's other script when both have it."""
    titles = {}
    for action in ACTIONS:
        titles.setdefault((action.script, action.command), action.title)
    # The commands' messages name these when they mean what the page does, not the first page with that command.
    titles[("analyze", "run")] = BY_KEY["read"].title
    titles[("analyze", "restore")] = BY_KEY["restore"].title
    titles[("analyze", "schedule")] = BY_KEY["schedule-remove"].title
    titles[("kb", "report")] = BY_KEY["report"].title
    return titles


TITLES = _titles()
# What each option is called on its page. --project and --db are the job chosen at the top.
LABELS = {field.option: field.label for action in ACTIONS for field in action.fields if field.option}
LABELS.update({"--project": "the job chosen at the top", "--db": "the job chosen at the top",
               "--at-logon": BY_KEY["schedule-logon"].title, "--remove": BY_KEY["schedule-remove"].title,
               "--yes": "the question", "--backup": "the backup's number"})
# A command named in a message: to its closing backtick, or to the bracket around it, or only its own two words.
_NAMED_COMMAND = re.compile(r"`?(?:python )?(analyze|kb)\.py ([a-z-]+)(?:`|[^`\n]*`|[^`\n)]*(?=\)))?")
_SAME_AGAIN = re.compile(r"[Rr]un the same (?:`run` )?command(?: again)?")
_BARE_RUN = re.compile(r"`run [^`]*`")
_PROGRAM_NAME = re.compile(r"\b(?:analyze|kb)\.py\b")
_ISO_TIME = re.compile(r"(\d{4}-\d\d-\d\d)T(\d\d:\d\d):\d\d(?:\.\d+)?Z")
_NAMED_OPTION = re.compile(r"`?(--[a-z][a-z-]*)(?: (?:[A-Z][A-Z-]+|<[^>]+>|fact-N|DIR|N))?`?")
_LOG_LINE = re.compile(r"^(\d{4}-\d\d-\d\d) (\d\d:\d\d):\d\d (INFO|WARNING|ERROR|DEBUG) (.*)$")
# The same line as the Overview shows it, from the database's log.
_STORED_LOG_LINE = re.compile(r"^\s+(\d{4}-\d\d-\d\d)T(\d\d:\d\d):\d\d (info|warning|error|debug): (.*)$")
_RAW_COUNTS = re.compile(r"(?:intel|insights): \{")
_PROGRESS = re.compile(r"progress: ([\d,]+)/([\d,]+) files \(([\d.]+)%\), ([\d,]+) found inside them, ([\d.]+) GB read, "
                       r"([\d.]+) min elapsed, ~([\d.]+) min left")
# The connections' steps (intel._Steps): "intel progress: step 3 of 7 (finding names in every file): 1200/31710 files
# (3.8%), 9.5 min elapsed, ~6 min left in this step"; the counts only in the steps that go file by file.
_INTEL_PROGRESS = re.compile(r"intel progress: step (\d+) of (\d+) \(([^)]*)\)(?:: ([\d,]+)/([\d,]+) files "
                             r"\(([\d.]+)%\))?, ([\d.]+) min elapsed(?:, ~([\d?]+) min left in this step)?")
_INTEL_DONE = re.compile(r"intel progress: done, ([\d.]+) min elapsed")
# A run's closing steps (analyze.py checking_progress, tell_backup): the job folder check, then the backup.
_FOLDER_CHECK = re.compile(r"job folder check: ([\d,]+) of ([\d,]+) files \(([\d.]+)%\)")
# A long plug-in page saying what it's doing (plugins.py, "Saying how far"): "status: 42% reading: 5 of 19 engines
# done" moves the bar to 42 %; "status: copying the PDF" says it with the bar moving. Only the bar shows them.
_STATUS = re.compile(r"^status: (?:(\d+(?:\.\d+)?)% )?(.+)$")
_CLOSING = re.compile(r"(Checking that the job folder is unchanged|Backing up the database)")


def plain(text: str) -> str:
    """A command's message without any command-line words: a command becomes the name of its page, an option the name
    of its field.

    >>> plain("Put back the latest good backup with `analyze.py restore` (the damaged one is kept).")
    'Put back the latest good backup with "Put back a backup" (the damaged one is kept).'
    >>> plain("If the job moved, add --moved.")
    'If the job moved, add "The job folder moved here (the old one is still there)".'
    """
    def page(match: re.Match) -> str:
        """`analyze.py restore` -> the page's title in quotes ("that page" when no page runs it)."""
        title = TITLES.get((match.group(1), match.group(2)))
        return f'"{title}"' if title else "that page"

    def option(match: re.Match) -> str:
        """`--moved` -> its field's label in quotes; left as written when no field has it."""
        label = LABELS.get(match.group(1))
        return f'"{label}"' if label else match.group(0)

    text = _SAME_AGAIN.sub("start it again", text.replace("Ctrl+C", "Stop"))
    text = _BARE_RUN.sub(f'"{TITLES[("analyze", "run")]}"', _NAMED_COMMAND.sub(page, text))
    text = _ISO_TIME.sub(r"\1 \2", _PROGRAM_NAME.sub("Project Analyzer", text))
    return _NAMED_OPTION.sub(option, text)


def plain_line(line: str, action: Action | None = None) -> str | None:
    """One line of a command's output for the results: the time and level of a log line go, the progress is in words,
    and on the Overview a file status says what it means. None for a line that means nothing to a person (the counts
    a build logs as raw data)."""
    line = line.rstrip()
    if _STATUS.match(line):
        return None        # a plug-in's status line is for the bar at the bottom (progress_text), not the results
    match = _LOG_LINE.match(line) or _STORED_LOG_LINE.match(line)
    if match:
        if _RAW_COUNTS.match(match.group(4)):
            return None
        message = progress_text(match.group(4))[1] or match.group(4)
        return f"{match.group(2)}  {plain(message)}"
    if action and action.key == "overview":
        words = re.match(r"^(\s+)([a-z_]+)(\s+)([\d,]+)$", line)
        if words and words.group(2) in STATUS_WORDS:
            return f"{words.group(1)}{STATUS_WORDS[words.group(2)]}: {words.group(4)}"
    return plain(line)


def progress_text(message: str) -> tuple[float | None, str]:
    """(how far, 0 to 1; the same in words) from a run's progress line; (None, "") for any other line.

    >>> progress_text("progress: 120/480 files (25.0%), 3 found inside them, 1.2 GB read, 5 min elapsed, ~15 min left")
    (0.25, '120 of 480 files read (25%), about 15 minutes left')
    >>> progress_text("progress: 0/1 files (0.0%), 340 found inside them, 0.0 GB read, 3 min elapsed, ~0 min left | now: a")
    (None, 'on the first file, 340 found inside it so far')
    >>> progress_text("intel progress: step 3 of 7 (finding names in every file): 15855/31710 files (50.0%), 9.5 min "
    ...               "elapsed, ~6 min left in this step")
    (0.357, 'connections, step 3 of 7 (finding names in every file): 50% of 31,710 files, about 6 minutes left in this step; 10 min so far')
    >>> progress_text("intel progress: step 7 of 7 (story lines and checks), 21.0 min elapsed")
    (0.857, 'connections, step 7 of 7 (story lines and checks); 21 min so far')
    >>> progress_text("job folder check: 12000 of 45000 files (27%)")
    (0.27, 'checking the job folder is unchanged: 12,000 of 45,000 files (27%)')
    >>> progress_text("Backing up the database (1.3 GB)...")
    (None, 'backing up the database (1.3 GB)...')
    >>> progress_text("status: 42% reading: 5 of 19 engines done; now docTR, EasyOCR; 12 min so far")
    (0.42, 'reading: 5 of 19 engines done; now docTR, EasyOCR; 12 min so far')
    >>> progress_text("status: copying the PDF into the work folder")
    (None, 'copying the PDF into the work folder')
    """
    status = _STATUS.match(message.strip())
    if status:
        return (min(float(status.group(1)), 100.0) / 100 if status.group(1) else None), status.group(2)
    check = _FOLDER_CHECK.search(message)
    if check:
        done, total = (int(check.group(i).replace(",", "")) for i in (1, 2))
        return float(check.group(3)) / 100, \
            f"checking the job folder is unchanged: {done:,} of {total:,} files ({float(check.group(3)):g}%)"
    closing = _CLOSING.search(message)
    if closing:
        # No way to tell how far: the bar moves (the window's _follow), with what is being done.
        rest = message[closing.start():].strip()
        return None, rest[0].lower() + rest[1:]
    intel = _INTEL_PROGRESS.search(message)
    if intel:
        step, steps, name = int(intel.group(1)), int(intel.group(2)), intel.group(3)
        part = float(intel.group(6)) / 100 if intel.group(6) else 0.0
        so_far = f"{float(intel.group(7)):.0f} min so far"
        words = f"connections, step {step} of {steps} ({name})"
        if intel.group(5):
            left = intel.group(8)
            words += f": {float(intel.group(6)):.0f}% of {int(intel.group(5).replace(',', '')):,} files" + (
                "" if not left or left == "?" else ", almost done with this step" if int(left) < 1 else
                f", about {int(left)} minute{'s' if int(left) != 1 else ''} left in this step")
        return round((step - 1 + part) / max(steps, 1), 3), f"{words}; {so_far}"
    done = _INTEL_DONE.search(message)
    if done:
        return 1.0, f"connections worked out in {float(done.group(1)):.0f} min"
    match = _PROGRESS.search(message)
    if not match:
        return None, ""
    if match.group(1) == "0":
        # Nothing finished means no estimate at all, not "no time left": a whole mailbox can be one file.
        found = match.group(4)
        return None, "on the first file" + (f", {found} found inside it so far" if found != "0" else "")
    minutes = float(match.group(7))
    left = "almost done" if minutes < 1 else f"about {minutes:.0f} minute{'s' if round(minutes) != 1 else ''} left" \
        if minutes < 120 else f"about {minutes / 60:.0f} hours left"
    return float(match.group(3)) / 100, f"{match.group(1)} of {match.group(2)} files read ({float(match.group(3)):g}%), {left}"


@dataclass(frozen=True)
class Outcome:
    """How a command ended: kind "done", "note" (it ended normally but has something to say, "Nothing found"), or
    "problem"; and what to tell the person."""

    kind: str
    message: str


# What a crash means, by what its last lines hold, most specific first.
_CRASHES = (
    ("SourceWriteRefused", "That place is inside the job folder, which Project Analyzer only reads. Choose a folder "
                           "outside it."),
    ("ModuleNotFoundError", "A part Project Analyzer needs isn't installed. Open \"What's installed\" under Set up."),
    ("ImportError", "A part Project Analyzer needs isn't installed. Open \"What's installed\" under Set up."),
    ("MemoryError", "The computer ran out of memory. Close other programs and try again. Nothing read is lost."),
    ("database is locked", "Another program is writing to this job right now. Try again in a minute."),
    ("PermissionError", "Windows refused that. A file may be open in another program, or the folder may be protected."),
    ("No space left", "The disk is full. Free some space and try again. Nothing read is lost."),
    ("FileNotFoundError", "A file or folder it needs isn't there. Is the drive connected?"),
)


def outcome(action: Action, code: int, lines: list[str]) -> Outcome:
    """What to say about a command that ended with exit code `code` after printing `lines`.

    An error nothing caught is never shown as it is: its details stay in the output file. A message the command
    printed itself is meant for a person, so it is kept, in plain words."""
    said = [line for line in lines if line.strip() and not _LOG_LINE.match(line) and not _STATUS.match(line.strip())]
    text = "\n".join(lines[-60:])
    # Only a read says this of itself; in a search's results it's a file's own words.
    stopping = next((line for line in reversed(lines[-200:]) if "Stopping:" in line), "") if action.stop == "ask" else ""
    if "asked to" in stopping:
        return Outcome("note", "Stopped. Nothing read is lost: start it again to go on.")
    if stopping:   # it stopped itself, for a reason worth more than the word: low on disk space, most files failing
        return Outcome("problem", plain(stopping.split("Stopping:", 1)[1].strip()) + " Nothing read is lost.")
    if code == 0:
        # What it said is in the results; its last line, a table's or a text's, means nothing on its own. A traceback
        # above a 0 was handled: a run that crashed, was started again by itself and then finished, say.
        return Outcome("done", "Finished." if lines else "Finished: nothing to show.")
    if "Traceback (most recent call last)" in text and action.program:
        # A plug-in's own error: its Python is its own, so a part missing there isn't one What's installed can add.
        if "ModuleNotFoundError" in text or "ImportError" in text:
            return Outcome("problem", "The plug-in stopped: a part it needs isn't in its own Python. Setting it up "
                                      "again on \"Plug-ins\" may help; the details are under \"Details\".")
        if "MemoryError" not in text and "No space left" not in text and "SourceWriteRefused" not in text:
            last = said[-1].strip()[:200] if said else ""
            return Outcome("problem", "The plug-in stopped on an error of its own. Nothing of Project Analyzer's was "
                                      f"changed. The details are under \"Details\": {last}")
    if "Traceback (most recent call last)" in text:
        for needle, meaning in _CRASHES:
            if needle in text:
                return Outcome("problem", meaning)
        return Outcome("problem", "Something went wrong inside Project Analyzer. Nothing read is lost. "
                                  f"The details are under \"Details\": {said[-1].strip()[:200] if said else ''}")
    last = said[-1].strip() if said else ""
    message = plain(re.sub(r"^error:\s*", "", last))
    if action.key == "check":
        return Outcome("note", "Some programs are missing: see \"What's installed\".")
    if last.startswith(_NOTHING_THERE) or last.startswith(tuple(f"error: {words}" for words in _NOTHING_THERE)):
        return Outcome("note", message)
    return Outcome("problem", message or f"It stopped without saying why (code {code}). The details are under \"Details\".")


# A command that found nothing to show ended well, whatever its exit code says: the job just doesn't have any yet.
_NOTHING_THERE = ("Nothing found", "Nothing to draw", "No file by that name", "No section records", "No people found",
                  "No automatic connections")
_FILE_ID = re.compile(r"\[([0-9a-f]{16})\]|^([0-9a-f]{16})\s")


def file_id_in(line: str) -> str | None:
    """The file id a line of results names, for the links in the results: "[0123456789abcdef]" or at the line's start."""
    match = _FILE_ID.search(line)
    return (match.group(1) or match.group(2)) if match else None


def picture_in(line: str) -> str | None:
    """The picture a line of `show` names, when it is there."""
    text = line.strip()
    return text if text.lower().endswith(".png") and Path(text).is_file() else None


# --- running a command in the background -------------------------------------------------------------------------------


def tidy_logs() -> None:
    """Remove old output files: all but the newest KEEP_LOGS, and never one from the last day (a task the AI follows
    later needs its output). One still open can't be removed on Windows (a quiet long job holds its own), so it's
    skipped: refusing to start every command until that job writes again would be far worse than one file too many."""
    cutoff = time.time() - 86400
    try:
        logs = sorted(LOG_FOLDER.glob("*.log"), key=lambda p: p.stat().st_mtime)
    except OSError:
        return
    for old in logs[:-KEEP_LOGS]:
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            continue


def process_started(pid: int) -> int:
    """When process `pid` started, as Windows counts it (100 ns since 1601), or 0 when there is no such process, it has
    ended, or it can't be asked. With its id it names one process for good: Windows reuses ids, so an id alone can
    name a stranger after a restart. An ended process can still be opened while its starter holds a handle to it, so
    its exit code is asked too."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return 0
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:   # 259: STILL_ACTIVE
            return 0
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
            return 0
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel32.CloseHandle(handle)


def note_long_job(pid: int, title: str) -> None:
    """Leave a note that a long job runs in process `pid`, for every window and connector on this computer (clash).
    Never fails: a missing note only lets a second long job start, as before."""
    try:
        LONG_FOLDER.mkdir(parents=True, exist_ok=True)
        (LONG_FOLDER / f"{pid}.json").write_text(json.dumps({"pid": pid, "title": title,
                                                             "started": process_started(pid)}), encoding="utf-8")
    except OSError:
        pass


def long_jobs_going() -> list[dict]:
    """The long jobs running now that any window or connector started ({pid, title}); a note whose process has ended,
    or whose id now belongs to another process, is removed."""
    going = []
    for path in sorted(LONG_FOLDER.glob("*.json")) if LONG_FOLDER.is_dir() else []:
        try:
            note = json.loads(path.read_text(encoding="utf-8"))
            started = process_started(int(note["pid"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if started and started == note.get("started"):
            going.append(note)
        else:
            path.unlink(missing_ok=True)
    return going


class Task:
    """One command running in the background, its output kept in a file.

    Nothing here waits: `start` returns at once and `new_lines` returns what was added since it was last asked, so the
    window asks four times a second and never freezes. The process isn't tied to the window: closing the window
    leaves it running, and its input is closed, so no command can stop to ask a question nobody sees."""

    def __init__(self, title: str, command: list[str], action: Action | None = None):
        """`title`: what the window shows; `command`: the full command line; `action`: the page it came from, if any.
        Nothing runs until start()."""
        self.title, self.command, self.action = title, command, action
        self.process: subprocess.Popen | None = None
        self.log: Path | None = None
        self.lines: list[str] = []
        self.started = 0.0
        self.stopped_by_hand = False
        self._offset = 0
        self._partial = b""

    def start(self) -> None:
        """Start the command: no window, UTF-8 output straight to its file (Python would hold it back in a file). A
        long one also leaves a note in LONG_FOLDER, so the window and every connector see it (clash)."""
        LOG_FOLDER.mkdir(parents=True, exist_ok=True)
        tidy_logs()
        self.log = LOG_FOLDER / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{id(self):x}.log"
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8:replace",
                   **{WATCHED_VARIABLE: "1"})
        with open(self.log, "wb") as output:
            # Out of the starter's Windows job where that's allowed: an AI app may end everything its connector
            # started when a chat ends, and a read must go on (it would resume, but from the last safe point).
            for flags in (NO_WINDOW | BREAKAWAY, NO_WINDOW):
                try:
                    self.process = subprocess.Popen(self.command, stdin=subprocess.DEVNULL, stdout=output,
                                                    stderr=subprocess.STDOUT, cwd=REPO, env=env, creationflags=flags)
                    break
                except PermissionError:   # a job that doesn't allow leaving it; the second try says why it failed
                    if not flags & BREAKAWAY:
                        raise
        self.started = time.time()
        if self.action and self.action.long:
            note_long_job(self.process.pid, self.title)

    @property
    def running(self) -> bool:
        """True until the process has ended."""
        return self.process is not None and self.process.poll() is None

    @property
    def code(self) -> int | None:
        """The exit code, once it has ended."""
        return self.process.poll() if self.process else None

    def new_lines(self, most: int = 262144) -> list[str]:
        """The whole lines written since the last call, at most `most` bytes' worth (a command printing a lot can't hold
        the window up). What's left comes with the next call; the last line comes once the process has ended."""
        if not self.log or not self.log.exists():
            return []
        # Whether it had ended is asked before reading: a process that writes its last line and ends in between would
        # otherwise have that line cut in two.
        was_running = self.running
        with open(self.log, "rb") as f:
            f.seek(self._offset)
            read = f.read(most)
        self._offset += len(read)
        data = self._partial + read
        ended = len(read) < most and not was_running
        lines = data.split(b"\n")
        self._partial = b"" if ended else lines.pop()
        if len(self._partial) > most:   # output with no line ends at all: shown in pieces rather than held back
            lines.append(self._partial)
            self._partial = b""
        fresh = [line.decode("utf-8", "replace").rstrip("\r") for line in lines]
        if ended and fresh and not fresh[-1]:
            fresh.pop()
        self.lines = (self.lines + fresh)[-KEEP_LINES:]
        return fresh

    def stop_now(self) -> None:
        """End the process and everything it started (a run's reader processes), at once."""
        if self.running:
            self.stopped_by_hand = True
            try:   # bounded: a window waiting on taskkill would stop drawing
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.process.pid)], stdin=subprocess.DEVNULL,
                               capture_output=True, creationflags=NO_WINDOW, timeout=30)
            except subprocess.TimeoutExpired:
                pass


# --- the jobs on this computer (only read) ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Job:
    """A job the window can choose: `name` is shown, `db` is passed to the commands, `folder` is its job folder ("" for
    none yet), `note` says when its database can't be read."""

    name: str
    db: Path
    folder: str = ""
    note: str = ""


def _read_only(db: Path) -> sqlite3.Connection:
    """The database for reading only, whoever is writing to it, at the address projectdb.readonly_uri makes (the
    same few lines: projectdb needs packages that may not be installed yet). A network path, or a mapped drive,
    must not go through `as_uri()`: SQLite refuses file://server/... and the job would be listed as damaged.

    >>> _readonly_uri(r"\\\\server\\share\\elm.db") == "file:////server/share/elm.db?mode=ro"
    True
    """
    return sqlite3.connect(_readonly_uri(db), uri=True, timeout=5)


def _readonly_uri(path) -> str:
    """projectdb.readonly_uri, which the self-test proves gives the same."""
    text = os.path.abspath(str(path)).replace("\\", "/")
    escaped = "".join(f"%{ord(c):02X}" if c in "%?# " else c for c in text)
    return ("file://" + escaped if escaped.startswith("//") else "file:/" + escaped) + "?mode=ro"


def read_job(db: Path) -> Job:
    """The job in the database `db`. A database that can't be read is still listed, so its backup can be put back."""
    try:
        con = _read_only(db)
        try:
            meta = dict(con.execute("SELECT key, value FROM meta WHERE key IN ('project_name', 'source_root')"))
        finally:
            con.close()
    except sqlite3.Error:
        return Job(db.stem, db, note="can't be opened: it may be damaged")
    return Job(meta.get("project_name") or db.stem, db, meta.get("source_root") or "")


def list_jobs(extra: tuple | list = ()) -> list[Job]:
    """The jobs in the suite's shared folder, by name, then the databases chosen by hand (`extra`). Without the Python
    packages nothing can be opened yet, so the list is empty until they're installed."""
    try:
        from . import projectdb
    except ImportError:
        return []
    found = {path.resolve(): path for path in (projectdb.shared_root() / "projects").glob("*.db")}
    found.update({Path(path).resolve(): Path(path) for path in extra if Path(path).is_file()})
    return sorted((read_job(path) for path in found.values()), key=lambda job: job.name.lower())


def job_running(db: Path) -> bool:
    """True while a run reads the job: pipeline.run_lock_file holds the id of a process that is alive. (pipeline.py
    needs packages that may not be installed; the self-test proves the name is the same.)"""
    try:
        held = db.with_name(db.name + ".run").read_text(encoding="ascii").split()
    except (OSError, ValueError):
        return False
    return run_lock_alive(held)


def run_lock_alive(held: list[str]) -> bool:
    """Whether the run lock's words name a process that runs: "PID CREATIONTIME" (pipeline.take_run_lock), or "PID"
    alone from an older version. With the creation time, a lock left by a run that was killed (a power cut) stops
    counting once Windows has given its id to another process; an id alone can't tell."""
    if not held or not held[0].isdigit():
        return False
    if len(held) > 1 and held[1].isdigit():
        return process_started(int(held[0])) == int(held[1])
    return readonly._alive(int(held[0]))


def end_run(db: Path) -> bool:
    """End the read of this job at once, with everything it started and the process that would start it again after an
    unexpected end (named in the run lock: pipeline.take_run_lock). False when nothing is reading it."""
    try:
        held = db.with_name(db.name + ".run").read_text(encoding="ascii").split()
    except (OSError, ValueError):
        return False
    if not run_lock_alive(held):
        return False
    first = held[2] if len(held) > 3 and run_lock_alive(held[2:4]) else held[0]
    subprocess.run(["taskkill", "/T", "/F", "/PID", first], stdin=subprocess.DEVNULL, capture_output=True,
                   creationflags=NO_WINDOW, timeout=60)
    return True


def latest_log(db: Path, count: int = 1) -> list[str]:
    """The job's newest log lines, oldest first; how a run the window didn't start, or started before it was last
    closed, is followed."""
    try:
        con = _read_only(db)
        try:
            rows = con.execute("SELECT message FROM log ORDER BY rowid DESC LIMIT ?", (count,)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    return [row[0] for row in reversed(rows)]


PICK_LOOKUPS = ("files", "questions", "rules", "facts", "outlook_folders")
# How long a listing of Outlook's folders is kept: the Picker asks again as each word is typed, and asking Outlook
# takes a second or two.
OUTLOOK_FOLDERS_KEPT = 30
_outlook_folders: dict = {}


def outlook_folder_list() -> tuple[list[tuple[str, int]], str]:
    """Outlook's mail folders as the Outlook Classic Reader plug-in lists them (its mail source's `folders`, read
    only), each folder after the one it is in: ([(path, messages)], ""), or ([], why not) when it can't (no plug-in,
    Outlook not open). Kept OUTLOOK_FOLDERS_KEPT seconds."""
    import time

    from . import plugins

    if time.monotonic() - _outlook_folders.get("at", float("-inf")) < OUTLOOK_FOLDERS_KEPT:
        return _outlook_folders["folders"], ""
    found = plugins.with_capability("mail_source")
    if not found:
        return [], "The Outlook Classic Reader plug-in isn't installed and set up: see the Plug-ins page."
    try:
        done = subprocess.run([str(found.python), "-m", found.mail_source["module"], "folders"], capture_output=True,
                              stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace", timeout=120,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as error:
        return [], f"The Outlook Classic Reader didn't answer ({error})."
    folders, problem = [], ""
    for line in done.stdout.splitlines():
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and "error" in data and "code" in data:
            problem = str(data["error"])
        elif isinstance(data, dict) and data.get("path"):
            folders.append((str(data["path"]), int(data.get("count") or 0)))
    if problem or not folders:
        return [], (problem.rstrip(".") + ".") if problem else "Outlook shows no mail folder the reader may read."
    _outlook_folders.update(at=time.monotonic(), folders=folders)
    return folders, ""


def folder_tree(folders: list[tuple[str, int]], words: str = "") -> list[tuple[str, str]]:
    """Outlook's folders as a Pick list drawn as a tree, as Outlook's folder pane shows them: (the path to link, the
    line to show), each subfolder under the folder it is in, named by its own name. With `words`, the folders whose
    path has all of them, with the folders they are in, so where each sits stays plain. `folders` lists each folder
    after the one it is in.

    >>> for _path, line in folder_tree([("Inbox", 721), ("Inbox/Projects", 0), ("Inbox/Projects/Quarry Rd", 1),
    ...                                 ("Inbox/Projects/Quarry Rd/Crew data", 2),
    ...                                 ("Inbox/Projects/Quarry Rd/Survey requests", 1), ("Sent Items", 146)]):
    ...     print(line)
    Inbox   (721 messages)
    └─ Projects   (0 messages)
       └─ Quarry Rd   (1 message)
          ├─ Crew data   (2 messages)
          └─ Survey requests   (1 message)
    Sent Items   (146 messages)
    >>> [line for _p, line in folder_tree([("Inbox", 9), ("Inbox/Crew data", 2), ("Inbox/Other", 1)], "crew")]
    ['Inbox   (9 messages)', '└─ Crew data   (2 messages)']
    """
    keys = [path.replace("\\", "/").strip("/").lower() for path, _n in folders]
    # Each folder's nearest listed folder it is inside (None at the top).
    parent: list[int | None] = []
    for i, key in enumerate(keys):
        inside = [j for j in range(i) if key.startswith(keys[j] + "/")]
        parent.append(max(inside, key=lambda j: len(keys[j])) if inside else None)
    terms = words.lower().split()
    shown = set(range(len(folders)))
    if terms:
        shown = set()
        for i, key in enumerate(keys):
            if all(t in key for t in terms):
                j: int | None = i
                while j is not None and j not in shown:
                    shown.add(j)
                    j = parent[j]
    order = [i for i in range(len(folders)) if i in shown]

    def last(i: int) -> bool:
        """No folder after it, among those shown, is in the same folder."""
        return not any(parent[j] == parent[i] for j in order if j > i)

    rows = []
    for i in order:
        path, count = folders[i]
        if parent[i] is None:
            name, lead = path, ""
        else:
            name = path.replace("\\", "/").strip("/")[len(keys[parent[i]]) + 1:]
            stems, j = [], parent[i]
            while parent[j] is not None:
                stems.append("   " if last(j) else "│  ")
                j = parent[j]
            lead = "".join(reversed(stems)) + ("└─ " if last(i) else "├─ ")
        rows.append((path, f"{lead}{name}   ({count:,} message{'s' if count != 1 else ''})"))
    return rows


def pick_rows(db: Path, lookup: str, words: str = "", limit: int = 300) -> list[tuple[str, str]]:
    """What a Pick button offers: (the value to fill in, what to show) for the files, open questions, current rules or
    facts of the job, or Outlook's folders, that have all of `words`. Empty when the database can't be read."""
    if lookup == "outlook_folders":
        # Drawn as a tree; when Outlook can't be asked, one row with nothing to fill in says why, so the list shows
        # the reason rather than nothing.
        folders, problem = outlook_folder_list()
        return [("", problem)] if problem else folder_tree(folders, words)[:limit]
    tables = {"files": ("id", "path", "files", "status <> 'duplicate'"),
              "questions": ("id", "question", "questions", "status = 'open'"),
              "rules": ("id", "rule", "rules", "retired IS NULL"),
              "facts": ("id", "fact", "facts", "1 = 1")}
    key, shown, table, keep = tables[lookup]
    terms = [f"%{word}%" for word in words.split()]
    where = " AND ".join([keep] + [f"{shown} LIKE ?"] * len(terms))
    try:
        con = _read_only(db)
        try:
            return [(r[0], r[1]) for r in con.execute(
                f"SELECT {key}, {shown} FROM {table} WHERE {where} ORDER BY {shown} LIMIT ?", (*terms, limit))]
        finally:
            con.close()
    except sqlite3.Error:
        return []


def job_stamp(db: Path) -> tuple | None:
    """A cheap sign of whether a job's database changed: the sizes and times of its files, with nothing opened, so
    looking every few seconds costs nothing on the biggest job. None when it isn't there.

    A -wal file with nothing in it is left out: any program that opens the database makes one and removes it, also when
    it only reads."""
    try:
        main = db.stat()
    except OSError:
        return None
    try:
        wal = db.with_name(db.name + "-wal").stat()
    except OSError:
        wal = None
    return (main.st_mtime_ns, main.st_size, (wal.st_mtime_ns, wal.st_size) if wal and wal.st_size else None)


def projects_folder() -> Path | None:
    """The folder of the job databases, or None before the Python packages are installed."""
    try:
        from . import projectdb
    except ImportError:
        return None
    return projectdb.shared_root() / "projects"


def job_files() -> frozenset[str]:
    """The names of the job databases in the shared folder: when it changes, a job came or went."""
    folder = projects_folder()
    return frozenset(path.name for path in folder.glob("*.db")) if folder else frozenset()


def runs_going(also: tuple | list = ()) -> list[Path]:
    """The databases a run is working on now, in the shared folder and among `also`."""
    folder = projects_folder()
    found = {path.with_name(path.name[:-len(".run")]) for path in folder.glob("*.db.run")} if folder else set()
    found |= {Path(path) for path in also if path}
    return sorted(path for path in found if job_running(path))


# Pages that need the Outlook Classic Reader plug-in (a mail source, plugins.with_capability): the window lists them
# only while it is installed, on and set up. "Add emails saved from Outlook" reads saved emails itself and stays.
NEEDS_MAIL_READER = frozenset({"outlook-link", "outlook-sync", "outlook-sync-all", "outlook-list", "outlook-list-all",
                               "outlook-unlink"})

# Quick commands that change what a long one may be using: the job's Outlook folders (a read syncs them), the
# plug-ins (a read runs the Outlook reader's own Python) and the job's name. They wait while anything long runs.
CHANGES_UNDER_A_RUN = frozenset({"outlook-unlink", "plugin-install", "plugin-on", "plugin-off", "plugin-remove",
                                 "rename"})


def clash_quick(action: Action, window_running: str | None = None) -> str | None:
    """Why a quick command that would change what a long one is using (CHANGES_UNDER_A_RUN) must not start now, in
    plain words, or None. `window_running` is the title of the long job the asking window runs itself, if any; runs
    and long jobs other programs started count too."""
    if action.key not in CHANGES_UNDER_A_RUN:
        return None
    going = window_running or (f"A read of {runs_going()[0].stem}" if runs_going() else "") or \
        next((note.get("title", "A long job") for note in long_jobs_going()), "")
    if going:
        return (f"\"{going}\" is running right now, and this would change what it is using. Wait until it has "
                "finished (or stop it with the Stop button below), then try again.")
    return None


def clash(action: Action, db: Path | None) -> str | None:
    """Why a long job must not start now, in plain words, or None. Another program's run on the same job (the AI's, a
    scheduled one) would be replaced, packed or read twice under it; two reads of different jobs at once are too much
    for a PC of 7 GB. Quick commands, like a search, go on beside a run."""
    if not action.long:
        return None
    going = runs_going([db] if db else [])
    if db and any(path.resolve() == Path(db).resolve() for path in going):
        return ("Another program is working on this job right now, so this doesn't start. Wait until it has finished, "
                "or stop it with the Stop button below.")
    if going and action.stop == "ask":
        return (f"Another job is being read right now ({going[0].stem}), so this doesn't start: two reads at once are "
                "too much for this computer. Wait until it has finished.")
    others = long_jobs_going()
    if others:
        return (f"\"{others[0]['title']}\" is running right now, started from another window or a chat, so this "
                "doesn't start: one long job runs at a time. Wait until it has finished.")
    return None


def note_problem(text: str) -> None:
    """Add a dated note to the window's problem file. Never fails: this runs when something has gone wrong already."""
    try:
        LOG_FOLDER.mkdir(parents=True, exist_ok=True)
        with open(LOG_FOLDER / PROBLEM_FILE_NAME, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} process {os.getpid()}: {text}\n")
    except OSError:
        pass


def settings() -> dict:
    """What the window remembers between uses (the last job, databases chosen by hand); {} when there is nothing yet."""
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(data: dict, new_python: bool = False) -> None:
    """Remember `data` (`new_python`: its "python" is news, not what was read when the window opened). Written to a new file first and then put in place, so a crash halfway can't leave a damaged
    file that forgets everything; the databases chosen by hand that another window remembered are kept too, since
    each window saves what it read when it opened. Not being able to is no reason to bother anyone."""
    try:
        SETTINGS_FOLDER.mkdir(parents=True, exist_ok=True)
        data = dict(data)
        on_disk = settings()
        data["extra_jobs"] = list(dict.fromkeys([*on_disk.get("extra_jobs", []), *data.get("extra_jobs", [])]))
        # The Python the packages were installed for, noted by the installer (packages.note), maybe while a window
        # that read the settings before was open: that window's next save would forget it, or put the old one back.
        if on_disk.get("python") and not new_python:
            data["python"] = on_disk["python"]
        fresh = SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".new")
        fresh.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(fresh, SETTINGS_FILE)
    except OSError:
        pass


# --- what is installed --------------------------------------------------------------------------------------------------


def setup_state() -> dict:
    """What is installed, looked at afresh: {"python": (ok, version), "modules": [missing Python modules, with what
    each is for], "programs": [{name, title, reads, without, path, found, winget, source, launcher}], "launcher": the
    ArtCraft Launcher's path or ""}. `launcher` on a program: it's an ArtCraft app, from the ArtCraft Launcher."""
    modules = missing_modules()
    programs = []
    for name, program in tools.PROGRAMS.items():
        path = tools.find(name)
        tools.TOOLS[name] = path
        programs.append({"name": name, "title": program.title, "reads": program.reads, "without": program.without,
                         "path": str(path), "found": path.exists(), "winget": program.winget, "source": program.source,
                         "launcher": program.launcher})
    launcher = tools.artcraft_launcher()
    return {"python": (sys.version_info >= (3, 12), sys.version.split()[0]), "modules": modules, "programs": programs,
            "launcher": str(launcher) if launcher else ""}


def missing_modules() -> list[tuple[str, str]]:
    """The Python packages this Python can't find, each with what it's for (tools.MODULES)."""
    return [(module, purpose) for module, purpose in tools.MODULES if importlib.util.find_spec(module) is None]


def find_new_packages() -> None:
    """Let this Python see packages installed since it started. On a new computer the per-user package folder doesn't
    exist when Python starts, so Python leaves it off its list, and just installed packages stay out of reach until the
    next start."""
    import site

    folder = site.getusersitepackages()
    if Path(folder).is_dir() and folder not in sys.path:
        site.addsitedir(folder)
    importlib.invalidate_caches()


def pip_command() -> list[str]:
    """Installing the Python packages, for a Python they're all published for (analyzer/packages.py): what
    `analyze.py install` does (analyze.PIP_COMMAND). Started in Project Analyzer's folder (Task), where -m finds it."""
    return [str(console_python()), "-m", "analyzer.packages"]


def winget_command(program_id: str) -> list[str] | None:
    """Installing a program with its own installer: what `analyze.py install` runs. No --accept-* options: winget shows
    the licence and asks the person itself, which is why it gets a window of its own. None without winget."""
    winget = shutil.which("winget")
    return [winget, "install", "--id", program_id, "-e", "--source", "winget", "--interactive"] if winget else None


def use_program_in(name: str, folder: str) -> Path | None:
    """Use a program installed in `folder`: found there, it is remembered, as `analyze.py install` does. None when it
    isn't there."""
    exe = tools.exe_in(name, folder)
    if exe:
        tools.save_location(name, exe)
        tools.TOOLS[name] = exe
    return exe
