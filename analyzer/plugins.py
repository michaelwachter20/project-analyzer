"""Plug-ins: programs of their own that add pages to Project Analyzer, its window, control.py and Claude's connector.

A plug-in is a folder holding a `plugin.json`:

    {"name": "outlook-classic-reader", "title": "Outlook Classic Reader", "version": "0.1.0",
     "description": "...", "analyzer": ">=0.3.3",
     "python": ".venv/Scripts/python.exe",            its own Python, with its own packages
     "requirements": "requirements.txt",              what that Python needs (or a pyproject.toml beside it)
     "pages": [{"key": "outlook-reader-whoami", "title": "Who's signed in to Outlook", "what": "...",
                "module": "outlook_reader_mcp.pages", "command": "whoami", "job": "none",
                "fields": [{"option": "--folder", "label": "The folder", "kind": "text"}]}],
     "mcp_server": {"name": "outlook-classic-reader", "module": "outlook_reader_mcp"},
     "mail_source": {"module": "outlook_reader_mcp.export"}}

Installed plug-ins are listed in `plug-ins\\plugins.json` in Project Analyzer's settings folder (%LOCALAPPDATA%\\Project
Analyzer): outside the program's folder, so unzipping a new release keeps them, and outside every job. Each is a copy
in `plug-ins\\<name>`, or a developer's own checkout, linked where it is (`--link`).

Optional keys: "section" (a section of its own in the window's list, shown above "Plug-ins": its pages go there unless
a page names one of the window's groups, `"group": "Outlook"`), a field of kind "ticks" with "choices_from" (a tick box
for each thing the plug-in's own command lists now, `"choices_from": "engines --names"`: the PDF engines installed on
this computer; fetch_choices) and "suggest_from" with "suggest_button" (a button that ticks what another of its
commands suggests: "Check this computer"; fetch_suggestion), a page's "confirm" (a question the window asks first)
and "ai_confirm" (one only an AI must have the person answer: a download the person ticked in the window themselves), and in "mcp_server" "job_folders_env" (the variable
its connector gets the job list of linked Outlook folders in).

Its pages are `actions.Action`s in the "Plug-ins" group (or its section), run as `<its Python> -m <module> <command>
[options]`, each in a process of its own (actions.Task), with the window's checks and questions: a plug-in that fails can't take the
window down. They never join `actions.ACTIONS`, which is the contract with analyze.py and kb.py that the self-test
holds to exactly: `all_actions()` and `by_key()` give both.

Saying how far: a long page ("long": true) can tell the bar at the bottom of the window what it's doing with lines of
its own, `status: 42% reading: 5 of 19 engines done, about 30 minutes left` (the bar at 42 %, the words beside it) or
`status: copying the PDF` (no way to tell how far: the bar moves). They're only for the bar: the results and the
outcome never show them. Print them flushed, every few seconds at most.

A plug-in that can't be loaded (a damaged manifest, a page whose key another already uses, a newer analyzer needed)
is listed with what's wrong and adds nothing; it never stops the window or the connector starting.

Its own packages go into its own Python, never the analyzer's: Outlook's pywin32 isn't something every user needs.
Setting that Python up downloads packages, so the window and `analyze.py plugins install` ask first.

Standard library only, like actions.py: plug-ins are listed before the analyzer's own packages are installed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__, actions

GROUP = "Plug-ins"
MANIFEST = "plugin.json"
REGISTRY = "plugins.json"
READER_LIST = "outlook-reader-folders.json"   # the job list in the shared folder (outlook.write_reader_list)
NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,39}$")
ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]{1,63}$")
SECTION = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ]{1,29}$")
KEY = re.compile(r"[a-z0-9][a-z0-9-]{1,59}$")
MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
KINDS = {"text", "long", "number", "decimal", "time", "tick", "choice", "ticks", "lines", "words", "folder", "folders",
         "file", "files", "savefile"}
WORD = re.compile(r"-{0,2}[a-z0-9][a-z0-9-]*$")      # a word of a command that lists a field's choices
# Never copied with a plug-in: its own Python is set up afresh, and a checkout's history isn't the plug-in.
NOT_COPIED = (".git", ".venv", "venv", "__pycache__", "*.pyc", ".pytest_cache", "build", "dist", "*.egg-info")


class PluginError(Exception):
    """A plug-in that can't be installed or loaded, in plain words."""


