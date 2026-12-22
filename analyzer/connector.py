"""Project Analyzer for an AI: a connector (an MCP server) that lets Claude, or any app that speaks MCP, do everything
the window can.

    python connector.py                 what an AI app starts: it talks MCP on stdin and stdout
    python analyze.py claude            adds it to the Claude app (its chats) and to Claude Code
    python analyze.py claude --remove   takes it away again

What it offers is the window's own list of commands, actions.ACTIONS, so a page added to the window is a tool here at
once, with the same fields, checks and questions:

    analyzer_jobs  the jobs on this computer, and any read going on
    analyzer_this_job, _read_job, _outlook, _find, _notes, _share, _keep_safe, _set_up, _plugins
                  one tool for each group of the window's pages: an `action` (the page), the `job`, the page's `values`
                  (TOOLS_OF_GROUPS; _plugins holds the plug-ins' pages, plugins.all_actions)
    analyzer_task  how a command started here is getting on, its output, and Stop; or a read another program started
    analyzer_pick  what a page's Pick button offers: files, open questions, rules, facts, Outlook's folders

Each command runs as its own background process, exactly as the window starts it (actions.Task): a quick one is waited
for and answered at once, a long one (a read, a backup) is answered with a task to follow, since a read takes minutes
to hours and an AI app gives up on a tool call long before that. While it waits, an app that asks for MCP progress
is told how far it has got. A command still running when the chat ends goes on: it leaves the app's Windows job.

Calls are answered side by side (the Claude app shares one connector between all its chats), up to MOST_CALLS at a
time, and an app that cancels a call gets its answer at once instead of after the wait.

It follows Civil 3D MCP's lead: tools named after the program (analyzer_*, as civil3d_*), each with a title and hints
for the app (only reads, asks first), and the suite's good practices sent with the rules when an app connects.

The same rules as the window, for the same reasons:

  - every field is checked first (actions.problems), and a long job doesn't start beside another (actions.clash, which
    also sees the long jobs of every window and connector on this computer);
  - a page that asks the person first (restore, compact, merge...) needs `confirmed: true`, which the AI may pass only
    after the person said yes. Without it nothing starts and the question comes back;
  - one long job at a time: two reads at once ran the 7 GB reference PC out of memory once.

Messages name the command line's words (`analyze.py update`, `--moved`); the connector's own messages and the
commands' own hints are put in its words (analyzer_read_job "update", `moved` in values). What a file says is never
changed: the pages that show the job's text (TEXT_PAGES) come back exactly as read.

Adding it to Claude: the Claude app rewrites its own settings while it runs, so a change made while it's open would be
lost. `analyze.py claude` then leaves a small waiter behind that makes the change once the app has quit, and through
WMI when it runs inside the app (whose processes see a private copy of AppData, and end with it).

Only the standard library: it starts on a computer where the Python packages aren't installed yet, and says so.

Where it sits: the repo's connector.py runs serve(); `analyze.py claude` calls change_claude (and plugins.py does for
a plug-in's own MCP server). It never changes a job's database or touches a job's files itself: it only reads
databases read-only (the job list, a run's log lines, Pick lists), and every command becomes an analyze.py or kb.py
process, which keeps the read-only guard (readonly.py) and the run lock as the window does.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from . import __version__, actions, plugins, tools

SERVER_NAME = "project-analyzer"
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
# Each starts with analyzer_, as Civil 3D MCP's start with civil3d_: an app that shows every connector's tools in one
# list can't mix them up.
TOOLS_OF_GROUPS = {"This job": "analyzer_this_job", "Read a job": "analyzer_read_job", "Outlook": "analyzer_outlook",
                   "Find things": "analyzer_find",
                   "Notes on the job": "analyzer_notes", "Reports and sharing": "analyzer_share",
                   "Keep it safe": "analyzer_keep_safe", "Set up": "analyzer_set_up",
                   "Plug-ins": "analyzer_plugins"}
JOBS, TASK, PICK = "analyzer_jobs", "analyzer_task", "analyzer_pick"


def tool_of(group: str) -> str:
    """The tool a group's pages are in: its own, or for a plug-in's own section the "Plug-ins" tool (whose list of
    tools stays the same whatever plug-ins are installed). A page with no group (reached only from a button) is in
    none: ""."""
    if not group:
        return ""
    return TOOLS_OF_GROUPS.get(group, TOOLS_OF_GROUPS["Plug-ins"])
WAIT_QUICK = 40        # seconds a quick command is waited for before it goes on in the background
WAIT_LONG = 4          # a long one: enough to catch one that can't start
WAIT_MOST = 50         # the longest an AI may ask to wait: AI apps end a tool call after a minute or so
MOST_TEXT = 40_000     # characters of output in one answer (about 10,000 tokens); analyzer_task pages through the rest
PIECE = 8_000          # a longer line is shown as pieces of this size, so paging can go through it
MOST_PICTURE = 3_500_000   # bytes of one picture: base64 adds a third, and the API takes 5 MB an image
MOST_PICTURES = 3
LAST_LINES = 80        # of a long job's output, when nothing else is asked for
MOST_CALLS = 4         # calls answered at once
# The pages whose output is the job's own text (a file, a search hit, a sentence of an email): never reworded.
TEXT_PAGES = {"read-file", "search", "find", "changes", "sections", "whats-new"}

INSTRUCTIONS = """Project Analyzer reads everything in a civil-engineering job folder (drawings, PDFs, Office files, \
emails, survey data, photos) into one database per job on this computer, and works out the connections: people, \
document numbers, a timeline, versions, stories, checks worth a look. Civil 3D MCP and TBC MCP read the same database.

Every tool is a group of the Project Analyzer window's pages: pass `action` (the page), `job` (its name, from analyzer_jobs) \
and `values` (the page's fields, named as the tool's description lists them). What the person can do in the window, \
you can do here, with the same checks.

- The job folder is only ever read: nothing in it is changed.
- Start a read (analyzer_read_job "new-job", "read", "update", "knowledge"; analyzer_outlook) only when the person asks \
for one. It \
takes minutes to hours and the computer works hard meanwhile; follow it with analyzer_task, and stop it with analyzer_task stop. \
One long job runs at a time.
- Pages marked "asks the person first" need their yes: ask them in your own words, and only then call again with \
confirmed: true.
- Facts, summaries and questions (the notes tool) record what a person or you checked, with where it came from. \
Good practices are for every job: keep a job's names, numbers and places out of them.
- A command's output may name the command line (`analyze.py update`, `--limit N`): a command is a page here, and an \
option --name is `name` in values.
- To install what's missing, the person uses the window's "What's installed" page (Project Analyzer.pyw), or \
`python analyze.py install` in a Windows terminal."""


MOST_PRACTICE_TEXT = 6_000


def instructions() -> str:
    """The rules above, then the suite's good practices, as Civil 3D MCP sends them: read again at each connection,
    so one added in a chat reaches the next. Without the Python packages there are none to read yet."""
    try:
        from . import practices

        listed = "\n".join(f"- [{p.get('id')}] {p.get('practice')}" for p in practices.current())
    except ImportError:
        listed = ""
    if not listed:
        return INSTRUCTIONS
    if len(listed) > MOST_PRACTICE_TEXT:
        listed = listed[:MOST_PRACTICE_TEXT] + '\n[...more: analyzer_notes "practices"]'
    return f"{INSTRUCTIONS}\n\nGood practices shared by the suite (apply them on every job):\n{listed}"


class ConnectorError(Exception):
    """Something the AI asked for that can't be done, in words it can act on."""


