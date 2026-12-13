"""Claude Code hooks: send the project's rules when they matter, and run the checks after each edit.

- On each prompt: core.md, the rules for the whole project and those about the task. The starting map too,
  if the project turned it on.
- When a file is first opened: the rules for such files.
- When a helper (subagent) starts: core.md and the rules for the whole project, which it has no other way
  to know. It starts with a context of its own, and doesn't see what went along with your prompts.

Everything is sent once to each agent, and again after its conversation was compacted.

Hooks must never block the user because of a Tiffin AI problem, so every error
is swallowed and the hook exits 0. Only real rule violations exit 2.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from .index import Index
from .project import CONTEXT_DIR, CONTEXT_HEADER, CORE_FILE, Project, run_git
from .session import Sent, edited_files, record_edit, transcript_of
from .text import estimate_tokens

# Each hook imports the rest of what it needs itself: Claude waits for both, and they need different parts.

MIN_PROMPT_CHARS = 12
FILE_TOOLS = "Read|Edit|Write|MultiEdit"
OLD_FILE_TOOLS = "Edit|Write|MultiEdit"  # what `init` installed before rules were sent on opening a file
PROMPT_COMMAND = "tiffinai hook prompt"
POST_EDIT_COMMAND = "tiffinai hook post-edit"
HELPER_COMMAND = "tiffinai hook subagent-start"
# Claude Code gives an agent at most 10,000 characters from a hook. Of anything longer it gets the first
# 2,000 and the name of a file, so a longer text has not been sent.
LIMIT = 9_800
# Claude Code starts these without the project's instructions, to keep looking things up cheap. So do we.
# They still get the rules for the files they open.
LEAN_HELPERS = ("Explore", "Plan", "web-fetch")
# How our messages about an edit start. `report` knows them by this.
BROKEN = "Tiffin AI found rule violations in your last edit."
UNALLOWED = "The user has not allowed the command yet."
TRIAL = "Project rules on trial found this in your last edit."
FORK = "fork"  # the type of a helper that starts with the whole conversation so far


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


def _sent_to(project: Project, event: dict[str, Any]) -> Sent:
    """What the agent this hook runs for has been sent."""
    sent = Sent(project, event.get("session_id"), event.get("agent_id"), transcript_of(event))
    if event.get("agent_id") and event.get("agent_type") == FORK:
        sent.inherit(event.get("transcript_path"))
    return sent


def _tell(stdout: TextIO, event_name: str, text: str, sent: Sent) -> None:
    stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": text}}))
    stdout.flush()
    sent.confirm()


def _claimed(context, sent: Sent, room: int = LIMIT - 100) -> str:
    """The text of a context, less what doesn't fit in ``room`` characters or another hook is sending already."""
    core = context.core
    if len(context.render()) > room:
        context.map, context.overflow = [], []
    if len(context.render()) > room and core:
        context.core = f"The project's core notes are too long to send. Read {CONTEXT_DIR}/{CORE_FILE} before you start."
    while context.picked and len(context.render()) > room:
        context.picked.pop()
    if not core.strip() or not sent.claim("core", core):
        context.core = ""
    context.picked = [p for p in context.picked if sent.claim(p.chunk.id, p.chunk.render())]
    context.overflow = [p for p in context.overflow if sent.claim("summary of " + p.chunk.id, p.chunk.summary())]
    return context.render().strip()