@dataclass(frozen=True)
class Plugin:
    """One installed plug-in, as its manifest says. `problem` is why it adds nothing ("" when it's fine)."""

    name: str
    title: str
    version: str
    description: str
    folder: Path
    enabled: bool = True
    linked: bool = False
    python: Path | None = None
    requirements: str = ""
    pages: tuple[actions.Action, ...] = ()
    mcp_server: dict = field(default_factory=dict)
    mail_source: dict = field(default_factory=dict)
    section: str = ""          # a section of its own in the window's list, where its pages go unless they name another
    problem: str = ""

    @property
    def ready(self) -> bool:
        """Its own Python is there and its packages were installed (or it isn't known that they weren't)."""
        return bool(self.python and self.python.is_file() and not unfinished_mark(self).exists())


def unfinished_mark(plugin: Plugin) -> Path:
    """The file beside a plug-in's own Python while its packages aren't all installed: made by `plugins setup`, removed
    when that ends well. Without it a set-up that failed halfway (no internet) looked finished, and its pages stopped
    with an error."""
    return plugin.python.parent / "setup-unfinished.txt"


def folder() -> Path:
    """Where plug-ins live: the settings folder's `plug-ins` (it follows PROJECT_ANALYZER_SETTINGS, as the tests do)."""
    return actions.SETTINGS_FOLDER / "plug-ins"