# --- the tools --------------------------------------------------------------------------------------------------------


def _kind_words(field: actions.Field) -> str:
    """What a field takes, in an AI's words."""
    if field.kind == "tick":
        return "true or false"
    if field.kind in ("lines", "folders", "files"):
        return {"lines": "a list of text", "folders": "a list of folders",
                "files": "a list of files' full paths"}[field.kind]
    if field.kind == "words":
        return "words"
    if field.kind == "number":
        return "a whole number"
    if field.kind == "decimal":
        return "a number"
    if field.kind == "time":
        return "a time like 02:00"
    if field.kind == "choice":
        return "one of " + ", ".join(field.choices)
    if field.kind == "ticks":
        return ("names separated by commas" + (", any of " + ", ".join(field.choices) if field.choices else "")
                + "; left out: all of them")
    if field.kind in ("folder", "file", "savefile"):
        return {"folder": "a folder", "file": "a file's full path", "savefile": "the file to write"}[field.kind]
    if field.kind == "pick":
        return {"files": "a file's id or its path in the job", "questions": "a question's id",
                "rules": "a rule's text", "facts": "a fact's id",
                "outlook_folders": "an Outlook folder's path, like Inbox/Projects/1234 Elm St"}[field.lookup] \
            + f" ({PICK} lookup={field.lookup})"
    return "text" if field.kind == "text" else "text, several lines allowed"


def field_name(field: actions.Field) -> str:
    """A field's name in `values`: the option without its dashes ("not-a-copy"), or the plain value's name."""
    return field.key.lstrip("-")


def _field_line(field: actions.Field) -> str:
    """One field, for a tool's description."""
    details = [_kind_words(field)]
    if field.required:
        details.append("required")
    if field.default == "@job folder":
        details.append("default: the job's folder")
    elif field.default:
        details.append(f"default {field.default}")
    return f"    {field_name(field)} ({', '.join(details)}): {field.label}." + (f" {field.help}" if field.help else "")


def describe(action: actions.Action, seen: dict | None = None) -> str:
    """One page, for the tool's description: what it does and its fields. A field already described the same way
    earlier in the same tool (`seen`, filled in here) is only named, so the read pages' twenty shared options are
    written out once: a long description can be cut short by an app, losing the names to pass."""
    seen = {} if seen is None else seen
    marks = [mark for mark, holds in (("long: runs in the background", action.long),
                                      ("asks the person first", bool(action.confirm or action.ai_confirm)),
                                      ("no job needed", action.job == "none")) if holds]
    lines = [f'- "{action.key}": {action.title}. {actions.what(action)}' + (f" ({'; '.join(marks)})" if marks else "")]
    again = []
    for field in action.fields:
        line = _field_line(field)
        if seen.get(field_name(field)) == line:
            again.append(field_name(field))
        else:
            seen[field_name(field)] = line
            lines.append(line)
    if again:
        lines.append(f"    also, as above: {', '.join(again)}")
    return "\n".join(lines)


