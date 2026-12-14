"""`tiffinai labs report`: where did Claude Code's tokens go?

`report` reads one Claude Code transcript (.jsonl): provider usage, plus an estimate of how many
tokens each tool's output added to the context.

`report --all` adds up every session for the project. It also splits the work at each prompt you
typed: the turns and searches before Claude's first edit are the agent finding its way around,
which is the part Tiffin AI's starting map is meant to cut. Prompts that got the map are counted
apart from prompts that didn't, so the two can be compared once the hooks have been on a while.

Both know what Tiffin AI itself put in the context, and how often the model read that again.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from .checks import ELSEWHERE
from .hooks import BROKEN, TRIAL, UNALLOWED
from .project import CONTEXT_HEADER, MAP_HEADER
from .text import estimate_tokens

FORMAT = 2  # raise it when what is read from a transcript changes: the dashboard keeps what it read
USAGE_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
SEARCH_TOOLS = frozenset({"Grep", "Glob", "LS"})
SHELL_TOOLS = frozenset({"Bash", "PowerShell"})
_SHELL_SEARCH = re.compile(
    r"""^\s*(?:(?:cd|Set-Location)\s+(?:"[^"]*"|'[^']*'|\S+)\s*(?:&&|;)\s*)?"""
    r"(?:grep|rg|find|ls|tree|dir|Get-ChildItem|gci|Select-String|git\s+(?:grep|ls-files))\b",
    re.IGNORECASE,
)
# User entries that aren't prompts you typed: slash commands, shell escapes, hook and system text.
_NOT_PROMPTS = (
    "<command-", "<local-command", "<bash-", "<system-reminder>", "<user-prompt-submit-hook>",
    "[Request interrupted", "Caveat:",
)

# What Tiffin AI adds to the context, by how it gets there, and what that costs on every later turn.
OWN = {
    "prompts": "with your prompts", "files": "with files and edits", "helpers": "to helpers as they start",
    "mcp": "MCP instructions and tool names", "answers": "answers of its MCP tools",
}
AGAIN = "again"
OWN_TEXTS = (CONTEXT_HEADER, BROKEN, TRIAL, ELSEWHERE, UNALLOWED)
OWN_EVENTS = {"PostToolUse": "files", "SubagentStart": "helpers"}
OWN_TOOLS = "mcp__tiffinai__"


def _strings(value) -> list[str]:
    if isinstance(value, dict):
        value = list(value.values())
    return [s for v in value for s in _strings(v)] if isinstance(value, list) else [value] if isinstance(value, str) else []


def _own_text(attachment: dict) -> tuple[str, str]:
    """What an attachment of Claude Code's holds from Tiffin AI, and how it got there."""
    kind = str(attachment.get("type") or "")
    if kind in ("hook_additional_context", "hook_blocking_error"):
        said = [s for s in _strings(attachment) if any(text in s for text in OWN_TEXTS)]
        return OWN_EVENTS.get(str(attachment.get("hookEvent")), "files" if kind == "hook_blocking_error" else "prompts"), "\n".join(said)
    if kind == "mcp_instructions_delta":
        blocks = zip(attachment.get("addedNames") or [], attachment.get("addedBlocks") or [])
        return "mcp", "\n".join(str(block) for name, block in blocks if name == "tiffinai")
    if kind == "deferred_tools_delta":
        return "mcp", "\n".join(str(line) for line in attachment.get("addedLines") or [] if str(line).startswith(OWN_TOOLS))
    return "", ""


def is_search(name: str, tool_input: dict) -> bool:
    """Grep, Glob and LS calls, and shell commands that look for files or text (grep, rg, find, ls...)."""
    if name in SEARCH_TOOLS:
        return True
    return name in SHELL_TOOLS and bool(_SHELL_SEARCH.match(str(tool_input.get("command") or "")))


@dataclass
class Prompt:
    """One prompt you typed, and the model turns that answered it."""

    with_map: bool = False  # Tiffin AI's prompt hook added a starting map
    edited: bool = False  # Claude edited a file before the next prompt
    turns: int = 0
    tokens: int = 0
    turns_before_edit: int = 0
    tokens_before_edit: int = 0
    searches_before_edit: int = 0
    day: str = ""


@dataclass
class Day:
    """One calendar day of a session (the computer's own time zone)."""

    usage: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    turns: int = 0
    models: dict[str, int] = field(default_factory=lambda: defaultdict(int))  # model -> tokens
    tool_calls: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    tool_output_tokens: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    user_prompt_tokens: int = 0
    own: dict[str, int] = field(default_factory=lambda: defaultdict(int))  # what Tiffin AI added: see OWN and AGAIN


