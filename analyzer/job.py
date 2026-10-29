"""What a handler works on (one file) and what it hands back (text, facts, and files found inside it).

The contract between the pipeline (pipeline.Runner) and the handlers (extract.py, mail.py):

    The pipeline builds a Job for one file (a top-level file from the job folder, or a file found inside another
    one), with a readable temporary copy in `job.local`, and calls `HANDLERS[job.kind](job)`. Nothing the handler
    produces is written to disk to keep: the pipeline stores it in the project database (store.py).

    The handler reads `job.local` and fills the Job in:
        job.add_text(title, body)   each piece of extracted text becomes one stored part, labelled `title`
                                    (a page, sheet, layout, slide, message...), as Markdown
        job.facts[...] = ...        structured details, stored as the file's props (title block, EXIF, properties)
        job.summary.append("...")   short phrases joined into the one-line `files.summary` ("12 pages, OCR on 3")
        job.author / job.doc_date   who wrote/sent it and when, from inside the file (`files.author`/`doc_date`)
        job.warn("...")             something went wrong but text was still extracted -> status `partial`
        job.add_child(Child(...))   a file found inside this one; the pipeline processes it at once
        job.add_ref(kind, raw, where)   a reference to another file (xref, link); stored in the `refs` table
        job.scratch()               a temporary folder, deleted after the handler finishes
      Anything a tool must write (a DXF conversion, OCR output, unpacked members) goes in job.scratch(), never next
      to the file and never anywhere kept.

    The handler signals failure by raising:
        PasswordProtected  -> status `password`
        Skip               -> status `no_reader` (the file can't be read by design)
        tools.ToolError or any other exception -> status `failed` (the message goes to `files.error`)
      Text already added before the exception is still stored.

Children are streamed: `add_child` hands each Child to the pipeline immediately (through `on_child`), which records,
stores and extracts it before the handler continues. A mailbox with 100,000 messages therefore never has more than
one message (plus its attachments) in memory.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


@dataclass
class Child:
    """A file found inside another one (archive member, email attachment, message in a mailbox).

    Either `data` / `src` (a real file, which then goes through its own handler), or `text` (a "virtual" file such as
    one message from a mailbox, already rendered as text, which can still have children of its own).

    Exactly one of `data`, `src` or `text` should be set:
        Child(inner="drawings/C-101.dwg", src=unpacked_path, mtime="2024-03-01T10:00:00")   archive member on disk
        Child(inner="RFI 12.pdf", data=b"%PDF...")                                          attachment in memory
        Child(inner="Inbox/000001 RE: RFI 12", text="From: ...", kind="email", children=[...])   mailbox message
    The pipeline records it as a `files` row with path "<parent path>::<inner>" and depth = parent's depth + 1
    (see pipeline.Runner._process_child).
    """

    # Name/path inside the parent, with "/" as separator (archive member path, attachment name, or
    # "<mail folder>/<number> <subject>"). Its last segment becomes the file's name, and its extension decides the
    # kind unless `kind` is given. Two children of the same parent with the same `inner` get the same id, so the
    # second one replaces the first in the database (see the note in pipeline.Runner._process_child).
    inner: str
    # The file's bytes, held in memory (email/mailbox attachments). Written to a temporary file to be read, then deleted.
    data: bytes | None = None
    # A file already on the local disk (e.g. unpacked from an archive into the parent's scratch folder). The pipeline
    # MOVES it into the child's temporary folder and deletes it once read, so it no longer exists at this path.
    src: Path | None = None
    # Modification time recorded inside the parent (e.g. the zip member's date), ISO text; None if unknown.
    mtime: str | None = None
    # Already-extracted text for a virtual file (one mailbox message, headers + body). When set, no handler runs:
    # the text is stored as the child's text directly.
    text: str | None = None
    # Forces the kind instead of guessing it from `inner` (mailbox messages use "email"). When set, the child's
    # `files.ext` is stored as "".
    kind: str | None = None
    # One-line summary for a virtual (text) child, e.g. "email from J. Smith, 2024-03-01: RE: RFI 12".
    summary: str | None = None
    # Date and author/sender from inside the item (virtual children only; real files get theirs from their handler).
    doc_date: str | None = None
    author: str | None = None
    # Files inside this virtual child (a message's attachments). Processed right after the child's own text.
    children: list["Child"] = field(default_factory=list)
    # What identifies the item whatever its position (a mailbox message: its folder and Message-ID). When set, the
    # child's id comes from it instead of from its path, so a mailbox exported again with new mail keeps the ids of
    # the messages already read and only the new ones are read (pipeline.Runner._process_child, analyze.py update).
    key: str | None = None
    # A signature picture (mail.layout_picture: a logo or social icon Outlook or Word put in the email). Not read and
    # not recorded; its fingerprint is remembered so the same picture under another name isn't read either
    # (pipeline.Runner._process_child).
    layout: bool = False


class Skip(Exception):
    """The file can't be read by design (binary data in a text extension, unreadable format...).

    Raise it from a handler with a short reason; the pipeline sets status `no_reader` and stores the reason in
    `files.error`. Example: `raise Skip("binary data, not text")`.
    """


class PasswordProtected(Exception):
    """The file is encrypted or needs a password, so its contents can't be read.

    Raised by handlers (directly, or from a ToolError via extract._check_password). The pipeline sets status
    `password` and stores the message (cut to 1000 characters) in `files.error`. No attempt is made to guess or
    remove passwords.
    """
    pass


@dataclass
class Job:
    """One file being extracted: where its readable copy is, where its outputs go, and what the handler found.

    Created by pipeline.Runner (one per top-level file and one per child), passed to exactly one handler, then stored
    in the project database (text parts, props, refs, the `files` row) by Runner._extract. See the module docstring
    for what a handler may set.
    """

    # The file's id in the `files` table (16 hex characters, see pipeline.file_id).
    id: str
    # For a child: "<parent path>::<inner>", e.g. "Mail.pst::Inbox/000012 RE: RFI 7::drawing.pdf".
    path: str  # logical path, relative to the source
    name: str  # the file name only (last part of the path)
    ext: str  # lower-case extension with the dot (kinds.ext_of), "" when none or for virtual children
    kind: str  # the handler kind (kinds.kind_of), possibly corrected by sniffing (an unknown extension -> "text")
    # <temp>/<id>/source<ext> for every file, top-level or found inside another one (deleted when it's done);
    # virtual text children: Path(), i.e. nothing - no handler reads it.
    local: Path  # a readable temporary copy on the local disk
    # Only created when the handler calls scratch(); removed by the pipeline when the handler returns.
    tmp: Path  # scratch folder, deleted afterwards
    depth: int  # 0 = file on the source; 1 = inside a top-level file; 2 = inside that; ... (limit: Runner.max_depth)
    # Extracted text, in order: (section title, text). Each becomes a stored part labelled with its title. Some titles
    # are special: pipeline.GENERATED_SECTIONS are not scanned for file paths, and intel.py reads "Email"/"Message"
    # sections as email headers + body.
    sections: list[tuple[str, str]] = field(default_factory=list)
    # Structured details, stored as props (Store.set_props: nested dicts become dotted keys). Values must be
    # JSON-friendly; anything else is stored with str().
    facts: dict = field(default_factory=dict)
    # Short phrases, joined with ", " into the one-line `files.summary`.
    summary: list[str] = field(default_factory=list)
    # Problems that didn't stop extraction. Any warning turns status `done` into `partial`; joined with "; " they go
    # into `files.error`.
    warnings: list[str] = field(default_factory=list)
    # When the file was written / sent / taken, and by whom, read from inside the file (not the file system dates).
    # Free text, usually ISO 8601; stored in `files.doc_date` and `files.author`.
    doc_date: str | None = None
    author: str | None = None
    # Which reader produced the text ('pandoc', 'markitdown', 'ezdxf', 'wordcraft'...), stored in `files.reader`.
    reader: str | None = None
    # Set by the pipeline: children are processed as soon as they're found, so a mailbox with 100,000 messages
    # never has to sit in memory.
    on_child: Callable[[Child], None] | None = None
    # How many children of each name this file has handed over so far (lower-cased inner path -> count). Used by the
    # pipeline to keep same-named children apart: the second "image001.png" attachment of one email becomes
    # "image001 (2).png" instead of overwriting the first (pipeline.Runner._process_child).
    child_names: Counter = field(default_factory=Counter)
    # References to other files (kind, as written, where in this file); resolved later by references.py.
    # Examples: ("xref", "P:\\Jobs\\1234\\Base.dwg", "BASE"), ("path in text", "C:\\Data\\x.pdf", "Text").
    refs: list[tuple[str, str, str]] = field(default_factory=list)

    def add_ref(self, kind: str, raw: str, where: str = "") -> None:
        """Note a reference from this file to another one, once.

        kind   what sort of reference: "xref", "linked image", "hyperlink", "path in text", ... (free text, shown in
               reports; references.py treats some kinds specially).
        raw    the target exactly as written in the file; empty values are ignored.
        where  where in this file it was found (xref name, section title, ...), "" if not meaningful.
        Exact repeats of the same (kind, raw, where) are dropped. The pipeline stores the list in the `refs` table
        after the handler finishes.
        """
        # A linear search, fine for the usual handful of references; a file with thousands would be slow-ish.
        if raw and (kind, raw, where) not in self.refs:
            self.refs.append((kind, raw, where))

    def add_child(self, child: Child) -> None:
        """Hand a file found inside this one to the pipeline, which processes it completely before returning.

        Raises RuntimeError if no pipeline is attached (on_child not set), e.g. when a handler is called on its own
        in a test. Exceptions raised while the pipeline processes the child (outside the child's own handler, e.g. a
        disk error writing it) come back out of this call into the parent's handler.
        """
        if self.on_child is None:
            raise RuntimeError("no child handler set")
        self.on_child(child)

    def add_text(self, title: str, body: str) -> None:
        """Add a section of extracted text. Leading/trailing whitespace is removed; empty text adds nothing, so
        handlers can call it without checking."""
        body = (body or "").strip()
        if body:
            self.sections.append((title, body))

    def warn(self, message: str) -> None:
        """Record a problem that didn't stop extraction. The file ends as `partial` instead of `done`."""
        self.warnings.append(message)

    def scratch(self) -> Path:
        """The job's temporary folder, created on first use. Everything in it is deleted when the handler returns,
        so handlers put intermediate files here (OCR output, DXF conversions, unpacked archive members)."""
        self.tmp.mkdir(parents=True, exist_ok=True)
        return self.tmp

    @property
    def chars(self) -> int:
        """Total characters of extracted text in all sections (stored in `files.chars`)."""
        return sum(len(body) for _, body in self.sections)
