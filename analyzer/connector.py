"""Project Analyzer for an AI: a connector (an MCP server) that lets Claude, or any app that speaks MCP, do everything
the window can.

    python connector.py                 what an AI app starts: it talks MCP on stdin and stdout
    python analyze.py claude            adds it to the Claude app (its chats) and to Claude Code
    python analyze.py claude --remove   takes it away again

What it offers is the window's own list of commands, actions.ACTIONS, so a page added to the window is a tool here at
once, with the same fields, checks and questions:

    analyzer_jobs  the jobs on this computer, and any read going on
    analyzer_this_job, _read_job, _find, _notes, _share, _keep_safe, _set_up
                  one tool for each group of the window's pages: an `action` (the page), the `job`, the page's `values`
    analyzer_task  how a command started here is getting on, its output, and Stop; or a read another program started
    analyzer_pick  what a page's Pick button offers: files, open questions, rules, facts

Each command runs as its own background process, exactly as the window starts it (actions.Task): a quick one is waited
for and answered at once, a long one (a read, a backup) is answered with a task to follow, since a read takes minutes
to hours and an AI app gives up on a tool call long before that. While it waits, an app that asks for MCP progress
is told how far it has got. A command still running when the chat ends goes on: it leaves the app's Windows job.

It follows Civil 3D MCP's lead: tools named after the program (analyzer_*, as civil3d_*), each with a title and hints
for the app (only reads, asks first), and the suite's good practices sent with the rules when an app connects.

The same rules as the window, for the same reasons:

  - every field is checked first (actions.problems), and a long job doesn't start beside another (actions.clash);
  - a page that asks the person first (restore, compact, merge...) needs `confirmed: true`, which the AI may pass only
    after the person said yes. Without it nothing starts and the question comes back;
  - one long job at a time: two reads at once ran the 7 GB reference PC out of memory once.

Messages name the command line's words (`analyze.py update`, `--moved`); they are put in this connector's words
(analyzer_read_job "update", `moved` in values) before they reach the AI.

Adding it to Claude: the Claude app rewrites its own settings while it runs, so a change made while it's open would be
lost. `analyze.py claude` then leaves a small waiter behind that makes the change once the app has closed, and through
WMI when it runs inside the app (whose processes see a private copy of AppData, and end with it).

Only the standard library: it starts on a computer where the Python packages aren't installed yet, and says so.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import __version__, actions, readonly, tools

SERVER_NAME = "project-analyzer"
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
# The window's groups, and the tool that holds each one's pages.
# Each starts with analyzer_, as Civil 3D MCP's start with civil3d_: an app that shows every connector's tools in one
# list can't mix them up.
TOOLS_OF_GROUPS = {"This job": "analyzer_this_job", "Read a job": "analyzer_read_job", "Find things": "analyzer_find",
                   "Notes on the job": "analyzer_notes", "Reports and sharing": "analyzer_share",
                   "Keep it safe": "analyzer_keep_safe", "Set up": "analyzer_set_up"}
JOBS, TASK, PICK = "analyzer_jobs", "analyzer_task", "analyzer_pick"
WAIT_QUICK = 40        # seconds a quick command is waited for before it goes on in the background
WAIT_LONG = 4          # a long one: enough to catch one that can't start
WAIT_MOST = 50         # the longest an AI may ask to wait: AI apps end a tool call after a minute or so
MOST_TEXT = 60_000     # characters of output in one answer; analyzer_task pages through the rest
MOST_PICTURE = 4_000_000
LAST_LINES = 80        # of a long job's output, when nothing else is asked for

INSTRUCTIONS = """Project Analyzer reads everything in a civil-engineering job folder (drawings, PDFs, Office files, \
emails, survey data, photos) into one database per job on this computer, and works out the connections: people, \
document numbers, a timeline, versions, stories, checks worth a look. Civil 3D MCP and TBC MCP read the same database.

Every tool is a group of the Project Analyzer window's pages: pass `action` (the page), `job` (its name, from analyzer_jobs) \
and `values` (the page's fields, named as the tool's description lists them). What the person can do in the window, \
you can do here, with the same checks.