def prompt_hook(stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
    """UserPromptSubmit: add the rules for the task as extra context, and the starting map if it is on."""
    sent = None
    try:
        event = _read_event(stdin)
        prompt = str(event.get("prompt") or "")
        if len(prompt.strip()) < MIN_PROMPT_CHARS:
            return 0
        project = Project.find(event.get("cwd") or None)
        if not project.db_path.exists():
            return 0
        from .route import build_context
        from .settings import map_with_prompts

        sent = _sent_to(project, event)
        with_map = map_with_prompts(project)
        with Index(project.db_path) as index:
            if with_map:
                _refresh_quietly(project, index)
            edited = edited_files(project, event.get("session_id"))
            context = build_context(project, index, prompt, with_map=with_map, edited=edited, guess_files=False, told=sent.told)
        if text := _claimed(context, sent):
            _tell(stdout, "UserPromptSubmit", f"{CONTEXT_HEADER}\n\n{text}", sent)
    except Exception:  # noqa: BLE001 - a hook must never break the session
        return 0
    finally:
        if sent:
            sent.release()
    return 0


def helper_hook(stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
    """SubagentStart: give a helper what applies whatever its task is."""
    sent = None
    try:
        event = _read_event(stdin)
        project = Project.find(event.get("cwd") or None)
        if not project.db_path.exists() or not event.get("agent_id") or not event.get("agent_type"):
            return 0
        sent = _sent_to(project, event)
        if not _lacks_essentials(event, sent):
            return 0
        with Index(project.db_path) as index:
            if text := _essentials(project, index, sent):
                _tell(stdout, "SubagentStart", f"{CONTEXT_HEADER}\n\n{text}", sent)
    except Exception:  # noqa: BLE001 - likewise
        return 0
    finally:
        if sent:
            sent.release()
    return 0


def _lacks_essentials(event: dict[str, Any], sent: Sent) -> bool:
    """Whether this agent may be without core.md and the rules for the whole project: a helper, or anyone
    whose conversation was compacted. (The main conversation gets them with its first prompt.)"""
    if event.get("agent_id") and event.get("agent_type") in LEAN_HELPERS:
        return False
    return bool(event.get("agent_id") or sent.compacted)


def _essentials(project: Project, index: Index, sent: Sent, room: int = LIMIT - 100) -> str:
    from .route import essentials

    return _claimed(essentials(project, index, sent.told), sent, room)


def _file_rules(chunks: list, rel: str, sent: Sent, room: int) -> str:
    """The rules for a file the agent has just opened or edited, if it hasn't had them yet. What doesn't
    fit in ``room`` characters comes with the next file it applies to."""
    from .route import FILE_BUDGET, rules_for_file

    title = f"Project rules for `{rel}` and files like it:"
    lines, left = [], FILE_BUDGET
    room -= len(title) + 1
    for c in rules_for_file(chunks, rel):
        text = c.render()
        if len(text) > LIMIT // 2:
            text = f"{c.summary()} (too long to send: read {c.source})"
        line = f"- [{c.id}] {text}"
        cost = estimate_tokens(text)
        if len(line) < room and (cost <= left or not lines) and sent.claim(c.id, c.render()):
            lines.append(line)
            left -= cost
            room -= len(line) + 1
    return "\n".join([title, *lines]) if lines else ""


@dataclass
class _Checked:
    """What the rules found in an edited file."""

    result: Any  # a CheckResult
    head: str = ""  # the commit it was compared with
    clean: bool = False  # the file is the same as in that commit


def _check_edit(project: Project, chunks: list, rel: str) -> _Checked:
    """Check a file's lines that are new since the last commit."""
    from .approval import Approvals
    from .changes import changes_since, whole_file
    from .checks import check

    head = ""
    changes = []
    if project.is_git:
        head = run_git(project.root, "rev-parse", "--verify", "--quiet", "HEAD").strip()
        changes = changes_since(project, "HEAD", [rel]) if head else []
    if not project.is_git or (all(c.aside for c in changes) and not run_git(project.root, "ls-files", "--", rel)):
        whole = whole_file(project, rel)  # nothing to compare with: all of it is new
        changes = [whole] if whole else []
    result = check(project, chunks, changes, Approvals(project).allows)
    return _Checked(result, head, all(c.aside for c in changes))


def _also_found(result, sent: Sent, room: int) -> str:
    """What else the agent should know about its edit: commands that may not run, what rules on trial found,
    and old problems. Of the last, only those that fit in ``room`` characters are said, and count as said."""
    from .checks import ELSEWHERE

    parts = []
    if waiting := [c for c in result.waiting if sent.claim("waiting " + c.id, c.command)]:
        names = ", ".join(c.id for c in waiting)
        parts.append(f"Not checked: {names}. {UNALLOWED} Only they can, with `tiffinai approve` in a terminal.")
        room -= len(parts[-1]) + 2
    if trial := [v for v in result.violations if v.trial]:
        text = f"{TRIAL} Tell the user; it blocks nothing:\n" + "\n".join(f"- {v}" for v in trial)
        if len(text) > room:
            text = text[: max(0, room - 80)].rsplit("\n", 1)[0] + "\n(There is more: `tiffinai check` shows all of it.)"
        parts.append(text)
        room -= len(text) + 2
    title = f"{ELSEWHERE} They block nothing, so tell the user:"
    room -= len(title)
    old = []
    for v in result.elsewhere:
        line = f"- {v}"
        if len(line) < room and sent.claim("elsewhere", str(v)):
            old.append(line)
            room -= len(line) + 1
    if old:
        parts.append("\n".join([title, *old]))
    return "\n\n".join(parts)


def _count_quietly(project: Project, event: dict[str, Any], rel: str, checked: _Checked, chunks: list) -> None:
    """Add the edit to the numbers for `tiffinai rework`. Any problem with that is not the agent's."""
    try:
        from .settings import counting

        if counting():
            from .rework import record

            record(project, event, rel, checked.result, [c for c in chunks if c.enforced], checked.head, checked.clean)
    except Exception:  # noqa: BLE001 - numbers are never worth an interruption
        pass


def file_hook(stdin: TextIO = sys.stdin, stderr: TextIO = sys.stderr, stdout: TextIO = sys.stdout) -> int:
    """PostToolUse on reading or changing a file: send the rules for such files, once. After a change,
    also note the file for later maps and run the enforced rules on it; exit 2 to show violations."""
    sent = checked = None
    try:
        event = _read_event(stdin)
        tool_input = event.get("tool_input") or {}
        file_path = tool_input.get("file_path") or tool_input.get("path")
        if not file_path:
            return 0
        project = Project.find(event.get("cwd") or None)
        if not project.db_path.exists():
            return 0
        rel = project.rel(str(file_path))
        changed = event.get("tool_name") != "Read"
        if changed:
            try:
                record_edit(project, event.get("session_id"), str(file_path))
            except Exception:  # noqa: BLE001 - the checks still matter if the note fails
                pass
        sent = _sent_to(project, event)
        with Index(project.db_path) as index:
            chunks = index.all_chunks()
            broken, parts, room = "", [], LIMIT
            if changed and any(c.enforced for c in chunks):
                try:
                    checked = _check_edit(project, chunks, rel)
                    if checked.result.blocking:
                        broken = f"{BROKEN} Fix them before continuing:\n" + "\n".join(f"- {v}" for v in checked.result.blocking)
                        room -= len(broken) + 2
                    parts.append(_also_found(checked.result, sent, room))
                except Exception:  # noqa: BLE001 - the rules still go out if a check fails
                    sent.release()
            claimed = len(sent.claimed)
            try:
                parts.append(_rules_to_send(project, index, chunks, event, rel, sent, room - sum(map(len, parts)) - 2))
            except Exception:  # noqa: BLE001 - and a violation is still reported if the rules can't be read
                sent.release(claimed)
        parts = [part for part in parts if part]
        if broken:
            # With exit code 2, Claude sees only this stream.
            stderr.write("\n\n".join([broken, *parts]) + "\n")
            stderr.flush()
            sent.confirm()
        elif parts:
            _tell(stdout, "PostToolUse", "\n\n".join(parts), sent)
        if checked:
            _count_quietly(project, event, rel, checked, chunks)
        return 2 if broken else 0
    except Exception:  # noqa: BLE001
        return 0
    finally:
        if sent:
            sent.release()


def _rules_to_send(project: Project, index: Index, chunks: list, event: dict[str, Any], rel: str, sent: Sent, room: int) -> str:
    """What an agent should know about the file it works on, and the essentials if it may have lost them."""
    parts = []
    room -= len(CONTEXT_HEADER) + 4
    if room > LIMIT // 2 and _lacks_essentials(event, sent) and (text := _essentials(project, index, sent, room)):
        parts.append(text)
        room -= len(text) + 2
    if any(c.paths and not c.enforced for c in chunks) and (text := _file_rules(chunks, rel, sent, room)):
        parts.append(text)
    return "\n\n".join([CONTEXT_HEADER, *parts]) if parts else ""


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
        c = _add_hook(hooks, "SubagentStart", HELPER_COMMAND)
        return a or b or c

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
