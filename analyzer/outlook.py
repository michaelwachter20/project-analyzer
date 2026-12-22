"""Emails from Outlook folders, read into the jobs' databases without keeping any file (`analyze.py outlook`).

Two ways in, both into the same place:

1. **Matched folders, read from Outlook itself.** You file each job's mail into an Outlook folder of its own (moving
   it there from the inbox is yours to do), link the folder to the job once, and from then on the analyzer reads what's
   new in every linked folder, for every job:

       python analyze.py outlook --project "Elm Street Drainage" --link "Inbox/Projects/1234 Elm St"
       python analyze.py outlook --sync --all-jobs

   Outlook is read by the Outlook Classic Reader plug-in (`mail_source`, plugins.py), strictly read-only, and only
   while Outlook is open: its messages arrive as JSON lines over a pipe (sync_folder), nothing is written to disk,
   and nothing in Outlook changes. What's new is decided by Message-ID, not by date: the reader is given the
   Message-IDs the job has and sends the rest, so mail filed into the folder late is read, and a message that couldn't
   be stored comes again. `analyze.py update` reads the job's linked folders too, when Outlook is open.
   A folder in a mailbox other than the default one is written with it: "//robin@example.com/Inbox/Projects".

2. **A drop folder, the bulk first import.** Messages saved out of Outlook (dragged as .msg, or .eml) into a temporary
   folder outside the job folder:

       python analyze.py outlook --project "Elm Street Drainage" --folder "Inbox/Projects/1234 Elm St" DROP

   Once a message is stored and committed, its file in DROP is deleted (it was temporary). A message that can't be
   read is left in DROP and reported, so nothing is lost silently.

Each Outlook folder belongs to one job (meta outlook_folders): linking or the first import links it, a folder linked
to another job is refused (link_folder). `--list` shows a job's folders (with `--all-jobs`, every job's), `--unlink
FOLDER` drops one (its emails stay).

Subfolders are the job's parts
------------------------------
People sort a job's mail into subfolders by what it is about ("1234 Elm St/Crew data", ".../Main job",
".../Survey requests"). A linked folder covers its subfolders, those there now and those made later: each reading asks
Outlook for its folder tree (the reader's `folders`) and reads every folder inside the linked one (sync_linked), each
into its own mailbox row, so a subfolder made next month is read without linking anything again. Each subfolder is a
*part* of the job, named by its path inside the linked folder ("Crew data", "Survey requests/2026"; props
outlook.linked and outlook.part on its row); `--only-this-folder` links a folder without its subfolders (meta
outlook_folders_alone).

- A message moved from one subfolder to another in Outlook moves part in the job: the reader says where each message
  already had is now ({"seen", "folder"}), and the email's prop outlook.folder follows it (its stored text, which names
  the folder it was first read from, stays as it was).
- job_parts sums each part up: how many emails, from when to when, who writes most, and the documents it is about
  (the RFIs, change orders, sheets the connections found in its emails), shown by `--list` and in REPORT.md.
- One folder still goes with one job, subfolders included: a folder inside another job's linked folder, or one with
  another job's folder inside it, is refused; linking a folder of this job's that holds folders it already has linked
  takes them in.

What happens to the messages
----------------------------
- The Outlook folder is one top-level `files` row of kind "mailbox" whose path is projectdb.OUTLOOK_PREFIX + the
  folder ("<outlook>\\Inbox\\Projects\\1234 Elm St"). Each message becomes an email inside it, stored exactly as a
  message in a .pst is (mail.py): "Folder", From, To, Cc, Date, Subject and thread headers, the attachment names,
  the body. So search, people, threads, story lines and checks treat it like any other email of the job.
- Attachments are read like a .pst's: each is written to the analyzer's own temporary folder, read by its own reader
  (a PDF as a PDF, a zip unpacked...) and deleted; the database keeps what was read and that it came from this email.
  Signature pictures aren't read (mail.layout_picture), and an attachment identical to a file already read is a
  duplicate. One the reader couldn't get from Outlook is named in the email, with why.
- A message already in the database is skipped: one read before, or the same message read from a .pst or .msg in the
  job folder (the same Message-ID: props email.message_id).
- Nothing in Outlook or the job folder is touched; the job folder stays protected against writes (readonly.protect).
  Writes stay on this computer too: a drop folder on a network drive is read, but its messages are left there (the
  delete is refused, since readonly.py refuses every write to a network drive, and logged as a warning).
- The automatic connections are rebuilt at the end (as after a run) unless --no-intel; then meta mail_added tells
  the next run they are out of date (intel.up_to_date).
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import subprocess
import tempfile
from email.utils import parsedate_to_datetime
from pathlib import Path

from . import mail, plugins, projectdb, readonly
from .job import Child, Job
from .pipeline import Runner, file_id, now, remove_tree
from .store import Store

log = logging.getLogger("analyzer")

# Meta key of the job's Outlook folders: a JSON list of folders as typed ("Inbox/Projects/1234 Elm St").
LINKS = "outlook_folders"
# Meta key of what was read from each linked folder: {folder_key: the newest message's received time, ISO}.
READ = "outlook_read"
# Meta key of the linked folders read without their subfolders: a JSON list of folder_keys.
ALONE = "outlook_folders_alone"
# How a message filed straight into the linked folder (not into one of its subfolders) is shown among the parts.
TOP_PART = "(the folder itself)"
MESSAGE_FILES = (".eml", ".msg")
# What the mail source says when Outlook can't be read just now: not an error of the job's, a reason to skip it.
CLOSED_CODES = ("not_running", "new_outlook", "unsigned")
NO_READER = ("The Outlook Classic Reader plug-in isn't installed and set up: it's what reads Outlook. Install it on the "
             "Plug-ins page (or `analyze.py plugins install`), then set it up.")


class OutlookError(Exception):
    """The import can't start or failed (no folder name, the drop folder is missing or inside the job folder, the
    reader failed)."""


class OutlookClosed(OutlookError):
    """Outlook can't be read just now (not open, New Outlook, not Microsoft's): the job's mail waits for next time."""


