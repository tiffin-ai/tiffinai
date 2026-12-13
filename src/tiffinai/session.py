"""What has happened in a Claude Code session: the files the agent edited, and what it was already told.

The edit hook records each edited file. The next prompt's map then favours files that changed
alongside them in the past. And everything the hooks send stays in the agent's context, so each
rule is sent once: sending it again costs tokens and says nothing new. When Claude Code compacts
the conversation, what was sent may be gone, so it is all sent again when next needed.

Both live in the local .tiffinai/ cache and are removed after a week.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

from .project import CACHE_DIR, CONTEXT_DIR, Project

SESSIONS = "sessions"
KEEP_DAYS = 7
MAX_FILES = 100  # per session; the oldest are dropped first
SENT = ".sent"  # the folder next to a session's file
# Claude Code's own note in the transcript. Inside any other text the quotes would be escaped.
COMPACTED = b'"subtype":"compact_boundary"'


def _session_file(project: Project, session_id: str | None) -> Path | None:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", session_id or "")[:80]
    return project.cache_dir / SESSIONS / f"{safe}.json" if safe else None


def edited_files(project: Project, session_id: str | None) -> list[str]:
    """Project files the session has edited, oldest first."""
    path = _session_file(project, session_id)
    if not path or not path.exists():
        return []
    try:
        files = json.loads(path.read_text(encoding="utf-8")).get("edited", [])
        return [str(f) for f in files]
    except (OSError, ValueError, AttributeError):
        return []


def record_edit(project: Project, session_id: str | None, file_path: str) -> bool:
    """Note that the session edited a file. Returns False if it isn't a file of this project."""
    path = _session_file(project, session_id)
    rel = project.rel(file_path)
    if not path or Path(rel).is_absolute() or rel.startswith(("../", f"{CACHE_DIR}/", f"{CONTEXT_DIR}/")):
        return False
    files = [f for f in edited_files(project, session_id) if f != rel] + [rel]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"edited": files[-MAX_FILES:]}), encoding="utf-8")
    _prune(path.parent)
    return True


def _prune(folder: Path) -> None:
    cutoff = time.time() - KEEP_DAYS * 86400
    for old in (*folder.glob("*.json"), *folder.glob(f"*{SENT}")):
        try:
            if old.stat().st_mtime < cutoff:
                shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink()
        except OSError:
            pass


class Sent:
    """What one agent in a session has been sent. A subagent has a context of its own, so it is told
    separately (``agent``).

    Each thing sent is an empty file. Claude Code runs hooks side by side when the agent opens
    several files at once, and creating a file is how exactly one of them gets to send it."""

    def __init__(self, project: Project, session_id: str | None, agent: str | None = None):
        path = _session_file(project, session_id)
        self.folder = path.with_suffix(SENT) if path else None
        self.agent = agent or ""

    def claim(self, name: str, text: str) -> bool:
        """Whether ``text`` still has to be sent; if so, it now counts as sent. Changed text is new text."""
        if not self.folder:
            return True  # no session to remember it in
        key = hashlib.sha1(f"{self.agent}\0{name}\0{text}".encode()).hexdigest()[:20]
        try:
            if not self.folder.is_dir():
                self.folder.mkdir(parents=True, exist_ok=True)
                _prune(self.folder.parent)
            os.close(os.open(self.folder / key, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            return False
        except OSError:
            return True  # better sent twice than not at all

    def forget_if_compacted(self, transcript: str | None) -> None:
        """Start over if Claude Code has compacted the conversation since the last look. Only what was
        added to the transcript since then is read."""
        if not self.folder or not transcript or not self.folder.is_dir():
            return
        mark = self.folder / "read-to"
        try:
            size = os.path.getsize(transcript)
            start = int(mark.read_text(encoding="utf-8")) if mark.exists() else 0
            with open(transcript, "rb") as fh:
                fh.seek(start if start <= size else 0)
                new = fh.read()
            if COMPACTED in new:
                for file in self.folder.iterdir():
                    file.unlink(missing_ok=True)
            mark.write_text(str(size - len(new) + new.rfind(b"\n") + 1), encoding="utf-8")  # a half-written last line is read again
        except (OSError, ValueError):
            pass
