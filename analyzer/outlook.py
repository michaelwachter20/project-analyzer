"""Emails from one Outlook folder, read into the job's database without keeping any file (`analyze.py outlook`).

Someone (usually an AI with Claude's Microsoft 365 connector, or a person dragging messages out of Outlook) saves
the messages of ONE Outlook folder into a temporary drop folder outside the job folder, then:

    python analyze.py outlook --project "Elm Street Drainage" --folder "Inbox/Projects/1234 Elm St" DROP

Each Outlook folder belongs to one job (meta outlook_folders): the first import links it, later ones can leave
--folder out when the job has only one, and a folder linked to another job is refused (link_folder). `--list` shows a
job's folders, `--unlink FOLDER` drops one (its emails stay).

Each message in DROP is one of:
    <name>.eml    a whole MIME message (headers, body, attachments inside it)
    <name>.msg    an Outlook message file (dragged out of Outlook)
    <name>.json   a message as a connector gives it (MESSAGE_FIELDS), with its attachments as files beside it

What happens to them
--------------------
- The Outlook folder is one top-level `files` row of kind "mailbox" whose path is projectdb.OUTLOOK_PREFIX + the
  folder ("<outlook>\\Inbox\\Projects\\1234 Elm St"). Each message becomes an email inside it, stored exactly as a
  message in a .pst is (mail.py): "Folder", From, To, Cc, Date, Subject and thread headers, the attachment names,
  the body. So search, people, threads, story lines and checks treat it like any other email of the job.
- Attachments are read like a .pst's: each is written to a temporary file, read by its own reader (a PDF as a PDF,
  a zip unpacked...) and deleted; the database keeps what was read and that it came from this email. Signature
  pictures aren't read (mail.layout_picture), and an attachment identical to a file already read is a duplicate.
- A .json message must say which Outlook folder it came from ("folder"); one from another folder is refused and left
  in DROP, so a connector search that strayed outside the folder adds nothing (folder_matches).
- A message already in the database is skipped: one imported before, or the same message read from a .pst or .msg in
  the job folder (the same Message-ID: props email.message_id).
- Once a message is stored and committed, its files in DROP are deleted (they were temporary). A message that can't
  be read is left in DROP and reported, so nothing is lost silently.
- Nothing in Outlook or the job folder is touched; the job folder stays protected against writes (readonly.protect).
- The automatic connections are rebuilt at the end (as after a run) unless --no-intel; then meta mail_added tells
  the next run they are out of date (intel.up_to_date).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from email.utils import parsedate_to_datetime
from pathlib import Path

from . import mail, projectdb, readonly
from .extract import html_to_text
from .job import Child, Job
from .pipeline import Runner, file_id, now, remove_tree
from .store import Store

log = logging.getLogger("analyzer")

# The fields of a .json message (all optional except one of body / body_html; unknown fields are ignored):
#   message_id   the Message-ID header ("<abc@mail.example.com>"): what tells a message apart from a copy of it
#   date         when it was sent or received: ISO 8601 ("2026-10-03T09:15:00-04:00") or an email Date header
#   from, to, cc, bcc   as the email shows them: "Robin Lee <rlee@example.com>", several separated by "; " or a list
#   subject, body (plain text), body_html (used when there is no body)
#   in_reply_to, references   thread headers, when the connector gives them
#   attachments  [{"name": "RFI 12.pdf", "file": "RFI 12.pdf"}]: "file" is a file in the drop folder ("name" is the
#                attachment's name in the email, default the file's name)
#   folder       REQUIRED: the Outlook folder the message is filed in, as Outlook shows it ("Inbox/Projects/1234 Elm
#                St", or only its name "1234 Elm St"); a message from another folder is refused (folder_matches)
MESSAGE_FIELDS = ("message_id", "date", "from", "to", "cc", "bcc", "subject", "body", "body_html", "in_reply_to",
                  "references", "attachments", "folder")
# Meta key of the job's Outlook folders: a JSON list of folders as typed ("Inbox/Projects/1234 Elm St").
LINKS = "outlook_folders"
MESSAGE_FILES = (".eml", ".msg", ".json")


class OutlookError(Exception):
    """The import can't start (no folder name, the drop folder is missing or inside the job folder)."""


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


def folder_matches(said: str, folder: str) -> bool:
    """True when a message's folder (`said`, as the connector gives it) is the import's folder: the same path, or,
    when it gives only a folder name, the same last part.

    >>> folder_matches("Inbox/Projects/1234 Elm St", "inbox/projects/1234 elm st"), folder_matches("1234 Elm St", "Inbox/Projects/1234 Elm St")
    (True, True)
    >>> folder_matches("Inbox/Projects/5678 Oak Ave", "Inbox/Projects/1234 Elm St"), folder_matches("", "Inbox")
    (False, False)
    """
    said, want = folder_key(said), folder_key(folder)
    if not said:
        return False
    return said == want or ("/" not in said and said == want.rsplit("/", 1)[-1])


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
            db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
            try:
                row = db.execute("SELECT value FROM meta WHERE key = ?", (LINKS,)).fetchone()
            finally:
                db.close()
        except sqlite3.Error:
            continue
        if row and any(folder_key(f) == want for f in json.loads(row[0] or "[]")):
            return path
    return None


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
    shown = "/".join(p.strip() for p in folder.replace("\\", "/").split("/") if p.strip())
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