def _add(into: dict[str, int], more: dict[str, int]) -> None:
    for key, n in more.items():
        into[key] += n


def _plain(value):
    """``dataclasses.asdict``, but before Python 3.12 that fails on the defaultdicts used here."""
    if is_dataclass(value):
        return {f.name: _plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return [_plain(v) for v in value] if isinstance(value, list) else value


def _local_day(stamp: object) -> str:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).astimezone().date().isoformat()
    except ValueError:
        return ""


def _usage_lines(usage: dict[str, int], turns: int, with_total: bool = False) -> list[str]:
    total_input = usage["input_tokens"] + usage["cache_creation_input_tokens"] + usage["cache_read_input_tokens"]
    lines = [
        f"  input, uncached       {usage['input_tokens']:>13,}",
        f"  input, cache writes   {usage['cache_creation_input_tokens']:>13,}",
        f"  input, cache reads    {usage['cache_read_input_tokens']:>13,}",
        f"  output                {usage['output_tokens']:>13,}",
    ]
    if with_total:
        lines.append(f"  total                 {total_input + usage['output_tokens']:>13,}")
    if total_input:
        lines.append(f"  cache hit share       {100 * usage['cache_read_input_tokens'] / total_input:>12.1f}%")
    lines.append(f"  model turns           {turns:>13,}")
    return lines


_ID = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.IGNORECASE)


def tool_label(name: str) -> str:
    """MCP tools as server/tool, or MCP/tool when the server's name is only an id."""
    if not name.startswith("mcp__") or name.count("__") < 2:
        return name
    _, server, tool = name.split("__", 2)
    return f"{'MCP' if _ID.match(server) else server}/{tool}"


def _content_lines(
    tool_output_tokens: dict[str, int], tool_calls: dict[str, int], prompt_tokens: int, limit: int | None = None
) -> list[str]:
    """One row per tool, biggest first; past ``limit`` rows the rest are added up into one."""
    total = sum(tool_output_tokens.values()) + prompt_tokens
    rows = [
        (f"{tool_label(name)} ({tool_calls[name]:,} calls)" if tool_calls.get(name) else tool_label(name), tokens)
        for name, tokens in sorted(tool_output_tokens.items(), key=lambda kv: -kv[1])
    ]
    if limit is not None and len(rows) > limit + 1:
        rest = rows[limit:]
        rows = rows[:limit] + [(f"{len(rest)} other tools", sum(tokens for _, tokens in rest))]
    rows.append(("your prompts", prompt_tokens))
    width = max(30, *(len(label) for label, _ in rows))
    lines = []
    for label, tokens in rows:
        share = f"{100 * tokens / total:5.1f}%" if total else "   -"
        lines.append(f"  {label:<{width}} {tokens:>10,}  {share}")
    return lines


@dataclass
class SessionReport:
    transcript: Path
    usage: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    tool_calls: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    tool_output_tokens: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    user_prompt_tokens: int = 0
    turns: int = 0
    prompts: list[Prompt] = field(default_factory=list)
    first_seen: str = ""  # timestamps of the first and last entries
    last_seen: str = ""
    models: dict[str, int] = field(default_factory=lambda: defaultdict(int))  # model -> tokens
    days: dict[str, Day] = field(default_factory=dict)  # the same numbers, by day
    own: dict[str, int] = field(default_factory=lambda: defaultdict(int))  # estimated tokens Tiffin AI added

    def since(self, day: str) -> "SessionReport":
        """Only what happened on ``day`` (YYYY-MM-DD) or later."""
        kept = {d: v for d, v in self.days.items() if d >= day}
        out = SessionReport(self.transcript, prompts=[p for p in self.prompts if p.day >= day], days=kept)
        for v in kept.values():
            _add(out.usage, v.usage)
            _add(out.models, v.models)
            _add(out.tool_calls, v.tool_calls)
            _add(out.tool_output_tokens, v.tool_output_tokens)
            _add(out.own, v.own)
            out.turns += v.turns
            out.user_prompt_tokens += v.user_prompt_tokens
        if kept:
            out.first_seen, out.last_seen = max(self.first_seen, min(kept)), self.last_seen
        return out

    def to_dict(self) -> dict:
        return {**_plain(self), "transcript": str(self.transcript)}

    @classmethod
    def from_dict(cls, data: dict) -> "SessionReport":
        days = {d: Day(**v) for d, v in data["days"].items()}
        prompts = [Prompt(**p) for p in data["prompts"]]
        return cls(**{**data, "transcript": Path(data["transcript"]), "days": days, "prompts": prompts})

    @property
    def total_input(self) -> int:
        u = self.usage
        return u["input_tokens"] + u["cache_creation_input_tokens"] + u["cache_read_input_tokens"]

    def render(self) -> str:
        lines = [f"Session: {self.transcript.name}", "", "Provider usage (from the transcript):"]
        lines += _usage_lines(self.usage, self.turns)
        lines += ["", "Content added to the context, by source (estimated tokens):"]
        lines += _content_lines(self.tool_output_tokens, self.tool_calls, self.user_prompt_tokens)
        lines += own_lines(self.own, sum(self.usage.values()))
        return "\n".join(lines)


