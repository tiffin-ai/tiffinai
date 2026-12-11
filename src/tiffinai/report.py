"""`tiffinai report`: where did a Claude Code session's tokens go?

Reads a Claude Code transcript (.jsonl) and reports provider usage plus an
estimate of how many tokens each tool's output added to the context.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .text import estimate_tokens


@dataclass
class SessionReport:
    transcript: Path
    usage: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    tool_calls: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    tool_output_tokens: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    user_prompt_tokens: int = 0
    turns: int = 0

    @property
    def total_input(self) -> int:
        u = self.usage
        return u["input_tokens"] + u["cache_creation_input_tokens"] + u["cache_read_input_tokens"]

    def render(self) -> str:
        u = self.usage
        lines = [f"Session: {self.transcript.name}", ""]
        lines.append("Provider usage (from the transcript):")
        lines.append(f"  input, uncached       {u['input_tokens']:>12,}")
        lines.append(f"  input, cache writes   {u['cache_creation_input_tokens']:>12,}")
        lines.append(f"  input, cache reads    {u['cache_read_input_tokens']:>12,}")
        lines.append(f"  output                {u['output_tokens']:>12,}")
        if self.total_input:
            share = 100 * u["cache_read_input_tokens"] / self.total_input
            lines.append(f"  cache hit share       {share:>11.1f}%")
        lines.append(f"  model turns           {self.turns:>12,}")
        lines.append("")
        lines.append("Content added to the context, by source (estimated tokens):")
        total = sum(self.tool_output_tokens.values()) + self.user_prompt_tokens
        rows = sorted(self.tool_output_tokens.items(), key=lambda kv: -kv[1])
        rows.append(("your prompts", self.user_prompt_tokens))
        for name, tokens in rows:
            calls = self.tool_calls.get(name)
            share = f"{100 * tokens / total:5.1f}%" if total else "   -"
            label = f"{name} ({calls} calls)" if calls else name
            lines.append(f"  {label:<30} {tokens:>10,}  {share}")
        return "\n".join(lines)


def _text_size(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            b.get("text", "") if isinstance(b, dict) else str(b) for b in content
        )
    return ""


def analyse(transcript: Path) -> SessionReport:
    report = SessionReport(transcript)
    tool_names: dict[str, str] = {}
    usage_by_message: dict[str, dict] = {}

    for raw in transcript.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            continue
        message = entry.get("message") or {}
        content = message.get("content")
        if entry.get("type") == "assistant":
            msg_id = message.get("id") or entry.get("uuid")
            if isinstance(message.get("usage"), dict):
                usage_by_message[msg_id] = message["usage"]  # streamed parts repeat usage: keep one
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    name = str(block.get("name") or "tool")
                    tool_names[block.get("id", "")] = name
                    report.tool_calls[name] += 1
        elif entry.get("type") == "user":
            if isinstance(content, str):
                report.user_prompt_tokens += estimate_tokens(content)
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_result":
                    name = tool_names.get(block.get("tool_use_id", ""), "tool")
                    report.tool_output_tokens[name] += estimate_tokens(_text_size(block.get("content")))
                elif block.get("type") == "text":
                    report.user_prompt_tokens += estimate_tokens(block.get("text", ""))

    report.turns = len(usage_by_message)
    for usage in usage_by_message.values():
        for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"):
            report.usage[key] += int(usage.get(key) or 0)
    return report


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
