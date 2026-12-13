"""Claude Code hooks: inject context on each prompt, send a file's rules when it is first opened, run
checks after each edit.

Hooks must never block the user because of a Tiffin AI problem, so every error
is swallowed and the hook exits 0. Only real rule violations exit 2.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, TextIO

from .index import Index
from .project import CONTEXT_HEADER, Project, run_git
from .session import Sent, edited_files, record_edit

# Each hook imports the rest of what it needs itself: Claude waits for both, and they need different parts.

MIN_PROMPT_CHARS = 12
FILE_TOOLS = "Read|Edit|Write|MultiEdit"
OLD_FILE_TOOLS = "Edit|Write|MultiEdit"  # what `init` installed before rules were sent on opening a file
PROMPT_COMMAND = "tiffinai hook prompt"
POST_EDIT_COMMAND = "tiffinai hook post-edit"


def _read_event(stream: TextIO) -> dict[str, Any]:
    try:
        data = json.loads(stream.read() or "{}")
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _refresh_quietly(project: Project, index: Index) -> None:
    """Catch the git history up with new commits; on any problem, keep the old map."""
    try:
        from .history import refresh

        refresh(project, index)
    except Exception:  # noqa: BLE001 - a stale map beats a broken prompt
        pass


def prompt_hook(stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
    """UserPromptSubmit: add the task's starting map and rules as extra context."""
    try:
        event = _read_event(stdin)
        prompt = str(event.get("prompt") or "")
        if len(prompt.strip()) < MIN_PROMPT_CHARS:
            return 0
        project = Project.find(event.get("cwd") or None)
        if not project.db_path.exists():
            return 0
        from .route import build_context

        with Index(project.db_path) as index:
            _refresh_quietly(project, index)
            edited = edited_files(project, event.get("session_id"))
            context = build_context(project, index, prompt, edited=edited, guess_files=False)
        sent = Sent(project, event.get("session_id"))
        sent.forget_if_compacted(event.get("transcript_path"))
        context.core = context.core if context.core.strip() and sent.claim("core", context.core) else ""
        context.picked = [p for p in context.picked if sent.claim(p.chunk.id, p.chunk.render())]
        context.overflow = [p for p in context.overflow if sent.claim("summary of " + p.chunk.id, p.chunk.summary())]
        text = context.render()
        if not text.strip():
            return 0
        out = {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": CONTEXT_HEADER + "\n\n" + text,
            }
        }
        stdout.write(json.dumps(out))
    except Exception:  # noqa: BLE001 - a hook must never break the session
        return 0
    return 0


def _rules_to_send(project: Project, chunks: list, event: dict[str, Any], rel: str) -> str:
    """The rules for a file the agent has just opened or edited, if it hasn't had them yet."""
    from .route import FILE_BUDGET, rules_for_file

    sent = Sent(project, event.get("session_id"), event.get("agent_id"))
    if not event.get("agent_id"):  # a subagent's conversation is another transcript
        sent.forget_if_compacted(event.get("transcript_path"))
    lines, left = [], FILE_BUDGET
    for c in rules_for_file(chunks, rel):
        if (c.tokens <= left or not lines) and sent.claim(c.id, c.render()):
            lines.append(f"- [{c.id}] {c.render()}")
            left -= c.tokens
    return f"{CONTEXT_HEADER}\n\nProject rules for `{rel}` and files like it:\n" + "\n".join(lines) if lines else ""


def _check_edit(project: Project, chunks: list, event: dict[str, Any], rel: str) -> tuple[list, str]:
    """The rules a file now breaks on lines that are new since the last commit, and what else the agent
    should know: what rules on trial found, and commands that may not run."""
    from .approval import Approvals
    from .changes import changes_since, whole_file
    from .checks import ELSEWHERE, check

    if project.is_git:
        head = "HEAD" if run_git(project.root, "rev-parse", "--verify", "--quiet", "HEAD") else ""
        changes = changes_since(project, head, [rel]) if head else []
    if not project.is_git or (all(c.aside for c in changes) and not run_git(project.root, "ls-files", "--", rel)):
        whole = whole_file(project, rel)  # nothing to compare with: all of it is new
        changes = [whole] if whole else []
    result = check(project, chunks, changes, Approvals(project).allows)
    sent = Sent(project, event.get("session_id"), event.get("agent_id"))
    parts = []
    if trial := [v for v in result.violations if v.trial]:
        parts.append("Project rules on trial found this in your last edit. Tell the user; it blocks nothing:\n" + "\n".join(f"- {v}" for v in trial))
    if old := [v for v in result.elsewhere if sent.claim("elsewhere", str(v))]:
        parts.append(f"{ELSEWHERE} They block nothing, so tell the user:\n" + "\n".join(f"- {v}" for v in old))
    if waiting := [c for c in result.waiting if sent.claim("waiting " + c.id, c.command)]:
        names = ", ".join(c.id for c in waiting)
        parts.append(f"Not checked: {names}. The user has not allowed the command yet. Only they can, with `tiffinai approve` in a terminal.")
    return result.blocking, "\n\n".join(parts)


def file_hook(stdin: TextIO = sys.stdin, stderr: TextIO = sys.stderr, stdout: TextIO = sys.stdout) -> int:
    """PostToolUse on reading or changing a file: send the rules for such files, once. After a change,
    also note the file for later maps and run the enforced rules on it; exit 2 to show violations."""
    try:
        event = _read_event(stdin)
        tool_input = event.get("tool_input") or {}
        file_path = tool_input.get("file_path") or tool_input.get("path")
        if not file_path:
            return 0
        project = Project.find(event.get("cwd") or None)
        if not project.db_path.exists():
            return 0
        changed = event.get("tool_name") != "Read"
        if changed:
            try:
                record_edit(project, event.get("session_id"), str(file_path))
            except Exception:  # noqa: BLE001 - the checks still matter if the note fails
                pass
        with Index(project.db_path) as index:
            chunks = index.all_chunks()
        rules = ""
        if any(c.paths and not c.enforced for c in chunks):
            try:
                rules = _rules_to_send(project, chunks, event, project.rel(str(file_path)))
            except Exception:  # noqa: BLE001 - likewise
                pass
        violations = []
        if changed and any(c.enforced for c in chunks):
            violations, said = _check_edit(project, chunks, event, project.rel(str(file_path)))
            rules = "\n\n".join(part for part in (said, rules) if part)
        if not violations:
            if rules:
                stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": rules}}))
            return 0
    except Exception:  # noqa: BLE001
        return 0
    stderr.write("Tiffin AI found rule violations in your last edit. Fix them before continuing:\n")
    for v in violations:
        stderr.write(f"- {v}\n")
    if rules:
        stderr.write(f"\n{rules}\n")  # with exit code 2, Claude sees only this stream
    return 2


def _add_hook(hooks: dict, event: str, command: str, matcher: str | None = None) -> bool:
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


def _merge_json(path: Path, update) -> bool:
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
        a = _add_hook(hooks, "UserPromptSubmit", PROMPT_COMMAND)
        b = _add_hook(hooks, "PostToolUse", POST_EDIT_COMMAND, matcher=FILE_TOOLS)
        return a or b

    return _merge_json(project.root / ".claude" / "settings.json", update)


def install_mcp_config(project: Project) -> bool:
    """Register the MCP server for this project in .mcp.json."""

    def update(data: dict) -> bool:
        servers = data.setdefault("mcpServers", {})
        if "tiffinai" in servers:
            return False
        servers["tiffinai"] = {"command": "tiffinai", "args": ["serve"]}
        return True

    return _merge_json(project.root / ".mcp.json", update)
