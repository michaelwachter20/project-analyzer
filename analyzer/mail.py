"""Email: single messages (.msg, .eml, .mht) and mailboxes (.pst, .ost, .mbox).

Each message becomes text (headers + body); its attachments become children that go through their own handlers.

Where this sits
---------------
pipeline.Runner calls `handle_email` for kind "email" and `handle_mailbox` for kind "mailbox" (see HANDLERS at the
bottom and kinds.py). Like every handler, they read the temporary copy in `job.local`.

    .msg        Outlook message files, read with the extract-msg library (_handle_msg)
    .eml, .mht  MIME messages (and MHTML web archives, which use the same format), read with Python's email package
                (_parse_mime)
    .mbox       Unix mailbox (many MIME messages in one file), read with Python's mailbox module (_handle_mbox)
    .pst, .ost  Outlook data files, read with libpff's Python binding `pypff` (_handle_pst)

How messages are recorded
-------------------------
- A single message file: its text goes into an "Email" section of its stored text; each attachment becomes a
  real-file Child (bytes in memory) that the pipeline writes to a temporary file and reads with its own handler
  (a PDF attachment is read as a PDF, a zipped attachment is unpacked, an attached .msg is read as an email...).
- A mailbox: every message becomes a *virtual* Child (`text` set, kind "email"): it gets its own `files` row and
  stored text (section "Message") without a handler, and its attachments are that child's children.
  Messages are handed over one at a time as they are read (job.add_child processes each completely before the next
  is read), so even a mailbox with 100,000 messages never sits in memory - at most one message and its attachments.

The text of a message (render) is "Header: value" lines, an "Attachments: a; b" line, a blank line, then the body.
intel.py relies on exactly this layout, in sections titled "Email" or "Message", to read senders, dates and the
thread headers (THREAD_HEADERS) that tie replies to the messages they answer.

Known limits
------------
- Messages that can't be read inside a .pst/.ost are counted and reported as a warning; nothing is recovered from them.
- Calendar items, contacts and tasks in a .msg are read like messages (plus location / start / end when present).
- Attachments are held in memory as bytes until the pipeline has read them, so one message with very large
  attachments uses that much memory for a moment.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import io
import mailbox
import re
import zipfile
from datetime import timezone
from email.message import EmailMessage
from email.utils import parsedate_to_datetime

from .extract import decode_text, html_to_text
from .job import Child, Job, PasswordProtected

# Kept in the extracted text so replies can be tied to the messages they answer (see intel.py threads).
THREAD_HEADERS = ("Message-ID", "In-Reply-To", "References")

# Pictures Outlook and Word put into an email's layout themselves: signature logos and social-media icons
# ("Outlook-a1b2c3d4.png", "Outlook-facebook.png", "Outlook-Image remo.jpg") and Word's signature pictures
# ("~WRD0042.jpg"). Small ones are a logo or a signature, never worth reading, and one company's logo can be in
# thousands of emails. Pasted screenshots are called image001.png and are always read: they are often small too and
# carry text (a table, a part of a drawing). The same logo under another name is recognised by its content
# (pipeline.Runner._signature_picture).
LAYOUT_PICTURE_BYTES = 30 * 1024
_LAYOUT_PICTURE = re.compile(r"^(?:outlook-[^\\/]*|~wrd\d+)\.(?:png|jpe?g|gif|bmp)$", re.I)
# The pipeline numbers a second attachment of the same name: "Outlook-Image remo (2).gif".
_NUMBERED = re.compile(r" \(\d+\)(?=\.[^.]+$)")


def layout_picture(name: str, size: int) -> bool:
    """True for a small picture Outlook or Word put into the email's layout (a logo, a signature, a social icon):
    named like _LAYOUT_PICTURE and at most LAYOUT_PICTURE_BYTES. Such attachments are listed in the email's
    "Attachments:" line but not read.

    >>> layout_picture("Outlook-a1b2c3d4.png", 22284), layout_picture("~WRD0042.jpg", 823)
    (True, True)
    >>> layout_picture("Outlook-Image remo (2).gif", 42), layout_picture("image001.png", 900)
    (True, False)
    >>> layout_picture("Outlook-photo.jpg", 2_000_000)
    False
    """
    return size <= LAYOUT_PICTURE_BYTES and bool(_LAYOUT_PICTURE.match(_NUMBERED.sub("", name.strip())))


def _attachment(children: list[Child], name: str, data: bytes) -> None:
    """Add one attachment to `children`, marked `layout` when it is a signature picture (layout_picture): the
    pipeline then doesn't read or record it."""
    children.append(Child(inner=name, data=data, layout=layout_picture(name, len(data))))


