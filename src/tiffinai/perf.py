"""`tiffinai labs profile`: how long the hooks take on this project, and where the time goes.

Each hook runs as Claude Code runs it, as a new process fed a made-up event, with TIFFINAI_PROFILE set so that it
writes down its own steps (see ``profiling``). Each run is one short session: a prompt, the agent reading a file,
an edit to it that changes nothing, and stopping. The report has times, step names, counts and sizes. It never
holds the prompt, a path, a rule or a command.

What the runs leave behind is taken away: their session files, and which rule notices had been said.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .project import Project
from .session import SESSIONS
from .text import estimate_tokens

HOOKS = ("prompt", "read", "edit", "stop")
PREFIX = "tiffinai-profile-"
DEFAULT_PROMPT = "Fix the bug in the code this project is about and add a test for it"


@dataclass
class Run:
    wall: float  # seconds, as the agent waits for it
    inside: float  # seconds from loading Tiffin AI to exiting
    steps: dict[str, float]
    counts: dict[str, int]
    tokens: int  # what the hook sent the agent


@dataclass
class HookTimes:
    name: str
    runs: list[Run] = field(default_factory=list)

    def walls(self) -> list[float]:
        return [r.wall for r in self.runs]


@dataclass
class Profile:
    hooks: dict[str, HookTimes]
    python: list[float]  # starting Python and doing nothing
    environment: dict

    def to_json(self) -> dict:
        return {
            "environment": self.environment,
            "python_start": summary(self.python),
            "hooks": {
                name: {
                    "wall": summary(h.walls()),
                    "inside": summary([r.inside for r in h.runs]),
                    "steps": {s: summary([r.steps.get(s, 0.0) for r in h.runs]) for s in step_names(h)},
                    "counts": {c: statistics.median([r.counts.get(c, 0) for r in h.runs]) for c in count_names(h)},
                    "tokens": statistics.median([r.tokens for r in h.runs]),
                }
                for name, h in self.hooks.items()
            },
        }


def summary(values: list[float]) -> dict:
    """Milliseconds. p99 only from 100 runs up: with fewer it is just the slowest."""
    if not values:
        return {}
    ms = sorted(v * 1000 for v in values)
    out = {
        "runs": len(ms), "mean": statistics.fmean(ms), "median": statistics.median(ms),
        "min": ms[0], "max": ms[-1], "p95": ms[min(len(ms) - 1, round(0.95 * (len(ms) - 1)))],
    }
    if len(ms) >= 100:
        out["p99"] = ms[min(len(ms) - 1, round(0.99 * (len(ms) - 1)))]
    return out


def step_names(h: HookTimes) -> list[str]:
    return sorted({s for r in h.runs for s in r.steps})


def count_names(h: HookTimes) -> list[str]:
    return sorted({c for r in h.runs for c in r.counts})


def pick_file(project: Project, chunks: list) -> str:
    """A file the read hook has work for: one that a rule's paths cover, else any source file."""
    from .text import any_glob

    tracked = project.tracked_files()
    scoped = [c.paths for c in chunks if c.paths]
    for rel in tracked:
        if any(any_glob(rel, paths) for paths in scoped):
            return rel
    return next((rel for rel in tracked if Path(rel).suffix in (".py", ".ts", ".js", ".go", ".rb", ".php", ".java")), tracked[0] if tracked else "")


def _events(project: Project, prompt: str, rel: str, session: str) -> dict[str, dict]:
    path = str(project.root / rel) if rel else ""
    base = {"cwd": str(project.root), "session_id": session}
    return {
        "prompt": {**base, "hook_event_name": "UserPromptSubmit", "prompt": prompt},
        "read": {**base, "hook_event_name": "PostToolUse", "tool_name": "Read", "tool_input": {"file_path": path}},
        "edit": {**base, "hook_event_name": "PostToolUse", "tool_name": "Edit", "tool_input": {"file_path": path, "old_string": "", "new_string": ""}},
        "stop": {**base, "hook_event_name": "Stop", "stop_hook_active": False},
    }


COMMANDS = {"prompt": "prompt", "read": "post-edit", "edit": "post-edit", "stop": "stop"}


def _one(python: str, hook: str, event: dict, target: Path, cwd: Path) -> Run:
    env = {**os.environ, "TIFFINAI_PROFILE": str(target)}
    target.unlink(missing_ok=True)
    began = time.perf_counter()
    proc = subprocess.run(
        [python, "-m", "tiffinai", "hook", COMMANDS[hook]], input=json.dumps(event), capture_output=True,
        text=True, encoding="utf-8", errors="replace", env=env, cwd=cwd,
    )
    wall = time.perf_counter() - began
    try:
        record = json.loads(target.read_text(encoding="utf-8").splitlines()[-1])
    except (OSError, ValueError, IndexError):
        record = {"seconds": 0.0, "steps": {}, "counts": {}}
    text = proc.stdout
    try:
        text = json.loads(proc.stdout).get("hookSpecificOutput", {}).get("additionalContext", "") if proc.stdout.strip() else ""
    except ValueError:
        pass
    return Run(
        wall, record["seconds"], {k: v["seconds"] for k, v in record["steps"].items()}, record["counts"],
        estimate_tokens(text + proc.stderr),
    )


