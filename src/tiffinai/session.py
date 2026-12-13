"""What has happened in a Claude Code session: the files the agent edited, and what it was already told.

The edit hook records each edited file. The next prompt's map then favours files that changed
alongside them in the past. And everything the hooks send stays in the agent's context, so each
rule is sent once: sending it again costs tokens and says nothing new. When Claude Code compacts
a conversation, what was sent may be gone, so it is all sent again when next needed.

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
WAITING = ".wait"  # ends the name of what a hook is about to send
HOOK_SECONDS = 60  # no hook lives longer: Claude Code stops ours after 30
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


def transcript_of(event: dict) -> Path | None:
    """The transcript of the agent a hook ran for. A helper has its own, in a folder next to the session's."""
    path, agent = event.get("transcript_path"), re.sub(r"[^A-Za-z0-9_-]", "", str(event.get("agent_id") or ""))
    if not path or not agent:
        return Path(path) if path else None
    return Path(path).with_suffix("") / "subagents" / f"{agent if agent.startswith('agent-') else f'agent-{agent}'}.jsonl"


class Sent:
    """What one agent in a session has been sent. A helper (subagent) has a context of its own, so it is
    told separately (``agent``).

    Claude Code runs hooks side by side when the agent opens several files at once, and may stop one
    halfway. So sending takes two steps: ``claim`` reserves a thing for exactly one hook, by creating a
    file, and ``confirm`` says it went out. What is never confirmed is free again, at once after
    ``release`` and otherwise when its hook must have ended.

    The names of the files hold the place of the last compaction in ``transcript``. A compaction then makes
    everything unsent without anyone deleting files under another hook's hands, and all hooks agree on it."""

    def __init__(self, project: Project, session_id: str | None, agent: str | None = None, transcript: str | Path | None = None):
        path = _session_file(project, session_id)
        self.project, self.session_id = project, session_id
        self.folder = path.with_suffix(SENT) if path else None
        self.who = hashlib.sha1(agent.encode()).hexdigest()[:10] if agent else "main"
        self.claimed: list[Path] = []
        self.compacted = self._last_compaction(transcript) if self.folder and transcript else 0

    def _last_compaction(self, transcript: str | Path) -> int:
        """Where in the transcript the last compaction is, 0 if there was none. Only what was added since
        the last look is read."""
        mark = self.folder / f"{self.who}.read"
        try:
            at, place = json.loads(mark.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            at, place = 0, 0
        try:
            with open(transcript, "rb") as fh:
                if at > fh.seek(0, os.SEEK_END):
                    at, place = 0, 0  # it was written anew
                fh.seek(at)
                new = fh.read()
            if (found := new.rfind(COMPACTED)) >= 0:
                place = at + found + 1
            if done := new.rfind(b"\n") + 1:  # a half-written last line is read again
                self._make_folder()
                part = mark.with_name(f"{mark.name}.{os.urandom(4).hex()}")
                part.write_text(json.dumps([at + done, place]), encoding="utf-8")
                try:
                    part.replace(mark)
                except OSError:  # another hook is reading it: the next look starts further back, and finds the same
                    part.unlink(missing_ok=True)
        except OSError:
            pass
        return place

    def _make_folder(self) -> None:
        if not self.folder.is_dir():
            self.folder.mkdir(parents=True, exist_ok=True)
            _prune(self.folder.parent)

    def _file(self, name: str, text: str) -> Path:
        key = hashlib.sha1(f"{name}\0{text}".encode()).hexdigest()[:20]
        return self.folder / f"{self.who}-{self.compacted}-{key}"

    def told(self, name: str, text: str) -> bool:
        """Whether the agent has this already. Changed text is new text."""
        return bool(self.folder) and self._file(name, text).exists()

    def claim(self, name: str, text: str) -> bool:
        """Whether this hook is the one to send ``text``. Call ``confirm`` once it has gone out."""
        if not self.folder:
            return True  # no session to remember it in
        sent = self._file(name, text)
        wait = sent.with_name(sent.name + WAITING)
        try:
            self._make_folder()
            if sent.exists():
                return False
            if wait.exists() and time.time() - wait.stat().st_mtime > HOOK_SECONDS:
                wait.unlink(missing_ok=True)  # the hook that was going to send it was stopped
            os.close(os.open(wait, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            if sent.exists():  # it went out just before this
                wait.unlink(missing_ok=True)
                return False
        except FileExistsError:
            return False
        except OSError:  # on Windows also while another hook is renaming it
            return not sent.exists()  # better sent twice than not at all
        self.claimed.append(sent)
        return True

    def confirm(self) -> None:
        """What this hook claimed has been written out."""
        for sent in self.claimed:
            try:
                sent.with_name(sent.name + WAITING).replace(sent)
            except OSError:
                pass
        self.claimed = []

    def release(self, start: int = 0) -> None:
        """What this hook claimed (from the ``start``-th on) and didn't confirm was not sent, so another may
        send it."""
        for sent in self.claimed[start:]:
            try:
                sent.with_name(sent.name + WAITING).unlink(missing_ok=True)
            except OSError:
                pass
        del self.claimed[start:]

    def inherit(self, transcript: str | Path | None) -> None:
        """A fork starts with the whole main conversation, so it has what that had been sent by then."""
        if not self.folder:
            return
        try:
            self._make_folder()
            os.close(os.open(self.folder / f"{self.who}.fork", os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            main = Sent(self.project, self.session_id, None, transcript)
            start = f"main-{main.compacted}-"
            for file in self.folder.glob(f"{start}*"):
                if not file.name.endswith(WAITING):
                    (self.folder / f"{self.who}-{self.compacted}-{file.name[len(start):]}").touch()
        except OSError:
            pass  # done before, or not possible: then it is told again