def attachments_note(names: list[str], children: list[Child]) -> list[str]:
    """Summary phrases for a message's attachments: "N attachments" and "N signature pictures not read"."""
    read = sum(not c.layout for c in children)
    skipped = len(children) - read
    return ([f"{read} attachment{'s' if read != 1 else ''}"] if read else []) + (
        [f"{skipped} signature picture{'s' if skipped != 1 else ''} not read"] if skipped else [])


def render(headers: list[tuple[str, str]], attachments: list[str], body: str) -> str:
    """Turn one message into the text stored for it.

    headers      (name, value) pairs in the order to show; pairs with an empty value are left out.
    attachments  attachment file names; listed on one "Attachments:" line when there are any.
    body         the message body as plain text.
    Example:
        render([("From", "a@x.com"), ("Cc", ""), ("Subject", "RFI 12")], ["plan.pdf"], "See attached.\\n")
        -> "From: a@x.com\\nSubject: RFI 12\\nAttachments: plan.pdf\\n\\nSee attached."
    """
    lines = [f"{k}: {v}" for k, v in headers if v]
    if attachments:
        lines.append("Attachments: " + "; ".join(attachments))
    return "\n".join(lines) + "\n\n" + (body or "").strip()


def _iso(value) -> str | None:
    """A message date as ISO 8601 text, or None when empty.

    Accepts a datetime (from extract-msg / pypff) or an email Date header string such as
    "Tue, 05 Mar 2024 09:15:00 -0800" (-> "2024-03-05T09:15:00-08:00"). A string that can't be parsed is returned
    unchanged, so the original text is never lost.
    """
    if value is None or value == "":
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    try:
        return parsedate_to_datetime(str(value)).isoformat()
    except (TypeError, ValueError):
        return str(value)


def sniff_ext(data: bytes) -> str:
    """Guess a file extension for an attachment that came without a name.

    Looks at the first bytes ("magic numbers"): PDF, OLE (old Office / .msg), PNG, JPEG, TIFF, GIF, zip (looking inside
    to tell .docx / .xlsx / .pptx / .vsdx from a plain .zip), RTF. Anything else is ".bin" (kind "unknown", which the
    pipeline then sniffs for text). The extension decides which handler the attachment goes to.
    """
    head = data[:8]
    if head.startswith(b"%PDF"):
        return ".pdf"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return ".msg"  # OLE: could also be .doc/.xls; the handlers report it if wrong
    if head.startswith(b"\x89PNG"):
        return ".png"
    if head.startswith(b"\xff\xd8"):
        return ".jpg"
    # TIFF, little-endian ("II") and big-endian ("MM") variants.
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return ".tif"
    if head.startswith(b"GIF8"):
        return ".gif"
    if head.startswith(b"PK"):
        # A zip container. Office Open XML files are zips with a known top folder inside.
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        except zipfile.BadZipFile:
            return ".zip"
        for prefix, ext in (("word/", ".docx"), ("xl/", ".xlsx"), ("ppt/", ".pptx"), ("visio/", ".vsdx")):
            if any(n.startswith(prefix) for n in names):
                return ext
        return ".zip"
    if head.startswith(b"{\\rtf"):
        return ".rtf"
    return ".bin"


# --- .eml / .mht / mbox messages (Python's email package) -------------------------------------------------------------


def _header(msg, name: str) -> str:
    """One header of a parsed message as text, "" when it has none. Python's email package raises on some damaged
    ones (IndexError for 'To: "', AttributeError for 'To: js@[10.0.0.1'): those are given as they were written, so one
    bad header doesn't lose the message."""
    try:
        return str(msg.get(name, ""))
    except Exception:  # noqa: BLE001 - the parser's own errors, of many kinds
        return next((str(v).strip() for k, v in msg.raw_items() if k.lower() == name.lower()), "")