def folder_path(folder: str) -> str:
    """The logical path of an Outlook folder's row: OUTLOOK_PREFIX + its parts joined with "\\".

    >>> folder_path(" Inbox / Projects/1234 Elm St ")
    '<outlook>\\\\Inbox\\\\Projects\\\\1234 Elm St'
    """
    parts = [p.strip() for p in folder.replace("\\", "/").split("/") if p.strip()]
    if not parts:
        raise OutlookError("--folder: name the Outlook folder, e.g. \"Inbox/Projects/1234 Elm St\"")
    return projectdb.OUTLOOK_PREFIX + "\\".join(parts)


def folder_key(folder: str) -> str:
    """A folder as compared: its parts, trimmed, joined with "/", lower case.

    >>> folder_key(" Inbox \\\\ Projects/1234 Elm St/ ")
    'inbox/projects/1234 elm st'
    """
    return "/".join(p.strip() for p in str(folder).replace("\\", "/").split("/") if p.strip()).lower()


def within(folder: str, outer: str) -> bool:
    """True when `folder` is `outer` or one of its subfolders, at any depth.

    >>> within("Inbox/Projects/1234 Elm St/Crew data", "inbox/projects/1234 elm st"), within("Inbox/Projects 2", "Inbox/Projects")
    (True, False)
    """
    inner, outer = folder_key(folder), folder_key(outer)
    return inner == outer or inner.startswith(outer + "/")


def part_of(folder: str, linked: str) -> str:
    """A folder's part of the job: its path inside the linked folder ("" for the linked folder itself), as Outlook
    names its folders.

    >>> part_of("Inbox/Projects/1234 Elm St/Survey requests/2026", "Inbox/Projects/1234 Elm St")
    'Survey requests/2026'
    """
    parts = [p.strip() for p in str(folder).replace("\\", "/").split("/") if p.strip()]
    return "/".join(parts[len(folder_key(linked).split("/")):])


def linked_folders(store: Store) -> list[str]:
    """The Outlook folders linked to this job (meta outlook_folders), as typed when they were linked."""
    return json.loads(store.get_meta(LINKS, "[]") or "[]")


def alone(store: Store) -> set[str]:
    """The folder_keys of the linked folders read without their subfolders (meta outlook_folders_alone)."""
    try:
        return set(json.loads(store.get_meta(ALONE, "[]") or "[]"))
    except ValueError:
        return set()


def job_with_folder(folder: str, projects: Path | None = None, not_db: Path | None = None) -> Path | None:
    """The database of another job in the `projects` folder (default <shared>\\projects) that has `folder` linked,
    or a folder inside it, or a folder it is inside (meta outlook_folders: subfolders go with the folder they're in),
    or None. Databases that can't be read are skipped."""
    import sqlite3

    want = folder_key(folder)
    for path in sorted((projects or projectdb.shared_root() / "projects").glob("*.db")):
        if not_db is not None and path.resolve() == Path(not_db).resolve():
            continue
        try:
            db = sqlite3.connect(projectdb.readonly_uri(path), uri=True, timeout=5)
            try:
                row = db.execute("SELECT value FROM meta WHERE key = ?", (LINKS,)).fetchone()
            finally:
                db.close()
        except sqlite3.Error:
            continue
        if row and any(within(want, f) or within(f, want) for f in json.loads(row[0] or "[]")):
            return path
    return None


def links_of(db: Path) -> list[str]:
    """The Outlook folders linked to the job in `db`, read only ([] when none, or it can't be read)."""
    import sqlite3

    try:
        con = sqlite3.connect(projectdb.readonly_uri(db), uri=True, timeout=5)
        try:
            row = con.execute("SELECT value FROM meta WHERE key = ?", (LINKS,)).fetchone()
        finally:
            con.close()
        links = json.loads(row[0] or "[]") if row else []
    except (sqlite3.Error, ValueError):
        return []
    return [str(f) for f in links] if isinstance(links, list) else []


def jobs_with_links(projects: Path | None = None) -> list[tuple[Path, list[str]]]:
    """Every job database in the `projects` folder (default <shared>\\projects) with Outlook folders linked, and its
    folders: [(database, [folder, ...])]. Read only; databases that can't be read are skipped."""
    found = []
    for path in sorted((projects or projectdb.shared_root() / "projects").glob("*.db")):
        links = links_of(path)
        if links:
            found.append((path, links))
    return found


READER_LIST = plugins.READER_LIST   # plugins.mcp_entry hands its path to the reader


def reader_list_path(shared: Path | None = None) -> Path:
    """The job list the Outlook reader's connector for Claude is limited to (its OUTLOOK_READER_FOLDERS_FILE):
    <shared>\\outlook-reader-folders.json. In the suite's shared folder, not in AppData, so the window, the command
    line and Claude (whose AppData is a private copy) all see the same list."""
    return (shared or projectdb.shared_root()) / READER_LIST


