"""The hooks and the MCP server when the Claude Code plugin (`extensions/claude-code/`) starts them, and not a
project's own settings.

A plugin is on in every project of the person who installed it, and Claude Code runs its hooks as well as those in the
project's settings. So these look first whether there is anything for them to do: nothing in a project without
.context/, and nothing where the project's own settings run the same hook.
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
from pathlib import Path
from typing import TextIO

from .project import CONTEXT_DIR, Project

PREFIX = "plugin-"  # `tiffinai hook plugin-prompt`: a version that doesn't know it does nothing
EVENTS = {"prompt": "UserPromptSubmit", "post-edit": "PostToolUse", "subagent-start": "SubagentStart", "stop": "Stop"}


def started_by_plugin() -> bool:
    """Whether Claude Code started this process for a plugin. It sets this only then."""
    return bool(os.environ.get("CLAUDE_PLUGIN_ROOT"))


def in_use(folder: Path) -> bool:
    """Whether the project ``folder`` is in has rules of its own, in .context/."""
    folder = folder.resolve()
    if not any((parent / CONTEXT_DIR).exists() for parent in (folder, *folder.parents)):
        return False  # most projects: no need to ask git where this one starts
    return Project.find(folder).context_dir.exists()


def settings_files(folder: Path) -> list[Path]:
    """The settings Claude Code reads for a session started in ``folder``. It doesn't look in the folders above."""
    own = os.environ.get("CLAUDE_CONFIG_DIR")
    return [
        folder / ".claude" / "settings.json", folder / ".claude" / "settings.local.json",
        (Path(own) if own else Path.home() / ".claude") / "settings.json",
    ]


def _commands(path: Path, event: str) -> list[str]:
    """The commands a settings file runs on ``event``. A file that can't be read has none: Claude Code runs none of them either."""
    try:
        entries = json.loads(path.read_text(encoding="utf-8-sig"))["hooks"][event]
        return [" ".join([h["command"], *h.get("args", [])]) for entry in entries for h in entry["hooks"] if "command" in h]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def runs_already(name: str, folder: Path) -> bool:
    """Whether the settings of a session started in ``folder`` run hook ``name`` themselves, however they start it."""
    ours = re.compile(rf"\btiffin(?:box)?ai\b.*\bhook\s+{re.escape(name)}(?![\w-])")
    return any(ours.search(command) for path in settings_files(folder) for command in _commands(path, EVENTS[name]))


def enabled(folder: Path) -> bool:
    """Whether the plugin is turned on for sessions started in ``folder``."""
    for path in settings_files(folder):
        try:
            plugins = json.loads(path.read_text(encoding="utf-8-sig"))["enabledPlugins"]
            if any(name.startswith("tiffinai@") and on for name, on in plugins.items()):
                return True
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return False


def plugin_hook(name: str, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout, stderr: TextIO = sys.stderr) -> int:
    """Run hook ``name``, if this project uses Tiffin AI and doesn't run that hook itself."""
    try:
        text = stdin.read()
        event = json.loads(text or "{}")
        cwd = Path(event.get("cwd") or Path.cwd())
        if not in_use(cwd) or runs_already(name, Path(os.environ.get("CLAUDE_PROJECT_DIR") or cwd)):
            return 0
        from . import hooks

        if name in ("prompt", "subagent-start"):
            return (hooks.prompt_hook if name == "prompt" else hooks.helper_hook)(io.StringIO(text), stdout)
        return (hooks.file_hook if name == "post-edit" else hooks.stop_hook)(io.StringIO(text), stderr, stdout)
    except Exception:  # noqa: BLE001 - a hook must never break the session
        return 0