def _part_text(part) -> str:
    """The text of a plain or HTML body part, HTML turned into text; "" for None. A part in a character set Python
    doesn't know ('windows-874', 'x-unknown') is decoded like a text file (extract.decode_text)."""
    if part is None:
        return ""
    try:
        content = part.get_content()
    except (KeyError, LookupError, UnicodeError):
        content = decode_text(part.get_payload(decode=True) or b"") or ""
    return html_to_text(content) if part.get_content_type() == "text/html" else content


def _attached_parts(part, body: list, in_alternative: bool = False):
    """Every part of a message that isn't its body: attachments and pictures, however deep the sending program put
    them. email's own iter_attachments looks at the top level only, so an Apple Mail message (its PDF beside the HTML
    version, inside the "alternative" part), a digitally signed one and a pasted screenshot next to a real attachment
    lost theirs. A scanner's email that is nothing but a PDF gives that PDF.

    body            the parts already read as the message's text (compared by identity).
    in_alternative  the part is inside a multipart/alternative: a nameless text part there is one more version of
                    the same message (a calendar invitation's, say), not an attachment.
    An attached email is given whole; its own attachments come out when it is read in turn."""
    if part.get_content_maintype() == "multipart":
        if part.is_multipart():
            inside = in_alternative or part.get_content_subtype() == "alternative"
            for sub in part.iter_parts():
                yield from _attached_parts(sub, body, inside)
    elif not any(part is b for b in body) and not (
            in_alternative and part.get_content_maintype() == "text" and not part.get_filename()):
        yield part


def _parse_mime(raw: bytes) -> tuple[str, str | None, str | None, str, list[Child]]:
    """Returns (text, date, sender, subject, attachment children) for one MIME message.

    raw       the complete message (headers + body) as bytes, e.g. a whole .eml file or one message from an mbox.
    text      render() of the From/To/Cc/Bcc/Date/Subject and thread headers, attachment names and body.
    date      the Date header as ISO text (or the raw header if unparsable), None if absent.
    sender    the From header, None if absent.
    subject   the Subject header ("" if absent).
    children  one real-file Child per attachment (bytes in memory). An attached email (message/rfc822) is passed on
              as its raw bytes and named .eml so it is read as an email in turn. Nameless attachments are called
              attachment_<n><guessed extension>. Attachments that can't be decoded or are empty are skipped;
              signature pictures are marked `layout` (layout_picture: the pipeline doesn't read them).
    The body is the plain-text part if it says anything, otherwise the HTML part turned into text.
    """
    # policy.default gives the modern EmailMessage API (get_body, iter_parts) and decodes encoded headers
    # (e.g. "=?utf-8?q?...?=") into readable text.
    msg: EmailMessage = email.message_from_bytes(raw, policy=email.policy.default)  # type: ignore[assignment]
    headers = [(k, _header(msg, k)) for k in ("From", "To", "Cc", "Bcc", "Date", "Subject") + THREAD_HEADERS]
    plain, rich = msg.get_body(preferencelist=("plain",)), msg.get_body(preferencelist=("html",))
    body = _part_text(plain)
    if not body.strip():   # some programs send an empty plain version next to the real, HTML one
        body = _part_text(rich)
    children: list[Child] = []
    names: list[str] = []
    for index, att in enumerate(_attached_parts(msg, [p for p in (plain, rich) if p is not None]), start=1):
        try:
            data = att.get_payload(decode=True)
            # An attached email has no "decodable" payload: it is a parsed message object. Turn it back into bytes.
            if data is None and att.get_content_type() == "message/rfc822":
                inner = att.get_payload()
                data = inner[0].as_bytes() if isinstance(inner, list) and inner else None
        except Exception:  # noqa: BLE001 - malformed parts are common in old mail
            data = None
        if not data:
            continue
        name = att.get_filename() or f"attachment_{index}{'.eml' if att.get_content_type() == 'message/rfc822' else sniff_ext(data)}"
        names.append(name)
        _attachment(children, name, data)
    return (render(headers, names, body), _iso(_header(msg, "Date")), _header(msg, "From") or None,
            _header(msg, "Subject"), children)