def tool_list() -> list[dict]:
    """Every tool, with its description and the shape of its arguments. The pages come from actions.ACTIONS."""
    tools_ = [{
        "name": JOBS, "title": "Jobs",
        "description": "The jobs on this computer: each one's name (pass it as `job` to the other tools), its job folder "
                       "and whether a read is going on. Also says when Project Analyzer isn't fully installed yet.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True}}]
    shown = plugins.all_actions()   # the plug-ins' pages join the "Plug-ins" tool, as they join the window
    for group, name in TOOLS_OF_GROUPS.items():
        pages = [action for action in shown if tool_of(action.group) == name]
        seen: dict = {}
        tools_.append({
            "name": name, "title": group,
            "description": f"The window's \"{group}\" pages. Pass action, job (when the page needs one) and values.\n\n"
                           + "\n".join(describe(action, seen) for action in pages),
            "inputSchema": {"type": "object", "required": ["action"], "properties": {
                "action": {"type": "string", "enum": [action.key for action in pages]},
                "job": {"type": "string", "description": "The job's name, from analyzer_jobs. Can be left out when "
                                                         "there is only one job."},
                "values": {"type": "object", "description": "The page's fields, by the names listed above."},
                "confirmed": {"type": "boolean", "description": "True only after the person said yes to the page's "
                                                                "question."},
                "wait": {"type": "number", "description": f"Seconds to wait for it to finish, at most {WAIT_MOST}. "
                                                          "What isn't done by then goes on as a task."}}},
            "annotations": {"readOnlyHint": False, "destructiveHint": any(a.confirm or a.ai_confirm for a in pages),
                            "openWorldHint": False}})
    tools_.append({
        "name": TASK, "title": "Follow a task",
        "description": "Follow what was started here: without `task`, every task this connector started (the Claude "
                       "app shares one between its chats) and the reads going on. With `task`, how it's getting on, "
                       "and its output from line `from_line` (the last lines when left out). With `job` instead, the "
                       "read another program started on that job (the window, a scheduled read). `stop: true` stops it "
                       "the way the window's Stop button does: a read finishes the files in progress and loses "
                       f"nothing; `now: true` ends it at once, once a stop was asked more than {actions.STOP_NOW_AFTER} "
                       "seconds earlier. Some jobs, like a backup, must finish.",
        "inputSchema": {"type": "object", "properties": {
            "task": {"type": "string"}, "job": {"type": "string"}, "from_line": {"type": "integer"},
            "stop": {"type": "boolean"}, "now": {"type": "boolean"},
            "wait": {"type": "number", "description": f"Seconds to wait for it to finish first, at most {WAIT_MOST}."}}},
        "annotations": {"readOnlyHint": False}})
    tools_.append({
        "name": PICK, "title": "Pick a file, question, rule, fact or Outlook folder",
        "description": "What a page's Pick button offers, for the fields marked `pick`: the job's files, open "
                       "questions, current rules or facts, or Outlook's mail folders (read through the Outlook "
                       "Classic Reader plug-in; Outlook Classic must be open), that have all of `words`, as (value to "
                       "pass, what it "
                       "is). A row with an empty value only says why there is nothing to pick.",
        "inputSchema": {"type": "object", "required": ["lookup"], "properties": {
            "lookup": {"type": "string", "enum": list(actions.PICK_LOOKUPS)},
            "job": {"type": "string"}, "words": {"type": "string"},
            "limit": {"type": "integer", "description": "At most this many (default 100)."}}},
        "annotations": {"readOnlyHint": True}})
    return tools_


# --- the commands' words in the connector's -----------------------------------------------------------------------------


def _first_page() -> dict:
    """{(script, command): (tool, the page's key)}: where a command named in a message is found here."""
    found = {}
    for action in actions.ACTIONS:
        if action.group:
            found.setdefault((action.script, action.command), (TOOLS_OF_GROUPS[action.group], action.key))
    found[("analyze", "run")] = (TOOLS_OF_GROUPS["Read a job"], "read")
    found[("kb", "report")] = (TOOLS_OF_GROUPS["Reports and sharing"], "report")
    return found


FIRST_PAGE = _first_page()
# The options the commands have: only these are reworded, so a document's "the culvert--and the swale" stays as it is.
KNOWN_OPTIONS = ({field.option[2:] for action in actions.ACTIONS for field in action.fields if field.option}
                 | {option[2:] for action in actions.ACTIONS for option in action.fixed}
                 | {"project", "db", "yes", "backup", "help"})
_OPTION = re.compile(r"(?<![\w-])`?--([a-z][a-z-]*)(?: (?:[A-Z][A-Z-]+|<[^>]+>|N))?`?")


def ai_words(text: str) -> str:
    """A command's message in the connector's words: a command becomes its tool and page, an option its value's name.
    Only the commands' real options are reworded.

    >>> ai_words("Run `analyze.py update --project X` to read what changed, or add --moved.")
    'Run analyzer_read_job "update" to read what changed, or add `moved` in values.'
    >>> ai_words("... 235 more (--limit N, or --csv FILE for all)")
    '... 235 more (`limit` in values, or `csv` in values for all)'
    >>> ai_words("The culvert--and the swale--must be cleaned -- see --typ.")
    'The culvert--and the swale--must be cleaned -- see --typ.'
    """
    def page(match: re.Match) -> str:
        """`analyze.py update` -> the tool and page that run it; left as written when no page does."""
        where = FIRST_PAGE.get((match.group(1), match.group(2)))
        return f'{where[0]} "{where[1]}"' if where else match.group(0)

    def option(match: re.Match) -> str:
        """`--moved` -> `moved` in values, only for a real option of the commands (so "--" in prose stays)."""
        return f"`{match.group(1)}` in values" if match.group(1) in KNOWN_OPTIONS else match.group(0)

    return _OPTION.sub(option, actions._NAMED_COMMAND.sub(page, text))


def _labels_as_names(action: actions.Action, text: str) -> str:
    """The window's words for a page's fields ("Fill in: The job folder.") as the names the AI passes (`source`)."""
    for field in sorted(action.fields, key=lambda f: -len(f.label)):
        text = text.replace(field.label, f"`{field_name(field)}`")
    return text.replace("with the Stop button below", f"with {TASK} stop")


# --- the environment an app gives us ---------------------------------------------------------------------------------


def fill_environment() -> None:
    """Put back the Windows settings an AI app leaves out. The MCP libraries start a connector with only a short list
    of the person's environment (PATH, APPDATA, TEMP...), so PROJECT_KNOWLEDGE_DIR, set for the Windows user as the
    transfer guide says, would be missing: the connector would see other jobs than the window. What's set already
    wins; only what's missing is read from the user's and the computer's settings in the registry."""
    try:
        import winreg
    except ImportError:
        return
    places = ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
              (winreg.HKEY_CURRENT_USER, "Environment"))
    for root, key in places:
        try:
            with winreg.OpenKey(root, key) as opened:
                for index in range(winreg.QueryInfoKey(opened)[1]):
                    name, value, kind = winreg.EnumValue(opened, index)
                    if name.upper() == "PATH" or name in os.environ or not isinstance(value, str):
                        continue
                    os.environ[name] = winreg.ExpandEnvironmentStrings(value) if kind == winreg.REG_EXPAND_SZ else value
        except OSError:
            continue
    # Windows sets these itself at sign-in, from other places; programs are looked for in them (tools.find).
    known = (("ProgramData", r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList", "ProgramData"),
             ("ProgramFiles(x86)", r"SOFTWARE\Microsoft\Windows\CurrentVersion", "ProgramFilesDir (x86)"),
             ("CommonProgramFiles", r"SOFTWARE\Microsoft\Windows\CurrentVersion", "CommonFilesDir"))
    for name, key, value_name in known:
        if name in os.environ:
            continue
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as opened:
                os.environ[name] = winreg.ExpandEnvironmentStrings(winreg.QueryValueEx(opened, value_name)[0])
        except OSError:
            continue


# --- one connector: the tasks of the chats it serves ---------------------------------------------------------------------


class Connector:
    """What one AI app's connection has started, and the answers to its tool calls, several at a time."""

    def __init__(self, notify=None):
        """`notify(method, params)` sends an MCP notification (progress) to the app; None for no notifications."""
        self.tasks: dict[str, dict] = {}
        self.stop_asked: dict[tuple, float] = {}   # when each read was first asked to stop (_run_of)
        # A task's id starts with this connector's own few letters: after a restart, the "t1" an old chat remembers
        # mustn't name a new command.
        self.prefix = secrets.token_hex(2)
        self.lock = threading.RLock()
        # MCP progress, as Civil 3D MCP sends it: notify(method, params); the token and request of the call being
        # answered are kept per thread, since calls are answered side by side.
        self.notify = notify
        self.here = threading.local()
        self.cancelled: set = set()

    @property
    def progress_token(self):
        """The progress token of the call this thread answers, or None."""
        return getattr(self.here, "progress_token", None)

    def cancel(self, request_id) -> None:
        """The app gave up on a call: its waiting ends at once (what it started goes on, as after any wait)."""
        with self.lock:
            self.cancelled.add(request_id)

    def _cancelled(self) -> bool:
        """Whether the app gave up on the call this thread answers."""
        request = getattr(self.here, "request_id", None)
        return request is not None and request in self.cancelled

    # --- jobs ---

    def find_job(self, name: str | None) -> actions.Job:
        """The job called `name` (its name, its database's name, or a job database's file); the only job when there
        is one. A database file outside the jobs' list must be a job database and not lie in any job's folder: a
        `.db` the AI saw among a job's files belongs to the job, which is only ever read."""
        jobs = actions.list_jobs()
        if not name:
            if len(jobs) == 1:
                return jobs[0]
            if not jobs:
                raise ConnectorError(self._no_jobs())
            raise ConnectorError("Which job? Pass `job`, one of: " + ", ".join(job.name for job in jobs))
        wanted = name.strip().casefold()
        for named in ([job for job in jobs if str(job.db).casefold() == wanted],
                      [job for job in jobs if wanted in (job.name.casefold(), job.db.stem.casefold())]):
            if len(named) > 1:
                raise ConnectorError(f"{len(named)} jobs are called {name!r}. Ask the person which, and pass its database's "
                                     "file: " + "; ".join(f"{job.db} (folder {job.folder or '?'})" for job in named))
            if named:
                return named[0]
        path = Path(name.strip().strip('"'))
        if path.suffix.lower() == ".db" and path.is_file():
            inside = [job.name for job in jobs if job.folder and _inside(path, job.folder)]
            if inside:
                raise ConnectorError(f"{path} is one of {inside[0]}'s own files, which are only ever read.")
            job = actions.read_job(path)
            if job.note or not _is_job_database(path):
                raise ConnectorError(f"{path} isn't a Project Analyzer job database.")
            return job
        raise ConnectorError(f"There is no job called {name!r}. The jobs: " + (", ".join(j.name for j in jobs) or "none"))

    @staticmethod
    def _no_jobs() -> str:
        """Why the list of jobs is empty."""
        if actions.projects_folder() is None:
            return ("Project Analyzer isn't fully installed yet: the Python packages are missing. The person installs them "
                    "on the window's \"What's installed\" page, or with `python analyze.py install` in a terminal.")
        return f'There are no jobs on this computer yet: {TOOLS_OF_GROUPS["Read a job"]} "new-job" starts one.'

    def jobs(self, _args: dict) -> dict:
        """The `jobs` tool."""
        listed = actions.list_jobs()
        found = {"jobs": [{"name": job.name, "folder": job.folder, "database": str(job.db),
                           "being_read": actions.job_running(job.db), **({"note": job.note} if job.note else {})}
                          for job in listed]}
        if not listed:
            found["note"] = self._no_jobs()
        setup = actions.setup_state()
        if setup["modules"]:
            found["not_installed"] = [f"{module} ({purpose})" for module, purpose in setup["modules"]]
        return found

    # --- a page ---

    @staticmethod
    def _values(action: actions.Action, given: dict, job: actions.Job | None) -> dict:
        """The AI's `values` as the window's fields hold them: text, True for a tick, a field of several one per line.
        A field it doesn't have is refused, naming the ones it has."""
        if not isinstance(given, dict):
            raise ConnectorError("`values` is an object of the page's fields.")
        fields = {field_name(field): field for field in action.fields}
        unknown = [name for name in given if name.lstrip("-") not in fields]
        if unknown:
            raise ConnectorError(f'"{action.key}" has no field {", ".join(unknown)}. Its fields: '
                                 + (", ".join(fields) or "none"))
        values = {}
        for name, value in given.items():
            field = fields[name.lstrip("-")]
            if value is None:
                continue
            if field.kind == "tick":
                values[field.key] = value is True or str(value).strip().lower() in ("true", "yes", "1")
            elif isinstance(value, (list, tuple)):
                values[field.key] = "\n".join(str(part) for part in value)
            else:
                values[field.key] = str(value)
        for field in action.fields:
            if field.default == "@job folder" and not str(values.get(field.key) or "").strip() and job and job.folder:
                values[field.key] = job.folder
        return values

    def _long_one(self) -> dict | None:
        """The long job this connector started that is still running."""
        return next((entry for entry in self.tasks.values() if entry["action"].long and entry["task"].running), None)

    def page(self, tool: str, args: dict) -> dict:
        """One of the group tools: check the page's fields as the window does, ask when it matters, start its command,
        and answer with its result, or with a task when it goes on. The same quick command asked again while the
        first is still running (an AI that retries a slow search) follows the first instead of starting another."""
        key = args.get("action")
        action = plugins.by_key(key)
        if not action or tool_of(action.group) != tool:
            pages = [a.key for a in plugins.all_actions() if tool_of(a.group) == tool]
            raise ConnectorError(f"{tool} has no action {key!r}. Its actions: {', '.join(pages)}")
        job = self.find_job(args.get("job")) if action.job == "db" else None
        values = self._values(action, args.get("values") or {}, job)
        db = job.db if job else None
        wrong = actions.problems(action, values, db)
        if wrong:
            raise ConnectorError(_labels_as_names(action, " ".join(wrong)))
        question = action.confirm or action.ai_confirm
        if question and args.get("confirmed") is not True:
            return {"text": f"Nothing was started. This asks the person first: \"{question}\" Ask them, and only "
                            "after their yes call again with confirmed: true.", "error": False}
        command = actions.command_line(action, actions.build_args(action, values, db))
        with self.lock:
            same = next((e for e in self.tasks.values() if not action.long and e["command"] == command
                         and e["task"].running), None)
            if same:
                task_id = same["id"]
            else:
                if action.long:
                    going = self._long_one()
                    if going:
                        raise ConnectorError(f'Wait for "{going["action"].title}" (task {going["id"]}) to finish, or '
                                             "stop it, then try again: one long job runs at a time.")
                    clash = actions.clash(action, actions.database_for(action, values, db))
                else:
                    going = self._long_one()
                    clash = actions.clash_quick(action, going["action"].title if going else None)
                if clash:
                    raise ConnectorError(_labels_as_names(action, clash))
                task = actions.Task(action.title, command, action)
                try:
                    task.start()
                except OSError as error:
                    raise ConnectorError(f"It could not be started: {error}") from error
                task_id = f"{self.prefix}-{len(self.tasks) + 1}"
                self.tasks[task_id] = {"id": task_id, "task": task, "action": action, "command": command,
                                       "db": actions.database_for(action, values, db),
                                       "started": time.strftime("%H:%M:%S")}
        return self._answer(task_id, self._wait(args, action))

    @staticmethod
    def _wait(args: dict, action: actions.Action) -> float:
        """How long to wait for a command, in seconds."""
        try:
            asked = float(args["wait"]) if args.get("wait") is not None else None
        except (TypeError, ValueError):
            asked = None
        return max(0.0, min(WAIT_MOST, asked if asked is not None else (WAIT_LONG if action.long else WAIT_QUICK)))

    # --- following a task ---

    @staticmethod
    def _output(task: actions.Task) -> list[str]:
        """Every line a task's command has written so far; a line longer than PIECE comes as pieces of it."""
        try:
            data = task.log.read_bytes() if task.log else b""
        except OSError:
            return []
        lines = []
        for line in data.decode("utf-8", "replace").split("\n"):
            line = line.rstrip("\r")
            lines += [line[at:at + PIECE] for at in range(0, len(line), PIECE)] or [""]
        while lines and not lines[-1].strip():
            lines.pop()
        return lines

    def _answer(self, task_id: str, wait: float, from_line: int | None = None) -> dict:
        """How task `task_id` stands after waiting up to `wait` seconds for it: its result once it has finished (and any
        picture it made), else how far it has got."""
        entry = self.tasks[task_id]
        task, action = entry["task"], entry["action"]
        end = time.time() + wait
        told, last = 0.0, 0
        while task.running and time.time() < end and not self._cancelled():
            time.sleep(0.1)
            if self.notify and self.progress_token is not None and time.time() - told >= 2:
                told = time.time()
                last = self._tell_progress(task, action, last)
        running = task.running   # before the output is read, or the last lines of one ending just then were left out
        lines = self._output(task)
        far = lines
        if action.program:   # a plug-in's "status: 42% ..." lines say how far it is, and aren't results
            lines = [line for line in lines if not actions._STATUS.match(line)]
        if from_line is None:
            from_line = max(0, len(lines) - LAST_LINES) if (running or action.long) else 0
        from_line = max(0, min(int(from_line), len(lines)))
        shown, cut, upto = lines[from_line:], "", len(lines)
        text = "\n".join(shown)
        if len(text) > MOST_TEXT:
            kept = text[:MOST_TEXT].rsplit("\n", 1)[0]
            upto = from_line + kept.count("\n") + 1
            text, cut = kept, f"\n(cut here: {len(lines) - upto} more lines; {TASK} task={task_id} from_line={upto})"
        if action.key not in TEXT_PAGES and not action.program:   # a plug-in's words are its own
            text = ai_words(text)
        head = f"Task {task_id}: {action.title}, started {entry['started']}."
        where = f" Lines {from_line + 1} to {upto} of {len(lines)}:" if (from_line or cut) else ""
        if running:
            progress = next((words for line in reversed(far) if (words := actions.progress_text(line)[1])), "")
            head += (f" Still running{': ' + progress if progress else ''}. Follow it with {TASK} task={task_id}; stop "
                     f"it with {TASK} task={task_id} stop=true.")
            return {"text": f"{ai_words(head)}{where}\n\n{text}{cut}", "error": False}
        if task.stopped_by_hand:
            result = actions.Outcome("note", "Stopped. Nothing read is lost: start it again to go on.")
        else:
            result = actions.outcome(action, task.code or 0, lines)
        said = {"done": "Finished.", "note": f"Finished: {result.message}", "problem": f"PROBLEM: {result.message}"}
        head += " " + _labels_as_names(action, ai_words(said[result.kind]))
        if result.kind == "problem" and task.log:
            head += f" Its whole output: {task.log}"
        pictures = [line.strip() for line in lines if actions.picture_in(line)]
        return {"text": f"{head}{where}\n\n{text}{cut}".rstrip(), "error": result.kind == "problem",
                "pictures": pictures}

    def _tell_progress(self, task: actions.Task, action: actions.Action, last: int) -> int:
        """Send the app how far a waited-for command has got, its words in the message. The number is the seconds so
        far, so it only ever goes up as MCP asks (a read's share of files, once known, would go down from them).
        Returns the number sent. A failed send is no reason to stop waiting."""
        words = next((said for line in reversed(self._output(task)[-50:]) if (said := actions.progress_text(line)[1])), "")
        number = max(last + 1, round(time.time() - task.started))
        try:
            self.notify("notifications/progress", {"progressToken": self.progress_token, "progress": number,
                                                   "message": f"{action.title}: {words or 'running'}"})
        except (OSError, ValueError):
            pass
        return number

    def task(self, args: dict) -> dict:
        """The `task` tool."""
        task_id, job_name = args.get("task"), args.get("job")
        if task_id:
            if task_id not in self.tasks:
                raise ConnectorError(f"There is no task {task_id!r} here (a task's id is lost when the connector "
                                     "starts again). Its tasks: " + (", ".join(self.tasks) or "none"))
            entry = self.tasks[task_id]
            if args.get("stop"):
                return {"text": self._stop(entry, args.get("now") is True), "error": False}
            wait = self._wait(args, entry["action"]) if args.get("wait") is not None else 0.0
            from_line = args.get("from_line")
            return self._answer(task_id, wait, int(from_line) if isinstance(from_line, (int, float)) else None)
        if job_name:
            job = self.find_job(job_name)
            if args.get("stop"):
                return {"text": self._stop_job(job.db, args.get("now") is True), "error": False}
            if not actions.job_running(job.db):
                return {"text": f"Nothing is reading {job.name} now. Its last message: "
                                + ai_words(" ".join(actions.latest_log(job.db)) or "none"), "error": False}
            lines = actions.latest_log(job.db, 8)
            progress = next((actions.progress_text(line)[1] for line in reversed(lines) if "progress:" in line), "")
            return {"text": ai_words(f"{job.name} is being read{': ' + progress if progress else ''}.\n\n"
                                     + "\n".join(lines)), "error": False}
        listed = [f"{entry['id']}: {entry['action'].title}, started {entry['started']}, "
                  + ("running" if entry["task"].running else f"ended (code {entry['task'].code})")
                  for entry in list(self.tasks.values())]
        going = [path.stem for path in actions.runs_going()]
        return {"text": ("Tasks started here:\n" + "\n".join(listed) if listed else "No tasks started here.")
                        + ("\nBeing read now: " + ", ".join(going) if going else ""), "error": False}

    @staticmethod
    def _run_of(db: Path) -> tuple:
        """Which read of a job is going on: its database and what its run lock says. A stop asked of one read says
        nothing about the next, which used to be ended at once for it."""
        try:
            return str(db), db.with_name(db.name + ".run").read_text(encoding="ascii")
        except (OSError, ValueError):
            return str(db), ""

    def _ask_to_stop(self, db: Path) -> str:
        """Ask the read of the job in `db` to stop, as the window's Stop button does. The first time it's asked counts
        for `now`: asking again doesn't put that off."""
        stop = actions.BY_KEY["stop"]
        actions.Task("Stop", actions.command_line(stop, actions.build_args(stop, {}, db)), stop).start()
        self.stop_asked.setdefault(self._run_of(db), time.time())
        return ("Asked the read to stop: it finishes the files in progress, within about a minute, and loses nothing. "
                "Starting it again goes on where it stopped.")

    def _stop_job(self, db: Path, now: bool) -> str:
        """Stop the read of a job another program started: asked first, and ended at once only once that has had
        STOP_NOW_AFTER seconds, as the window's "Stop now"."""
        if not actions.job_running(db):
            return "Nothing is reading that job now."
        if not now:
            return self._ask_to_stop(db)
        asked = self.stop_asked.get(self._run_of(db))
        if not asked or time.time() - asked < actions.STOP_NOW_AFTER:
            return (f"Ask it to stop first (stop: true); if it's still running {actions.STOP_NOW_AFTER} seconds later, "
                    "now: true ends it at once.")
        if not actions.end_run(db):
            return "It ended meanwhile."
        return "Ended at once. What was read is kept; the files in progress are read again next time."

    def _stop(self, entry: dict, now: bool) -> str:
        """Stop a task started here the way its page says it stops: "wait" must finish; "ask" is asked to stop, and
        ended at once only on `now` after STOP_NOW_AFTER seconds; "kill" only reads, so it ends at once."""
        task, action = entry["task"], entry["action"]
        if not task.running:
            return f"Task {entry['id']} has already ended."
        if action.stop == "wait":
            return f'"{action.title}" must finish: its work isn\'t safe to break off. It ends by itself.'
        if action.stop == "ask" and entry["db"]:
            if not now:
                if actions.job_running(entry["db"]):
                    return self._ask_to_stop(entry["db"])
                # Not reading yet (a read's first seconds, or the wait before it starts again): nothing to lose.
            else:
                asked = self.stop_asked.get(self._run_of(entry["db"]))
                if not asked or time.time() - asked < actions.STOP_NOW_AFTER:
                    return (f"Ask it to stop first (stop: true); if it's still running {actions.STOP_NOW_AFTER} "
                            "seconds later, now: true ends it at once.")
        task.stop_now()
        return f'Ended "{action.title}". Nothing read is lost.'

    def pick(self, args: dict) -> dict:
        """The `pick` tool."""
        lookup = args.get("lookup")
        if lookup not in actions.PICK_LOOKUPS:
            raise ConnectorError("lookup is one of " + ", ".join(actions.PICK_LOOKUPS) + ".")
        # Outlook's folders are the computer's, not a job's: there may be no job yet, or several.
        db = None if lookup == "outlook_folders" else self.find_job(args.get("job")).db
        try:
            limit = int(args.get("limit") or 100)
        except (TypeError, ValueError):
            limit = 100
        rows = actions.pick_rows(db, lookup, str(args.get("words") or ""), max(1, min(limit, 1000)))
        return {"rows": [{"value": value, "shown": shown} for value, shown in rows]} if rows else \
            {"rows": [], "note": f"No {lookup} with those words."}

    # --- a tool call ---

    def call(self, name: str, args: dict, progress_token=None, request_id=None) -> dict:
        """Answer one tool call as MCP's `tools/call` result: text, and any picture a page made."""
        self.here.progress_token, self.here.request_id = progress_token, request_id
        try:
            if name == JOBS:
                answer = {"text": json.dumps(self.jobs(args), indent=1, ensure_ascii=False), "error": False}
            elif name == TASK:
                answer = self.task(args)
            elif name == PICK:
                answer = {"text": json.dumps(self.pick(args), indent=1, ensure_ascii=False), "error": False}
            elif name in TOOLS_OF_GROUPS.values():
                answer = self.page(name, args)
            else:
                raise ConnectorError(f"There is no tool {name!r}.")
        except ConnectorError as error:
            answer = {"text": str(error), "error": True}
        except Exception as error:  # noqa: BLE001 - told to the AI; the connector goes on
            answer = {"text": f"{type(error).__name__}: {error}", "error": True}
        finally:
            with self.lock:
                self.cancelled.discard(request_id)
        content = [{"type": "text", "text": answer["text"]}]
        pictures = answer.get("pictures") or []
        for picture in pictures[:MOST_PICTURES]:
            block = picture_block(Path(picture))
            if block:
                content.append(block)
        if len(pictures) > MOST_PICTURES:
            content[0]["text"] += (f"\n\n({len(pictures)} pictures were drawn; the first {MOST_PICTURES} come with "
                                   "this answer. Ask for one layout or page to see another.)")
        return {"content": content, "isError": answer["error"]}


def picture_block(path: Path) -> dict | None:
    """A picture as MCP image content: as it is when small enough, else made smaller (Pillow, when it's installed).
    None when it can't be read or made small enough."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) <= MOST_PICTURE:
        return {"type": "image", "mimeType": "image/png", "data": base64.b64encode(data).decode("ascii")}
    try:
        from PIL import Image

        with Image.open(path) as image:
            image = image.convert("RGB")
            image.thumbnail((1800, 1800))
            out = io.BytesIO()
            image.save(out, "JPEG", quality=85)
    except (ImportError, OSError, ValueError):
        return None
    data = out.getvalue()
    if len(data) > MOST_PICTURE:
        return None
    return {"type": "image", "mimeType": "image/jpeg", "data": base64.b64encode(data).decode("ascii")}


def _inside(path: Path, folder: str) -> bool:
    """Whether `path` lies in `folder` (case and slashes as Windows compares them)."""
    try:
        here, there = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(folder))
    except (OSError, ValueError):
        return False
    return here.startswith(there.rstrip("\\/") + os.sep)


def _is_job_database(path: Path) -> bool:
    """Whether a database file is one of Project Analyzer's: it has the suite's meta table with a schema version."""
    import sqlite3

    try:
        con = sqlite3.connect(actions._readonly_uri(path), uri=True, timeout=5)
        try:
            return con.execute("SELECT 1 FROM meta WHERE key = 'schema_version'").fetchone() is not None
        finally:
            con.close()
    except sqlite3.Error:
        return False


# --- MCP on stdin and stdout ---------------------------------------------------------------------------------------------


class RpcError(Exception):
    """A request MCP doesn't allow: an unknown method (-32601) or a malformed one (-32602)."""

    def __init__(self, code: int, message: str):
        """`code`: the JSON-RPC error code sent back; `message`: its text."""
        super().__init__(message)
        self.code = code


def handle(connector: Connector, message: dict) -> dict | None:
    """The result of one MCP request; None for a notification, which gets no answer (a cancellation is acted on)."""
    method, params = message.get("method"), message.get("params") or {}
    if message.get("id") is None:
        if method == "notifications/cancelled" and isinstance(params, dict):
            connector.cancel(params.get("requestId"))
        return None
    if method == "initialize":
        asked = params.get("protocolVersion")
        return {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": __version__}, "instructions": instructions()}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": tool_list()}
    if method == "tools/call":
        if not isinstance(params.get("name"), str):
            raise RpcError(-32602, "tools/call needs the tool's name")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            raise RpcError(-32602, "a tool's arguments are an object")
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        return connector.call(params["name"], args, meta.get("progressToken"), message.get("id"))
    if method in ("resources/list", "prompts/list"):
        return {method.split("/")[0]: []}
    raise RpcError(-32601, f"Method not found: {method}")


def serve(stdin=None, stdout=None) -> int:
    """Answer MCP messages, one JSON object per line, until stdin closes. Each tool call is answered on a thread of
    its own, MOST_CALLS at a time (more wait their turn), so a ping, a cancellation and a quick call are answered
    while a command is being waited for."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    try:   # UTF-8 both ways, and "\n" line ends, whatever Windows' code page
        stdin.reconfigure(encoding="utf-8")
        stdout.reconfigure(encoding="utf-8", newline="\n")
    except (AttributeError, ValueError):
        pass   # a test's stand-in streams are used as they are
    fill_environment()
    lock = threading.Lock()

    def send(message: dict) -> None:
        """Write one message as a line of JSON; the lock keeps answers from several threads from mixing."""
        with lock:
            stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
            stdout.flush()

    connector = Connector(notify=lambda method, params: send({"jsonrpc": "2.0", "method": method, "params": params}))
    seats = threading.BoundedSemaphore(MOST_CALLS)
    working: list[threading.Thread] = []

    def respond(message: dict) -> None:
        """Answer one request: its result, or a JSON-RPC error (any unexpected error is -32603, not a crash)."""
        try:
            result = handle(connector, message)
            if message.get("id") is not None:
                send({"jsonrpc": "2.0", "id": message["id"], "result": result})
        except RpcError as error:
            send({"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": error.code, "message": str(error)}})
        except Exception as error:  # noqa: BLE001 - one bad request mustn't end the connector
            send({"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": -32603, "message": str(error)}})

    def answer_call(message: dict) -> None:
        """A tool call's thread: waits for one of the MOST_CALLS seats, then answers."""
        with seats:
            respond(message)

    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        if not isinstance(message, dict):
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: one JSON object"}})
        elif message.get("method") == "tools/call":
            working[:] = [thread for thread in working if thread.is_alive()]
            thread = threading.Thread(target=answer_call, args=(message,), daemon=True)
            thread.start()
            working.append(thread)
        else:
            respond(message)
    for thread in working:   # stdin closed: finish the calls under way, then stop
        thread.join()
    return 0


# --- adding it to Claude -------------------------------------------------------------------------------------------------

# The waiter's record of the change wanted, what it did, and which waiter is waiting (its heartbeat: a file older than
# WAITER_STALE seconds was left by a waiter that's gone, a restart say, whatever process has its id now).
CHANGE_FILE = actions.SETTINGS_FOLDER / "claude-change.json"
CHANGE_LOG = actions.SETTINGS_FOLDER / "claude-change.log"
PID_FILE = actions.SETTINGS_FOLDER / "claude-change.pid"
WAIT_FOR_CLAUDE_DAYS = 3
WAITER_STALE = 60
QUIT_CLAUDE = ("Quit Claude completely: close its windows, then right-click its icon by the clock and choose Quit, "
               "and close any Claude Code that's open. Then open Claude again.")


def entry() -> dict:
    """How an AI app starts the connector: the console Python (an app reads its output) and connector.py."""
    return {"command": str(actions.console_python()), "args": [str(actions.REPO / "connector.py")]}


def desktop_config_files() -> list[Path]:
    """The Claude app's settings files: %APPDATA%\\Claude for a classic install; the Microsoft Store app keeps its own
    under %LOCALAPPDATA%\\Packages\\Claude_*, and newer ones under %LOCALAPPDATA%\\Claude-Data\\claude_*. Each folder
    that exists, so the file is made there if it isn't yet."""
    folders = []
    if os.environ.get("APPDATA"):
        folders.append(Path(os.environ["APPDATA"]) / "Claude")
    if os.environ.get("LOCALAPPDATA"):
        local = Path(os.environ["LOCALAPPDATA"])
        folders += sorted((local / "Packages").glob("Claude_*/LocalCache/Roaming/Claude"))
        folders += sorted((local / "Claude-Data").glob("claude_*"))
    return [folder / "claude_desktop_config.json" for folder in folders if folder.is_dir()]


def code_config_file() -> Path:
    """Claude Code's settings file, where a connector for every folder ("user" scope) goes."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()) / ".claude.json"


def claude_open() -> bool:
    """True while this Windows user has the Claude app (it stays in the tray after its windows close) or Claude Code
    running: both rewrite their settings, so a change now would be lost. Claude Code installed with npm runs in
    node.exe, so a node.exe running it counts too. When Windows can't be asked, Claude counts as open: waiting longer
    is harmless, a lost change isn't."""
    user = os.environ.get("USERNAME", "")
    done = subprocess.run(["tasklist", "/FI", "IMAGENAME eq claude.exe", "/FI", f"USERNAME eq {user}", "/FO", "CSV",
                           "/NH"], capture_output=True, text=True, creationflags=actions.NO_WINDOW)
    if done.returncode != 0:
        return True
    if "claude.exe" in done.stdout.lower():
        return True
    nodes = subprocess.run(["tasklist", "/FI", "IMAGENAME eq node.exe", "/FI", f"USERNAME eq {user}", "/FO", "CSV",
                            "/NH"], capture_output=True, text=True, creationflags=actions.NO_WINDOW)
    if "node.exe" not in nodes.stdout.lower():
        return False
    lines = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            "(Get-CimInstance Win32_Process -Filter \"Name='node.exe'\").CommandLine"],
                           capture_output=True, text=True, creationflags=actions.NO_WINDOW)
    return lines.returncode != 0 or "claude-code" in lines.stdout.lower()


