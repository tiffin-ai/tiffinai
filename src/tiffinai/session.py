"""What has happened in a Claude Code session: the files the agent edited, and what it was already told.

The edit hook records each edited file. The next prompt's map then favours files that changed
alongside them in the past. Each prompt starts a turn, and the files edited since then are the turn's:
only what they lack can keep the agent working when it stops, and not work that was there before.
The hooks remember the last text each agent received for a rule.
When Claude Code compacts a conversation, what was sent may be gone, so it is sent when next needed.

Both live in the local .tiffinai/ cache and are removed after a week. They hold file names, never their text.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path

from .project import CACHE_DIR, CONTEXT_DIR, Project

SESSIONS = "sessions"
KEEP_DAYS = 7
MAX_FILES = 100  # per session; the oldest are dropped first
SENT = ".sent"  # the folder next to a session's file
HOOK_SECONDS = 60  # no hook lives longer: Claude Code stops ours after 30
# Claude Code's own note in the transcript. Inside any other text the quotes would be escaped.
COMPACTED = b'"subtype":"compact_boundary"'
DELIVERY_SCHEMA = """
CREATE TABLE IF NOT EXISTS delivery (
    agent TEXT, compaction INTEGER, name BLOB, sent BLOB, pending BLOB, owner BLOB, expires REAL,
    PRIMARY KEY (agent, compaction, name)
);
CREATE TABLE IF NOT EXISTS forks (agent TEXT PRIMARY KEY);
"""


def _session_file(project: Project, session_id: str | None) -> Path | None:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", session_id or "")[:80]
    return project.cache_dir / SESSIONS / f"{safe}.json" if safe else None


def _state(path: Path | None) -> dict:
    """A session's file as it is, or nothing if it is missing or can't be read."""
    if not path or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _files(value) -> list[str]:
    return [str(f) for f in value] if isinstance(value, list) else []


def edited_files(project: Project, session_id: str | None) -> list[str]:
    """Project files the session has edited, oldest first."""
    return _files(_state(_session_file(project, session_id)).get("edited"))


def turn_edits(project: Project, session_id: str | None) -> tuple[int, set[str]]:
    """Which turn of the session this is, and the files it has edited so far. A session whose turns were
    never counted, or whose file can't be read, is in turn 0 with no files: nothing is known to be its own."""
    state = _state(_session_file(project, session_id))
    turn = state.get("turn")
    return (turn if isinstance(turn, int) else 0), set(_files(state.get("this_turn")))


def _save(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state), encoding="utf-8")
    _prune(path.parent)


def start_turn(project: Project, session_id: str | None) -> None:
    """A prompt: from now on, edits belong to a new turn."""
    path = _session_file(project, session_id)
    if not path:
        return
    state = _state(path)
    turn = state.get("turn")
    state["turn"] = (turn if isinstance(turn, int) else 0) + 1
    state["this_turn"] = []
    _save(path, state)


def record_edit(project: Project, session_id: str | None, file_path: str) -> bool:
    """Note that the session edited a file. Returns False if it isn't a file of this project."""
    path = _session_file(project, session_id)
    rel = project.rel(file_path)
    if not path or Path(rel).is_absolute() or rel.startswith(("../", f"{CACHE_DIR}/", f"{CONTEXT_DIR}/")):
        return False
    state = _state(path)
    files = [f for f in _files(state.get("edited")) if f != rel] + [rel]
    state["edited"] = files[-MAX_FILES:]
    if "turn" in state:
        state["this_turn"] = [f for f in _files(state.get("this_turn")) if f != rel][-MAX_FILES + 1 :] + [rel]
    _save(path, state)
    return True


