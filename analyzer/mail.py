"""Email: single messages (.msg, .eml, .mht) and mailboxes (.pst, .ost, .mbox).

Each message becomes text (headers + body); its attachments become children that go through their own handlers.
"""

from __future__ import annotations

import email
import email.policy
import io
import mailbox
import zipfile
from email.message import EmailMessage
from email.utils import parsedate_to_datetime

from .extract import html_to_text
from .job import Child, Job, PasswordProtected

COMMIT_EVERY = 200
# Kept in the extracted text so replies can be tied to the messages they answer (see intel.py threads).
THREAD_HEADERS = ("Message-ID", "In-Reply-To", "References")


def render(headers: list[tuple[str, str]], attachments: list[str], body: str) -> str:
    lines = [f"{k}: {v}" for k, v in headers if v]
    if attachments:
        lines.append("Attachments: " + "; ".join(attachments))
    return "\n".join(lines) + "\n\n" + (body or "").strip()


def _iso(value) -> str | None:
    if value is None or value == "":
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    try:
        return parsedate_to_datetime(str(value)).isoformat()
    except (TypeError, ValueError):
        return str(value)


def sniff_ext(data: bytes) -> str:
    """Guess a file extension for an attachment that came without a name."""
    head = data[:8]
    if head.startswith(b"%PDF"):
        return ".pdf"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return ".msg"  # OLE: could also be .doc/.xls; the handlers report it if wrong
    if head.startswith(b"\x89PNG"):
        return ".png"
    if head.startswith(b"\xff\xd8"):
        return ".jpg"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return ".tif"
    if head.startswith(b"GIF8"):
        return ".gif"
    if head.startswith(b"PK"):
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


def _parse_mime(raw: bytes) -> tuple[str, str | None, str | None, str, list[Child]]:
    """Returns (text, date, sender, subject, attachment children) for one MIME message."""
    msg: EmailMessage = email.message_from_bytes(raw, policy=email.policy.default)  # type: ignore[assignment]
    headers = [(k, str(msg.get(k, ""))) for k in ("From", "To", "Cc", "Bcc", "Date", "Subject") + THREAD_HEADERS]
    body = ""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is not None:
            content = part.get_content()
            body = html_to_text(content) if part.get_content_type() == "text/html" else content
    except (KeyError, LookupError, UnicodeError):
        body = ""
    children: list[Child] = []
    names: list[str] = []
    for index, att in enumerate(msg.iter_attachments(), start=1):
        try:
            data = att.get_payload(decode=True)
            if data is None and att.get_content_type() == "message/rfc822":
                inner = att.get_payload()
                data = inner[0].as_bytes() if isinstance(inner, list) and inner else None
        except Exception:  # noqa: BLE001 - malformed parts are common in old mail
            data = None
        if not data:
            continue
        name = att.get_filename() or f"attachment_{index}{'.eml' if att.get_content_type() == 'message/rfc822' else sniff_ext(data)}"
        names.append(name)
        children.append(Child(inner=name, data=data))
    date = _iso(msg.get("Date"))
    return render(headers, names, body), date, str(msg.get("From", "")) or None, str(msg.get("Subject", "")), children


def _apply(job: Job, text: str, date, sender, subject, children) -> None:
    job.add_text("Email", text)
    for child in children:
        job.add_child(child)
    job.doc_date = date
    job.author = sender
    job.summary.append(f"email from {sender or '?'}, {date or 'no date'}: {subject[:80]}")
    if children:
        job.summary.append(f"{len(children)} attachments")


# --- .msg (extract-msg) -----------------------------------------------------------------------------------------------


def _msg_attachment_name(att, index: int) -> str:
    for attr in ("longFilename", "shortFilename", "name", "displayName"):
        value = getattr(att, attr, None)
        if value and isinstance(value, str):
            return value
    return f"attachment_{index}"


