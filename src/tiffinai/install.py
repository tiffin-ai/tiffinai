"""Connecting Claude Code: what `tiffinai init` adds to a project's settings.

The hooks themselves are in hooks.py, where nothing may raise. Here it may: `init` is run by a person, who
has to hear that a settings file can't be changed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .project import Project

FILE_TOOLS = "Read|Edit|Write|MultiEdit"
OLD_FILE_TOOLS = "Edit|Write|MultiEdit"  # what `init` installed before rules were sent on opening a file
PROMPT_COMMAND = "tiffinai hook prompt"
POST_EDIT_COMMAND = "tiffinai hook post-edit"
HELPER_COMMAND = "tiffinai hook subagent-start"


def add_hook(hooks: dict, event: str, command: str, matcher: str | None = None) -> bool:
    entries = hooks.setdefault(event, [])
    for entry in entries:
        for hook in entry.get("hooks", []):
            if hook.get("command") == command:
                if matcher and entry.get("matcher") == OLD_FILE_TOOLS and len(entry["hooks"]) == 1:
                    entry["matcher"] = matcher  # ours, from an older version
                    return True
                return False
    entry: dict[str, Any] = {"hooks": [{"type": "command", "command": command, "timeout": 30}]}
    if matcher:
        entry = {"matcher": matcher, **entry}
    entries.append(entry)
    return True


def merge_json(path: Path, update) -> bool:
    data: dict[str, Any] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"{path} is not valid JSON; fix it first ({exc})") from exc
    changed = update(data)
    if changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return changed


def install_claude_hooks(project: Project) -> bool:
    """Add Tiffin AI's hooks to .claude/settings.json (keeps everything already there)."""

    def update(data: dict) -> bool:
        hooks = data.setdefault("hooks", {})
        a = add_hook(hooks, "UserPromptSubmit", PROMPT_COMMAND)
        b = add_hook(hooks, "PostToolUse", POST_EDIT_COMMAND, matcher=FILE_TOOLS)
        c = add_hook(hooks, "SubagentStart", HELPER_COMMAND)
        return a or b or c

    return merge_json(project.root / ".claude" / "settings.json", update)


def install_mcp_config(project: Project) -> bool:
    """Register the MCP server for this project in .mcp.json."""

    def update(data: dict) -> bool:
        servers = data.setdefault("mcpServers", {})
        if "tiffinai" in servers:
            return False
        servers["tiffinai"] = {"command": "tiffinai", "args": ["serve"]}
        return True

    return merge_json(project.root / ".mcp.json", update)