def own_lines(own: dict[str, int], all_tokens: int) -> list[str]:
    """What Tiffin AI itself cost, as far as a transcript shows it."""
    added = sum(own.get(k, 0) for k in OWN)
    if not added:
        return []
    again = own.get(AGAIN, 0)
    lines = ["", "Of these, added by Tiffin AI itself (estimated tokens):"]
    lines += [f"  {label:<32} {own[k]:>10,}" for k, label in OWN.items() if own.get(k)]
    lines += [f"  {'in all':<32} {added:>10,}", f"  {'read again on later turns':<32} {again:>10,}"]
    if all_tokens:
        lines.append(f"  {'share of all tokens':<32} {100 * (added + again) / all_tokens:>9.1f}%")
    return lines


def _text_size(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            b.get("text", "") if isinstance(b, dict) else str(b) for b in content
        )
    return ""


def _typed_prompt(entry: dict, content) -> bool:
    """Whether a user entry (with no tool results) is a prompt you typed: not a command, hook text,
    subagent task or summary."""
    if entry.get("isMeta") or entry.get("isSidechain") or entry.get("isCompactSummary"):
        return False
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        blocks = [b for b in content if isinstance(b, dict)]
        text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        if not text.strip() and any(b.get("type") == "image" for b in blocks):
            text = "[image]"
    else:
        return False
    text = text.lstrip()
    return bool(text) and not text.startswith(_NOT_PROMPTS)