def registry() -> list[dict]:
    """The installed plug-ins: [{name, folder, enabled, linked}]; [] when there are none or the file can't be read."""
    try:
        data = json.loads((folder() / REGISTRY).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = data.get("installed") if isinstance(data, dict) else None
    return [e for e in entries if isinstance(e, dict) and isinstance(e.get("name"), str)] if isinstance(entries, list) \
        else []


def save_registry(entries: list[dict]) -> None:
    """Write the list of installed plug-ins whole: a new file first, then in its place."""
    folder().mkdir(parents=True, exist_ok=True)
    fresh = folder() / (REGISTRY + ".new")
    fresh.write_text(json.dumps({"installed": entries}, indent=2) + "\n", encoding="utf-8")
    os.replace(fresh, folder() / REGISTRY)


def version_ok(needed: str, have: str = __version__) -> bool:
    """Whether this analyzer is new enough for a plug-in: `needed` is ">=X.Y.Z" or empty.

    >>> version_ok(">=0.3.3", "0.3.3"), version_ok(">=0.4", "0.3.10"), version_ok("", "0.1")
    (True, False, True)
    """
    match = re.fullmatch(r"\s*>=\s*(\d+(?:\.\d+)*)\s*", needed or "")
    if not needed:
        return True
    if not match:
        return False

    def parts(text: str) -> list[int]:
        """The first four numbers of a version, padded with zeros, for comparing ("0.3" -> [0, 3, 0, 0, ...])."""
        return [int(p) for p in re.findall(r"\d+", text)][:4] + [0] * 4

    return parts(have)[:4] >= parts(match.group(1))[:4]


def read_manifest(where: Path) -> dict:
    """A plug-in folder's manifest, checked: what must be there is, of the right kind. Raises PluginError."""
    path = Path(where) / MANIFEST
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as error:
        raise PluginError(f"There is no {MANIFEST} in {where}: it isn't a plug-in's folder.") from error
    except ValueError as error:
        raise PluginError(f"{path} can't be read ({error}).") from error
    if not isinstance(data, dict):
        raise PluginError(f"{path} isn't laid out as a plug-in's manifest.")
    name = data.get("name")
    if not isinstance(name, str) or not NAME.match(name):
        raise PluginError(f"{path}: its name must be lowercase letters, digits and dashes ({name!r}).")
    for key in ("title", "version"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise PluginError(f"{path}: it needs a {key}.")
    if not version_ok(str(data.get("analyzer") or "")):
        raise PluginError(f"{data['title']} needs Project Analyzer {data.get('analyzer')}; this is {__version__}. "
                          "Update Project Analyzer first.")
    # An older PDF Crosscheck's "pdf_reader" is left alone: nothing reads a job through a plug-in's PDF reader now.
    for part in ("mcp_server", "mail_source"):
        value = data.get(part)
        if value is not None and (not isinstance(value, dict) or not MODULE.match(str(value.get("module", "")))):
            raise PluginError(f"{path}: its {part} needs a module name.")
    if data.get("mcp_server") and not NAME.match(str(data["mcp_server"].get("name", ""))):
        raise PluginError(f"{path}: its MCP server needs a name of lowercase letters, digits and dashes.")
    if data.get("mcp_server") and "job_folders_env" in data["mcp_server"] \
            and not ENV_NAME.match(str(data["mcp_server"]["job_folders_env"])):
        raise PluginError(f"{path}: its MCP server's job_folders_env is an environment variable's name.")
    section = data.get("section")
    if section is not None and (not isinstance(section, str) or not SECTION.match(section)
                                or section.strip().lower() in {g.lower() for g in actions.GROUPS}):
        raise PluginError(f"{path}: its section is a name of its own, 2 to 30 letters, digits and spaces, not one of "
                          f"the window's ({section!r}).")
    if not isinstance(data.get("pages", []), list):
        raise PluginError(f"{path}: its pages are a list.")
    return data


def _field(raw: dict, where: str) -> actions.Field:
    """One field of a plug-in page, as the window's own are. Raises PluginError."""
    if not isinstance(raw, dict):
        raise PluginError(f"{where}: a field is an object.")
    option, name, kind = str(raw.get("option", "")), str(raw.get("name", "")), str(raw.get("kind", "text"))
    if option and not re.fullmatch(r"--[a-z][a-z0-9-]*", option):
        raise PluginError(f"{where}: option {option!r} must look like --name.")
    if not option and not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise PluginError(f"{where}: a field without an option needs a name.")
    if kind not in KINDS:
        raise PluginError(f"{where}: unknown kind {kind!r}.")
    choices = raw.get("choices") or ()
    choices_from = tuple(str(raw.get("choices_from") or "").split())
    suggest_from = tuple(str(raw.get("suggest_from") or "").split())
    for key, words in (("choices_from", choices_from), ("suggest_from", suggest_from)):
        if words and (kind != "ticks" or not all(WORD.match(w) for w in words)):
            raise PluginError(f"{where}: {key} is for a ticks field, and is its command's words, like "
                              "\"engines --names\".")
    if kind == "ticks" and not option:
        raise PluginError(f"{where}: a ticks field needs an option.")
    return actions.Field(option, str(raw.get("label") or option or name), kind, help=str(raw.get("help", "")),
                         required=bool(raw.get("required")), default=str(raw.get("default", "")),
                         choices=tuple(str(c) for c in choices), more=bool(raw.get("more")), name=name,
                         choices_from=choices_from, suggest_from=suggest_from,
                         suggest_button=str(raw.get("suggest_button") or "Suggest") if suggest_from else "")


def _ask(action: actions.Action, words: tuple[str, ...], timeout: float):
    """What a plug-in's command answers as JSON on its last line, run in the plug-in's own Python. Raises
    PluginError."""
    if not action.program or not Path(action.program[0]).is_file():
        raise PluginError("the plug-in isn't set up yet")
    try:
        done = subprocess.run([*action.program, *words], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
                              creationflags=actions.NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PluginError(f"it couldn't be asked ({type(error).__name__})") from error
    lines = done.stdout.strip().splitlines()
    try:
        if done.returncode == 0 and lines:
            return json.loads(lines[-1])
    except ValueError:
        pass
    said = (done.stderr or done.stdout).strip().splitlines()
    raise PluginError(f"its answer couldn't be read ({said[-1][:160] if said else 'it said nothing'})")


def fetch_choices(action: actions.Action, field: actions.Field,
                  timeout: float = 120) -> tuple[list[tuple[str, str, bool]], str]:
    """A field's choices as ([(value, what the page calls it, ticked at first)], a note to show under them): its own
    `choices`, all ticked, or for one with `choices_from` what the plug-in's command says now. The command writes
    JSON as its last line: a list of values or of [value, label] pairs, or `{"choices": [{"value", "label", "on"}],
    "note": ...}` (`engines --names`: the AI model, PaddleOCR-VL, not ticked at first, with a * and the note saying
    what it means). It may take a while (the PDF plug-in asks each engine's own Python), so the window asks on a
    thread. Raises PluginError."""
    if not field.choices_from:
        return [(c, c, True) for c in field.choices], ""
    answer = _ask(action, field.choices_from, timeout)
    listed, note = (answer.get("choices"), str(answer.get("note") or "")) if isinstance(answer, dict) else (answer, "")
    if not isinstance(listed, list):
        raise PluginError("its list couldn't be read (it isn't a list)")
    found = []
    for item in listed:
        if isinstance(item, dict):
            value, label, on = item.get("value"), item.get("label") or item.get("value"), item.get("on", True)
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            value, label, on = item[0], item[1], True
        else:
            value, label, on = item, item, True
        if isinstance(value, str) and WORD.match(value):
            found.append((value, str(label), on is not False))
    return found, note


def fetch_suggestion(action: actions.Action, field: actions.Field, timeout: float = 120) -> tuple[list[str], str]:
    """Which of a ticks field's boxes to tick, and why, as the plug-in's `suggest_from` command says now: JSON
    `{"tick": [...], "note": "6.8 GB of memory ...: 22 of 23 ticked. Left out: ..."}` (`engines --suggest`, behind
    "Check this computer"). Raises PluginError."""
    answer = _ask(action, field.suggest_from, timeout)
    if not isinstance(answer, dict) or not isinstance(answer.get("tick"), list):
        raise PluginError("its answer couldn't be read (no list of what to tick)")
    return [str(v) for v in answer["tick"]], str(answer.get("note") or "")


def _page(raw: dict, plugin: str, python: Path, where: str, section: str = "") -> actions.Action:
    """One page of a plug-in, as an Action run in the plug-in's own Python. It goes under the group it names (one of
    the window's, or the plug-in's own `section`), else the plug-in's section, else "Plug-ins". Raises PluginError."""
    if not isinstance(raw, dict):
        raise PluginError(f"{where}: a page is an object.")
    key = str(raw.get("key", ""))
    if not KEY.match(key):
        raise PluginError(f"{where}: page key {key!r} must be lowercase letters, digits and dashes.")
    module, command = str(raw.get("module", "")), str(raw.get("command", ""))
    if not MODULE.match(module) or not re.fullmatch(r"[a-z][a-z0-9-]*", command):
        raise PluginError(f"{where}: page {key} needs a module and a command.")
    job = str(raw.get("job", "none"))
    stop = str(raw.get("stop", "kill"))
    if job not in ("db", "none") or stop not in ("ask", "kill", "wait"):
        raise PluginError(f"{where}: page {key}: job is db or none, stop is ask, kill or wait.")
    fields = tuple(_field(f, f"{where}: page {key}") for f in raw.get("fields") or ())
    group = str(raw.get("group") or section or GROUP)
    if group not in actions.GROUPS and group != section:
        raise PluginError(f"{where}: its group {group!r} isn't one of the window's ({', '.join(actions.GROUPS)}) or "
                          "the plug-in's own section.")
    return actions.Action(key, group, str(raw.get("title") or key), str(raw.get("what", "")), f"plugin:{plugin}",
                          command, fields, job=job, long=bool(raw.get("long")), stop=stop,
                          confirm=str(raw.get("confirm", "")), ai_confirm=str(raw.get("ai_confirm", "")),
                          button=str(raw.get("button") or "Start"),
                          program=(str(python), "-m", module))


def load(entry: dict, taken: set[str] | None = None) -> Plugin:
    """The plug-in a registry entry names. Never raises: what's wrong goes in `problem`, and it then adds no pages.
    `taken` holds the page keys already used (the analyzer's own, earlier plug-ins'); it is filled in here."""
    taken = set(actions.BY_KEY) if taken is None else taken
    where = Path(str(entry.get("folder", "")))
    base = Plugin(str(entry.get("name")), str(entry.get("name")), "?", "", where, bool(entry.get("enabled", True)),
                  bool(entry.get("linked")))
    try:
        data = read_manifest(where)
        if data["name"] != base.name:
            raise PluginError(f"{where} now holds {data['name']!r}, not {base.name!r}.")
        python = (where / str(data.get("python") or ".venv/Scripts/python.exe")).resolve()
        pages = []
        for raw in data.get("pages") or []:
            page = _page(raw, base.name, python, f"{where / MANIFEST}", str(data.get("section") or ""))
            if page.key in taken:
                raise PluginError(f"its page {page.key!r} has the same key as another page.")
            taken.add(page.key)
            pages.append(page)
    except PluginError as error:
        return Plugin(base.name, base.name, "?", "", where, base.enabled, base.linked, problem=str(error))
    return Plugin(base.name, data["title"], data["version"], str(data.get("description", "")), where, base.enabled,
                  base.linked, python, str(data.get("requirements", "")), tuple(pages),
                  dict(data.get("mcp_server") or {}), dict(data.get("mail_source") or {}),
                  section=str(data.get("section") or ""))


def installed() -> list[Plugin]:
    """Every installed plug-in, in the order installed, each loaded (or with its problem)."""
    taken = set(actions.BY_KEY)
    return [load(entry, taken) for entry in registry()]


def plugin_actions() -> tuple[actions.Action, ...]:
    """The pages of every plug-in that is on and loads."""
    return tuple(page for plugin in installed() if plugin.enabled and not plugin.problem for page in plugin.pages)


def all_groups() -> tuple[str, ...]:
    """The window's sections, top to bottom: its own, then each plug-in's own section (a plug-in that is on and loads,
    in the order installed), then "Plug-ins" last."""
    own = tuple(g for g in actions.GROUPS if g != GROUP)
    added = []
    for plugin in installed():
        if plugin.enabled and not plugin.problem and plugin.section and plugin.section not in added:
            added.append(plugin.section)
    return own + tuple(added) + (GROUP,)


def all_actions() -> tuple[actions.Action, ...]:
    """The analyzer's own pages, then the plug-ins'."""
    return actions.ACTIONS + plugin_actions()


def by_key(key: str) -> actions.Action | None:
    """A page by its key: the analyzer's own first, then the plug-ins'."""
    return actions.BY_KEY.get(key) or next((a for a in plugin_actions() if a.key == key), None)


def find(name: str) -> Plugin:
    """An installed plug-in by its name (or its title). Raises PluginError."""
    wanted = name.strip().casefold()
    for plugin in installed():
        if wanted in (plugin.name.casefold(), plugin.title.casefold()):
            return plugin
    names = ", ".join(p.name for p in installed()) or "none"
    raise PluginError(f"No plug-in called {name!r} is installed. Installed: {names}.")


def with_capability(capability: str) -> Plugin | None:
    """The first plug-in that is on, loads, is set up, and offers `capability` ("mail_source", "mcp_server")."""
    return next((p for p in installed() if p.enabled and not p.problem and p.ready and getattr(p, capability)), None)


# --- installing ---------------------------------------------------------------------------------------------------------


def install(source: Path, link: bool = False) -> Plugin:
    """Install the plug-in in `source`: copied into the plug-ins folder (a newer copy replaces the old one, whose
    folder goes to the Recycle Bin), or with `link` used where it is (a developer's checkout). Its Python isn't set up
    here: that downloads packages, so it's asked for separately (setup_commands). Returns it. Raises PluginError."""
    source = Path(source).resolve()
    data = read_manifest(source)
    entries = [e for e in registry() if e.get("name") != data["name"]]
    if link:
        target = source
    else:
        target = folder() / data["name"]
        if target.resolve() != source:
            if target.exists():
                to_recycle_bin(target)
            shutil.copytree(source, target, ignore=shutil.ignore_patterns(*NOT_COPIED))
    entries.append({"name": data["name"], "folder": str(target), "enabled": True, "linked": link})
    save_registry(entries)
    return find(data["name"])


def remove(name: str) -> Plugin:
    """Take a plug-in away: its copy goes to the Recycle Bin; a linked checkout is only forgotten. Returns what it
    was. Raises PluginError."""
    plugin = find(name)
    if not plugin.linked and plugin.folder.exists() and plugin.folder.resolve().parent == folder().resolve():
        to_recycle_bin(plugin.folder)
    save_registry([e for e in registry() if e.get("name") != plugin.name])
    return plugin


def set_enabled(name: str, on: bool) -> Plugin:
    """Turn a plug-in on or off: off, its pages and tools go, and nothing of it runs. Raises PluginError."""
    plugin = find(name)
    save_registry([dict(e, enabled=on) if e.get("name") == plugin.name else e for e in registry()])
    return find(plugin.name)


def setup_commands(plugin: Plugin) -> list[list[str]]:
    """What sets up a plug-in's own Python: a venv where its manifest says, then pip (from pypi.org) installing what
    it needs: the plug-in itself with its dependencies when it has a pyproject.toml, else its requirements file. Each
    is run with the plug-in's folder as the working folder."""
    if not plugin.python:
        return []
    venv = plugin.python.parent.parent
    commands = [] if plugin.python.is_file() else [[str(actions.console_python()), "-m", "venv", str(venv)]]
    wants = ["-e", "."] if (plugin.folder / "pyproject.toml").is_file() else \
        ["-r", plugin.requirements] if plugin.requirements and (plugin.folder / plugin.requirements).is_file() else []
    if wants:
        commands.append([str(plugin.python), "-m", "pip", "install", "--disable-pip-version-check", *wants])
    return commands


def packages_wanted(plugin: Plugin) -> list[str]:
    """The packages setting a plug-in up installs, as its files name them (for the question asked before)."""
    names: list[str] = []
    pyproject = plugin.folder / "pyproject.toml"
    if pyproject.is_file():
        text = pyproject.read_text(encoding="utf-8", errors="replace")
        block = re.search(r"(?ms)^dependencies\s*=\s*\[(.*?)\]", text)
        names += re.findall(r"[\"']([^\"']+)[\"']", block.group(1)) if block else []
    elif plugin.requirements and (plugin.folder / plugin.requirements).is_file():
        names += [line.strip() for line in (plugin.folder / plugin.requirements).read_text(
            encoding="utf-8", errors="replace").splitlines() if line.strip() and not line.lstrip().startswith("#")]
    return names


def to_recycle_bin(path: Path) -> None:
    """Send a folder to the Recycle Bin (it can be got back), through Windows' own file operations."""
    script = ("Add-Type -AssemblyName Microsoft.VisualBasic; [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory("
              f"'{str(path).replace(chr(39), chr(39) * 2)}', 'OnlyErrorDialogs', 'SendToRecycleBin')")
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                          text=True, creationflags=actions.NO_WINDOW)
    if done.returncode != 0 or Path(path).exists():
        raise PluginError(f"{path} couldn't be sent to the Recycle Bin: {(done.stderr or done.stdout).strip()[:200]}")


def mcp_entry(plugin: Plugin) -> dict:
    """How Claude starts a plug-in's MCP server: its own Python and module, with the Windows settings some AI apps
    leave out of a connector's environment (Python's sockets and COM can fail to start without them).

    A server whose manifest names `job_folders_env` (the Outlook reader: OUTLOOK_READER_FOLDERS_FILE) is given the
    path of the job list in that variable: the Outlook folders the person linked to jobs
    (outlook.write_reader_list), so Claude reads only what the person said belongs to a job."""
    env = {name: os.environ[name] for name in ("SystemRoot", "COMSPEC", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                                               "TEMP", "TMP") if os.environ.get(name)}
    if plugin.mcp_server.get("job_folders_env"):
        from .projectdb import shared_root   # here, not at the top: this module is standard library only

        env[str(plugin.mcp_server["job_folders_env"])] = str(shared_root() / READER_LIST)
    return {"command": str(plugin.python), "args": ["-m", plugin.mcp_server["module"]], "env": env}
