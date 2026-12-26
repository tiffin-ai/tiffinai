"""Which coding agents are installed here, and what is known about giving each one a model and an effort.

What is known comes in three strengths, and the output says which: checked against the agent installed on the
computer where it was written down, taken from the agent's official documentation, or not known. Billing (a
subscription or an API key) is never guessed: Tiffin AI can't see it, so it is "unknown".
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field

from .project import program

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
        Capability("model at start", "-m <model>", VERIFIED, "codex --help 0.179.0, 2026-12-19: accepted, stopped only at sign-in"),
        Capability("effort at start", "-c model_reasoning_effort=low|medium|high|xhigh|max", DOCUMENTED, f"-c checked against codex 0.179.0; the key from https://learn.chatgpt.com/docs/config-file/config-reference, {_ON}"),
        Capability("headless", "codex exec --json; codex exec resume <id> (takes -m)", VERIFIED, "codex exec --help 0.179.0, 2026-12-19"),
        Capability("between turns", "/model; App Server turn/start takes model and effort", DOCUMENTED, f"https://learn.chatgpt.com/docs/app-server, {_ON}"),
        Capability("model names", "gpt-6-luna, gpt-6.2-sol, gpt-6.3-astra (by list price)", DOCUMENTED, "prices.py, checked 2026-12-13; not signed in, so not run"),
    )),
    Known("copilot", "GitHub Copilot CLI", ("copilot",), (
        Capability("model at start", "--model <model> (default auto)", VERIFIED, "copilot --help 1.0.129, 2026-12-19"),
        Capability("effort at start", "--reasoning-effort none|minimal|low|medium|high|xhigh|max, with a named model only: auto refuses it", VERIFIED, "copilot 1.0.129, run 2026-12-19"),
        Capability("start with a task", "-i <task> (interactive), -p <task> (headless) with --output-format", VERIFIED, "copilot --help 1.0.129, 2026-12-19"),
        Capability("model names", "depend on the account: name yours with labs routing set model.copilot.<tier>", UNKNOWN, "not signed in"),
    )),
    Known("opencode", "OpenCode", ("opencode",), (
        Capability("model at start", "-m provider/model", VERIFIED, "opencode --help 1.19.6, 2026-12-19: accepted, stopped at the provider"),
        Capability("effort at start", "none at the interactive start; opencode run --variant <name>", VERIFIED, "opencode run --help 1.19.6, 2026-12-19"),
        Capability("headless", "opencode run --format json, -s <session> or -c to go on", VERIFIED, "opencode run --help 1.19.6, 2026-12-19"),
        Capability("model names", "provider/model of your own providers: name yours with labs routing set model.opencode.<tier>", UNKNOWN, "not signed in"),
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


def detect(known: tuple[Known, ...] = KNOWN, which=program, version=_version) -> list[Found]:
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
