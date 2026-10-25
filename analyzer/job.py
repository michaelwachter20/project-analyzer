"""What a handler works on (one file) and what it hands back (text, facts, and files found inside it)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


@dataclass
class Child:
    """A file found inside another one (archive member, email attachment, message in a mailbox).

    Either `data` / `src` (a real file, which then goes through its own handler), or `text` (a "virtual" file such as
    one message from a mailbox, already rendered as text, which can still have children of its own).
    """

    inner: str
    data: bytes | None = None
    src: Path | None = None
    mtime: str | None = None
    text: str | None = None
    kind: str | None = None
    summary: str | None = None
    doc_date: str | None = None
    author: str | None = None
    children: list["Child"] = field(default_factory=list)


class Skip(Exception):
    """The file can't be read by design (binary data in a text extension, unreadable format...)."""


class PasswordProtected(Exception):
    pass


@dataclass
class Job:
    id: str
    path: str  # logical path, relative to the source
    name: str
    ext: str
    kind: str
    local: Path  # a readable copy on the local disk
    out: Path  # this file's output folder
    tmp: Path  # scratch folder, deleted afterwards
    depth: int
    sections: list[tuple[str, str]] = field(default_factory=list)
    facts: dict = field(default_factory=dict)
    summary: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    doc_date: str | None = None
    author: str | None = None
    # Set by the pipeline: children are processed as soon as they're found, so a mailbox with 100,000 messages
    # never has to sit in memory.
    on_child: Callable[[Child], None] | None = None
    child_count: int = 0
    # References to other files (kind, as written, where in this file); resolved later by references.py.
    refs: list[tuple[str, str, str]] = field(default_factory=list)

    def add_ref(self, kind: str, raw: str, where: str = "") -> None:
        if raw and (kind, raw, where) not in self.refs:
            self.refs.append((kind, raw, where))

    def add_child(self, child: Child) -> None:
        self.child_count += 1
        if self.on_child is None:
            raise RuntimeError("no child handler set")
        self.on_child(child)

    def add_text(self, title: str, body: str) -> None:
        body = (body or "").strip()
        if body:
            self.sections.append((title, body))

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def scratch(self) -> Path:
        self.tmp.mkdir(parents=True, exist_ok=True)
        return self.tmp

    @property
    def chars(self) -> int:
        return sum(len(body) for _, body in self.sections)