def python_start(python: str, runs: int) -> list[float]:
    out = []
    for _ in range(runs):
        began = time.perf_counter()
        subprocess.run([python, "-c", "pass"], capture_output=True)
        out.append(time.perf_counter() - began)
    return out


def environment(project: Project, rel: str, chunks: list, runs: int) -> dict:
    return {
        "tiffinai": __version__, "python": platform.python_version(), "os": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(), "cpus": os.cpu_count(), "runs": runs,
        "files": len(project.tracked_files()), "rules": len(chunks), "checks": sum(1 for c in chunks if c.enforced),
        "file_rules": sum(1 for c in chunks if c.paths and _covers(c, rel)), "worktree": (project.root / ".git").is_file(),
    }


def _covers(chunk, rel: str) -> bool:
    from .text import any_glob

    return bool(rel) and any_glob(rel, chunk.paths)


def profile_hooks(project: Project, runs: int = 10, prompt: str = DEFAULT_PROMPT, rel: str | None = None, python: str = sys.executable) -> Profile:
    from .chunk import chunks_for
    from .compile import SEEN_NOTICES, refresh_rules
    from .index import Index

    with Index(project.db_path) as index:
        refresh_rules(project, index)
        chunks = chunks_for(index.all_chunks(), "claude")
        seen = index.get_meta(SEEN_NOTICES)
    rel = rel if rel is not None else pick_file(project, chunks)
    hooks = {name: HookTimes(name) for name in HOOKS}
    folder = Path(tempfile.mkdtemp(prefix="tiffinai-profile-"))
    try:
        for i in range(runs):
            session = f"{PREFIX}{uuid.uuid4().hex[:12]}"
            for name, event in _events(project, prompt, rel, session).items():
                if name in ("read", "edit") and not rel:
                    continue
                hooks[name].runs.append(_one(python, name, event, folder / f"{name}-{i}.json", project.root))
        return Profile(hooks, python_start(python, runs), environment(project, rel, chunks, runs))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        clean_up(project, seen)


def clean_up(project: Project, seen: str | None) -> None:
    """Take away the profile's sessions, and put back which notices had been said."""
    from .compile import SEEN_NOTICES
    from .index import Index

    for path in (project.cache_dir / SESSIONS).glob(PREFIX + "*"):
        shutil.rmtree(path, ignore_errors=True) if path.is_dir() else path.unlink(missing_ok=True)
    with Index(project.db_path) as index:
        if seen is None:
            index.db.execute("DELETE FROM meta WHERE key = ?", (SEEN_NOTICES,))
        else:
            index.set_meta(SEEN_NOTICES, seen)
        index.db.commit()


def import_times(python: str = sys.executable, module: str = "tiffinai.hooks") -> list[tuple[str, int, int]]:
    """``python -X importtime``: (module, its own µs, with what it imports µs), slowest first."""
    proc = subprocess.run([python, "-X", "importtime", "-c", f"import {module}"], capture_output=True, text=True)
    rows = []
    for line in proc.stderr.splitlines():
        parts = [p.strip() for p in line.removeprefix("import time:").split("|")]
        if len(parts) == 3 and parts[0].isdigit():
            rows.append((parts[2].strip(), int(parts[0]), int(parts[1])))
    return sorted(rows, key=lambda r: -r[2])


def to_text(p: Profile) -> str:
    env = p.environment
    lines = [
        f"Hook times on this project: {env['runs']} runs of each, as new processes, as Claude Code runs them.",
        f"tiffinai {env['tiffinai']}, Python {env['python']}, {env['os']} ({env['machine']}, {env['cpus']} CPUs). "
        f"{env['files']} files, {env['rules']} rules ({env['checks']} with checks), {env['file_rules']} for the file read"
        + (", in a git worktree." if env["worktree"] else "."),
        f"Starting Python alone: {summary(p.python).get('median', 0):.0f} ms (median).",
        "",
        f"  {'hook':8}{'median':>8}{'p95':>8}{'min':>7}{'max':>7}  {'in Tiffin AI':>12}  {'git':>4}  {'sql':>4}  {'sent':>6}",
    ]
    data = p.to_json()["hooks"]
    for name in HOOKS:
        h = data[name]
        if not h["wall"]:
            continue
        w, counts = h["wall"], h["counts"]
        sql = sum(v for k, v in counts.items() if k.startswith("sqlite ") and k != "sqlite open")
        lines.append(
            f"  {name:8}{w['median']:>6.0f}ms{w['p95']:>6.0f}ms{w['min']:>5.0f}ms{w['max']:>5.0f}ms  "
            f"{h['inside'].get('median', 0):>10.0f}ms  {counts.get('git', 0):>4.0f}  {sql:>4.0f}  {h['tokens']:>4.0f}tk"
        )
    lines += ["", "Where the time goes inside Tiffin AI (median ms per run; steps can hold other steps):"]
    for name in HOOKS:
        steps = data[name]["steps"]
        top = sorted(((s, v["median"]) for s, v in steps.items()), key=lambda kv: -kv[1])[:6]
        if top:
            lines.append(f"  {name:8}" + ", ".join(f"{s} {ms:.0f}" for s, ms in top if ms >= 0.5))
    lines += [
        "",
        "\"in Tiffin AI\" runs from loading Tiffin AI to exiting; the rest of each time is starting Python and the process.",
        "git: git processes started. sql: SQLite statements. sent: what the hook gave the agent, estimated.",
    ]
    return "\n".join(lines)