def header_value(text: str, name: str) -> str:
    """One header's value from a rendered message (render: "Name: value" lines before the first blank line), ""
    when it has none.

    >>> header_value("From: a@x.com\\nMessage-ID: <1@x>\\n\\nHi", "Message-ID")
    '<1@x>'
    """
    for line in text.split("\n\n", 1)[0].splitlines():
        if line.startswith(name + ": "):
            return line[len(name) + 2:].strip()
    return ""


def attachment_names(text: str) -> list[str]:
    """The attachment names on a rendered message's "Attachments:" line (render), [] when it has none."""
    names = header_value(text, "Attachments")
    return names.split("; ") if names else []


def _apply(job: Job, text: str, date, sender, subject, children) -> None:
    """Put one parsed single message into its Job: the "Email" section, the attachments as children (each processed
    immediately), the date and sender, and a summary like "email from X, <date>: <subject>" + "N attachments" (and
    "N signature pictures not read" when the text names more attachments than there are children)."""
    job.add_text("Email", text)
    for child in children:
        job.add_child(child)
    job.doc_date = date
    job.author = sender
    job.summary.append(f"email from {sender or '?'}, {date or 'no date'}: {subject[:80]}")
    job.summary.extend(attachments_note(attachment_names(text), children))
    # Kept as a detail so the same message read another way (an Outlook folder, a .pst) is recognised (outlook.py).
    if header_value(text, "Message-ID"):
        job.facts["email"] = {"message_id": header_value(text, "Message-ID")}


# --- .msg (extract-msg) -----------------------------------------------------------------------------------------------


def _msg_attachment_name(att, index: int) -> str:
    """The best file name extract-msg offers for an attachment (long name first, then the 8.3 short name, then
    display names), or attachment_<index> when none is set. Note: no extension is guessed for nameless ones."""
    for attr in ("longFilename", "shortFilename", "name", "displayName"):
        value = getattr(att, attr, None)
        if value and isinstance(value, str):
            return value
    return f"attachment_{index}"


def _handle_msg(job: Job) -> None:
    """Outlook .msg files (read_msg), applied to the Job like any single message; unreadable attachments are
    warnings (status `partial`)."""
    _apply(job, *read_msg(job.local, job.warn))


def read_msg(path, warn) -> tuple[str, str | None, str | None, str, list[Child]]:
    """One Outlook .msg file: (text, date, sender, subject, attachment children), as _parse_mime gives for a MIME
    message: headers, body (plain text, else HTML turned into text) and attachments, via extract-msg.

    Also picks up Location / Start / End for meeting requests and appointments. An attached email inside the .msg is
    exported as its own .msg and becomes a child read in turn; if export isn't possible, a short text version (subject,
    sender, body) is passed on as a .txt child instead. An attachment that can't be read is skipped and `warn(text)`
    is called. Raises PasswordProtected for encrypted/protected messages; other open errors propagate (`failed`).
    """
    # Imported here so the rest of the analyzer works without extract-msg installed (`analyze.py check` reports it).
    import extract_msg

    try:
        msg = extract_msg.openMsg(str(path))
    except Exception as error:  # noqa: BLE001 - extract-msg raises many types for bad files
        if "encrypt" in str(error).lower() or "password" in str(error).lower():
            raise PasswordProtected(str(error)) from error
        raise
    try:
        def get(attr):
            """Read one property of the message, or None when it is missing or fails to decode."""
            try:
                return getattr(msg, attr, None)
            except Exception:  # noqa: BLE001 - properties decode lazily and may fail
                return None

        body = get("body") or ""
        if not body.strip():
            html_body = get("htmlBody")
            if html_body:
                # extract-msg gives the HTML body as bytes; assumed UTF-8, with bad bytes replaced.
                body = html_to_text(html_body.decode("utf-8", errors="replace") if isinstance(html_body, bytes) else html_body)
        sender = get("sender")
        date = _iso(get("date"))
        subject = get("subject") or ""
        # Same header names as _parse_mime / _pst_message, so intel.py reads every kind of email the same way.
        # (The "References" thread header is not read from .msg files.)
        headers = [("From", sender), ("To", get("to")), ("Cc", get("cc")), ("Bcc", get("bcc")),
                   ("Date", date), ("Subject", subject), ("Message-ID", get("messageId")),
                   ("In-Reply-To", get("inReplyTo"))]
        headers = [(k, str(v)) for k, v in headers if v]
        # Meetings, contacts and tasks carry their details in other fields.
        for attr, label in (("location", "Location"), ("startDate", "Start"), ("endDate", "End")):
            value = get(attr)
            if value:
                headers.append((label, str(value)))

        children: list[Child] = []
        names: list[str] = []
        for index, att in enumerate(get("attachments") or [], start=1):
            name = _msg_attachment_name(att, index)
            try:
                data = att.data
            except Exception as error:  # noqa: BLE001
                warn(f"attachment {name} could not be read: {error}")
                continue
            if data is None:
                continue
            if not isinstance(data, (bytes, bytearray)):
                # An attached email (a message inside the message).
                # extract-msg gives it as a message object rather than bytes; try to export it as a .msg file.
                exported = None
                for method in ("exportBytes",):
                    fn = getattr(data, method, None)
                    if fn:
                        try:
                            exported = fn()
                        except Exception:  # noqa: BLE001
                            exported = None
                if exported:
                    data = exported
                    if not name.lower().endswith(".msg"):
                        name += ".msg"
                else:
                    # Fallback: keep at least its subject, sender and body as a small text file.
                    inner_body = getattr(data, "body", "") or ""
                    inner_subject = getattr(data, "subject", "") or ""
                    data = render([("Subject", inner_subject), ("From", str(getattr(data, "sender", "") or ""))], [], inner_body).encode("utf-8")
                    name += ".txt"
            names.append(name)
            _attachment(children, name, bytes(data))
        return render(headers, names, body), date, str(sender) if sender else None, str(subject), children
    finally:
        # Releases the file handle on the local copy (otherwise it couldn't be deleted afterwards on Windows).
        try:
            msg.close()
        except Exception:  # noqa: BLE001
            pass