- The job folder is only ever read: nothing in it is changed.
- Start a read (analyzer_read_job "new-job", "read", "update", "knowledge", "outlook") only when the person asks for one. It \
takes minutes to hours and the computer works hard meanwhile; follow it with analyzer_task, and stop it with analyzer_task stop. \
One long job runs at a time.
- Pages marked "asks the person first" need their yes: ask them in your own words, and only then call again with \
confirmed: true.
- Facts, summaries and questions (the notes tool) record what a person or you checked, with where it came from. \
Good practices are for every job: keep a job's names, numbers and places out of them.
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
    if field.kind in ("lines", "folders"):
        return "a list of text" if field.kind == "lines" else "a list of folders"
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
    if field.kind in ("folder", "file", "savefile"):
        return {"folder": "a folder", "file": "a file's full path", "savefile": "the file to write"}[field.kind]
    if field.kind == "pick":
        return {"files": "a file's id or its path in the job", "questions": "a question's id",
                "rules": "a rule's text", "facts": "a fact's id"}[field.lookup] + f" ({PICK} lookup={field.lookup})"
    return "text" if field.kind == "text" else "text, several lines allowed"


def field_name(field: actions.Field) -> str:
    """A field's name in `values`: the option without its dashes ("not-a-copy"), or the plain value's name."""
    return field.key.lstrip("-")


def describe(action: actions.Action) -> str:
    """One page, for the tool's description: what it does and its fields."""
    marks = [mark for mark, holds in (("long: runs in the background", action.long),
                                      ("asks the person first", bool(action.confirm)),
                                      ("no job needed", action.job == "none")) if holds]
    lines = [f'- "{action.key}": {action.title}. {action.what}' + (f" ({'; '.join(marks)})" if marks else "")]
    for field in action.fields:
        details = [_kind_words(field)]
        if field.required:
            details.append("required")
        if field.default == "@job folder":
            details.append("default: the job's folder")
        elif field.default:
            details.append(f"default {field.default}")
        lines.append(f"    {field_name(field)} ({', '.join(details)}): {field.label}." + (f" {field.help}" if field.help else ""))
    return "\n".join(lines)