def write_reader_list(shared: Path | None = None) -> list[dict]:
    """Write the job list: every job's linked Outlook folders, each with whether its subfolders go with it,
    {"folders": [{"path", "subfolders", "job"}]}. Only the person links a folder to a job, so Claude, through the
    reader, reads only mail the person has said belongs to a job. Called whenever links may have changed (linking,
    unlinking, every reading); written whole and then swapped in, so the reader never sees half a list. Returns the
    folders written."""
    import sqlite3

    shared = shared or projectdb.shared_root()
    folders = []
    for path in sorted((shared / "projects").glob("*.db")):
        try:
            con = sqlite3.connect(projectdb.readonly_uri(path), uri=True, timeout=5)
            try:
                rows = dict(con.execute("SELECT key, value FROM meta WHERE key IN (?, ?)", (LINKS, ALONE)).fetchall())
            finally:
                con.close()
            links, single = json.loads(rows.get(LINKS) or "[]"), set(json.loads(rows.get(ALONE) or "[]"))
        except (sqlite3.Error, ValueError, TypeError):
            continue
        folders += [{"path": str(f), "subfolders": folder_key(str(f)) not in single, "job": path.stem}
                    for f in (links if isinstance(links, list) else [])]
    target = reader_list_path(shared)
    text = json.dumps({"about": "The Outlook folders linked to jobs in Project Analyzer: the only ones the Outlook "
                                "reader's connector for Claude may read. Written by Project Analyzer.",
                       "folders": folders}, indent=1)
    try:
        if target.is_file() and target.read_text(encoding="utf-8") == text:
            return folders
    except OSError:
        pass
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    scratch.write_text(text, encoding="utf-8")
    os.replace(scratch, target)
    return folders


def link_folder(store: Store, folder: str, subfolders: bool | None = None) -> str:
    """Link `folder` to this job (meta outlook_folders) and return the link that now covers it: the folder as stored,
    or the job's folder it is already inside (its subfolders are read with it). Folders of this job's inside it are
    taken in. `subfolders` False reads it without its subfolders, True with them (the default for a new link); None
    leaves an existing link as it was.
    Inside, or holding, another job's folder: OutlookError naming that job (one Outlook folder belongs to one job)."""
    folder_path(folder)  # an empty name is refused
    links = linked_folders(store)
    single = alone(store)
    for linked in links:
        if folder_key(linked) == folder_key(folder) or (within(folder, linked) and folder_key(linked) not in single):
            if subfolders is not None and folder_key(linked) == folder_key(folder):
                _set_alone(store, single, folder_key(linked), not subfolders)
            return linked
    other = job_with_folder(folder, Path(store.path).parent, not_db=Path(store.path))
    if other:
        raise OutlookError(f"The Outlook folder {folder} belongs to another job ({other.stem}), or holds or is inside one "
                           "of its folders. One Outlook folder goes with one job, subfolders included: unlink it there "
                           "first (`analyze.py outlook --project <that job> --unlink FOLDER`), or use another folder.")
    # A folder in another mailbox keeps its "//mailbox/" start, which is how the reader tells it apart.
    other_mailbox = folder.strip().replace("\\", "/").startswith("//")
    shown = ("//" if other_mailbox else "") + "/".join(p.strip() for p in folder.replace("\\", "/").split("/")
                                                       if p.strip())
    reads_inside = subfolders is not False
    kept = [f for f in links if not (reads_inside and within(f, shown))]   # now parts of the new one
    store.set_meta(LINKS, json.dumps(kept + [shown]))
    _set_alone(store, {k for k in single if any(folder_key(f) == k for f in kept)}, folder_key(shown),
               not reads_inside)
    store.commit()
    return shown


def _set_alone(store: Store, single: set[str], key: str, on: bool) -> None:
    """Mark the linked folder `key` as read without (on) or with its subfolders, in meta outlook_folders_alone."""
    single = (set(single) | {key}) if on else (set(single) - {key})
    store.set_meta(ALONE, json.dumps(sorted(single)))
    store.commit()


def unlink_folder(store: Store, folder: str) -> bool:
    """Drop `folder` from this job's Outlook folders; the emails already read from it stay. False when it wasn't
    linked."""
    links = linked_folders(store)
    kept = [f for f in links if folder_key(f) != folder_key(folder)]
    if len(kept) == len(links):
        return False
    store.set_meta(LINKS, json.dumps(kept))
    read = _read_marks(store)
    for key in [k for k in read if within(k, folder)]:
        read.pop(key, None)
    store.set_meta(READ, json.dumps(read))
    _set_alone(store, alone(store), folder_key(folder), False)
    store.commit()
    return True


def folder_for_import(store: Store, folder: str | None) -> str:
    """The folder an import reads into: `folder` (linked to the job now if it wasn't: link_folder), or with none the
    job's only linked folder. OutlookError when there is none or more than one to choose from."""
    if folder:
        return link_folder(store, folder)
    links = linked_folders(store)
    if len(links) == 1:
        return links[0]
    if not links:
        raise OutlookError("--folder: name the Outlook folder these emails come from, e.g. \"Inbox/Projects/1234 Elm St\" "
                           "(it is remembered for this job).")
    raise OutlookError("--folder: this job has several Outlook folders; name the one these emails come from: "
                       + "; ".join(links))