def _handle_msg(job: Job) -> None:
    import extract_msg

    try:
        msg = extract_msg.openMsg(str(job.local))
    except Exception as error:  # noqa: BLE001 - extract-msg raises many types for bad files
        if "encrypt" in str(error).lower() or "password" in str(error).lower():
            raise PasswordProtected(str(error)) from error
        raise
    try:
        def get(attr):
            try:
                return getattr(msg, attr, None)
            except Exception:  # noqa: BLE001 - properties decode lazily and may fail
                return None

        body = get("body") or ""
        if not body.strip():
            html_body = get("htmlBody")
            if html_body:
                body = html_to_text(html_body.decode("utf-8", errors="replace") if isinstance(html_body, bytes) else html_body)
        sender = get("sender")
        date = _iso(get("date"))
        subject = get("subject") or ""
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
                job.warn(f"attachment {name} could not be read: {error}")
                continue
            if data is None:
                continue
            if not isinstance(data, (bytes, bytearray)):
                # An attached email (a message inside the message).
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
                    inner_body = getattr(data, "body", "") or ""
                    inner_subject = getattr(data, "subject", "") or ""
                    data = render([("Subject", inner_subject), ("From", str(getattr(data, "sender", "") or ""))], [], inner_body).encode("utf-8")
                    name += ".txt"
            names.append(name)
            children.append(Child(inner=name, data=bytes(data)))
        _apply(job, render(headers, names, body), date, str(sender) if sender else None, str(subject), children)
    finally:
        try:
            msg.close()
        except Exception:  # noqa: BLE001
            pass


def handle_email(job: Job) -> None:
    if job.ext == ".msg":
        _handle_msg(job)
    else:
        _apply(job, *_parse_mime(job.local.read_bytes()))


# --- Mailboxes ----------------------------------------------------------------------------------------------------------


def handle_mailbox(job: Job) -> None:
    if job.ext == ".mbox":
        _handle_mbox(job)
    else:
        _handle_pst(job)


def _handle_mbox(job: Job) -> None:
    box = mailbox.mbox(str(job.local), create=False)
    count = 0
    for index, message in enumerate(box, start=1):
        text, date, sender, subject, children = _parse_mime(message.as_bytes())
        job.add_child(Child(inner=f"{index:06d} {subject[:60]}", text=text, kind="email", doc_date=date,
                                  author=sender, summary=f"email from {sender or '?'}: {subject[:80]}", children=children))
        count += 1
    job.summary.append(f"{count} messages")


def _safe(value, default=""):
    try:
        return value() if callable(value) else value
    except Exception:  # noqa: BLE001 - libpff raises on damaged records
        return default


def _decode(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        for encoding in ("utf-8", "cp1252"):
            try:
                return value.decode(encoding)
            except UnicodeDecodeError:
                continue
        return value.decode("utf-8", errors="replace")
    return str(value)


def _pst_attachment_name(att, index: int, data: bytes) -> str:
    for attr in ("name", "long_filename", "filename"):
        value = _safe(lambda: getattr(att, attr, None), None)
        if value:
            return _decode(value)
    return f"attachment_{index}{sniff_ext(data)}"


def _handle_pst(job: Job) -> None:
    import pypff

    pst = pypff.file()
    try:
        pst.open(str(job.local))
    except Exception as error:  # noqa: BLE001
        if "encrypt" in str(error).lower() or "password" in str(error).lower():
            raise PasswordProtected(str(error)) from error
        raise
    counts = {"messages": 0, "failed": 0, "attachments": 0}
    try:
        root = pst.get_root_folder()
        _walk_pst(root, "", job, counts)
    finally:
        pst.close()
    job.summary.append(f"{counts['messages']} messages, {counts['attachments']} attachments")
    if counts["failed"]:
        job.warn(f"{counts['failed']} damaged messages could not be read")


def _walk_pst(folder, folder_path: str, job: Job, counts: dict) -> None:
    name = _decode(_safe(lambda: folder.name, "")) or ""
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
    subject = _decode(_safe(lambda: message.subject, ""))
    sender = _decode(_safe(lambda: message.sender_name, ""))
    raw_headers = _decode(_safe(lambda: message.transport_headers, ""))
    parsed = email.message_from_string(raw_headers, policy=email.policy.default) if raw_headers else None

    def header(key):
        return str(parsed.get(key, "")) if parsed is not None else ""

    when = _safe(lambda: message.delivery_time, None) or _safe(lambda: message.client_submit_time, None) \
        or _safe(lambda: message.creation_time, None)
    date = _iso(when) or _iso(header("Date"))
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
            size = _safe(lambda: att.size, 0) or _safe(att.get_size, 0) or 0
            data = att.read_buffer(size) if size else b""
        except Exception:  # noqa: BLE001
            continue
        if not data:
            continue
        name = _pst_attachment_name(att, k + 1, data)
        names.append(name)
        children.append(Child(inner=name, data=data))
        counts["attachments"] += 1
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
        summary=f"email from {from_line or '?'}, {date or 'no date'}: {subject[:80]}",
        children=children,
    )


HANDLERS = {"email": handle_email, "mailbox": handle_mailbox}
