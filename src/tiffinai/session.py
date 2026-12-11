"""Which files the agent has edited in a Claude Code session, so later prompts can build on them.

The edit hook records each edited file. The next prompt's map then favours files that changed
alongside them in the past, and rules attached to their paths apply. One small JSON file per
session lives in the local .tiffinai/ cache and is removed after a week.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .project import CACHE_DIR, CONTEXT_DIR, Project

SESSIONS = "sessions"
KEEP_DAYS = 7
MAX_FILES = 100  # per session; the oldest are dropped first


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
    for old in folder.glob("*.json"):
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass
