"""Which coding agents are installed here, and what is known about giving each one a model and an effort.

What is known comes in three strengths, and the output says which: checked against the agent installed on the
computer where it was written down, taken from the agent's official documentation, or not known. Billing (a
subscription or an API key) is never guessed: Tiffin AI can't see it, so it is "unknown".
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field

VERIFIED, DOCUMENTED, UNKNOWN = "verified", "documented", "unknown"
_ON = "read 2026-12-19"


@dataclass(frozen=True)
class Capability:
    what: str
    how: str
    strength: str  # VERIFIED, DOCUMENTED or UNKNOWN
    source: str = ""


@dataclass(frozen=True)
class Known:
    name: str
    label: str
    commands: tuple[str, ...]
    capabilities: tuple[Capability, ...]


KNOWN = (
    Known("claude", "Claude Code", ("claude",), (
        Capability("model at start", "--model <alias or full name>", VERIFIED, "claude --help, Claude Code 2.1.345, 2026-12-19"),
        Capability("effort at start", "--effort low|medium|high|xhigh|max", VERIFIED, "claude --help, Claude Code 2.1.345, 2026-12-19"),
        Capability("headless", "-p/--print with --output-format stream-json", VERIFIED, "claude --help, Claude Code 2.1.345, 2026-12-19"),
        Capability("resume", "--resume <session id>, --continue", VERIFIED, "claude --help, Claude Code 2.1.345, 2026-12-19"),
        Capability("model from a hook", "not offered: hooks add context and can block, they don't choose the model", DOCUMENTED, "https://code.claude.com/docs/en/hooks"),
        Capability("SDK", "Claude Agent SDK: model, effort; setModel() mid-session", DOCUMENTED, f"https://code.claude.com/docs/en/agent-sdk/typescript, {_ON}"),
    )),
    Known("codex", "OpenAI Codex CLI", ("codex",), (
        Capability("model at start", "--model/-m <model>, or config key model", DOCUMENTED, f"https://learn.chatgpt.com/docs/developer-commands?surface=cli, {_ON}"),
        Capability("effort at start", "-c model_reasoning_effort=low|medium|high|xhigh|max|ultra (depends on the model)", DOCUMENTED, f"https://learn.chatgpt.com/docs/config-file/config-reference, {_ON}"),
        Capability("between turns", "/model, /model --reasoning=<level>; App Server turn/start takes model and effort", DOCUMENTED, f"https://learn.chatgpt.com/docs/app-server, {_ON}"),
        Capability("headless", "codex exec --json (JSONL events with token usage, no cost)", DOCUMENTED, f"https://learn.chatgpt.com/docs/non-interactive-mode, {_ON}"),
        Capability("resume", "codex resume [ID], codex exec resume [ID]", DOCUMENTED, f"https://learn.chatgpt.com/docs/developer-commands?surface=cli, {_ON}"),
    )),
    Known("copilot", "GitHub Copilot CLI", ("copilot",), (
        Capability("model at start", "--model <model> (or auto)", DOCUMENTED, f"https://docs.github.com/en/copilot/reference/cli-command-reference, {_ON}"),
        Capability("effort at start", "--effort low|medium|high|xhigh|max", DOCUMENTED, f"https://docs.github.com/en/copilot/reference/cli-command-reference, {_ON}"),
        Capability("between turns", "/model (model and effort for the session)", DOCUMENTED, f"https://docs.github.com/en/copilot/reference/cli-command-reference, {_ON}"),
        Capability("headless", "-p <prompt> --output-format json", DOCUMENTED, f"https://docs.github.com/en/copilot/reference/cli-command-reference, {_ON}"),
    )),
    Known("opencode", "OpenCode", ("opencode",), (
        Capability("model at start", "opencode run --model provider/model", DOCUMENTED, f"https://opencode.ai/docs/cli/commands/, {_ON}"),
        Capability("effort at start", "a model variant, provider/model#variant; values come from the model catalog", DOCUMENTED, f"https://opencode.ai/docs/models/, {_ON}"),
        Capability("headless", "opencode run --format json", DOCUMENTED, f"https://opencode.ai/docs/cli/commands/, {_ON}"),
    )),
    Known("cursor", "Cursor CLI", ("cursor-agent",), (
        Capability("model at start", "not verified: Cursor's CLI docs now lead to Grok Build", UNKNOWN, f"https://cursor.com/cli, {_ON}"),
    )),
)


@dataclass
class Found:
    name: str
    label: str
    path: str | None
    version: str | None
    capabilities: tuple[Capability, ...] = field(default_factory=tuple)
    billing: str = UNKNOWN

    def to_json(self) -> dict:
        return {
            "agent": self.name, "label": self.label, "installed": bool(self.path), "version": self.version, "billing": self.billing,
            "capabilities": [{"what": c.what, "how": c.how, "strength": c.strength, "source": c.source} for c in self.capabilities],
        }


def _version(path: str) -> str | None:
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    first = (out.stdout or out.stderr).strip().splitlines()
    return first[0][:80] if out.returncode == 0 and first else None


def detect(known: tuple[Known, ...] = KNOWN, which=shutil.which, version=_version) -> list[Found]:
    """Each known agent, whether it is on the PATH, and its version. Runs `<agent> --version` and nothing else."""
    found = []
    for k in known:
        path = next((p for p in (which(c) for c in k.commands) if p), None)
        found.append(Found(k.name, k.label, path, version(path) if path else None, k.capabilities))
    return found


def to_text(found: list[Found]) -> str:
    lines = []
    for f in found:
        state = f"installed, {f.version}" if f.path and f.version else ("installed" if f.path else "not installed here")
        lines.append(f"{f.label} ({state}; billing: {f.billing})")
        for c in f.capabilities:
            lines.append(f"  {c.what:20} {c.how}  [{c.strength}]")
        lines.append("")
    lines.append("verified: checked against the agent itself. documented: from its official docs, not checked here. Sources: --json.")
    return "\n".join(lines)