def _read_marks(store: Store) -> dict:
    """{folder_key: the newest message read from that folder, ISO} (meta outlook_read)."""
    try:
        data = json.loads(store.get_meta(READ, "{}") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _iso(value: str) -> str | None:
    """A date as ISO 8601 text: ISO text as it is, an email Date header converted, anything else unchanged."""
    value = str(value or "").strip()
    if not value or value[:4].isdigit():
        return value or None
    try:
        return parsedate_to_datetime(value).isoformat()
    except (TypeError, ValueError):
        return value


def _email_child(text: str, date: str | None, sender: str | None, subject: str, children: list[Child], folder: str,
                 fallback: str) -> Child:
    """A message as a virtual email Child of the Outlook folder `folder` (as typed): where it was filed first, as for a
    message in a .pst (mail._pst_message), and the key that tells it apart from its copies."""
    text = f"Folder: {folder}\n{text}"
    stamp = (date or "")[:16].replace("T", " ").replace(":", "")
    return Child(
        inner=f"{stamp} {subject[:60]}".strip() or fallback,
        text=text, kind="email", doc_date=date, author=sender,
        summary=", ".join([f"email from {sender or '?'}, {date or 'no date'}: {subject[:80]}"]
                          + mail.attachments_note(mail.attachment_names(text), children)),
        children=children,
        key=mail.message_key(folder, mail.header_value(text, "Message-ID"), date, sender, subject, text),
    )


def read_message(path: Path, folder: str) -> Child:
    """One message file of the drop folder (.msg or .eml) as a virtual email Child for the Outlook folder `folder` (as
    typed). Raises on a file that isn't a message."""
    if path.suffix.lower() == ".msg":
        warnings: list[str] = []
        text, date, sender, subject, children = mail.read_msg(path, warnings.append)
        for warning in warnings:
            log.warning("%s: %s", path.name, warning)
    else:
        text, date, sender, subject, children = mail._parse_mime(path.read_bytes())
    return _email_child(text, date, sender, subject, children, folder, path.stem)


def _child_from_reader(data: dict, folder: str, scratch: Path) -> Child:
    """A message as the Outlook Classic Reader streams it (one JSON line) as a virtual email Child. Its attachments
    arrive in the line (base64); a small one is handed over as bytes, a bigger one as a file in `scratch` (the analyzer's
    own temporary folder: the pipeline moves it, reads it and deletes it), so a message with many big attachments
    never holds them all twice in memory. One the reader couldn't get is named, with why."""
    if not isinstance(data, dict) or not isinstance(data.get("subject", ""), str):
        raise ValueError("not a message")
    children: list[Child] = []
    names: list[str] = []
    missing: list[str] = []
    for att in data.get("attachments") or []:
        name = str(att.get("name") or "attachment")
        names.append(name)
        if not att.get("data_b64"):
            missing.append(f"{name}: {att.get('error') or 'not read'}")
            continue
        try:
            raw = base64.b64decode(att["data_b64"], validate=True)
        except (binascii.Error, ValueError):
            missing.append(f"{name}: its contents came damaged")
            continue
        if len(raw) <= mail.LAYOUT_PICTURE_BYTES:
            mail._attachment(children, name, raw)
        else:
            copy = scratch / f"{len(children):04d}{Path(name).suffix[:16]}"
            copy.write_bytes(raw)
            children.append(Child(inner=name, src=copy))
    date = _iso(data.get("date") or data.get("received"))
    sender_name, sender_address = str(data.get("from_name") or ""), str(data.get("from_address") or "")
    sender = (f"{sender_name} <{sender_address}>" if sender_name and sender_address else sender_name or sender_address
              or None)
    subject = str(data.get("subject") or "")
    headers = [("From", sender or ""), ("To", str(data.get("to") or "")), ("Cc", str(data.get("cc") or "")),
               ("Date", date or ""), ("Subject", subject), ("Message-ID", str(data.get("message_id") or "")),
               ("In-Reply-To", str(data.get("in_reply_to") or "")), ("References", str(data.get("references") or ""))]
    body = str(data.get("body") or "")
    if missing:
        body += "\n\n[Attachments that couldn't be read from Outlook: " + "; ".join(missing) + "]"
    text = mail.render(headers, names, body)
    return _email_child(text, date, sender, subject, children, folder, str(data.get("entry_id") or "message")[:40])


class _FolderWriter:
    """Writing the messages of one Outlook folder into the job: its mailbox row, the Runner that reads attachments,
    the Message-IDs already known. Used as `with _FolderWriter(...) as writer: writer.add(child)`."""

    def __init__(self, store: Store, folder: str, max_depth: int = 6, processes: bool = True, linked: str = ""):
        """`folder`: the Outlook folder being read; `linked`: the linked folder it is part of (itself by default);
        `max_depth` / `processes` go to the Runner that reads attachments. Nothing is written until `with`."""
        self.store, self.folder, self.linked = store, folder, linked or folder
        self.path = folder_path(folder)
        self.shown = self.path[len(projectdb.OUTLOOK_PREFIX):].replace("\\", "/")
        self.top = file_id(self.path)
        self.max_depth, self.processes = max_depth, processes
        self.result = {"folder": self.path, "added": 0, "already": 0, "failed": [], "attachments": 0,
                       "signature_pictures": 0}

    def __enter__(self) -> "_FolderWriter":
        """Make the folder's mailbox row (once) and its outlook props, commit, and start a Runner for attachments. The
        Runner protects the job folder against writes (readonly.protect) for the rest of the process; a job with no
        job folder gets an empty temporary stand-in instead."""
        store = self.store
        with store.lock:
            if not store.db.execute("SELECT 1 FROM files WHERE id = ?", (self.top,)).fetchone():
                store.db.execute(
                    "INSERT INTO files(id, root_id, parent_id, depth, path, name, ext, kind, size, mtime, ctime, status) "
                    "VALUES (?, ?, NULL, 0, ?, ?, '', 'mailbox', NULL, ?, NULL, 'done')",
                    (self.top, self.top, self.path, self.path.rsplit("\\", 1)[-1], now()))
        store.set_props(self.top, {"mailbox": {"ids": "message key"},
                                   "outlook": {"folder": self.shown, "linked": self.linked,
                                               "part": part_of(self.folder, self.linked)}})
        store.commit()
        self.known = known_message_ids(store)
        # The job folder stays protected for the whole import; with none (a job read from Outlook only), an empty
        # folder stands in for it.
        source = store.get_meta("source_root")
        self.stand_in = None if source and Path(source).is_dir() else Path(tempfile.mkdtemp(prefix="pa-outlook-"))
        self.runner = Runner(Path(source) if self.stand_in is None else self.stand_in, store, workers=1,
                             max_depth=self.max_depth, processes=self.processes)
        self.parent = Job(id=self.top, path=self.path, name=self.path.rsplit("\\", 1)[-1], ext="", kind="mailbox",
                          local=Path(), tmp=self.runner.tmp_dir / self.top, depth=0)
        self.parent.on_child = lambda child: self.runner.add_inside(self.parent, child)
        self.runner.open_readers()
        return self

    def scratch(self) -> Path:
        """An empty temporary folder for one message's big attachments."""
        scratch = self.runner.tmp_dir / "attachments"
        remove_tree(scratch)
        scratch.mkdir(parents=True, exist_ok=True)
        return scratch

    def add(self, child: Child) -> str:
        """Store one message, committed: "added", or "already" when it's in the job (the same Message-ID, or the same
        key as one without)."""
        message_id = mail.header_value(child.text, "Message-ID").lower()
        if message_id and message_id in self.known:
            self.result["already"] += 1
            return "already"
        before = _messages(self.store, self.top)
        self.parent.add_child(child)
        self.store.commit()
        if message_id:
            self.known.add(message_id)
        if _messages(self.store, self.top) > before:
            self.result["added"] += 1
            self.result["attachments"] += sum(not c.layout for c in child.children)
            self.result["signature_pictures"] += sum(c.layout for c in child.children)
            return "added"
        self.result["already"] += 1
        return "already"

    def __exit__(self, kind, error, trace) -> None:
        """When nothing went wrong: mark the mailbox done with its count, commit. Always: note meta mail_added when mail
        was added (each message is kept as it's stored, so a reading cut off halfway still changed the connections); finish the Runner (its temporary folder goes) and remove the stand-in folder, if one was made."""
        try:
            if kind is None:
                self.store.update(self.top, status="done", finished=now(),
                                  summary=f"{_messages(self.store, self.top)} messages read from Outlook folder "
                                          f"{self.shown}")
            if self.result["added"]:
                self.store.set_meta("mail_added", projectdb.js_now())
            self.store.commit()
        finally:
            self.runner.finish()
            if self.stand_in is not None:
                readonly.unprotect(self.stand_in)   # the Runner guards it as the job folder, and it's only ours
                remove_tree(self.stand_in)


def known_message_ids(store: Store) -> set[str]:
    """The Message-IDs of the emails already in the database (props email.message_id), lower case: email files and
    messages of a mailbox or Outlook folder, not a message attached to another email. Emails read before this detail
    was kept get it now, from their stored headers, once (an empty value when they have none)."""
    store.commit()  # text still waiting to be packed is written first
    missing = {r["id"] for r in store.query(
        "SELECT id FROM files WHERE kind = 'email' AND status IN ('done', 'partial') AND id NOT IN "
        "(SELECT file_id FROM props WHERE key = 'email.message_id')")}
    if missing:
        found = dict.fromkeys(missing, "")
        block_id, block = None, b""
        # Each email's first "Email"/"Message" part, in block order, so each block is decompressed once.
        for part in store.query("SELECT p.file_id, p.block_id, p.offset, p.length FROM text_parts p WHERE p.label IN "
                                "('Email', 'Message') AND p.file_id IN (SELECT id FROM files WHERE kind = 'email' AND "
                                "id NOT IN (SELECT file_id FROM props WHERE key = 'email.message_id')) ORDER BY "
                                "p.block_id, p.seq"):
            if part["file_id"] not in missing or found[part["file_id"]]:
                continue
            if part["block_id"] != block_id:
                stored = store.query("SELECT codec, data FROM text_blocks WHERE id = ?", (part["block_id"],))[0]
                block_id, block = part["block_id"], projectdb.decompress(stored["codec"], stored["data"])
            text = block[part["offset"]:part["offset"] + part["length"]].decode("utf-8", "replace")
            found[part["file_id"]] = mail.header_value(text, "Message-ID")
        store.insert_many("INSERT INTO props(file_id, key, value) VALUES (?, ?, ?)",
                          [(fid, "email.message_id", mid) for fid, mid in found.items()])
        store.commit()
    # Only emails of their own: a message forwarded as an attachment inside another email doesn't make the email
    # itself known (it is imported as an email of the folder).
    return {r["value"].lower() for r in store.query(
        "SELECT p.value FROM props p JOIN files f ON f.id = p.file_id LEFT JOIN files up ON up.id = f.parent_id WHERE "
        "p.key = 'email.message_id' AND p.value <> '' AND (up.id IS NULL OR up.kind <> 'email')")}


def _check_drop(store: Store, drop: Path) -> Path:
    """The drop folder, refused when it's missing or inside the job folder."""
    drop = Path(drop)
    if not drop.is_dir():
        raise OutlookError(f"The drop folder doesn't exist: {drop}")
    roots = [store.get_meta("source_root")] + json.loads(store.get_meta("original_roots", "[]") or "[]")
    if any(r and readonly.inside(drop, Path(r)) for r in roots):
        raise OutlookError("The drop folder must be outside the job folder (Project Analyzer only reads that).")
    return drop


def import_folder(store: Store, folder: str | None, drop: Path, max_depth: int = 6, processes: bool = True) -> dict:
    """Read the messages saved in `drop` (.msg, .eml) into the Outlook folder `folder` of the job in `store`, then
    delete them from `drop`; with folder None, the job's only linked folder (folder_for_import).

    Returns {"folder": its logical path, "added", "already", "failed": [(file name, why)], "attachments",
    "signature_pictures"}. The caller rebuilds the connections (intel) afterwards.
    """
    drop = _check_drop(store, drop)
    folder = folder_for_import(store, folder)
    with _FolderWriter(store, folder, max_depth, processes) as writer:
        for message in sorted(p for p in drop.iterdir() if p.is_file() and p.suffix.lower() in MESSAGE_FILES):
            try:
                child = read_message(message, writer.shown)
            except Exception as error:  # noqa: BLE001 - one bad message must not stop the others
                log.warning("not a message that can be read, left in the drop folder: %s (%s)", message.name, error)
                writer.result["failed"].append((message.name, str(error)[:200]))
                continue
            writer.add(child)
            try:
                os.remove(message)
            except OSError as error:
                log.warning("could not delete %s from the drop folder: %s", message.name, error)
    return writer.result


# --- reading Outlook itself, through the Outlook Classic Reader plug-in ---------------------------------------------------


def mail_source() -> list[str]:
    """How the analyzer runs the plug-in that reads Outlook: [its Python, "-m", its module]. Raises OutlookError when
    no such plug-in is installed, on and set up."""
    from . import plugins

    found = plugins.with_capability("mail_source")
    if not found:
        raise OutlookError(NO_READER)
    return [str(found.python), "-m", found.mail_source["module"]]


def _stream(command: list[str], given: list[str] | None = None):
    """Run the mail source and yield each JSON line it prints, as it prints it; its own words on stderr go to the log.
    `given` lines are written to its stdin (the Message-IDs already had), on a thread of their own so a long list
    can't stand in the way of what it prints. Raises OutlookClosed / OutlookError for an error line, or for a reader
    that ended without saying it was done."""
    import collections
    import threading

    process = subprocess.Popen(command, stdin=subprocess.PIPE if given is not None else subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if given is not None:
        def hand_over():
            try:
                for line in given:
                    process.stdin.write(line.encode("utf-8", "replace") + b"\n")
                process.stdin.close()
            except OSError:
                pass   # the reader ended first (an error it reports on stdout)

        threading.Thread(target=hand_over, daemon=True).start()
    # Its stderr is read as it comes, on a thread of its own: a reader writing much there while the messages are read
    # here would otherwise fill the pipe, and each would wait on the other for good.
    said_aside: collections.deque = collections.deque(maxlen=20)
    drain = threading.Thread(target=lambda: said_aside.extend(
        raw.decode("utf-8", "replace").rstrip() for raw in process.stderr), daemon=True)
    drain.start()
    said_done = False
    try:
        for raw in process.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except ValueError:
                log.warning("the Outlook reader said something that isn't a message: %s", line[:200])
                continue
            # The reader's own failure has a code; a message it skipped ({"skipped", "error"}) is no failure of its.
            if isinstance(data, dict) and "error" in data and "code" in data and "skipped" not in data:
                kind = OutlookClosed if data.get("code") in CLOSED_CODES else OutlookError
                raise kind(str(data["error"]))
            if isinstance(data, dict) and data.get("done"):
                said_done = True
            yield data
    finally:
        try:
            process.stdout.close()   # a reading given up halfway: the reader stops at its next line
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        drain.join(timeout=5)
        for line in said_aside:
            if line:
                log.info("Outlook reader: %s", line)
    if not said_done:
        raise OutlookError(f"The Outlook reader stopped before it had finished (exit code {process.returncode}).")


def outlook_folders(command: list[str] | None = None) -> list[dict]:
    """Outlook's own mail folders, as the reader lists them: [{"path": "Inbox/Projects/1234 Elm St", "store", "count"}].
    Raises OutlookClosed when Outlook isn't open."""
    return [d for d in _stream([*(command or mail_source()), "folders"]) if isinstance(d, dict) and "path" in d]


def sync_folder(store: Store, folder: str, command: list[str] | None = None, max_depth: int = 6,
                processes: bool = True, linked: str | None = None, seen: list | None = None) -> dict:
    """Read what's new in the Outlook folder `folder` into the job, from Outlook itself through the read-only
    reader (`command`: by default the installed plug-in). `folder` is a linked folder (linked now if it isn't), or with
    `linked`, a subfolder of that linked folder: one part of the job.

    "New" is by Message-ID, not by date: the reader is given every Message-ID the job already has and sends the
    folder's other messages. A message filed into the folder today that arrived weeks ago is read; one that couldn't be
    stored (or was cut off by a reading stopped halfway) comes again next time; one already in the job from a .pst or
    another folder isn't sent at all. Messages arrive over a pipe: nothing is written to disk but the attachments' own
    temporary copies, read and deleted as a .pst's are.

    Returns import_folder's result with "newest" (the newest message received, kept in meta outlook_read for the
    record), "skipped" (messages Outlook wouldn't give, retried next time), "older" (messages older than the reader's
    day limit, not read), "linked" (the linked folder), "part" (this folder's part of it, "" for the folder itself)
    and "moved" (messages already in the job that are now filed here; with `seen`, a list, what the reader saw is only
    added to it, for sync_job to tell once every folder is read). Raises OutlookClosed (Outlook isn't open) or
    OutlookError."""
    command = command or mail_source()
    if linked is None:
        folder = linked = link_folder(store, folder)
    marks = _read_marks(store)
    asked = [*command, "messages", "--folder", folder, "--known-stdin"]
    follow = seen is None
    seen = [] if follow else seen
    with _FolderWriter(store, folder, max_depth, processes, linked) as writer:
        writer.result.update(newest=marks.get(folder_key(folder)), skipped=0, older=0, linked=linked,
                             part=part_of(folder, linked), moved=0)
        sent = 0
        for data in _stream(asked, sorted(writer.known)):
            if not isinstance(data, dict):
                continue
            if "seen" in data:
                seen.append((str(data["seen"]).lower(), str(data.get("folder") or folder)))
                continue
            if data.get("done"):
                if data.get("newest"):
                    writer.result["newest"] = max(str(data["newest"]), writer.result["newest"] or "")
                writer.result["older"] = int(data.get("older_not_read") or 0)
                if data.get("count") is not None and int(data["count"]) != sent:
                    log.warning("the Outlook reader said it sent %s messages, %s arrived", data["count"], sent)
                continue
            if "skipped" in data:
                writer.result["skipped"] += 1
                writer.result["failed"].append((str(data.get("subject") or "a message")[:80],
                                                f"Outlook wouldn't give it ({str(data.get('error'))[:150]}); "
                                                "asked for again next time"))
                continue
            sent += 1
            # Already in the job (the same Message-ID): dropped before its attachments are decoded.
            message_id = str(data.get("message_id") or "").strip().lower()
            if message_id and message_id in writer.known:
                writer.result["already"] += 1
                continue
            try:
                child = _child_from_reader(data, writer.shown, writer.scratch())
            except Exception as error:  # noqa: BLE001 - one bad message must not stop the others
                log.warning("a message from Outlook couldn't be read: %s (%s)", str(data.get("subject"))[:80], error)
                writer.result["failed"].append((str(data.get("subject") or data.get("entry_id"))[:80], str(error)[:200]))
                continue
            writer.add(child)
    if follow:
        writer.result["moved"] = sum(_follow_moves(store, seen).values())
    if writer.result.get("newest") and writer.result["newest"] != marks.get(folder_key(folder)):
        marks[folder_key(folder)] = writer.result["newest"]
        store.set_meta(READ, json.dumps(marks))
        store.commit()
    return writer.result


def _email_folders(store: Store) -> dict[str, tuple[str, str]]:
    """{Message-ID: (the email's file id, the Outlook folder it is filed in now)} for the emails read from Outlook:
    its prop outlook.folder when it was moved since, else its row's folder."""
    rows = store.query(
        "SELECT m.value AS message_id, f.id AS id, "
        "COALESCE((SELECT value FROM props WHERE file_id = f.id AND key = 'outlook.folder'), "
        "(SELECT value FROM props WHERE file_id = up.id AND key = 'outlook.folder')) AS folder "
        "FROM files f JOIN files up ON up.id = f.parent_id JOIN props m ON m.file_id = f.id "
        "AND m.key = 'email.message_id' WHERE f.kind = 'email' AND up.kind = 'mailbox' AND up.depth = 0 "
        "AND substr(up.path, 1, ?) = ? AND m.value <> ''",
        (len(projectdb.OUTLOOK_PREFIX), projectdb.OUTLOOK_PREFIX))
    return {r["message_id"].lower(): (r["id"], r["folder"] or "") for r in rows}


def _follow_moves(store: Store, seen: list[tuple[str, str]]) -> dict[str, int]:
    """Mark the emails the reader saw filed in another Outlook folder than the one the job has them in (moved from
    one subfolder of a job to another, say): their prop outlook.folder becomes where they are now. A message with a
    copy in two folders stays where the job has it as long as it's still there too. Returns {folder key: how many
    moved into it}."""
    if not seen:
        return {}
    where = _email_folders(store)
    folders: dict[str, dict[str, str]] = {}   # message id -> {folder key: the folder}, everywhere it was seen
    for message_id, folder in seen:
        folders.setdefault(message_id, {})[folder_key(folder)] = folder
    moved: dict[str, int] = {}
    with store.lock:
        for message_id, places in folders.items():
            found = where.get(message_id)
            if not found or folder_key(found[1]) in places:
                continue   # not read from Outlook (a .pst's), or still where it was
            key, folder = next(iter(places.items()))
            store.db.execute("DELETE FROM props WHERE file_id = ? AND key = 'outlook.folder'", (found[0],))
            store.db.execute("INSERT INTO props(file_id, key, value) VALUES (?, 'outlook.folder', ?)",
                             (found[0], "/".join(p for p in folder.replace("\\", "/").split("/") if p)))
            moved[key] = moved.get(key, 0) + 1
    if moved:
        store.commit()
    return moved


def sync_linked(store: Store, linked: str, command: list[str], listing: list[dict], max_depth: int = 6,
                processes: bool = True, seen: list | None = None) -> list[dict]:
    """Read a linked folder and every folder inside it that Outlook lists now (`listing`, the reader's `folders`),
    each as a part of the job; only the folder itself when it is linked without its subfolders. A folder Outlook
    doesn't have just now gives a result marked "missing", and one that can't be read a result with "error" (why),
    instead of failing the others; OutlookClosed still ends it all. `seen`: as in sync_folder."""
    paths = [str(d.get("path") or "") for d in listing]
    if not any(folder_key(p) == folder_key(linked) for p in paths):
        return [{"folder": folder_path(linked), "linked": linked, "part": "", "missing": True, "added": 0, "already": 0,
                 "failed": [], "attachments": 0, "moved": 0, "older": 0, "skipped": 0}]
    inside = [] if folder_key(linked) in alone(store) else sorted(
        (p for p in paths if within(p, linked) and folder_key(p) != folder_key(linked)), key=folder_key)
    results = []
    for folder in [linked, *inside]:
        try:
            results.append(sync_folder(store, folder, command, max_depth, processes, linked=linked, seen=seen))
        except OutlookClosed:
            raise
        except OutlookError as error:
            log.warning("Outlook folder %s couldn't be read: %s", folder, error)
            results.append({"folder": folder_path(folder), "linked": linked, "part": part_of(folder, linked),
                            "error": str(error), "added": 0, "already": 0, "failed": [], "attachments": 0, "moved": 0,
                            "older": 0, "skipped": 0})
    return results


def sync_job(store: Store, command: list[str] | None = None, max_depth: int = 6, processes: bool = True) -> list[dict]:
    """Read every Outlook folder linked to the job, with its subfolders (sync_linked): one result per part. Asks
    Outlook for its folders once; raises OutlookClosed when Outlook isn't open."""
    command = command or mail_source()
    links = linked_folders(store)
    if not links:
        return []
    listing = outlook_folders(command)
    seen: list[tuple[str, str]] = []
    results = [result for linked in links
               for result in sync_linked(store, linked, command, listing, max_depth, processes, seen)]
    # Only once every folder is read: until then a message seen here may be a copy of one still where it was. With one
    # folder unread that can't be told, so it waits for the next time.
    if not any(r.get("error") for r in results):
        moved = _follow_moves(store, seen)
        for result in results:
            result["moved"] = moved.get(folder_key(result["linked"] + ("/" + result["part"] if result["part"] else "")), 0)
    return results


def job_parts(store: Store) -> list[dict]:
    """Each part of the job's Outlook mail, what it is about: [{"linked", "part" (TOP_PART for the folder itself),
    "emails", "first", "last" (dates), "senders" [(name, emails)], "about" [(document number, emails)]}], by
    linked folder and part. A moved message counts in the part it is filed in now. "about" needs the connections
    (intel) built; it is empty before."""
    links = linked_folders(store)
    rows = store.query(
        "SELECT f.id AS id, f.doc_date AS date, f.author AS author, "
        "COALESCE((SELECT value FROM props WHERE file_id = f.id AND key = 'outlook.folder'), "
        "(SELECT value FROM props WHERE file_id = up.id AND key = 'outlook.folder')) AS folder "
        "FROM files f JOIN files up ON up.id = f.parent_id WHERE f.kind = 'email' AND up.kind = 'mailbox' "
        "AND up.depth = 0 AND substr(up.path, 1, ?) = ?", (len(projectdb.OUTLOOK_PREFIX), projectdb.OUTLOOK_PREFIX))
    try:
        about_rows = store.query(
            "SELECT ef.file_id AS id, e.name AS name FROM intel_entity_files ef JOIN intel_entities e "
            "ON e.id = ef.entity_id WHERE e.type = 'docref'")
    except Exception:  # noqa: BLE001 - no connections built yet
        about_rows = []
    about: dict[str, set[str]] = {}
    for row in about_rows:
        about.setdefault(row["id"], set()).add(row["name"])
    parts: dict[tuple[str, str], dict] = {}
    for row in rows:
        folder = row["folder"] or ""
        linked = next((link for link in sorted(links, key=lambda link: -len(folder_key(link)))
                       if within(folder, link)), "")
        if not linked:
            continue   # read before its folder was unlinked
        key = (linked, part_of(folder, linked) or TOP_PART)
        part = parts.setdefault(key, {"linked": linked, "part": key[1], "emails": 0, "dates": [], "senders": {},
                                      "about": {}})
        part["emails"] += 1
        if row["date"]:
            part["dates"].append(str(row["date"])[:10])
        sender = str(row["author"] or "").split("<")[0].strip().strip('"') or "?"
        part["senders"][sender] = part["senders"].get(sender, 0) + 1
        for name in about.get(row["id"], ()):
            part["about"][name] = part["about"].get(name, 0) + 1
    found = []
    for (linked, name), part in sorted(parts.items(), key=lambda kv: (folder_key(kv[0][0]), kv[0][1] != TOP_PART,
                                                                       kv[0][1].lower())):
        found.append({"linked": linked, "part": name, "emails": part["emails"],
                      "first": min(part["dates"]) if part["dates"] else "", "last": max(part["dates"]) if part["dates"]
                      else "", "senders": sorted(part["senders"].items(), key=lambda s: (-s[1], s[0]))[:3],
                      "about": sorted(part["about"].items(), key=lambda a: (-a[1], a[0]))[:6]})
    return found


def _messages(store: Store, top: str) -> int:
    """How many messages the Outlook folder's row has."""
    return store.query("SELECT COUNT(*) AS n FROM files WHERE parent_id = ?", (top,))[0]["n"]