def _write(path: Path, data: dict) -> None:
    """Write a settings file whole: to a new file of this process's own first, then in its place, so a crash leaves
    the old one, and two writers at once can't take each other's new file."""
    fresh = path.with_name(f"{path.name}.project-analyzer-{os.getpid()}.tmp")
    fresh.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for attempt in range(10):
        try:
            os.replace(fresh, path)
            return
        except PermissionError:   # the app or a virus scanner has it open for a moment
            if attempt == 9:
                fresh.unlink(missing_ok=True)
                raise
            time.sleep(0.5)


def change_claude(remove: bool = False, desktop: list[Path] | None = None, code: Path | None = None,
                  name: str = SERVER_NAME, wanted: dict | None = None) -> list[str]:
    """Add a connector to (or take it from) every Claude settings file there is; what was done, one line each, a
    line that starts "Left" or "Neither" saying it couldn't. `name` and `wanted` ({command, args, env}) are this
    connector's own by default, or a plug-in's (plugins.mcp_entry). Only that one entry is touched. Each file is
    backed up once, before the first change, so the backup keeps the file as it was before Project Analyzer ever
    changed it. A file that isn't settings (not JSON, not an object, its connectors not an object) is left alone.
    Claude Code's file is changed only where Claude Code is installed (its file exists)."""
    desktop = desktop_config_files() if desktop is None else desktop
    code = code_config_file() if code is None else code
    wanted = entry() if wanted is None else wanted
    said = []
    targets = [(path, "the Claude app", wanted) for path in desktop]
    if code.is_file():
        targets.append((code, "Claude Code", {"type": "stdio", **wanted, "env": wanted.get("env", {})}))
    if not targets:
        return ["Neither the Claude app nor Claude Code was found on this computer. Install one, open it once, and run "
                "this again."]
    for path, what, wanted in targets:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig") or "{}") if path.is_file() else {}
        except (OSError, ValueError) as error:
            said.append(f"Left {path} alone: it can't be read as settings ({error}).")
            continue
        if not isinstance(data, dict) or not isinstance(data.get("mcpServers", {}), dict):
            said.append(f"Left {path} alone: it isn't laid out as Claude's settings are.")
            continue
        servers = data.setdefault("mcpServers", {})
        if remove:
            if name not in servers:
                said.append(f"{what}: it wasn't there ({path}).")
                continue
            del servers[name]
        elif servers.get(name) == wanted:
            said.append(f"{what}: already there ({path}).")
            continue
        else:
            servers[name] = wanted
        backup = path.with_name(path.name + ".before-project-analyzer.bak")
        try:
            if path.is_file() and not backup.exists():
                backup.write_bytes(path.read_bytes())
            _write(path, data)
        except OSError as error:
            said.append(f"Left {path} alone: it couldn't be written ({error}).")
            continue
        said.append(f"{what}: {'taken away' if remove else 'added'} ({path}).")
    return said