def handle_email(job: Job) -> None:
    """Handler for kind "email": .msg via extract-msg; .eml / .mht (and anything else of this kind) as MIME.

    Sets an "Email" section, author (sender), doc_date, summary, and one child per attachment. The whole file is read
    into memory, which is fine for single messages.
    """
    if job.ext == ".msg":
        _handle_msg(job)
    else:
        _apply(job, *_parse_mime(job.local.read_bytes()))


# --- Mailboxes ----------------------------------------------------------------------------------------------------------


def handle_mailbox(job: Job) -> None:
    """Handler for kind "mailbox": .mbox with Python's mailbox module, .pst/.ost with libpff.

    Every message becomes a virtual child (its own `files` row and stored text); attachments become that message's
    children. Summary: "N messages" (mbox) or "N messages, N attachments" (pst/ost).
    """
    if job.ext == ".mbox":
        _handle_mbox(job)
    else:
        _handle_pst(job)


def _handle_mbox(job: Job) -> None:
    """Read a Unix mbox file message by message; each becomes a virtual email child named "<NNNNNN> <subject>".

    The 6-digit running number keeps names unique and in file order even when subjects repeat ("RE: RFI 12").
    A message that can't be read is skipped and counted (a warning, status `partial`), as in a .pst. An error while its
    child is processed stops the handler (status `failed`); messages already handed over stay recorded.
    """
    # create=False: never create a file if it's missing (it never is: job.local is the copy just made).
    box = mailbox.mbox(str(job.local), create=False)
    count = failed = 0
    for index, message in enumerate(box, start=1):
        try:
            text, date, sender, subject, children = _parse_mime(message.as_bytes())
        except Exception:  # noqa: BLE001 - one damaged message shouldn't stop the mailbox
            failed += 1
            continue
        job.add_child(Child(inner=f"{index:06d} {subject[:60]}", text=text, kind="email", doc_date=date,
                            author=sender, summary=", ".join([f"email from {sender or '?'}: {subject[:80]}"]
                                                             + attachments_note(attachment_names(text), children)),
                            children=children,
                            key=message_key("", message.get("Message-ID"), date, sender, subject, text)))
        count += 1
    job.facts["mailbox"] = {"ids": "message key"}
    job.summary.append(f"{count} messages")
    if failed:
        job.warn(f"{failed} damaged messages could not be read")


