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

from . import mail, projectdb, readonly
from .job import Child, Job
from .pipeline import Runner, file_id, now, remove_tree
from .store import Store

log = logging.getLogger("analyzer")

# Meta key of the job's Outlook folders: a JSON list of folders as typed ("Inbox/Projects/1234 Elm St").
LINKS = "outlook_folders"
# Meta key of what was read from each linked folder: {folder_key: the newest message's received time, ISO}.
READ = "outlook_read"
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


def linked_folders(store: Store) -> list[str]:
    """The Outlook folders linked to this job (meta outlook_folders), as typed when they were linked."""
    return json.loads(store.get_meta(LINKS, "[]") or "[]")


def job_with_folder(folder: str, projects: Path | None = None, not_db: Path | None = None) -> Path | None:
    """The database of another job in the `projects` folder (default <shared>\\projects) that has `folder` linked
    (meta outlook_folders), or None. Databases that can't be read are skipped."""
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
        if row and any(folder_key(f) == want for f in json.loads(row[0] or "[]")):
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


def link_folder(store: Store, folder: str) -> str:
    """Link `folder` to this job (meta outlook_folders) and return it as stored. Already linked: nothing changes.
    Linked to another job: OutlookError naming that job (one Outlook folder belongs to one job)."""
    folder_path(folder)  # an empty name is refused
    links = linked_folders(store)
    for linked in links:
        if folder_key(linked) == folder_key(folder):
            return linked
    other = job_with_folder(folder, Path(store.path).parent, not_db=Path(store.path))
    if other:
        raise OutlookError(f"The Outlook folder {folder} belongs to another job ({other.stem}). One Outlook folder goes "
                           "with one job: unlink it there first (`analyze.py outlook --project <that job> --unlink "
                           "FOLDER`), or use another folder.")
    # A folder in another mailbox keeps its "//mailbox/" start, which is how the reader tells it apart.
    other_mailbox = folder.strip().replace("\\", "/").startswith("//")
    shown = ("//" if other_mailbox else "") + "/".join(p.strip() for p in folder.replace("\\", "/").split("/")
                                                       if p.strip())
    store.set_meta(LINKS, json.dumps(links + [shown]))
    store.commit()
    return shown


def unlink_folder(store: Store, folder: str) -> bool:
    """Drop `folder` from this job's Outlook folders; the emails already read from it stay. False when it wasn't
    linked."""
    links = linked_folders(store)
    kept = [f for f in links if folder_key(f) != folder_key(folder)]
    if len(kept) == len(links):
        return False
    store.set_meta(LINKS, json.dumps(kept))
    read = _read_marks(store)
    read.pop(folder_key(folder), None)
    store.set_meta(READ, json.dumps(read))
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

    def __init__(self, store: Store, folder: str, max_depth: int = 6, processes: bool = True):
        self.store, self.folder = store, folder
        self.path = folder_path(folder)
        self.shown = self.path[len(projectdb.OUTLOOK_PREFIX):].replace("\\", "/")
        self.top = file_id(self.path)
        self.max_depth, self.processes = max_depth, processes
        self.result = {"folder": self.path, "added": 0, "already": 0, "failed": [], "attachments": 0,
                       "signature_pictures": 0}

    def __enter__(self) -> "_FolderWriter":
        store = self.store
        with store.lock:
            if not store.db.execute("SELECT 1 FROM files WHERE id = ?", (self.top,)).fetchone():
                store.db.execute(
                    "INSERT INTO files(id, root_id, parent_id, depth, path, name, ext, kind, size, mtime, ctime, status) "
                    "VALUES (?, ?, NULL, 0, ?, ?, '', 'mailbox', NULL, ?, NULL, 'done')",
                    (self.top, self.top, self.path, self.path.rsplit("\\", 1)[-1], now()))
        store.set_props(self.top, {"mailbox": {"ids": "message key"}, "outlook": {"folder": self.shown}})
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
                processes: bool = True) -> dict:
    """Read what's new in the linked Outlook folder `folder` into the job, from Outlook itself through the read-only
    reader (`command`: by default the installed plug-in).

    "New" is by Message-ID, not by date: the reader is given every Message-ID the job already has and sends the
    folder's other messages. A message filed into the folder today that arrived weeks ago is read; one that couldn't be
    stored (or was cut off by a reading stopped halfway) comes again next time; one already in the job from a .pst or
    another folder isn't sent at all. Messages arrive over a pipe: nothing is written to disk but the attachments' own
    temporary copies, read and deleted as a .pst's are.

    Returns import_folder's result with "newest" (the newest message received, kept in meta outlook_read for the
    record), "skipped" (messages Outlook wouldn't give, retried next time), "older" (messages older than the reader's
    day limit, not read) and "linked" (the folder as linked). Raises OutlookClosed (Outlook isn't open) or
    OutlookError."""
    command = command or mail_source()
    folder = link_folder(store, folder)
    marks = _read_marks(store)
    asked = [*command, "messages", "--folder", folder, "--known-stdin"]
    with _FolderWriter(store, folder, max_depth, processes) as writer:
        writer.result.update(newest=marks.get(folder_key(folder)), skipped=0, older=0, linked=folder)
        sent = 0
        for data in _stream(asked, sorted(writer.known)):
            if not isinstance(data, dict):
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
    if writer.result.get("newest") and writer.result["newest"] != marks.get(folder_key(folder)):
        marks[folder_key(folder)] = writer.result["newest"]
        store.set_meta(READ, json.dumps(marks))
        store.commit()
    return writer.result


def sync_job(store: Store, command: list[str] | None = None, max_depth: int = 6, processes: bool = True) -> list[dict]:
    """sync_folder for every Outlook folder linked to the job. Raises OutlookClosed as soon as Outlook isn't open (the
    rest would say the same)."""
    command = command or mail_source()
    return [sync_folder(store, folder, command, max_depth, processes) for folder in linked_folders(store)]


def _messages(store: Store, top: str) -> int:
    """How many messages the Outlook folder's row has."""
    return store.query("SELECT COUNT(*) AS n FROM files WHERE parent_id = ?", (top,))[0]["n"]