def analyse(transcript: Path) -> SessionReport:
    report = SessionReport(transcript)
    tool_names: dict[str, str] = {}
    usage_by_message: dict[str, dict] = {}
    answered_by: dict[str, tuple[Prompt, bool]] = {}  # message -> its prompt, and whether before the first edit
    current: Prompt | None = None
    answered = False  # a model turn has started on the current prompt
    map_pending = False  # hook text seen before the prompt it belongs to
    seen: dict[str, tuple[str, str]] = {}  # message -> its model and day
    day = ""
    kept = fresh = 0  # what Tiffin AI added that the model has read before, and that it has yet to read

    for raw in transcript.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        stamp = entry.get("timestamp")
        if isinstance(stamp, str) and stamp:
            report.first_seen = min(report.first_seen or stamp, stamp)
            report.last_seen = max(report.last_seen, stamp)
            day = _local_day(stamp) or day
        today = report.days.setdefault(day, Day())
        message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        content = message.get("content")
        if entry.get("subtype") == "compact_boundary":
            kept = fresh = 0  # summed up, and no longer read as it was
        if isinstance(entry.get("attachment"), dict):
            kind, text = _own_text(entry["attachment"])
            if text:
                today.own[kind] += estimate_tokens(text)
                fresh += estimate_tokens(text)

        if entry.get("type") == "assistant":
            msg_id = message.get("id") or entry.get("uuid")
            if isinstance(message.get("usage"), dict) and msg_id not in usage_by_message:
                today.own[AGAIN] += kept
                kept, fresh = kept + fresh, 0
            if isinstance(message.get("usage"), dict):
                usage_by_message[msg_id] = message["usage"]  # streamed parts repeat usage: keep one
                seen[msg_id] = (str(message.get("model") or ""), day)
            if current is not None and msg_id not in answered_by:
                answered_by[msg_id] = (current, not current.edited)
                answered = True
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    name = str(block.get("name") or "tool")
                    tool_names[block.get("id", "")] = name
                    report.tool_calls[name] += 1
                    today.tool_calls[name] += 1
                    if current is not None and not current.edited:
                        if name in EDIT_TOOLS:
                            current.edited = True
                        elif is_search(name, block.get("input") or {}):
                            current.searches_before_edit += 1
            continue

        has_result = False
        if entry.get("type") == "user":
            if isinstance(content, str):
                report.user_prompt_tokens += estimate_tokens(content)
                today.user_prompt_tokens += estimate_tokens(content)
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_result":
                    has_result = True
                    name = tool_names.get(block.get("tool_use_id", ""), "tool")
                    added = estimate_tokens(_text_size(block.get("content")))
                    report.tool_output_tokens[name] += added
                    today.tool_output_tokens[name] += added
                    if name.startswith(OWN_TOOLS):
                        today.own["answers"] += added
                        fresh += added
                elif block.get("type") == "text":
                    report.user_prompt_tokens += estimate_tokens(block.get("text", ""))
                    today.user_prompt_tokens += estimate_tokens(block.get("text", ""))
            if not has_result and _typed_prompt(entry, content):
                current, answered, map_pending = Prompt(with_map=map_pending, day=day), False, False
                report.prompts.append(current)
        # The hook's text, wherever Claude Code put it (never in a tool result: that could be a
        # command that printed it; nor in its notes of whole requests, which repeat older prompts).
        if not has_result and entry.get("type") != "api-request-blob" and CONTEXT_HEADER in raw and MAP_HEADER in raw:
            if current is not None and not answered:
                current.with_map = True
            else:
                map_pending = True

    for d in report.days.values():
        _add(report.own, d.own)
    report.turns = len(usage_by_message)
    for msg_id, usage in usage_by_message.items():
        tokens = 0
        model, when = seen[msg_id]
        bucket = report.days[when]
        for key in USAGE_KEYS:
            n = int(usage.get(key) or 0)
            report.usage[key] += n
            bucket.usage[key] += n
            tokens += n
        bucket.turns += 1
        if tokens:  # Claude Code's own notes, like "usage limit reached", have a made-up model and no tokens
            report.models[model] += tokens
            bucket.models[model] += tokens
        if msg_id in answered_by:
            prompt, before_edit = answered_by[msg_id]
            prompt.turns += 1
            prompt.tokens += tokens
            if before_edit:
                prompt.turns_before_edit += 1
                prompt.tokens_before_edit += tokens
    return report


# --- every session for a project ------------------------------------------------------------------


def claude_project_dir(project_root: Path, home: Path | None = None) -> Path:
    """Claude Code keeps transcripts under ~/.claude/projects/<path with symbols replaced by '-'>."""
    encoded = re.sub(r"[^A-Za-z0-9]", "-", str(project_root))
    return (home or Path.home()) / ".claude" / "projects" / encoded


def claude_projects(home: Path | None = None) -> list[ClaudeFolder]:
    """Every folder Claude Code was started in on this computer, read from its transcripts. The
    private copies `eval outcome` makes are left out: they are tests, not work."""
    base = (home or Path.home()) / ".claude" / "projects"
    found = []
    for folder in sorted(base.iterdir()) if base.is_dir() else []:
        transcripts = sorted(folder.glob("*.jsonl")) if folder.is_dir() else []
        started_in = next((cwd for cwd in map(_started_in, transcripts) if cwd), None)
        if started_in and not any(part.startswith("tiffinai-eval-") for part in started_in.parts):
            found.append(ClaudeFolder(started_in, folder, len(transcripts)))
    return found


def _started_in(transcript: Path) -> Path | None:
    try:
        with transcript.open(encoding="utf-8", errors="replace") as fh:
            for _, line in zip(range(50), fh):
                if '"cwd"' in line:
                    cwd = json.loads(line).get("cwd")
                    if isinstance(cwd, str) and cwd:
                        return Path(cwd)
    except (OSError, ValueError, AttributeError):
        pass
    return None


