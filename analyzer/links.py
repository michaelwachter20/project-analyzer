"""Links from the reports to the job's own files.

The project database keeps no copies of the files, so a report links to the real file in the job folder
(`file:///E:/Jobs/Elm%20Street/Documents/minutes.docx`): clicking it opens the file itself, as long as the drive is
attached. A file found inside another one (an email attachment, an archive member) links to the file that holds it.
The label always shows the full logical path ("Email\\RFI 12.msg::sketch.pdf"), so it's clear which file is meant.
"""

from __future__ import annotations

import urllib.parse
from pathlib import Path

from .projectdb import OUTLOOK_PREFIX, USER_PREFIX


class Linker:
    """Builds links for one project database (read once, at creation)."""

    def __init__(self, store):
        self.root = store.get_meta("source_root") or store.get_meta("source") or ""
        # The job's User Knowledge folder, for the user's own documents (paths starting with USER_PREFIX).
        self.user_root = store.get_meta("user_knowledge_root") or ""
        self.rows = {r["id"]: (r["path"], r["root_id"]) for r in store.query("SELECT id, path, root_id FROM files")}

    def path(self, file_id: str) -> str:
        """The logical path of a file (its id when unknown)."""
        return self.rows.get(file_id, (file_id, None))[0]

    def url(self, file_id: str) -> str | None:
        """file:/// URL of the file in the job folder, or of the top-level file holding it; None when unknown or not on
        the drive (an email read from Outlook)."""
        row = self.rows.get(file_id)
        if not row:
            return None
        top = self.rows.get(row[1], row)[0].split("::")[0]
        if top.startswith(OUTLOOK_PREFIX):
            return None
        root = self.root
        if top.startswith(USER_PREFIX):
            root, top = self.user_root, top[len(USER_PREFIX):]
        if not root:
            return None
        return "file:///" + urllib.parse.quote((Path(root) / top).as_posix(), safe="/:")

    def md(self, file_id: str, where: str = "") -> str:
        """A Markdown link "[path (where)](file:///...)"; the plain label when there's no URL. Square brackets in the
        label become parentheses so they can't end the label early."""
        label = (self.path(file_id) + (f" ({where})" if where else "")).replace("[", "(").replace("]", ")")
        url = self.url(file_id)
        return f"[{label}]({url})" if url else label