def tool_list() -> list[dict]:
    """Every tool, with its description and the shape of its arguments. The pages come from actions.ACTIONS."""
    tools_ = [{
        "name": JOBS, "title": "Jobs",
        "description": "The jobs on this computer: each one's name (pass it as `job` to the other tools), its job folder "
                       "and whether a read is going on. Also says when Project Analyzer isn't fully installed yet.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True}}]
    for group, name in TOOLS_OF_GROUPS.items():
        pages = [action for action in actions.ACTIONS if action.group == group]
        tools_.append({
            "name": name, "title": group,
            "description": f"The window's \"{group}\" pages. Pass action, job (when the page needs one) and values.\n\n"
                           + "\n".join(describe(action) for action in pages),
            "inputSchema": {"type": "object", "required": ["action"], "properties": {
                "action": {"type": "string", "enum": [action.key for action in pages]},
                "job": {"type": "string", "description": "The job's name, from `jobs`. Can be left out when there is "
                                                         "only one job."},
                "values": {"type": "object", "description": "The page's fields, by the names listed above."},
                "confirmed": {"type": "boolean", "description": "True only after the person said yes to the page's "
                                                                "question."},
                "wait": {"type": "number", "description": f"Seconds to wait for it to finish, at most {WAIT_MOST}. "
                                                          "What isn't done by then goes on as a task."}}},
            "annotations": {"readOnlyHint": False, "destructiveHint": any(a.confirm for a in pages),
                            "openWorldHint": False}})
    tools_.append({
        "name": TASK, "title": "Follow a task",
        "description": "Follow what was started here: without `task`, every task of this chat and the reads going on. "
                       "With `task`, how it's getting on, and its output from line `from_line` (the last lines when "
                       "left out). With `job` instead, the read another program started on that job (the window, a "
                       "scheduled read). `stop: true` stops it the way the window's Stop button does: a read finishes "
                       "the files in progress and loses nothing; `now: true` ends it at once, once a stop was asked "
                       f"more than {actions.STOP_NOW_AFTER} seconds earlier. Some jobs, like a backup, must finish.",
        "inputSchema": {"type": "object", "properties": {
            "task": {"type": "string"}, "job": {"type": "string"}, "from_line": {"type": "integer"},
            "stop": {"type": "boolean"}, "now": {"type": "boolean"},
            "wait": {"type": "number", "description": f"Seconds to wait for it to finish first, at most {WAIT_MOST}."}}},
        "annotations": {"readOnlyHint": False}})
    tools_.append({
        "name": PICK, "title": "Pick a file, question, rule or fact",
        "description": "What a page's Pick button offers, for the fields marked `pick`: the job's files, open "
                       "questions, current rules or facts that have all of `words`, as (value to pass, what it is).",
        "inputSchema": {"type": "object", "required": ["lookup"], "properties": {
            "lookup": {"type": "string", "enum": ["files", "questions", "rules", "facts"]},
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
_OPTION = re.compile(r"`?--([a-z][a-z-]*)(?: (?:[A-Z][A-Z-]+|<[^>]+>|N))?`?")


def ai_words(text: str) -> str:
    """A command's message in the connector's words: a command becomes its tool and page, an option its value's name.

    >>> ai_words("Run `analyze.py update --project X` to read what changed, or add --moved.")
    'Run analyzer_read_job "update" to read what changed, or add `moved` in values.'
    >>> ai_words("... 235 more (--limit N, or --csv FILE for all)")
    '... 235 more (`limit` in values, or `csv` in values for all)'
    """
    def page(match: re.Match) -> str:
        where = FIRST_PAGE.get((match.group(1), match.group(2)))
        return f'{where[0]} "{where[1]}"' if where else match.group(0)

    text = actions._NAMED_COMMAND.sub(page, text)
    return _OPTION.sub(lambda match: f"`{match.group(1)}` in values", text)


# --- one connector: the tasks of one chat --------------------------------------------------------------------------------


class Connector:
    """What one AI app's connection has started, and the answers to its tool calls."""

    def __init__(self, notify=None):
        self.tasks: dict[str, dict] = {}
        self.stop_asked: dict[str, float] = {}
        # MCP progress, as Civil 3D MCP sends it: notify(method, params), and the token of the call being answered,
        # when its app asked for progress.
        self.notify = notify
        self.progress_token = None

    # --- jobs ---

    def find_job(self, name: str | None) -> actions.Job:
        """The job called `name` (its name, its database's name, or the database file); the only job when there is one."""
        jobs = actions.list_jobs()
        if not name:
            if len(jobs) == 1:
                return jobs[0]
            if not jobs:
                raise ConnectorError(self._no_jobs())
            raise ConnectorError("Which job? Pass `job`, one of: " + ", ".join(job.name for job in jobs))
        wanted = name.strip().casefold()
        for job in jobs:
            if wanted in (job.name.casefold(), job.db.stem.casefold(), str(job.db).casefold()):
                return job
        if name.lower().endswith(".db") and Path(name).is_file():
            return actions.read_job(Path(name))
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
        """The long job this connection started that is still running."""
        return next((entry for entry in self.tasks.values() if entry["action"].long and entry["task"].running), None)

    def page(self, tool: str, args: dict) -> dict:
        """One of the group tools: check the page's fields as the window does, ask when it matters, start its command,
        and answer with its result, or with a task when it goes on."""
        key = args.get("action")
        action = actions.BY_KEY.get(key)
        if not action or TOOLS_OF_GROUPS.get(action.group) != tool:
            pages = [a.key for a in actions.ACTIONS if TOOLS_OF_GROUPS.get(a.group) == tool]
            raise ConnectorError(f"{tool} has no action {key!r}. Its actions: {', '.join(pages)}")
        job = self.find_job(args.get("job")) if action.job == "db" else None
        values = self._values(action, args.get("values") or {}, job)
        db = job.db if job else None
        wrong = actions.problems(action, values, db)
        if wrong:
            raise ConnectorError(ai_words(" ".join(wrong)))
        if action.long:
            going = self._long_one()
            if going:
                raise ConnectorError(f'Wait for "{going["action"].title}" (task {going["id"]}) to finish, or stop it, '
                                     "then try again: one long job runs at a time.")
            clash = actions.clash(action, actions.database_for(action, values, db))
            if clash:
                raise ConnectorError(clash)
        if action.confirm and args.get("confirmed") is not True:
            return {"text": f"Nothing was started. This asks the person first: \"{action.confirm}\" Ask them, and only "
                            "after their yes call again with confirmed: true.", "error": False}
        task = actions.Task(action.title, actions.command_line(action, actions.build_args(action, values, db)), action)
        try:
            task.start()
        except OSError as error:
            raise ConnectorError(f"It could not be started: {error}") from error
        task_id = f"t{len(self.tasks) + 1}"
        self.tasks[task_id] = {"id": task_id, "task": task, "action": action,
                               "db": actions.database_for(action, values, db), "started": time.strftime("%H:%M:%S")}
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
        """Every line a task's command has written so far."""
        try:
            data = task.log.read_bytes() if task.log else b""
        except OSError:
            return []
        return [line.rstrip("\r") for line in data.decode("utf-8", "replace").split("\n")]

    def _answer(self, task_id: str, wait: float, from_line: int | None = None) -> dict:
        """How task `task_id` stands after waiting up to `wait` seconds for it: its result once it has finished (and any
        picture it made), else how far it has got."""
        entry = self.tasks[task_id]
        task, action = entry["task"], entry["action"]
        end = time.time() + wait
        told = 0.0
        while task.running and time.time() < end:
            time.sleep(0.1)
            if self.notify and self.progress_token is not None and time.time() - told >= 2:
                told = time.time()
                self._tell_progress(task, action)
        lines = self._output(task)
        while lines and not lines[-1].strip():
            lines.pop()
        running = task.running
        if from_line is None:
            from_line = max(0, len(lines) - LAST_LINES) if (running or action.long) else 0
        shown, cut = lines[from_line:], ""
        text = "\n".join(shown)
        if len(text) > MOST_TEXT:
            kept = text[:MOST_TEXT].rsplit("\n", 1)[0]
            next_line = from_line + kept.count("\n") + 1
            text, cut = kept, f"\n(cut here: {len(lines) - next_line} more lines; {TASK} task={task_id} from_line={next_line})"
        head = f"Task {task_id}: {action.title}, started {entry['started']}."
        if running:
            progress = next((actions.progress_text(line)[1] for line in reversed(lines) if "progress:" in line), "")
            head += (f" Still running{': ' + progress if progress else ''}. Follow it with {TASK} task={task_id}; stop "
                     f"it with {TASK} task={task_id} stop=true.")
            if from_line:
                head += f" Lines {from_line + 1} to {len(lines)} of its output:"
            return {"text": ai_words(f"{head}\n\n{text}{cut}"), "error": False}
        result = actions.outcome(action, task.code or 0, lines)
        said = {"done": "Finished.", "note": f"Finished: {result.message}", "problem": f"PROBLEM: {result.message}"}
        head += f" {said[result.kind]}" + (" (stopped by hand)" if task.stopped_by_hand else "")
        if from_line:
            head += f" Lines {from_line + 1} to {len(lines)} of {len(lines)}:"
        answer = {"text": ai_words(f"{head}\n\n{text}{cut}".rstrip()), "error": result.kind == "problem",
                  "pictures": [line.strip() for line in lines if actions.picture_in(line)][:3]}
        return answer

    def _tell_progress(self, task: actions.Task, action: actions.Action) -> None:
        """Send the app how far a waited-for command has got: a read's share of files, else the seconds so far (MCP
        progress only ever goes up). A failed send is no reason to stop waiting."""
        fraction, words = next((actions.progress_text(line) for line in reversed(self._output(task)[-50:])
                                if "progress:" in line), (None, ""))
        seconds = time.time() - task.started
        params = {"progressToken": self.progress_token, "message": f"{action.title}: {words or 'running'}"}
        params.update({"progress": round(fraction * 100, 1), "total": 100} if fraction is not None else
                      {"progress": round(seconds)})
        try:
            self.notify("notifications/progress", params)
        except (OSError, ValueError):
            pass

    def task(self, args: dict) -> dict:
        """The `task` tool."""
        task_id, job_name = args.get("task"), args.get("job")
        if task_id:
            if task_id not in self.tasks:
                raise ConnectorError(f"There is no task {task_id!r} in this chat. Its tasks: "
                                     + (", ".join(self.tasks) or "none"))
            entry = self.tasks[task_id]
            if args.get("stop"):
                return {"text": self._stop(entry, args.get("now") is True), "error": False}
            wait = self._wait(args, entry["action"]) if args.get("wait") is not None else 0.0
            from_line = args.get("from_line")
            return self._answer(task_id, wait, int(from_line) if isinstance(from_line, (int, float)) else None)
        if job_name:
            job = self.find_job(job_name)
            if args.get("stop"):
                return {"text": self._ask_to_stop(job.db), "error": False}
            if not actions.job_running(job.db):
                return {"text": f"Nothing is reading {job.name} now. Its last message: "
                                + ai_words(" ".join(actions.latest_log(job.db)) or "none"), "error": False}
            lines = actions.latest_log(job.db, 8)
            progress = next((actions.progress_text(line)[1] for line in reversed(lines) if "progress:" in line), "")
            return {"text": ai_words(f"{job.name} is being read{': ' + progress if progress else ''}.\n\n"
                                     + "\n".join(lines)), "error": False}
        listed = [f"{entry['id']}: {entry['action'].title}, started {entry['started']}, "
                  + ("running" if entry["task"].running else f"ended (code {entry['task'].code})")
                  for entry in self.tasks.values()]
        going = [path.stem for path in actions.runs_going()]
        return {"text": ("Tasks of this chat:\n" + "\n".join(listed) if listed else "No tasks in this chat.")
                        + ("\nBeing read now: " + ", ".join(going) if going else ""), "error": False}

    def _ask_to_stop(self, db: Path | None) -> str:
        """Ask the read of the job in `db` to stop, as the window's Stop button does."""
        if not db or not actions.job_running(db):
            return "Nothing is reading that job now."
        stop = actions.BY_KEY["stop"]
        actions.Task("Stop", actions.command_line(stop, actions.build_args(stop, {}, db)), stop).start()
        self.stop_asked[str(db)] = time.time()
        return ("Asked the read to stop: it finishes the files in progress, within about a minute, and loses nothing. "
                "Starting it again goes on where it stopped.")

    def _stop(self, entry: dict, now: bool) -> str:
        """Stop a task of this chat the way its page says it stops."""
        task, action = entry["task"], entry["action"]
        if not task.running:
            return f"Task {entry['id']} has already ended."
        if action.stop == "wait":
            return f'"{action.title}" must finish: its work isn\'t safe to break off. It ends by itself.'
        if action.stop == "ask":
            asked = self.stop_asked.get(str(entry["db"]))
            if now:
                if not asked or time.time() - asked < actions.STOP_NOW_AFTER:
                    return (f"Ask it to stop first (stop: true); if it's still running {actions.STOP_NOW_AFTER} seconds "
                            "later, now: true ends it at once.")
                task.stop_now()
                return "Ended at once. What was read is kept; the files in progress are read again next time."
            if entry["db"] and actions.job_running(entry["db"]):
                return self._ask_to_stop(entry["db"])
        task.stop_now()
        return f'Stopped "{action.title}".'

    def pick(self, args: dict) -> dict:
        """The `pick` tool."""
        job = self.find_job(args.get("job"))
        lookup = args.get("lookup")
        if lookup not in ("files", "questions", "rules", "facts"):
            raise ConnectorError("lookup is one of files, questions, rules, facts.")
        limit = int(args.get("limit") or 100)
        rows = actions.pick_rows(job.db, lookup, str(args.get("words") or ""), max(1, min(limit, 1000)))
        return {"rows": [{"value": value, "shown": shown} for value, shown in rows]} if rows else \
            {"rows": [], "note": f"No {lookup} with those words."}

    # --- a tool call ---

    def call(self, name: str, args: dict, progress_token=None) -> dict:
        """Answer one tool call as MCP's `tools/call` result: text, and any picture a page made."""
        self.progress_token = progress_token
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
        content = [{"type": "text", "text": answer["text"]}]
        for picture in answer.get("pictures") or []:
            try:
                data = Path(picture).read_bytes()
            except OSError:
                continue
            if len(data) <= MOST_PICTURE:
                content.append({"type": "image", "mimeType": "image/png", "data": base64.b64encode(data).decode("ascii")})
        return {"content": content, "isError": answer["error"]}


# --- MCP on stdin and stdout ---------------------------------------------------------------------------------------------


class RpcError(Exception):
    """A request MCP doesn't allow: an unknown method (-32601) or a malformed one (-32602)."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def handle(connector: Connector, message: dict) -> dict | None:
    """The result of one MCP request; None for a notification, which gets no answer."""
    method, params = message.get("method"), message.get("params") or {}
    if message.get("id") is None:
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
        return connector.call(params["name"], args, meta.get("progressToken"))
    if method in ("resources/list", "prompts/list"):
        return {method.split("/")[0]: []}
    raise RpcError(-32601, f"Method not found: {method}")


def serve(stdin=None, stdout=None) -> int:
    """Answer MCP messages, one JSON object per line, until stdin closes. Tool calls are answered one at a time on a
    thread of their own, so a ping is answered while a command is being waited for."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    try:   # UTF-8 both ways, and "\n" line ends, whatever Windows' code page
        stdin.reconfigure(encoding="utf-8")
        stdout.reconfigure(encoding="utf-8", newline="\n")
    except (AttributeError, ValueError):
        pass   # a test's stand-in streams are used as they are
    lock = threading.Lock()

    def send(message: dict) -> None:
        with lock:
            stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
            stdout.flush()

    connector = Connector(notify=lambda method, params: send({"jsonrpc": "2.0", "method": method, "params": params}))

    def respond(message: dict) -> None:
        try:
            result = handle(connector, message)
            if message.get("id") is not None:
                send({"jsonrpc": "2.0", "id": message["id"], "result": result})
        except RpcError as error:
            send({"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": error.code, "message": str(error)}})
        except Exception as error:  # noqa: BLE001 - one bad request mustn't end the connector
            send({"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": -32603, "message": str(error)}})

    calls: queue.Queue = queue.Queue()

    def work() -> None:
        while (message := calls.get()) is not None:
            respond(message)

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        if not isinstance(message, dict):
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: one JSON object"}})
        elif message.get("method") == "tools/call":
            calls.put(message)
        else:
            respond(message)
    calls.put(None)
    worker.join()
    return 0


# --- adding it to Claude -------------------------------------------------------------------------------------------------

# The waiter's record of the change wanted, what it did, and which waiter is waiting.
CHANGE_FILE = actions.SETTINGS_FOLDER / "claude-change.json"
CHANGE_LOG = actions.SETTINGS_FOLDER / "claude-change.log"
PID_FILE = actions.SETTINGS_FOLDER / "claude-change.pid"
WAIT_FOR_CLAUDE_DAYS = 3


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
    """True while the Claude app or Claude Code runs: both rewrite their settings, so a change now would be lost."""
    done = subprocess.run(["tasklist", "/FI", "IMAGENAME eq claude.exe", "/FO", "CSV", "/NH"], capture_output=True,
                          text=True, creationflags=actions.NO_WINDOW)
    return "claude.exe" in done.stdout.lower()


def _write(path: Path, data: dict) -> None:
    """Write a settings file whole: to a new file first, then in its place, so a crash leaves the old one."""
    fresh = path.with_name(path.name + ".project-analyzer.tmp")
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


def change_claude(remove: bool = False, desktop: list[Path] | None = None, code: Path | None = None) -> list[str]:
    """Add the connector to (or take it from) every Claude settings file there is; what was done, one line each.
    Only its own entry is touched, and each file is backed up first. A file that isn't valid JSON is left alone. Claude
    Code's file is changed only where Claude Code is installed (its file exists)."""
    desktop = desktop_config_files() if desktop is None else desktop
    code = code_config_file() if code is None else code
    said = []
    targets = [(path, "the Claude app", entry()) for path in desktop]
    if code.is_file():
        targets.append((code, "Claude Code", {"type": "stdio", **entry(), "env": {}}))
    if not targets:
        return ["Neither the Claude app nor Claude Code was found on this computer. Install one, open it once, and run "
                "this again."]
    for path, what, wanted in targets:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig") or "{}") if path.is_file() else {}
        except (OSError, ValueError) as error:
            said.append(f"Left {path} alone: it can't be read as settings ({error}).")
            continue
        servers = data.get("mcpServers") if isinstance(data.get("mcpServers"), dict) else {}
        if remove:
            if SERVER_NAME not in servers:
                said.append(f"{what}: it wasn't there ({path}).")
                continue
            del servers[SERVER_NAME]
        elif servers.get(SERVER_NAME) == wanted:
            said.append(f"{what}: already there ({path}).")
            continue
        else:
            servers[SERVER_NAME] = wanted
        data["mcpServers"] = servers
        if path.is_file():
            (path.with_name(path.name + ".before-project-analyzer.bak")).write_bytes(path.read_bytes())
        _write(path, data)
        said.append(f"{what}: {'taken away' if remove else 'added'} ({path}).")
    return said


def change_when_closed(remove: bool) -> str:
    """Make the change once Claude has closed, by a waiter of its own (wait_and_change). From inside the Claude app
    the waiter is started through WMI: a process of the app sees a private copy of AppData and ends when the app does.
    The wish goes on the waiter's command line, since a file written from in here would be in that private copy.
    Returns what to tell the person."""
    quiet = actions.console_python().with_name("pythonw.exe")
    command = [str(quiet if quiet.exists() else actions.console_python()), "-m", "analyzer.connector",
               "--when-claude-closes", "remove" if remove else "add"]
    if tools.private_view():
        line = subprocess.list2cmdline(command).replace("'", "''")
        script = (f"Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments "
                  f"@{{CommandLine='{line}'; CurrentDirectory='{str(actions.REPO).replace(chr(39), chr(39) * 2)}'}}")
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                       creationflags=actions.NO_WINDOW)
    else:
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(command, cwd=actions.REPO, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=flags)
    return ("The Claude app is open, and it rewrites its settings while it runs, so the change would be lost now. It "
            f"is made as soon as Claude is closed (every window of it, and Claude Code): {CHANGE_LOG} says when.")


def _note(text: str) -> None:
    """A line in the waiter's log."""
    try:
        with open(CHANGE_LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass


def wait_and_change(wish: str) -> int:
    """The waiter: note `wish` ("add" or "remove") in CHANGE_FILE, wait for Claude to close, then make the newest wish
    noted there, so asking to add and then to take away ends with it taken away. A second waiter notes its wish and
    leaves the rest to the first."""
    actions.SETTINGS_FOLDER.mkdir(parents=True, exist_ok=True)
    CHANGE_FILE.write_text(json.dumps({"remove": wish == "remove", "asked": time.strftime("%Y-%m-%d %H:%M:%S")}),
                           encoding="utf-8")
    try:
        held = int(PID_FILE.read_text(encoding="ascii"))
    except (OSError, ValueError):
        held = 0
    if held and held != os.getpid() and readonly._alive(held):
        _note(f"Noted: {wish}. The waiter already running makes the change.")
        return 0
    PID_FILE.write_text(str(os.getpid()), encoding="ascii")
    try:
        _note("Waiting for Claude to close.")
        end = time.time() + WAIT_FOR_CLAUDE_DAYS * 86400
        while claude_open():
            if time.time() > end:
                _note(f"Gave up: Claude stayed open for {WAIT_FOR_CLAUDE_DAYS} days.")
                return 1
            time.sleep(5)
        time.sleep(3)   # its last process may still be saving its settings
        try:
            wanted = json.loads(CHANGE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            wanted = {"remove": False}
        for line in change_claude(bool(wanted.get("remove"))):
            _note(line)
        CHANGE_FILE.unlink(missing_ok=True)
        return 0
    finally:
        PID_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--when-claude-closes"] and sys.argv[2:] in (["add"], ["remove"]):
        sys.exit(wait_and_change(sys.argv[2]))
    sys.exit(serve())
