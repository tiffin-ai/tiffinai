"""`tiffinai report`: where did Claude Code's tokens go?

`report` reads one Claude Code transcript (.jsonl): provider usage, plus an estimate of how many
tokens each tool's output added to the context.

`report --all` adds up every session for the project. It also splits the work at each prompt you
typed: the turns and searches before Claude's first edit are the agent finding its way around,
which is the part Tiffin AI's starting map is meant to cut. Prompts that got the map are counted
apart from prompts that didn't, so the two can be compared once the hooks have been on a while.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .text import estimate_tokens

USAGE_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
# The prompt hook starts its text with this; finding it in a transcript means the prompt got a map.
CONTEXT_HEADER = "Context from Tiffin AI:"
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

    @property
    def total_input(self) -> int:
        u = self.usage
        return u["input_tokens"] + u["cache_creation_input_tokens"] + u["cache_read_input_tokens"]

    def render(self) -> str:
        lines = [f"Session: {self.transcript.name}", "", "Provider usage (from the transcript):"]
        lines += _usage_lines(self.usage, self.turns)
        lines += ["", "Content added to the context, by source (estimated tokens):"]
        lines += _content_lines(self.tool_output_tokens, self.tool_calls, self.user_prompt_tokens)
        return "\n".join(lines)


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
        message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        content = message.get("content")

        if entry.get("type") == "assistant":
            msg_id = message.get("id") or entry.get("uuid")
            if isinstance(message.get("usage"), dict):
                usage_by_message[msg_id] = message["usage"]  # streamed parts repeat usage: keep one
            if current is not None and msg_id not in answered_by:
                answered_by[msg_id] = (current, not current.edited)
                answered = True
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    name = str(block.get("name") or "tool")
                    tool_names[block.get("id", "")] = name
                    report.tool_calls[name] += 1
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
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_result":
                    has_result = True
                    name = tool_names.get(block.get("tool_use_id", ""), "tool")
                    report.tool_output_tokens[name] += estimate_tokens(_text_size(block.get("content")))
                elif block.get("type") == "text":
                    report.user_prompt_tokens += estimate_tokens(block.get("text", ""))
            if not has_result and _typed_prompt(entry, content):
                current, answered, map_pending = Prompt(with_map=map_pending), False, False
                report.prompts.append(current)
        # The hook's text, wherever Claude Code put it (never in a tool result: that could be a
        # command that printed it).
        if not has_result and CONTEXT_HEADER in raw:
            if current is not None and not answered:
                current.with_map = True
            else:
                map_pending = True

    report.turns = len(usage_by_message)
    for msg_id, usage in usage_by_message.items():
        tokens = 0
        for key in USAGE_KEYS:
            n = int(usage.get(key) or 0)
            report.usage[key] += n
            tokens += n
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

    @property
    def total_tokens(self) -> int:
        return sum(self.usage[k] for k in USAGE_KEYS)

    @property
    def prompts(self) -> int:
        return self.with_map.prompts + self.without_map.prompts + self.no_edit.prompts

    def add(self, s: SessionReport, subagent: bool = False) -> None:
        for key in USAGE_KEYS:
            self.usage[key] += s.usage[key]
        self.turns += s.turns
        for name, n in s.tool_calls.items():
            self.tool_calls[name] += n
        for name, n in s.tool_output_tokens.items():
            self.tool_output_tokens[name] += n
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
                "No prompt has had Tiffin AI's map yet. With the hooks on, compare the two columns after a few weeks."
            )
        for f in self.left_out:
            lines.append(
                f"Not counted: {f.sessions} sessions started in {f.started_in}, above this project. "
                "Add --include-parents to count them (they may include work on other projects there)."
            )
        return "\n".join(lines)


def analyse_all(folders: list[ClaudeFolder], left_out: list[ClaudeFolder] | None = None) -> ProjectReport:
    """Add up every session (and its subagents' transcripts) in ``folders``."""
    report = ProjectReport(sources=list(folders), left_out=list(left_out or []))
    for folder in folders:
        for path in sorted(folder.path.glob("*.jsonl")):
            report.add(analyse(path))
        for path in sorted(folder.path.glob("*/subagents/*.jsonl")):
            report.add(analyse(path), subagent=True)
    return report