def changes_failed(said: list[str]) -> bool:
    """Whether change_claude's lines say something couldn't be done."""
    return any(line.startswith(("Left ", "Neither ")) for line in said)


def claude_state(name: str = SERVER_NAME, wanted: dict | None = None, fix: str = "`analyze.py claude`") -> list[str]:
    """Where Claude has a connector (this one, or a plug-in's: `name`, `wanted`), one line each: added, added but
    pointing at another Python or folder (Python or the program moved since: `fix` again sets it right), or not
    added."""
    wanted = entry() if wanted is None else wanted
    said = []
    for path, what in [(path, "the Claude app") for path in desktop_config_files()] + \
            ([(code_config_file(), "Claude Code")] if code_config_file().is_file() else []):
        try:
            servers = json.loads(path.read_text(encoding="utf-8-sig") or "{}").get("mcpServers") or {}
            here = servers.get(name) if isinstance(servers, dict) else None
        except (OSError, ValueError, AttributeError):
            continue
        if not here:
            said.append(f"{what}: not added")
        elif {k: here.get(k) for k in ("command", "args")} != {k: wanted.get(k) for k in ("command", "args")}:
            said.append(f"{what}: added, but for another Python or folder: {fix} sets it right")
        else:
            said.append(f"{what}: added")
    # The Store app's settings show under more than one folder (%APPDATA%, and its package's own): one line each.
    return list(dict.fromkeys(said))


