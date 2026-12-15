"""The agent configuration that `tiffinai init` adds to a project.

The hooks themselves are in hooks.py, where nothing may raise. Here it may: `init` is run by a person, who
has to hear that a settings file can't be changed.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .project import Project

try:
    import tomllib
except ImportError:  # Python 3.10 still supports appending ordinary Codex tables.
    tomllib = None

FILE_TOOLS = "Read|Edit|Write|MultiEdit"
OLD_FILE_TOOLS = "Edit|Write|MultiEdit"  # what `init` installed before rules were sent on opening a file
PROMPT_COMMAND = "tiffinai hook prompt"
POST_EDIT_COMMAND = "tiffinai hook post-edit"
HELPER_COMMAND = "tiffinai hook subagent-start"
STOP_COMMAND = "tiffinai hook stop"
CODEX_PROMPT_COMMAND = "tiffinai hook codex-prompt"  # Codex reads other instruction files than Claude Code
CODEX_STOP_COMMAND = "tiffinai hook codex-stop"
CODEX_MCP = '[mcp_servers.tiffinai]\ncommand = "tiffinai"\nargs = ["serve"]\n'
TOML_SERVER_KEY = r"""(?:mcp_servers|"mcp_servers"|'mcp_servers')"""
TOML_TIFFIN_KEY = r"""(?:tiffinai|"tiffinai"|'tiffinai')"""
CODEX_SERVER_DEFINED = re.compile(rf"(?m)^[ \t]*\[?[ \t]*{TOML_SERVER_KEY}\s*\.\s*{TOML_TIFFIN_KEY}(?=\s*[.\]=])")
CODEX_INLINE_SERVERS = re.compile(rf"(?m)^[ \t]*{TOML_SERVER_KEY}[ \t]*=")
CODEX_SERVER_TABLE = re.compile(rf"(?m)^[ \t]*\[[ \t]*{TOML_SERVER_KEY}[ \t]*\][^\n]*\n([^\[]*)")
CODEX_SERVER_ENTRY = re.compile(rf"(?m)^[ \t]*{TOML_TIFFIN_KEY}[ \t]*=")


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
        d = add_hook(hooks, "Stop", STOP_COMMAND)
        return a or b or c or d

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


def install_codex_hooks(project: Project) -> bool:
    """Register Codex lifecycle hooks in the project, leaving hook trust to Codex."""
    def update(data: dict) -> bool:
        hooks = data.setdefault("hooks", {})
        moved = False
        for entry in hooks.get("UserPromptSubmit", []):  # set up by hand, or by an earlier version: Claude Code's hook
            for hook in entry.get("hooks", []) if isinstance(entry, dict) else []:
                if isinstance(hook, dict) and hook.get("command") == PROMPT_COMMAND:
                    hook["command"], moved = CODEX_PROMPT_COMMAND, True
        prompt = add_hook(hooks, "UserPromptSubmit", CODEX_PROMPT_COMMAND)
        stop = add_hook(hooks, "Stop", CODEX_STOP_COMMAND)
        return moved or prompt or stop

    return merge_json(project.root / ".codex" / "hooks.json", update)


def install_codex_mcp(project: Project) -> bool:
    """Append a project MCP table without reformatting or replacing other settings."""
    path = project.root / ".codex" / "config.toml"
    if path.resolve() != path:
        raise ValueError(f"{path} is linked. Open the real project configuration to update it.")
    raw = path.read_bytes() if path.exists() else b""
    original = raw.decode("utf-8-sig")
    if tomllib is not None:
        servers = tomllib.loads(original).get("mcp_servers", {})
        if isinstance(servers, dict) and "tiffinai" in servers:
            return False
    else:
        # Leave existing inline/dotted entries intact. Python 3.10 cannot
        # validate transformations of inline tables using its standard library.
        if CODEX_SERVER_DEFINED.search(original):
            return False
        if (table := CODEX_SERVER_TABLE.search(original)) and CODEX_SERVER_ENTRY.search(table[1]):
            return False
        if CODEX_INLINE_SERVERS.search(original):
            raise ValueError(f"{path} declares an inline MCP table. An extra MCP table cannot be appended to it safely.")
    sep = b"\n\n" if raw and not raw.endswith(b"\n") else b"\n" if raw else b""
    data = raw + sep + CODEX_MCP.encode("utf-8")
    if tomllib is not None:
        try:
            tomllib.loads(data.decode("utf-8-sig"))
        except ValueError as error:
            raise ValueError(f"{path} cannot accept the Tiffin AI table alongside its existing MCP settings.") from error
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return True