def latest_transcript(project_root: Path, home: Path | None = None) -> Path | None:
    folder = claude_project_dir(project_root, home)
    if not folder.is_dir():
        return None
    files = sorted(folder.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


@dataclass(frozen=True)
class ClaudeFolder:
    started_in: Path  # the folder Claude Code was started in
    path: Path  # where Claude Code keeps those sessions' transcripts
    sessions: int


def claude_folders(project_root: Path, parents: bool = False, home: Path | None = None) -> list[ClaudeFolder]:
    """Transcript folders for sessions started in the project and, with ``parents``, in folders above it."""
    roots = [project_root, *project_root.parents] if parents else [project_root]
    found = []
    for root in roots:
        folder = claude_project_dir(root, home)
        if folder.is_dir():
            sessions = sum(1 for _ in folder.glob("*.jsonl"))
            if sessions:
                found.append(ClaudeFolder(root, folder, sessions))
    return found


@dataclass
class PromptGroup:
    prompts: int = 0
    turns_before_edit: int = 0
    searches_before_edit: int = 0
    tokens_before_edit: int = 0
    tokens: int = 0

    def add(self, p: Prompt) -> None:
        self.prompts += 1
        self.turns_before_edit += p.turns_before_edit
        self.searches_before_edit += p.searches_before_edit
        self.tokens_before_edit += p.tokens_before_edit
        self.tokens += p.tokens

    def per_prompt(self, total: int) -> float:
        return total / self.prompts if self.prompts else 0.0


@dataclass
class ProjectReport:
    sources: list[ClaudeFolder]
    left_out: list[ClaudeFolder] = field(default_factory=list)  # sessions started above the project, not counted
    sessions: int = 0
    subagent_runs: int = 0
    first_seen: str = ""
    last_seen: str = ""
    usage: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    turns: int = 0
    tool_calls: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    tool_output_tokens: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    user_prompt_tokens: int = 0
    with_map: PromptGroup = field(default_factory=PromptGroup)  # led to an edit, got Tiffin AI's map
    without_map: PromptGroup = field(default_factory=PromptGroup)  # led to an edit, no map
    no_edit: PromptGroup = field(default_factory=PromptGroup)  # questions, reviews, "yes", commands
    prompts_with_map: int = 0  # whether or not they led to an edit
    models: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    days: dict[str, dict[str, int]] = field(default_factory=dict)  # day -> tokens, turns and prompts
    own: dict[str, int] = field(default_factory=lambda: defaultdict(int))  # estimated tokens Tiffin AI added

    @property
    def total_tokens(self) -> int:
        return sum(self.usage[k] for k in USAGE_KEYS)

    @property
    def prompts(self) -> int:
        return self.with_map.prompts + self.without_map.prompts + self.no_edit.prompts

    def add(self, s: SessionReport, subagent: bool = False) -> None:
        for key in USAGE_KEYS:
            self.usage[key] += s.usage.get(key, 0)
        self.turns += s.turns
        for name, n in s.tool_calls.items():
            self.tool_calls[name] += n
        for name, n in s.tool_output_tokens.items():
            self.tool_output_tokens[name] += n
        _add(self.models, s.models)
        _add(self.own, s.own)
        for day, d in s.days.items():
            if day and d.turns:
                total = self.days.setdefault(day, {"tokens": 0, "turns": 0})
                total["tokens"] += sum(d.usage.values())
                total["turns"] += d.turns
        if s.first_seen:
            self.first_seen = min(self.first_seen or s.first_seen, s.first_seen)
            self.last_seen = max(self.last_seen, s.last_seen)
        if subagent:  # its "prompt" is the task the main agent wrote
            self.subagent_runs += 1
            return
        self.sessions += 1
        self.user_prompt_tokens += s.user_prompt_tokens
        for p in s.prompts:
            group = self.no_edit if not p.edited else self.with_map if p.with_map else self.without_map
            group.add(p)
            self.prompts_with_map += p.with_map

    def to_dict(self) -> dict:
        """The numbers ``render`` prints, for `report --json` and the dashboard."""

        def group(g: PromptGroup) -> dict:
            return {
                "prompts": g.prompts,
                "turns_before_edit": g.per_prompt(g.turns_before_edit),
                "searches_before_edit": g.per_prompt(g.searches_before_edit),
                "tokens_before_edit": g.per_prompt(g.tokens_before_edit),
            }

        total_input = self.total_tokens - self.usage["output_tokens"]
        return {
            "sessions": self.sessions, "subagent_runs": self.subagent_runs, "prompts": self.prompts,
            "prompts_with_map": self.prompts_with_map, "first_seen": self.first_seen, "last_seen": self.last_seen,
            "turns": self.turns, "total_tokens": self.total_tokens, "usage": {k: self.usage[k] for k in USAGE_KEYS},
            "cache_hit_share": self.usage["cache_read_input_tokens"] / total_input if total_input else 0.0,
            "prompt_tokens": self.user_prompt_tokens,
            "own": {k: self.own.get(k, 0) for k in (*OWN, AGAIN)},
            "models": [{"model": m or "unknown", "tokens": n} for m, n in sorted(self.models.items(), key=lambda kv: -kv[1])],
            "tools": [
                {"tool": tool_label(name), "calls": self.tool_calls.get(name, 0), "tokens": self.tool_output_tokens.get(name, 0)}
                for name in sorted(
                    set(self.tool_calls) | set(self.tool_output_tokens),
                    key=lambda n: (-self.tool_output_tokens.get(n, 0), -self.tool_calls.get(n, 0), n),
                )
            ],
            "days": [{"day": d, **v} for d, v in sorted(self.days.items())],
            "with_map": group(self.with_map), "without_map": group(self.without_map), "no_edit": group(self.no_edit),
        }

    def render(self) -> str:
        period = f", {self.first_seen[:10]} to {self.last_seen[:10]}" if self.first_seen else ""
        lines = [
            f"Claude Code sessions for this project: {self.sessions}, plus {self.subagent_runs} subagent runs; "
            f"{self.prompts} prompts{period}.",
            "Transcripts read:",
        ]
        for f in self.sources:
            lines.append(f"  {f.path}  ({f.sessions} sessions started in {f.started_in})")
        total = self.total_tokens
        lines += ["", "Tokens (from the transcripts):"]
        lines += _usage_lines(self.usage, self.turns, with_total=True)
        if self.turns:
            context = (total - self.usage["output_tokens"]) / self.turns
            lines.append(f"  context per turn, avg {context:>13,.0f}")
        lines += ["", "Content added to the context, by source (estimated tokens):"]
        lines += _content_lines(self.tool_output_tokens, self.tool_calls, self.user_prompt_tokens, limit=12)
        lines += own_lines(self.own, total)

        groups = (("with Tiffin AI's map", self.with_map), ("without", self.without_map))
        width = 22
        lines += [
            "",
            "Prompts that led to an edit, until Claude's first edit (average per prompt):",
            f"  {'':24}" + "".join(f"{label:>{width}}" for label, _ in groups),
        ]

        def row(label: str, value) -> None:
            cells = [value(g) if g.prompts else "-" for _, g in groups]
            lines.append(f"  {label:24}" + "".join(f"{c:>{width}}" for c in cells))

        lines.append(f"  {'prompts':24}" + "".join(f"{g.prompts:>{width},}" for _, g in groups))
        row("model turns", lambda g: f"{g.per_prompt(g.turns_before_edit):.1f}")
        row("searches", lambda g: f"{g.per_prompt(g.searches_before_edit):.1f}")
        row("tokens", lambda g: f"{g.per_prompt(g.tokens_before_edit):,.0f}")
        row("tokens per turn", lambda g: f"{g.tokens_before_edit / g.turns_before_edit:,.0f}" if g.turns_before_edit else "-")
        if total:
            row("share of all tokens", lambda g: f"{100 * g.tokens_before_edit / total:.1f}%")
        if self.no_edit.prompts:
            share = f", {100 * self.no_edit.tokens / total:.1f}% of all tokens" if total else ""
            lines.append(f"Prompts that edited nothing (questions, reviews, \"yes\"): {self.no_edit.prompts:,}{share}.")
        lines += [
            "",
            "Searches: Grep, Glob and LS calls, and shell commands such as grep, rg, find and ls.",
            "Tokens include cache reads: each turn re-reads the whole context so far.",
        ]
        if not self.with_map.prompts:
            lines.append(
                "No prompt has had Tiffin AI's map yet. It is off unless you turn it on: tiffinai settings map on"
            )
        for f in self.left_out:
            lines.append(
                f"Not counted: {f.sessions} sessions started in {f.started_in}, above this project. "
                "Add --include-parents to count them (they may include work on other projects there)."
            )
        return "\n".join(lines)


def analyse_all(
    folders: list[ClaudeFolder],
    left_out: list[ClaudeFolder] | None = None,
    since: str | None = None,
    read: Callable[[Path], SessionReport] = analyse,
) -> ProjectReport:
    """Add up every session (and its subagents' transcripts) in ``folders``, or only the part from the
    day ``since`` on. ``read`` lets a caller that asks often remember what it has read."""
    report = ProjectReport(sources=list(folders), left_out=list(left_out or []))
    for folder in folders:
        for pattern, subagent in (("*.jsonl", False), ("*/subagents/*.jsonl", True)):
            for path in sorted(folder.path.glob(pattern)):
                session = read(path)
                if since:
                    session = session.since(since)
                    if not session.days:
                        continue
                report.add(session, subagent)
    return report