def _listing(value) -> str:
    """A list of addresses as one header value ("a; b"), or the text as it is."""
    if isinstance(value, (list, tuple)):
        return "; ".join(str(v) for v in value if v)
    return str(value or "")


def _iso(value: str) -> str | None:
    """A date as ISO 8601 text: ISO text as it is, an email Date header converted, anything else unchanged."""
    value = str(value or "").strip()
    if not value or value[:4].isdigit():
        return value or None
    try:
        return parsedate_to_datetime(value).isoformat()
    except (TypeError, ValueError):
        return value


def _from_json(path: Path, drop: Path, folder: str, scratch: Path) -> tuple[str, str | None, str | None, str,
                                                                         list[Child], list[Path]]:
    """A .json message: (text, date, sender, subject, attachment children, its attachment files in the drop).
    Raises ValueError for a message that doesn't say it is filed in `folder`. An attachment bigger than a signature
    picture is copied into `scratch` and handed over as a file (Child.src: the pipeline moves it, reads it and deletes
    it), so a message with many big attachments never holds them all in memory; the drop's own file stays until the
    message is stored."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not a message (a JSON object with MESSAGE_FIELDS)")
    if not data.get("folder"):
        raise ValueError("it doesn't say which Outlook folder it came from (\"folder\")")
    if not folder_matches(str(data["folder"]), folder):
        raise ValueError(f"it is from another Outlook folder ({data['folder']}), not {folder}")
    body = str(data.get("body") or "")
    if not body.strip() and data.get("body_html"):
        body = html_to_text(str(data["body_html"]))
    children: list[Child] = []
    names: list[str] = []
    files: list[Path] = []
    for att in data.get("attachments") or []:
        file = (drop / str(att.get("file") or att.get("name") or "")).resolve()
        if not readonly.inside(file, drop.resolve()) or not file.is_file():
            raise ValueError(f"attachment {att.get('file') or att.get('name')!r} isn't a file in the drop folder")
        name = str(att.get("name") or file.name)
        names.append(name)
        files.append(file)
        if file.stat().st_size <= mail.LAYOUT_PICTURE_BYTES:
            mail._attachment(children, name, file.read_bytes())
        else:
            copy = scratch / f"{len(children):04d}{file.suffix}"
            shutil.copyfile(file, copy)
            children.append(Child(inner=name, src=copy))
    date = _iso(data.get("date"))
    sender = _listing(data.get("from")) or None
    subject = str(data.get("subject") or "")
    headers = [("From", sender or ""), ("To", _listing(data.get("to"))), ("Cc", _listing(data.get("cc"))),
               ("Bcc", _listing(data.get("bcc"))), ("Date", date or ""), ("Subject", subject),
               ("Message-ID", str(data.get("message_id") or "")), ("In-Reply-To", str(data.get("in_reply_to") or "")),
               ("References", _listing(data.get("references")))]
    return mail.render(headers, names, body), date, sender, subject, children, files


def read_message(path: Path, drop: Path, folder: str, scratch: Path) -> tuple[Child, list[Path]]:
    """One message file of the drop folder as a virtual email Child for the Outlook folder `folder` (as typed), and
    the drop files it used (itself and, for .json, its attachments). `scratch`: an empty temporary folder for the big
    attachments' copies (_from_json). Raises on a file that isn't a message."""
    ext = path.suffix.lower()
    files = [path]
    if ext == ".json":
        text, date, sender, subject, children, extra = _from_json(path, drop, folder, scratch)
        files += extra
    elif ext == ".msg":
        warnings: list[str] = []
        text, date, sender, subject, children = mail.read_msg(path, warnings.append)
        for warning in warnings:
            log.warning("%s: %s", path.name, warning)
    else:
        text, date, sender, subject, children = mail._parse_mime(path.read_bytes())
    # Where it was filed, first, as for a message in a .pst (mail._pst_message).
    text = f"Folder: {folder}\n{text}"
    stamp = (date or "")[:16].replace("T", " ").replace(":", "")
    return Child(
        inner=f"{stamp} {subject[:60]}".strip() or path.stem,
        text=text, kind="email", doc_date=date, author=sender,
        summary=", ".join([f"email from {sender or '?'}, {date or 'no date'}: {subject[:80]}"]
                          + mail.attachments_note(mail.attachment_names(text), children)),
        children=children,
        key=mail.message_key(folder, mail.header_value(text, "Message-ID"), date, sender, subject, text),
    ), files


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


def import_folder(store: Store, folder: str | None, drop: Path, max_depth: int = 6, processes: bool = True) -> dict:
    """Read the messages in `drop` into the Outlook folder `folder` of the job in `store` (module docstring); with
    folder None, the job's only linked folder (folder_for_import).

    Returns {"folder": its logical path, "added", "already", "failed": [(file name, why)], "attachments",
    "signature_pictures"}. The caller rebuilds the connections (intel) afterwards.
    """
    drop = Path(drop)
    if not drop.is_dir():
        raise OutlookError(f"The drop folder doesn't exist: {drop}")
    roots = [store.get_meta("source_root")] + json.loads(store.get_meta("original_roots", "[]") or "[]")
    if any(r and readonly.inside(drop, Path(r)) for r in roots):
        raise OutlookError("The drop folder must be outside the job folder (Project Analyzer only reads that).")
    folder = folder_for_import(store, folder)
    path = folder_path(folder)
    shown = path[len(projectdb.OUTLOOK_PREFIX):].replace("\\", "/")
    top = file_id(path)
    with store.lock:
        if not store.db.execute("SELECT 1 FROM files WHERE id = ?", (top,)).fetchone():
            store.db.execute(
                "INSERT INTO files(id, root_id, parent_id, depth, path, name, ext, kind, size, mtime, ctime, status) "
                "VALUES (?, ?, NULL, 0, ?, ?, '', 'mailbox', NULL, ?, NULL, 'done')",
                (top, top, path, path.rsplit("\\", 1)[-1], now()))
    store.set_props(top, {"mailbox": {"ids": "message key"}, "outlook": {"folder": shown}})
    store.commit()
    known = known_message_ids(store)
    # The job folder stays protected for the whole import; with none (a job read from Outlook only), an empty
    # folder stands in for it.
    source = store.get_meta("source_root")
    stand_in = None if source and Path(source).is_dir() else Path(tempfile.mkdtemp(prefix="pa-outlook-"))
    runner = Runner(Path(source) if stand_in is None else stand_in, store, workers=1, max_depth=max_depth,
                    processes=processes)
    parent = Job(id=top, path=path, name=path.rsplit("\\", 1)[-1], ext="", kind="mailbox", local=Path(),
                 tmp=runner.tmp_dir / top, depth=0)
    parent.on_child = lambda child: runner.add_inside(parent, child)
    result = {"folder": path, "added": 0, "already": 0, "failed": [], "attachments": 0, "signature_pictures": 0}
    runner.open_readers()
    try:
        messages = sorted(p for p in drop.iterdir() if p.is_file() and p.suffix.lower() in MESSAGE_FILES)
        used = {f for p in messages if p.suffix.lower() == ".json" for f in _json_attachment_files(p, drop)}
        for message in messages:
            if message.resolve() in used:
                continue  # a .json message's attachment that happens to be an .eml or .msg: read with it
            scratch = runner.tmp_dir / "attachments"
            remove_tree(scratch)
            scratch.mkdir(parents=True, exist_ok=True)
            try:
                child, files = read_message(message, drop, shown, scratch)
            except Exception as error:  # noqa: BLE001 - one bad message must not stop the others
                log.warning("not a message that can be read, left in the drop folder: %s (%s)", message.name, error)
                result["failed"].append((message.name, str(error)[:200]))
                continue
            message_id = mail.header_value(child.text, "Message-ID").lower()
            if message_id and message_id in known:
                result["already"] += 1
            else:
                before = _messages(store, top)
                parent.add_child(child)
                store.commit()
                if _messages(store, top) > before:
                    result["added"] += 1
                    result["attachments"] += sum(not c.layout for c in child.children)
                    result["signature_pictures"] += sum(c.layout for c in child.children)
                else:
                    result["already"] += 1  # the same key as a message imported before (one without a Message-ID)
                if message_id:
                    known.add(message_id)
            for file in files:
                try:
                    os.remove(file)
                except OSError as error:
                    log.warning("could not delete %s from the drop folder: %s", file.name, error)
        store.update(top, status="done", summary=f"{_messages(store, top)} messages read from Outlook folder {shown}",
                     finished=now())
        if result["added"]:
            store.set_meta("mail_added", projectdb.js_now())
        store.commit()
    finally:
        runner.finish()
        if stand_in is not None:
            readonly.unprotect(stand_in)   # the Runner guards it as the job folder, and it's only ours
            remove_tree(stand_in)
    return result


def _json_attachment_files(path: Path, drop: Path) -> set[Path]:
    """The drop files a .json message names as its attachments (none when it can't be read: read_message reports
    that)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {(drop / str(a.get("file") or a.get("name") or "")).resolve() for a in data.get("attachments") or []}
    except (OSError, ValueError, AttributeError, TypeError):
        return set()


def _messages(store: Store, top: str) -> int:
    """How many messages the Outlook folder's row has."""
    return store.query("SELECT COUNT(*) AS n FROM files WHERE parent_id = ?", (top,))[0]["n"]