def _prune(folder: Path) -> None:
    cutoff = time.time() - KEEP_DAYS * 86400
    for old in (*folder.glob("*.json"), *folder.glob(f"*{SENT}")):
        try:
            if old.stat().st_mtime < cutoff:
                if old.is_dir():
                    import shutil  # rarely needed, and slow to load in every hook

                    shutil.rmtree(old, ignore_errors=True)
                else:
                    old.unlink()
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
    halfway. So sending takes two steps: ``claim`` reserves a name for one hook, and ``confirm``
    records its latest text digest. What is never confirmed is free again, at once after
    ``release`` and otherwise when its hook must have ended.

    A compaction uses a new namespace without touching what other hooks have reserved."""

    def __init__(self, project: Project, session_id: str | None, agent: str | None = None, transcript: str | Path | None = None):
        path = _session_file(project, session_id)
        self.project, self.session_id = project, session_id
        self.folder = path.with_suffix(SENT) if path else None
        self.who = hashlib.sha256(agent.encode()).hexdigest()[:10] if agent else "main"
        self.claimed: list[bytes] = []
        self._db: sqlite3.Connection | None = None
        self._owner = os.urandom(16)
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

    def _delivery(self) -> sqlite3.Connection:
        if self._db is None:
            self._make_folder()
            db = sqlite3.connect(self.folder / "delivery.db", isolation_level=None)
            try:
                db.executescript(DELIVERY_SCHEMA)
            except sqlite3.Error:
                db.close()
                raise
            self._db = db
        return self._db

    def told(self, name: str, text: str) -> bool:
        """Whether this was the latest text sent for this name."""
        if not self.folder:
            return False
        row = self._delivery().execute(
            "SELECT sent FROM delivery WHERE agent=? AND compaction=? AND name=?",
            (self.who, self.compacted, _digest(name)),
        ).fetchone()
        return bool(row and row[0] == _digest(text))

    def claim(self, name: str, text: str) -> bool:
        """Whether this hook is the one to send ``text``. Call ``confirm`` once it has gone out."""
        if not self.folder:
            return True  # no session to remember it in
        if self.told(name, text):
            return False
        key, now = _digest(name), time.time()
        claimed = self._delivery().execute(
            """INSERT INTO delivery (agent, compaction, name, pending, owner, expires) VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT (agent, compaction, name) DO UPDATE SET
                   pending=excluded.pending, owner=excluded.owner, expires=excluded.expires
               WHERE delivery.sent IS NOT excluded.pending AND (delivery.owner IS NULL OR delivery.expires < ?)""",
            (self.who, self.compacted, key, _digest(text), self._owner, now + HOOK_SECONDS, now),
        )
        if not claimed.rowcount:
            return False
        self.claimed.append(key)
        return True

    def confirm(self) -> None:
        """What this hook claimed has been written out."""
        self._finish(True, 0)

    def release(self, start: int = 0) -> None:
        """What this hook claimed (from the ``start``-th on) and didn't confirm was not sent, so another may
        send it."""
        self._finish(False, start)

    def _finish(self, confirm: bool, start: int) -> None:
        if keys := self.claimed[start:]:
            try:
                with self._db as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.executemany(
                        """UPDATE delivery SET sent=CASE WHEN ? THEN pending ELSE sent END, pending=NULL, owner=NULL, expires=NULL
                            WHERE agent=? AND compaction=? AND name=? AND owner=?""",
                        ((confirm, self.who, self.compacted, key, self._owner) for key in keys),
                    )
            except sqlite3.Error:
                pass  # the reservation expires if this write could not finish
            del self.claimed[start:]

    def close(self) -> None:
        self.release()
        if self._db is not None:
            self._db.close()
            self._db = None

    def inherit(self, transcript: str | Path | None) -> None:
        """A fork starts with the whole main conversation, so it has what that had been sent by then."""
        if not self.folder:
            return
        try:
            db = self._delivery()
            if db.execute("SELECT 1 FROM forks WHERE agent=?", (self.who,)).fetchone():
                return
            main = Sent(self.project, self.session_id, transcript=transcript)
            with db:
                db.execute("BEGIN IMMEDIATE")
                first = db.execute("INSERT OR IGNORE INTO forks VALUES (?)", (self.who,)).rowcount
                # A resumed fork from an older version started before the parent's current state.
                if first and not (self.folder / f"{self.who}.fork").exists():
                    db.execute(
                        """INSERT OR IGNORE INTO delivery (agent, compaction, name, sent)
                           SELECT ?, ?, name, sent FROM delivery WHERE agent=? AND compaction=? AND sent IS NOT NULL""",
                        (self.who, self.compacted, main.who, main.compacted),
                    )
        except (OSError, sqlite3.Error):
            pass  # if inheritance failed, the helper will be told the rules directly


def _digest(text: str) -> bytes:
    return hashlib.sha256(text.encode()).digest()