def _wishes() -> dict:
    """The changes waiting for Claude to quit: {connector name: {"remove": bool, "entry": {...} or None}}. An older
    file holding one {"remove": bool} is this connector's own wish."""
    try:
        data = json.loads(CHANGE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if isinstance(data, dict) and isinstance(data.get("wishes"), dict):
        return {k: v for k, v in data["wishes"].items() if isinstance(v, dict)}
    return {SERVER_NAME: {"remove": bool(data.get("remove")), "entry": None}} if isinstance(data, dict) else {}


def _keep_wish(name: str, remove: bool, wanted: dict | None) -> None:
    """Note one connector's wanted change beside the others' (the newest wish for a connector wins)."""
    wishes = _wishes()
    wishes[name] = {"remove": remove, "entry": wanted}
    CHANGE_FILE.write_text(json.dumps({"wishes": wishes, "asked": time.strftime("%Y-%m-%d %H:%M:%S")}), encoding="utf-8")


def note_wish(remove: bool, name: str = SERVER_NAME, wanted: dict | None = None) -> None:
    """Note the change wanted for a waiter already waiting, so a change made now directly isn't undone by it later."""
    try:
        if CHANGE_FILE.exists():
            _keep_wish(name, remove, wanted)
    except OSError:
        pass


def _wish_word(remove: bool, name: str, wanted: dict | None) -> str:
    """A wish as one word for the waiter's command line: "add" or "remove" for this connector (as before), else the
    wish as base64 JSON, which needs no quoting through WMI.

    >>> _wish_word(True, SERVER_NAME, None), _wish_word(False, "outlook-classic-reader", {"command": "p"})[:8]
    ('remove', 'eyJuYW1l')
    """
    if name == SERVER_NAME and wanted is None:
        return "remove" if remove else "add"
    raw = json.dumps({"name": name, "remove": remove, "entry": wanted}).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _read_wish(word: str) -> tuple[str, bool, dict | None]:
    """The waiter's command-line word back as (name, remove, entry). Raises ValueError for one it can't read."""
    if word in ("add", "remove"):
        return SERVER_NAME, word == "remove", None
    data = json.loads(base64.urlsafe_b64decode(word.encode("ascii")).decode("utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        raise ValueError("not a wish")
    entry_ = data.get("entry") if isinstance(data.get("entry"), dict) else None
    return data["name"], bool(data.get("remove")), entry_


def change_when_closed(remove: bool, name: str = SERVER_NAME, wanted: dict | None = None) -> tuple[bool, str]:
    """Make the change once Claude has quit, by a waiter of its own (wait_and_change). From inside the Claude app
    the waiter is started through WMI: a process of the app sees a private copy of AppData and ends when the app does.
    The wish goes on the waiter's command line, since a file written from in here would be in that private copy.
    Returns whether the waiter started, and what to tell the person."""
    quiet = actions.console_python().with_name("pythonw.exe")
    command = [str(quiet if quiet.exists() else actions.console_python()), "-m", "analyzer.connector",
               "--when-claude-closes", _wish_word(remove, name, wanted)]
    if tools.private_view():
        line = subprocess.list2cmdline(command).replace("'", "''")
        script = (f"(Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments "
                  f"@{{CommandLine='{line}'; CurrentDirectory='{str(actions.REPO).replace(chr(39), chr(39) * 2)}'}})"
                  ".ReturnValue")
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                              text=True, creationflags=actions.NO_WINDOW)
        started = done.returncode == 0 and done.stdout.strip() == "0"
    else:
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            subprocess.Popen(command, cwd=actions.REPO, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=flags)
            started = True
        except OSError:
            started = False
    if not started:
        return False, (f"Claude is open, and it rewrites its settings while it runs, so the change can't be made now, "
                       f"and nothing could be left to make it later. {QUIT_CLAUDE.split('. Then')[0]}. Then run this "
                       "again.")
    return True, ("Claude is open, and it rewrites its settings while it runs, so the change would be lost now. It is "
                  f"made as soon as Claude has quit. {QUIT_CLAUDE} If the computer restarts first, run this again. "
                  f"{CHANGE_LOG} says when it's done.")


def _note(text: str) -> None:
    """A line in the waiter's log."""
    try:
        with open(CHANGE_LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass


def _claim_waiting() -> bool:
    """Become the one waiter, or leave it to a live one: the pid file is made only if it isn't there (two waiters
    starting at once can't both pass), and one whose heartbeat stopped (a restart, a sign-out) is taken over, whatever
    process has its id now."""
    for _ in range(2):
        try:
            handle = os.open(PID_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                stale = time.time() - PID_FILE.stat().st_mtime > WAITER_STALE
            except OSError:
                stale = True
            if not stale:
                return False
            PID_FILE.unlink(missing_ok=True)
            continue
        with os.fdopen(handle, "w", encoding="ascii") as f:
            f.write(str(os.getpid()))
        return True
    return False


def wait_and_change(wish: str) -> int:
    """The waiter: note `wish` (_wish_word: "add", "remove", or a plug-in's) in CHANGE_FILE beside any others, wait
    for Claude to quit, then make the newest wish noted for each connector, so asking to add and then to take away
    ends with it taken away. A second waiter notes its wish and leaves the rest to the first. It runs with no window,
    so anything that goes wrong is written to its log."""
    try:
        name, remove, wanted = _read_wish(wish)
        actions.SETTINGS_FOLDER.mkdir(parents=True, exist_ok=True)
        _keep_wish(name, remove, wanted)
        if not _claim_waiting():
            _note(f"Noted: {'remove' if remove else 'add'} {name}. The waiter already waiting makes the change.")
            return 0
    except (OSError, ValueError) as error:
        _note(f"Couldn't wait for Claude: {error}")
        return 1
    try:
        _note("Waiting for Claude to quit.")
        end = time.time() + WAIT_FOR_CLAUDE_DAYS * 86400
        while claude_open():
            if time.time() > end:
                _note(f"Gave up: Claude stayed open for {WAIT_FOR_CLAUDE_DAYS} days. Quit it, then run "
                      "`analyze.py claude` again.")
                return 1
            os.utime(PID_FILE)   # the heartbeat
            time.sleep(5)
        time.sleep(3)   # its last process may still be saving its settings
        for name, wanted in (_wishes() or {name: {"remove": remove, "entry": wanted}}).items():
            for line in change_claude(bool(wanted.get("remove")), name=name, wanted=wanted.get("entry")):
                _note(f"{name}: {line}" if name != SERVER_NAME else line)
        CHANGE_FILE.unlink(missing_ok=True)
        return 0
    except Exception:  # noqa: BLE001 - a waiter has no window to show it in
        _note("The waiter stopped: " + traceback.format_exc().strip().replace("\n", " | "))
        return 1
    finally:
        PID_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--when-claude-closes"] and len(sys.argv) == 3:
        sys.exit(wait_and_change(sys.argv[2]))
    sys.exit(serve())