def message_key(folder: str, message_id, date, sender, subject: str, text: str) -> str:
    """What identifies a message in a mailbox whatever its position: its folder and Message-ID header, or, for a
    message without one (drafts, some internal Exchange mail), its date, sender, subject and the start of its text.
    The same message in a mailbox exported again gets the same key (Child.key)."""
    message_id = str(message_id or "").strip()
    if message_id:
        return f"{folder}|{message_id}"
    digest = hashlib.sha1(f"{date}|{sender}|{subject}|{text[:4000]}".encode("utf-8", "replace")).hexdigest()
    return f"{folder}|no-id:{digest}"


def _safe(value, default=""):
    """Call `value` (or return it, if it isn't callable) and return `default` if that raises.

    libpff raises on damaged records when a property is read, so every read goes through this, usually as
    `_safe(lambda: message.subject, "")`. The lambda is called right away, so it always sees the current loop values.
    """
    try:
        return value() if callable(value) else value
    except Exception:  # noqa: BLE001 - libpff raises on damaged records
        return default


def _decode(value) -> str:
    """Text from a libpff value: str as is, bytes as UTF-8, else Windows-1252, else UTF-8 with bad bytes replaced;
    None -> "". Anything else is converted with str()."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        for encoding in ("utf-8", "cp1252"):
            try:
                return value.decode(encoding)
            except UnicodeDecodeError:
                continue
        # Only reached for the few bytes cp1252 doesn't define (0x81, 0x8D, 0x8F, 0x90, 0x9D).
        return value.decode("utf-8", errors="replace")
    return str(value)


def _local_time(when):
    """A time libpff gives (UTC, without saying so) in this computer's time zone, which is then written with it
    ("2026-03-05T17:15:00-08:00"). As plain UTC, mail sent on an American evening was dated the next day."""
    try:
        return when.replace(tzinfo=timezone.utc).astimezone()
    except (AttributeError, OSError, OverflowError, ValueError):   # None, or a year Windows can't convert
        return when


def _pst_attachment_name(att, index: int, data: bytes) -> str:
    """An attachment's file name from libpff, or attachment_<index><guessed extension> when it has none.

    The attributes are tried in order; if none is present and non-empty, the fallback name is used.
    """
    for attr in ("name", "long_filename", "filename"):
        value = _safe(lambda: getattr(att, attr, None), None)
        if value:
            return _decode(value)
    return f"attachment_{index}{sniff_ext(data)}"


def _handle_pst(job: Job) -> None:
    """Read an Outlook .pst/.ost with libpff, walking every folder from the root, one message at a time.

    Damaged messages and folders are skipped and counted; if there are any, a warning says how many (status
    `partial`). Raises PasswordProtected when libpff's open error mentions a password or encryption; other open
    errors propagate (`failed`).
    """
    # Imported here so the rest of the analyzer works without libpff installed (`analyze.py check` reports it).
    import pypff

    pst = pypff.file()
    try:
        pst.open(str(job.local))
    except Exception as error:  # noqa: BLE001
        if "encrypt" in str(error).lower() or "password" in str(error).lower():
            raise PasswordProtected(str(error)) from error
        raise
    # Running totals updated by _walk_pst / _pst_message; "failed" counts damaged messages AND damaged folders.
    counts = {"messages": 0, "failed": 0, "attachments": 0}
    try:
        root = pst.get_root_folder()
        _walk_pst(root, "", job, counts)
    finally:
        # Close even after an error, so the local copy isn't left locked.
        pst.close()
    job.summary.append(f"{counts['messages']} messages, {counts['attachments']} attachments")
    job.facts["mailbox"] = {"ids": "message key"}
    if counts["failed"]:
        job.warn(f"{counts['failed']} damaged messages could not be read")


def _walk_pst(folder, folder_path: str, job: Job, counts: dict) -> None:
    """Hand every message in `folder` to the pipeline (job.add_child), then do the same for each subfolder, depth
    first (recursive).

    folder_path is the path of the parent folder, e.g. "/Top of Outlook data file/Inbox"; this folder's name is added
    to it. A message whose reading or processing raises is counted in counts["failed"] and skipped, so one damaged
    message (or a failure while processing one of its attachments) doesn't stop the mailbox.
    """
    name = _decode(_safe(lambda: folder.name, "")) or ""
    # The root folder normally has no name, so it adds nothing to the path.
    here = f"{folder_path}/{name}" if name else folder_path
    for i in range(_safe(lambda: folder.number_of_sub_messages, 0) or 0):
        try:
            message = folder.get_sub_message(i)
            job.add_child(_pst_message(message, here, i, counts))
            counts["messages"] += 1
        except Exception:  # noqa: BLE001 - one damaged message shouldn't stop the mailbox
            counts["failed"] += 1
    for j in range(_safe(lambda: folder.number_of_sub_folders, 0) or 0):
        try:
            _walk_pst(folder.get_sub_folder(j), here, job, counts)
        except Exception:  # noqa: BLE001
            counts["failed"] += 1


def _pst_message(message, folder_path: str, index: int, counts: dict) -> Child:
    """Turn one libpff message into a virtual email Child, with its attachments (read into memory) as children.

    Header values come from the message's stored internet headers ("transport headers") when present, since those
    hold the full From/To/Cc and thread headers; otherwise only Outlook's sender display name is known. The date is
    the Date header, as for an .eml (so the same message gets the same date from both), else the delivery time, else
    the time it was sent, else when it was created (_local_time).
    The text gets an extra "Folder:" line (where it was filed in Outlook). Child.inner is
    "<folder path>/<NNNNNN> <first 60 characters of the subject>", numbered from 1 within the folder.
    counts["attachments"] is increased per attachment; unreadable or empty attachments are skipped silently.
    """
    subject = _decode(_safe(lambda: message.subject, ""))
    sender = _decode(_safe(lambda: message.sender_name, ""))
    raw_headers = _decode(_safe(lambda: message.transport_headers, ""))
    # Parse the stored header block like the top of an .eml; messages that never went over the internet (drafts,
    # some internal Exchange mail) have none.
    parsed = email.message_from_string(raw_headers, policy=email.policy.default) if raw_headers else None

    def header(key):
        """The value of one header from the stored internet headers, "" when missing."""
        return _header(parsed, key) if parsed is not None else ""

    when = _safe(lambda: message.delivery_time, None) or _safe(lambda: message.client_submit_time, None) \
        or _safe(lambda: message.creation_time, None)
    date = _iso(header("Date")) or _iso(_local_time(when))
    body = _decode(_safe(lambda: message.plain_text_body, b""))
    if not body.strip():
        html_body = _decode(_safe(lambda: message.html_body, b""))
        if html_body:
            body = html_to_text(html_body)
    children: list[Child] = []
    names: list[str] = []
    for k in range(_safe(lambda: message.number_of_attachments, 0) or 0):
        try:
            att = message.get_attachment(k)
            # The size from the `size` property, or from get_size() if that gives nothing. (Note: `att.get_size` itself
            # is looked up outside _safe, so if it doesn't exist the AttributeError skips the attachment.)
            size = _safe(lambda: att.size, 0) or _safe(att.get_size, 0) or 0
            data = att.read_buffer(size) if size else b""
        except Exception:  # noqa: BLE001
            continue
        if not data:
            continue
        name = _pst_attachment_name(att, k + 1, data)
        names.append(name)
        _attachment(children, name, data)
        counts["attachments"] += 1
    # Prefer the full From header ("Name <address>") over the display name alone.
    from_line = header("From") or sender
    headers = [("Folder", folder_path), ("From", from_line), ("To", header("To")), ("Cc", header("Cc")),
               ("Date", date or ""), ("Subject", subject)] + [(k, header(k)) for k in THREAD_HEADERS]
    text = render(headers, names, body)
    return Child(
        inner=f"{folder_path.strip('/')}/{index + 1:06d} {subject[:60]}",
        text=text,
        kind="email",
        doc_date=date,
        author=from_line or None,
        summary=", ".join([f"email from {from_line or '?'}, {date or 'no date'}: {subject[:80]}"]
                          + attachments_note(names, children)),
        children=children,
        key=message_key(folder_path, header("Message-ID"), date, from_line, subject, body),
    )


# kind (from kinds.py) -> handler. Merged with extract.HANDLERS in pipeline.HANDLERS.
HANDLERS = {"email": handle_email, "mailbox": handle_mailbox}
