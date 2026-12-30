"""`tiffinai labs eval outcome`: does Tiffin AI make a real agent cheaper, faster or better on this repo?

Each recent commit is a task: its subject line is the request, and the files it changed are what
the agent should end up editing. For every task and condition, the harness:

1. makes a private copy of the repo at the commit's parent, with every later commit, branch and
   tag removed, so the agent can't find the real fix even with `git log --all`;
2. sets up what the condition gets: the repo's own context files, Tiffin AI (your current
   `.context/` rules, the history learned up to the parent, the hooks and the MCP server), both,
   or neither;
3. runs Claude Code headless on the task and records cost, tokens, time and tool calls from its
   stream, then which files it changed, whether your test command passes and whether your
   enforced rules hold.

Runs are controlled: none of the user's own settings, plugins, skills or MCP servers load, and the
model and Claude Code version of every run are recorded. ``repeats`` runs each task several times,
so a real difference can be told from an agent's run-to-run variation. An eval stopped by Claude's
usage limit can be resumed.

`tiffinai labs bench` runs the same harness on other people's repos (``external``). Those are not trusted:
see ``prepare``.

The pilot in the design doc compares the full context file (C1) with Tiffin AI's routed rules,
map and checks (C4): the defaults here.
"""

from __future__ import annotations

import contextlib
import csv
import hashlib
import html
import io
import json
import os
import random
import re
import secrets
import shutil
import signal
import stat
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Callable

from . import __version__
from .approval import Approvals
from .changes import whole_file
from .checks import check as check_rules
from .chunk import load_chunks
from .compile import build_rules
from .history import file_weight, read_history
from .history import learn as learn_history
from .importer import INSTRUCTION_FILES, _rules_dir_at, apply_import, plan_import
from .index import Index
from .install import FILE_TOOLS as HOOKED_TOOLS
from .install import add_hook, merge_json
from .prices import known_model, price_of
from .project import CACHE_DIR, CONTEXT_DIR, CONTEXT_HEADER, Project, program, run_git
from .report import analyse
from .route import build_context
from .route import DELIVERIES
from .settings import configure_auto_import, set_delivery, set_map_with_prompts
from .text import estimate_tokens

USAGE = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
MCP_SERVER = "mcp__tiffinai"  # all of its tools, in a permission rule
MCP_PREFIX = MCP_SERVER + "__"
SEARCH_TOOLS = ("Grep", "Glob", "LS")
FILE_TOOLS = ("Read", "Edit", "Write", "Glob", "Grep")
SHELL_TOOLS = ("Bash", "PowerShell")  # on Windows, Claude Code has both
# The web could hand the agent the real fix (a public repo's commit), so it is always off.
BLOCKED_TOOLS = ("WebFetch", "WebSearch")
MIN_TASKS_FOR_RANGE = 5  # with fewer tasks, a 95% range would look more certain than it is
LOCAL_INSTRUCTION_FILES = ("CLAUDE.local.md",)
CUT_TOKENS = 500  # what the ``cut`` condition leaves of each instruction file
# Why a run has no proper end. The first kind counts: the agent didn't finish, or Tiffin AI itself broke, which only
# happens to the conditions that have it and would happen to a user too. Such a run is judged by its work, and what
# it cost is part of the result. The others say nothing about the condition: they are left out, and listed.
COUNTED_FAILURES = ("timeout", "token_cap", "lost", "mcp")
INFRASTRUCTURE = ("usage_limit", "setup", "agent_start", "agent_error", "refused", "judge", "harness")
# The limits Claude Code itself stops at. Such a run ended as it should, and its work is judged.
AGENT_LIMITS = ("error_max_turns", "error_max_budget_usd")


@dataclass(frozen=True)
class Condition:
    name: str
    instructions: bool  # keep the repo's CLAUDE.md, AGENTS.md, .cursorrules and rule folders
    tiffin: bool  # add Tiffin AI: rules from .context/, the learned history, hooks and the MCP server
    label: str
    design: str  # the condition's id in the design doc's experiment table
    delivery: str = "legacy"  # `tiffinai settings delivery` in the Tiffin AI copy
    enforce: bool = False  # the benchmark's own rule checks are installed as blocking checks
    map: bool | None = None  # the starting map with the prompt, whatever the eval's option; None: the option
    cut: bool = False  # keep only the start of each instruction file: less context without any tool


CONDITIONS = {
    c.name: c
    for c in (
        Condition("full", True, False, "full context file", "C1"),
        Condition("tiffin", False, True, "Tiffin AI", "C4"),
        Condition("full+tiffin", True, True, "full file + Tiffin AI", "C2"),
        Condition("none", False, False, "no context file", "C0"),
        # One thing at a time on top of the repo's own instructions:
        Condition("full+checks", True, True, "full file + checks only", "C5", "enforcement-only", True, False),
        Condition("full+minimal", True, True, "full file + minimal guidance", "C6", "minimal", False, False),
        Condition("full+balanced", True, True, "full file + balanced guidance", "C7", "balanced", False, False),
        Condition("full+map", True, True, "full file + map only", "C8", "enforcement-only", False, True),
        Condition("full+tiffin+checks", True, True, "full file + balanced + checks", "C9", "balanced", True, None),
        # The simplest way to send less, to tell what Tiffin AI adds from what any shortening would do:
        Condition("cut", True, False, "full file cut short", "C10", cut=True),
    )
}
DEFAULT_CONDITIONS = ("full", "tiffin")


# --- the tasks ---------------------------------------------------------------------------------


@dataclass
class Task:
    hash: str
    subject: str
    prompt: str
    files: list[str]  # what the real change edited or added: the answer (instruction files left out)
    passing: list[int] = field(default_factory=list)  # how many of its tests pass before and after the real change
    issue: str = ""  # where the prompt comes from, if not the commit's message


def _files_at(project: Project, rev: str) -> set[str]:
    return {line for line in run_git(project.root, "ls-tree", "-r", "--name-only", rev).splitlines() if line}


def pick_tasks(
    project: Project,
    n: int = 20,
    max_files: int = 15,
    full_message: bool = False,
    commits: list[str] | None = None,
) -> list[Task]:
    """The newest ``n`` focused commits that edited at least one existing file, or the ``commits`` named.

    The first commit has no parent to start from, and merges aren't tasks, so both are skipped.
    """
    history = read_history(project)  # newest first, merges left out
    wanted: list[str] | None = None
    if commits:
        wanted = []
        for ref in commits:
            full = run_git(project.root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
            if not full:
                raise ValueError(f"No commit named {ref!r}.")
            wanted.append(full)
        by_hash = {c["hash"]: c for c in history}
        missing = [w[:7] for w in wanted if w not in by_hash]
        if missing:
            raise ValueError(f"Not usable as tasks (merges, or no files changed): {', '.join(missing)}.")
        history = [by_hash[w] for w in wanted]

    tasks: list[Task] = []
    for c in history:
        if wanted is None and len(tasks) == n:
            break
        files = sorted({f for f in c["files"] if file_weight(f) > 0})
        if not files or (wanted is None and len(c["files"]) > max_files):
            continue
        if not run_git(project.root, "rev-parse", "--verify", "--quiet", c["hash"] + "^").strip():
            continue  # the first commit: nothing to start from
        if wanted is None and not set(files) & _files_at(project, c["hash"] + "^"):
            continue  # only new files: nothing in the repo to find
        prompt = (c["subject"] + "\n\n" + c["body"]).strip() if full_message else c["subject"]
        tasks.append(Task(hash=c["hash"], subject=c["subject"], prompt=prompt, files=files))
    return tasks


@dataclass
class Plan:
    """What an eval would do, before anything runs."""

    tasks: list[Task]
    conditions: list[Condition]
    repeats: int = 1
    rules: int = 0  # rules in .context/, besides core.md
    warnings: list[str] = field(default_factory=list)

    @property
    def runs(self) -> int:
        return len(self.tasks) * len(self.conditions) * self.repeats


def plan_outcome(
    project: Project,
    conditions: list[str],
    n: int = 20,
    repeats: int = 1,
    max_files: int = 15,
    full_message: bool = False,
    commits: list[str] | None = None,
) -> Plan:
    """Pick the tasks and check that every condition can run. Raises ValueError, saying why, if not."""
    if not project.is_git:
        raise ValueError("This folder is not a git repository, so there are no past changes to replay.")
    unknown = [c for c in conditions if c not in CONDITIONS]
    if unknown:
        raise ValueError(f"Unknown condition(s): {', '.join(unknown)}. Use: {', '.join(CONDITIONS)}.")
    plan = Plan([], [CONDITIONS[c] for c in conditions], repeats)
    if any(c.tiffin for c in plan.conditions):
        if not project.context_dir.is_dir():
            raise ValueError("No .context/ here. Run `tiffinai init` first: the Tiffin AI conditions use your rules.")
        rules, errors = load_chunks(project.context_dir, project.root)
        if errors:
            raise ValueError("\n".join(errors))
        plan.rules = len(rules)
        if not rules and any(not c.instructions for c in plan.conditions if c.tiffin):
            plan.warnings.append(
                ".context/ has no rules besides core.md, so `tiffin` takes CLAUDE.md away with nothing in its place. "
                "Run `tiffinai import` first, or use full+tiffin."
            )
    plan.tasks = pick_tasks(project, n=n, max_files=max_files, full_message=full_message, commits=commits)
    if not plan.tasks:
        raise ValueError("No past changes to replay: no commit edited existing files.")
    return plan


# --- a private copy of the repo ------------------------------------------------------------------


def remove_tree(path: Path) -> None:
    """Delete a folder, read-only files (git objects on Windows) included; leftovers are ignored."""

    def retry(func, p, _exc) -> None:
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass

    if not path.exists():
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:  # pragma: no cover - older Pythons
        shutil.rmtree(path, onerror=retry)


# Git LFS would fetch files from the internet while checking out, and install hooks.
NO_LFS = ("-c", "filter.lfs.smudge=", "-c", "filter.lfs.process=", "-c", "filter.lfs.required=false")


def make_copy(project: Project, rev: str, dest: Path, external: bool = False) -> Project:
    """Clone the repo into ``dest`` and check out ``rev``, keeping no later commits reachable.

    The clone borrows the repo's objects (``--shared``), so it is quick and small. Every branch,
    tag and remote is removed except one branch at ``rev``, so neither the agent nor Tiffin AI's
    history learning can see the change being tested. An ``external`` repo keeps its own line endings
    (its tests run on Linux) and gets no Git LFS.
    """
    own = ("-c", "core.autocrlf=false") if external else ()
    run_git(
        project.root, "clone", "--quiet", "--shared", "--no-checkout", "--template=", *own, str(project.root), str(dest), check=True
    )
    branch = run_git(dest, "symbolic-ref", "--quiet", "--short", "HEAD").strip() or "main"
    run_git(dest, *(NO_LFS if external else ()), "checkout", "--quiet", "-B", branch, rev, check=True)
    keep = f"refs/heads/{branch}"
    others = [ref for ref in run_git(dest, "for-each-ref", "--format=%(refname)").split() if ref != keep]
    # All in one go: a project can have thousands, and a git process for each takes minutes.
    subprocess.run(
        ["git", "update-ref", "--no-deref", "--stdin"], cwd=dest, input=b"".join(b"delete %s\n" % ref.encode() for ref in others), capture_output=True, check=True,
    )
    run_git(dest, "remote", "remove", "origin")
    remove_tree(dest / ".git" / "logs")  # the reflog still remembers where the clone started
    exclude = dest / ".git" / "info" / "exclude"  # Tiffin AI's cache is never part of the agent's change
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a", encoding="utf-8") as fh:
        fh.write(f"\n{CACHE_DIR}/\n")
    copy = Project(dest.resolve())
    _restore_links(copy, external)
    return copy


def _restore_links(copy: Project, external: bool) -> None:
    """Make linked instruction files readable. Git on Windows checks a symbolic link out as a small file
    holding the target's name, so where CLAUDE.md links to AGENTS.md, which is common, the agent would
    silently get no instructions. Such a file gets the target's text instead.

    In an ``external`` repo, a real link that leads out of the copy is removed."""
    for entry in run_git(copy.root, "ls-files", "--stage", "-z").split("\0"):
        meta, _, rel = entry.partition("\t")
        path = copy.root / rel
        if not meta.startswith("120000"):
            continue
        if path.is_symlink():
            if external and not path.resolve().is_relative_to(copy.root):
                path.unlink()
        elif is_instruction_file(rel) and path.is_file():
            target = (path.parent / path.read_text(encoding="utf-8", errors="replace").strip()).resolve()
            if target.is_relative_to(copy.root) and target.is_file():
                path.write_bytes(target.read_bytes())


def is_instruction_file(rel: str) -> bool:
    """Files an agent reads as standing instructions: what the no-file conditions take away."""
    p = PurePosixPath(rel)
    if not p.parts or p.parts[0] == CONTEXT_DIR:
        return False
    return p.name in INSTRUCTION_FILES or p.name in LOCAL_INSTRUCTION_FILES or _rules_dir_at(p.parts) >= 0


def _digest(path: Path) -> str:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return "-"  # deleted


def dirty_files(root: Path) -> dict[str, str]:
    """Files that differ from HEAD (changed, added, deleted), with a fingerprint of their content."""
    out = run_git(root, "status", "--porcelain", "-z", "--untracked-files=all")
    entries = out.split("\0")
    found: dict[str, str] = {}
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        status, rel = entry[:2], entry[3:]
        if "R" in status or "C" in status:
            i += 1  # the old name follows a rename or copy
        if rel.startswith(f"{CACHE_DIR}/"):
            continue
        found[rel] = _digest(root / rel)
    return found


def changes_since(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Files whose state changed between two ``dirty_files`` snapshots: the agent's change."""
    return sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))


# The hooks and the MCP server start in the copy. Python would look for modules there first, so a repository with a
# yaml/ folder or a typing.py of its own would run its code in them, on this computer. -P (or -I before 3.11) stops that.
OWN_MODULES = "-P" if sys.version_info >= (3, 11) else "-I"


def hook_command(python: str, sub: str) -> str:
    return f'"{Path(python).as_posix()}" {OWN_MODULES} -m tiffinai hook {sub}'


def _strip_tiffinai_hooks(data: dict) -> bool:
    """Remove Tiffin AI hooks a repo committed, so only the condition decides whether they run."""
    changed = False
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    for event in list(hooks):
        entries = hooks[event] if isinstance(hooks[event], list) else []
        kept_entries = []
        for entry in entries:
            inner = entry.get("hooks", []) if isinstance(entry, dict) else []
            kept = [h for h in inner if "tiffinai" not in str(h.get("command", ""))]
            if len(kept) != len(inner):
                changed = True
            if kept or not inner:
                kept_entries.append({**entry, "hooks": kept} if inner else entry)
        if kept_entries:
            hooks[event] = kept_entries
        else:
            del hooks[event]
            changed = True
    return changed


@dataclass
class Setup:
    removed: list[str] = field(default_factory=list)  # instruction files taken away
    map_files: list[str] = field(default_factory=list)  # what Tiffin AI's map listed for the task
    context_tokens: int = 0  # size of what the prompt hook adds
    tool_tokens: int = 0  # size of the MCP server's instructions and tools
    error: str = ""


def prepare(
    copy: Project, condition: Condition, context_src: Path, task: Task, mcp_config: Path, python: str, external: bool = False,
    with_map: bool = False, checks: tuple = (), learn: bool = True,
) -> Setup:
    """Give the copy what ``condition`` gets, and write its MCP config to ``mcp_config``. ``with_map``: the
    Tiffin AI conditions get the starting map with the prompt. ``learn``: read the history for it, which takes
    minutes on a large repo.

    An ``external`` repo is someone else's code, and Claude Code runs on this computer. Its settings
    can hold hooks, which are commands, so everything in its .claude/ but the rules is removed, in
    every condition. A .context/ it may have can hold commands too, so it is removed as well. The
    Tiffin AI conditions then start as `tiffinai init` leaves a repo. Where the instruction files stay,
    automatic import reads them, and sends only what the agent doesn't already load: copying them
    into .context/ would send it all again. Where they go, they are imported, as they were at that
    commit, so that Tiffin AI is what brings them.
    """
    setup = Setup()
    if external:
        remove_tree(copy.context_dir)
        for item in (copy.root / ".claude").glob("*"):
            if item.name != "rules":
                remove_tree(item) if item.is_dir() and not item.is_symlink() else item.unlink()
        if condition.tiffin:
            copy.context_dir.mkdir()
            if condition.instructions:
                configure_auto_import(copy, True)
            else:
                apply_import(copy, plan_import(copy))
    if not condition.instructions:
        for rel in copy.tracked_files():
            if is_instruction_file(rel):
                (copy.root / rel).unlink(missing_ok=True)
                setup.removed.append(rel)

    if condition.cut:
        for rel in copy.tracked_files():
            if is_instruction_file(rel) and (copy.root / rel).is_file():
                cut_short(copy.root / rel)

    settings = copy.root / ".claude" / "settings.json"
    if settings.exists():
        try:
            merge_json(settings, _strip_tiffinai_hooks)
        except RuntimeError:
            pass  # not JSON: Claude Code ignores it too

    servers: dict = {}
    if condition.tiffin:
        if not external:
            remove_tree(copy.context_dir)
            shutil.copytree(context_src, copy.context_dir)
        with_map = with_map if condition.map is None else condition.map
        set_map_with_prompts(copy, with_map)
        set_delivery(copy, condition.delivery)
        if condition.enforce:
            write_checks(copy, checks)

        def add_hooks(data: dict) -> bool:
            hooks = data.setdefault("hooks", {})
            a = add_hook(hooks, "UserPromptSubmit", hook_command(python, "prompt"))
            b = add_hook(hooks, "PostToolUse", hook_command(python, "post-edit"), matcher=HOOKED_TOOLS)
            c = add_hook(hooks, "SubagentStart", hook_command(python, "subagent-start"))
            d = add_hook(hooks, "Stop", hook_command(python, "stop"))
            return a or b or c or d

        merge_json(settings, add_hooks)
        servers["tiffinai"] = {"command": python, "args": [OWN_MODULES, "-m", "tiffinai", "serve"]}
    commit_setup(copy)
    if condition.tiffin:
        result = build_rules(copy)
        if result.errors:
            setup.error = "the rules did not build: " + "; ".join(str(e) for e in result.errors[:3])
            return setup
        with Index(copy.db_path) as index:
            if learn:
                learn_history(copy, index)
            context = build_context(copy, index, task.prompt, with_map=with_map, guess_files=False, agent="claude", delivery=DELIVERIES[condition.delivery])
        setup.map_files = [e.path for e in context.map]
        setup.context_tokens = context.tokens
        from .overhead import mcp_tokens

        tools = mcp_tokens(copy)
        setup.tool_tokens = tools["instructions"] + sum(tools["definitions"].values())
    mcp_config.write_text(json.dumps({"mcpServers": servers}, indent=2), encoding="utf-8")
    return setup


def commit_setup(copy: Project) -> None:
    """Commit what ``prepare`` changed, under the same message in every condition. Claude Code tells the agent the
    state of the repository: uncommitted, one condition would show new or deleted files where another shows none."""
    date = run_git(copy.root, "show", "-s", "--format=%cI", "HEAD").strip()
    who = ("-c", "user.name=Setup", "-c", "user.email=setup@example.invalid", "-c", "commit.gpgsign=false", "-c", "core.safecrlf=false")
    run_git(copy.root, *who, "add", "--all", check=True)
    run_git(copy.root, *who, "commit", "--quiet", "--no-verify", "--allow-empty", f"--date={date}", "-m", "Project setup", check=True)


def cut_short(path: Path, tokens: int = CUT_TOKENS) -> None:
    """Keep the whole lines at the start of a file that fit in ``tokens``."""
    kept, used = [], 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True):
        used += estimate_tokens(line)
        if used > tokens:
            break
        kept.append(line)
    path.write_text("".join(kept), encoding="utf-8", newline="")


def write_checks(copy: Project, checks: tuple) -> None:
    """The benchmark's rules as blocking checks, so the hooks correct the agent while it works. The same rules
    score the run afterwards: this is what separates checking during the work from scoring after it."""
    import yaml

    folder = copy.context_dir / "rules"
    folder.mkdir(parents=True, exist_ok=True)
    for rule_id, says, files, forbid, *require in checks:
        enforce = {"kind": "change", "require": list(require[0])} if require else {"kind": "grep", "pattern": forbid}
        meta = {"id": f"bench-{rule_id}", "paths": list(files), "enforce": {**enforce, "message": says}}
        (folder / f"bench-{rule_id}.md").write_text(f"---\n{yaml.safe_dump(meta, sort_keys=False)}---\n{says}\n", encoding="utf-8")


# --- running the agent ---------------------------------------------------------------------------


@dataclass
class RawRun:
    returncode: int
    stdout: str
    stderr: str
    seconds: float
    timed_out: bool = False
    over_tokens: bool = False  # stopped at the token cap


Runner = Callable[[list[str], str, Path, float], RawRun]


def find_claude(name: str) -> str | None:
    return program(name)


def claude_version(claude: str) -> str:
    """The version of the Claude Code that would run, or '' if it doesn't say."""
    try:
        said = subprocess.run([claude, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    found = re.match(r"\s*(\d+\.\d+\.\d+)", said or "")
    return found[1] if found else ""


def claude_command(
    claude: str, mcp_config: Path, max_turns: int, model: str | None = None, allow_bash: bool = False,
    max_usd: float | None = None, effort: str | None = None,
) -> list[str]:
    """Claude Code, headless. The task goes in on stdin, so no shell ever parses it.

    Every run starts from the same place, whoever runs it: only the copy's own settings load (that
    is where Tiffin AI's hooks are), never the user's settings, plugins or skills, and only the MCP
    servers in ``mcp_config``. The agent gets the file tools; shell tools only with ``allow_bash``.
    Edits inside the copy are accepted without asking, and so are Tiffin AI's own tools, as they
    would be for someone who uses it: nobody is there to say yes, so anything else is refused.
    """
    shell = SHELL_TOOLS if allow_bash else ()
    cmd = [claude, "-p", "--output-format", "stream-json", "--verbose", "--include-hook-events", "--max-turns", str(max_turns)]
    cmd += ["--permission-mode", "acceptEdits", "--no-session-persistence"]
    cmd += ["--setting-sources", "project", "--tools", ",".join(FILE_TOOLS + shell)]
    if model:
        cmd += ["--model", model]
    if effort:
        cmd += ["--effort", effort]
    if max_usd:
        cmd += ["--max-budget-usd", f"{max_usd:g}"]
    cmd += ["--allowedTools", ",".join((MCP_SERVER, *shell))]
    cmd += ["--disallowedTools", ",".join(BLOCKED_TOOLS + (() if allow_bash else SHELL_TOOLS))]
    cmd += ["--strict-mcp-config", "--mcp-config", str(mcp_config)]
    return cmd


# How to sign in, through whom, and what Claude Code needs to run at all. Every other CLAUDE variable comes from the
# session an eval may be started from, or changes what the agent does; one turns hooks off.
KEPT_VARIABLES = (
    "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_", "CLAUDE_CODE_SKIP_", "CLAUDE_CODE_API_KEY_", "CLAUDE_CODE_CLIENT_",
    "CLAUDE_CODE_GIT_BASH_PATH",
)
CHANGES_THE_AGENT = ("MAX_THINKING_TOKENS", "ANTHROPIC_MODEL", "DISABLE_PROMPT_CACHING")


def agent_environment() -> dict[str, str]:
    """This process's environment, as if the eval had been started from a plain terminal."""
    env = {}
    for name, value in os.environ.items():
        upper = name.upper()
        if upper in CHANGES_THE_AGENT or upper.startswith("CLAUDE") and not upper.startswith(KEPT_VARIABLES):
            continue
        if upper == "PYTHONPATH":  # a relative or empty entry means the folder a hook starts in: see OWN_MODULES
            value = os.pathsep.join(p for p in value.split(os.pathsep) if os.path.isabs(p))
            if not value:
                continue
        env[name] = value
    return env


def _stop(proc: subprocess.Popen) -> None:
    """End a program and all it started. Installed with npm, Claude Code on Windows is a .cmd: ending only that
    leaves the agent running, and spending."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL, capture_output=True)
    else:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    if proc.poll() is None:
        proc.kill()


def run_claude(cmd: list[str], prompt: str, cwd: Path, timeout: float, max_tokens: int | None = None) -> RawRun:
    """Run Claude Code to its end, or until ``timeout`` seconds or ``max_tokens`` tokens. The tokens are those of
    every request together, cache included, counted as the messages arrive: one request can go over the cap."""
    start = time.monotonic()
    try:
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=agent_environment(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            start_new_session=os.name != "nt",  # so that _stop can end all of it
        )
    except OSError as exc:
        return RawRun(-1, "", str(exc), time.monotonic() - start)
    out: list[str] = []
    err: list[str] = []
    over = threading.Event()

    def read_out() -> None:
        seen: dict[str, int] = {}
        for line in proc.stdout:
            out.append(line)
            if max_tokens and not over.is_set():
                _count_request(line, seen)
                if sum(seen.values()) > max_tokens:
                    over.set()
                    _stop(proc)

    def write_in() -> None:
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
        except OSError:
            pass  # it stopped before it read the task: its exit code and stderr say why

    threads = [threading.Thread(target=t, daemon=True) for t in (read_out, lambda: err.extend(proc.stderr), write_in)]
    for t in threads:
        t.start()
    timed_out = False
    try:
        proc.wait(timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _stop(proc)
        proc.wait()
    except BaseException:  # Ctrl+C: don't leave an agent running, and spending, behind
        _stop(proc)
        raise
    seconds = time.monotonic() - start
    for t in threads:
        t.join(10)  # what is left in the pipes. A process the agent left behind can hold them open
    return RawRun(-1 if timed_out else proc.returncode, "".join(out), "".join(err), seconds, timed_out, over.is_set())


def _count_request(line: str, seen: dict[str, int]) -> None:
    """Add the tokens of the request ``line`` reports to ``seen``. One message comes as several lines."""
    try:
        msg = json.loads(line)
        if msg.get("type") == "assistant":
            message = msg["message"]
            seen[str(message.get("id"))] = sum(int((message.get("usage") or {}).get(k) or 0) for k in USAGE)
    except (ValueError, KeyError, TypeError, AttributeError):
        pass


@dataclass
class StreamStats:
    usage: dict[str, int] = field(default_factory=dict)
    cost_usd: float | None = None
    turns: int = 0
    subtype: str = ""  # success, error_max_turns, ...
    is_error: bool = False
    tool_calls: dict[str, int] = field(default_factory=dict)
    files_read: list[str] = field(default_factory=list)
    mcp: dict[str, str] = field(default_factory=dict)  # MCP server -> status at start
    has_result: bool = False
    model: str = ""
    agent_version: str = ""
    limited: bool = False  # Claude's usage limit cut the run short
    limit_resets: float | None = None  # when it ends, if Claude Code said so
    denied: list[str] = field(default_factory=list)  # tools Claude Code refused to let the agent use
    hook_tokens: int = 0  # what Tiffin AI's hooks told the agent, over the whole run
    hook_seconds: float = 0.0  # how long the agent waited for hooks
    added_usd: float = 0.0  # estimated part of the cost for what Tiffin AI's hooks said, and its tools
    hook_errors: int = 0  # hooks that broke. Exit code 2 is a hook at work: it found a broken rule
    cold_start: bool = False  # the first request found nothing in the prompt cache, which makes it dearer
    requests: int = 0  # calls to the model
    retries: int = 0  # calls that were tried again
    thinking_tokens: int = 0  # part of the output tokens
    peak_context: int = 0  # the largest prompt of any request
    context_window: int = 0  # as Claude Code reports it for the model


def _rel_to(root: Path, path: str) -> str:
    p = Path(path)
    if p.is_absolute():
        try:
            return p.resolve().relative_to(root.resolve()).as_posix()
        except (ValueError, OSError):
            return p.as_posix()
    return PurePosixPath(path.replace("\\", "/")).as_posix()


def hook_tokens(output: str) -> int:
    try:
        added = json.loads(output)["hookSpecificOutput"]["additionalContext"]
    except (ValueError, KeyError, TypeError):
        return 0
    return estimate_tokens(added) if CONTEXT_HEADER in added else 0


def _seconds_between(start: str, end: str) -> float:
    try:
        a, b = (datetime.fromisoformat(t.replace("Z", "+00:00")) for t in (start, end))
        return max(0.0, (b - a).total_seconds())
    except (ValueError, TypeError):
        return 0.0


@dataclass
class Request:
    """One call to the model, as the messages of the stream show it."""

    model: str = ""
    usage: dict = field(default_factory=dict)
    written: int = 0  # estimated tokens of its text and tool calls

    def add(self, message: dict) -> None:
        self.model = str(message.get("model") or self.model)
        self.usage = message.get("usage") or self.usage
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "text":
                self.written += estimate_tokens(str(block.get("text") or ""))
            elif isinstance(block, dict) and block.get("type") == "tool_use":
                self.written += estimate_tokens(json.dumps(block.get("input") or {})) + 30  # and the call around it

    @property
    def prompt(self) -> int:
        return sum(int(self.usage.get(k) or 0) for k in USAGE if k != "output_tokens")


def rebuilt_cost(requests: list[Request], thinking: int) -> tuple[dict[str, int], float | None]:
    """What a run used that was stopped before Claude Code could say. The stream gives each request's prompt, but
    not how much it wrote, so that is estimated from the text. On 82 finished runs this came to 93% of the real
    cost (86% to 98%). Without a list price for the model, there is no cost."""
    usage = {k: sum(int(r.usage.get(k) or 0) for r in requests) for k in USAGE}
    usage["output_tokens"] = thinking + sum(r.written for r in requests)
    total = 0.0
    for r in requests:
        if not (model := known_model(r.model)):
            return usage, None
        price = price_of(model, r.prompt)
        hour = int((r.usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0)
        total += int(r.usage.get("input_tokens") or 0) * price.fresh + int(r.usage.get("cache_read_input_tokens") or 0) * price.read
        total += hour * price.write_1h + (int(r.usage.get("cache_creation_input_tokens") or 0) - hour) * price.write_5m
        total += r.written * price.out
    return usage, (total + thinking * price_of(known_model(requests[-1].model)).out) / 1e6


def _cost_of_added(added: list[tuple[int, int]], requests: int, model: str) -> float:
    """What text the hooks added cost: written to the cache by the next request, and read from it by all later ones."""
    if not model:
        return 0.0
    price = price_of(model)
    return sum(n * (price.write_1h + price.read * (requests - before - 1)) for n, before in added if requests > before) / 1e6


def parse_stream(text: str, root: Path, tool_tokens: int = 0) -> StreamStats:
    """Read Claude Code's ``stream-json`` output: tool calls as they happen, totals at the end. ``tool_tokens``: what
    Tiffin AI's MCP tools add to every request."""
    stats = StreamStats()
    calls: Counter[str] = Counter()
    read: list[str] = []
    requests: dict[str, Request] = {}
    hooks: dict[str, str] = {}  # when each started
    added: list[tuple[int, int]] = []  # tokens a hook said, after how many requests
    for line in text.splitlines():
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        if kind == "system" and msg.get("subtype") == "init":
            stats.model = str(msg.get("model") or "")
            stats.agent_version = str(msg.get("claude_code_version") or "")
            for server in msg.get("mcp_servers") or []:
                if isinstance(server, dict) and server.get("name"):
                    stats.mcp[str(server["name"])] = str(server.get("status", ""))
        elif kind == "system" and msg.get("subtype") == "hook_response":
            said = hook_tokens(str(msg.get("output") or msg.get("stdout") or ""))
            if msg.get("exit_code") == 2:  # a finding: Claude Code gives the agent what the hook wrote to stderr
                said += estimate_tokens(str(msg.get("stderr") or ""))
            stats.hook_tokens += said
            added.append((said, len(requests)))
            stats.hook_errors += msg.get("exit_code") not in (None, 0, 2)
            stats.hook_seconds += _seconds_between(hooks.pop(str(msg.get("hook_id")), ""), str(msg.get("written_at") or ""))
        elif kind == "system" and msg.get("subtype") == "hook_started":
            hooks[str(msg.get("hook_id"))] = str(msg.get("written_at") or "")
        elif kind == "system" and msg.get("subtype") == "api_retry":
            stats.retries += 1
        elif kind == "system" and msg.get("subtype") == "thinking_tokens":
            stats.thinking_tokens += int(msg.get("estimated_tokens_delta") or 0)
        elif kind == "assistant":
            message = msg.get("message") or {}
            content = message.get("content")
            requests.setdefault(str(message.get("id")), Request()).add(message)
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    name = str(block.get("name") or "tool")
                    calls[name] += 1
                    path = (block.get("input") or {}).get("file_path")
                    if name == "Read" and path:
                        rel = _rel_to(root, str(path))
                        if rel not in read:
                            read.append(rel)
        elif kind == "rate_limit_event":
            info = msg.get("rate_limit_info") or {}
            if info.get("status") == "rejected" and isinstance(info.get("resetsAt"), (int, float)):
                stats.limit_resets = float(info["resetsAt"])
        elif kind == "result":
            stats.has_result = True
            stats.limited = bool(msg.get("is_error")) and msg.get("api_error_status") == 429
            stats.denied = [str(d.get("tool_name")) for d in msg.get("permission_denials") or [] if isinstance(d, dict)]
            stats.subtype = str(msg.get("subtype") or "")
            stats.is_error = bool(msg.get("is_error"))
            stats.turns = int(msg.get("num_turns") or 0)
            cost = msg.get("total_cost_usd", msg.get("cost_usd"))
            stats.cost_usd = float(cost) if isinstance(cost, (int, float)) else None
            usage = msg.get("usage") or {}
            stats.usage = {k: int(usage.get(k) or 0) for k in USAGE}
            stats.context_window = max((int(m.get("contextWindow") or 0) for m in (msg.get("modelUsage") or {}).values()), default=0)
            stats.thinking_tokens = int((usage.get("output_tokens_details") or {}).get("thinking_tokens") or stats.thinking_tokens)
    stats.requests = len(requests)
    stats.cold_start = bool(requests) and not next(iter(requests.values())).usage.get("cache_read_input_tokens")
    stats.peak_context = max((r.prompt for r in requests.values()), default=0)
    stats.added_usd = _cost_of_added([(tool_tokens, 0), *added], stats.requests, known_model(stats.model))
    if not stats.has_result and requests:
        stats.usage, stats.cost_usd = rebuilt_cost(list(requests.values()), stats.thinking_tokens)
    stats.tool_calls = dict(calls)
    stats.files_read = read
    return stats


# --- one run, and the whole eval -----------------------------------------------------------------


@dataclass
class RunResult:
    condition: str
    ok: bool = False
    error: str = ""
    subtype: str = ""
    cost_usd: float | None = None
    usage: dict[str, int] = field(default_factory=dict)
    turns: int = 0
    seconds: float = 0.0
    tool_calls: dict[str, int] = field(default_factory=dict)
    files_read: list[str] = field(default_factory=list)
    edited: list[str] = field(default_factory=list)  # what the agent changed
    found: list[str] = field(default_factory=list)  # the answer files among them
    tests_passed: bool | None = None
    test_output: str = ""
    violations: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    map_files: list[str] = field(default_factory=list)
    context_tokens: int = 0
    mcp: dict[str, str] = field(default_factory=dict)
    content_tokens: dict[str, int] = field(default_factory=dict)  # estimated tokens each tool's output added
    transcript: str = ""
    model: str = ""
    agent_version: str = ""
    limited: bool = False  # cut short by Claude's usage limit: says nothing about the condition
    limit_resets: float | None = None
    error_type: str = ""  # one of COUNTED_FAILURES or INFRASTRUCTURE
    tests_ok: int | None = None  # how many of the task's tests passed, if the test program says so
    requests: int = 0
    retries: int = 0
    thinking_tokens: int = 0
    peak_context: int = 0
    hook_seconds: float = 0.0
    tool_tokens: int = 0  # estimated size of Tiffin AI's MCP tools, which every request has
    added_usd: float = 0.0  # estimated part of the cost for those and for what its hooks said, read again included
    cold_start: bool = False
    index_bytes: int = 0  # what Tiffin AI kept on disk for the run
    patch: str = ""  # the file with the agent's change
    stopped_by: list[str] = field(default_factory=list)  # [error_type, error] from before its tests could not be run
    suite_passed: bool | None = None  # whether the project's other tests still pass, where the benchmark runs them
    context_window: int = 0
    cost_estimated: bool = False  # rebuilt from the messages: the run was stopped before it reported a cost
    started: str = ""  # local time

    @property
    def counts(self) -> bool:
        """Whether the run says something about its condition: see COUNTED_FAILURES."""
        return self.ok or self.error_type in COUNTED_FAILURES

    @property
    def tokens(self) -> int:
        return sum(self.usage.values())

    @property
    def calls(self) -> int:
        return sum(self.tool_calls.values())

    @property
    def searches(self) -> int:
        return sum(n for name, n in self.tool_calls.items() if name in SEARCH_TOOLS)

    @property
    def tiffin_calls(self) -> int:
        return sum(n for name, n in self.tool_calls.items() if name.startswith(MCP_PREFIX))


@dataclass
class CaseOutcome:
    """One task, run once under each condition. With repeats, each repeat is a case of its own."""

    hash: str
    subject: str
    prompt: str
    files: list[str]
    runs: dict[str, RunResult] = field(default_factory=dict)
    trial: int = 1


@dataclass
class Options:
    conditions: tuple[str, ...] = DEFAULT_CONDITIONS
    repeats: int = 1
    max_turns: int = 40
    model: str | None = None
    timeout_s: float = 20 * 60
    allow_bash: bool = False
    setup_cmd: str | None = None
    test_cmd: str | None = None
    external: bool = False  # someone else's repo: see ``prepare``
    image: str = ""  # the Docker image that judged the runs, for external repos
    map: bool = False  # Tiffin AI sends its starting map with the prompt
    # The benchmark's checkable rules, (id, says, files, forbid pattern) or, for a rule about what a change leaves out,
    # (id, says, files, "", files that must change too): conditions with ``enforce`` get them as checks.
    checks: tuple = ()
    protocol: str = ""  # fingerprint of a benchmark's tasks, image, rules and test command
    effort: str | None = None  # None: Claude Code's default for the model
    max_usd: float | None = None  # Claude Code stops a run after the request that passes this
    max_tokens: int | None = None  # the same for tokens, cache included
    seed: int = 0  # decides which condition goes first on each task
    claude: str = "claude"
    python: str = sys.executable


# Decides whether the agent's change is right, given the copy it worked in: (passed, output), and if it ran the
# project's other tests too, whether those pass.
Judge = Callable[[Project, Task], tuple]
# Finds the project rules the agent's change breaks, given the copy and the files it edited.
Review = Callable[[Project, list[str]], list[str]]


def _shell(cmd: str, cwd: Path, timeout: float = 15 * 60) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd, shell=True, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return -1, f"timed out after {int(timeout)}s"
    return proc.returncode, (proc.stdout + proc.stderr)


def _tail(text: str, lines: int = 20) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


def save_change(copy: Project, edited: list[str], path: Path) -> None:
    """Write what the agent changed as a patch that `git apply` takes, new files and binary ones included."""
    path.write_bytes(b"")
    if edited:
        run_git(copy.root, "add", "--intent-to-add", "--force", "--", *[f for f in edited if (copy.root / f).exists()])
        run_git(copy.root, "diff", "--binary", "--no-ext-diff", "--no-textconv", f"--output={path}", "HEAD", "--", *edited)


def judge_run(result: RunResult, judge: Judge, copy: Project, task: Task) -> None:
    """Test the agent's work. If the tests can't be run at all, that is not the agent's doing: the run is kept as
    one to judge again, from its patch, and costs nothing more."""
    try:
        result.tests_passed, output, *more = judge(copy, task)
    except Exception as exc:  # noqa: BLE001 - Docker stopped, for one
        if result.error_type != "judge":
            result.stopped_by = [result.error_type, result.error] if result.error else []
        result.error, result.error_type = f"the tests could not be run: {exc}", "judge"
        return
    result.tests_ok = tests_that_passed(output)
    result.test_output = "" if result.tests_passed else _tail(output)
    result.suite_passed = more[0] if more else None
    Path(result.patch).with_suffix(".tests.txt").write_text(output, encoding="utf-8")


# Instructions and settings differ between conditions, and no test reads them.
_SETUP = ("--exclude=.claude/*", "--exclude=.context/*")


def judge_again(project: Project, task: Task, result: RunResult, judge: Judge, work: Path, external: bool) -> None:
    """Judge a run whose tests could not be run before, from the change it saved. Starts no agent."""
    copy_dir = work / f"judge-{Path(result.patch).stem}"
    try:
        copy = make_copy(project, task.hash + "^", copy_dir, external)
        if Path(result.patch).stat().st_size:
            not_code = [f"--exclude={f}" for f in {*copy.tracked_files(), *result.edited} if is_instruction_file(f)]
            run_git(copy.root, "apply", "--binary", "--whitespace=nowarn", *not_code, *_SETUP, str(Path(result.patch).resolve()), check=True)
        judge_run(result, judge, copy, task)
        if result.error_type == "judge" and result.tests_passed is None:
            return
        result.error_type, result.error = result.stopped_by or ("", "")  # a run that ran out of time still did
        result.ok = not result.error
    except (OSError, RuntimeError) as exc:
        result.error = f"the tests could not be run on the saved change: {exc}"
    finally:
        remove_tree(copy_dir)


def _unused(path: Path) -> Path:
    """``path``, or the next free name after it: a run done again keeps the transcript of the first."""
    n, free = 1, path
    while free.exists():
        n, free = n + 1, path.with_name(f"{path.stem}.{n + 1}{path.suffix}")
    return free


def tests_that_passed(output: str) -> int | None:
    """How many tests passed, from what pytest, mocha or Django's runner prints. None if it says nothing."""
    if found := re.findall(r"^\s*(\d+) passing\b", output, re.MULTILINE):  # mocha
        return int(found[-1])
    if ran := re.findall(r"^Ran (\d+) tests? in ", output, re.MULTILINE):  # unittest, Django
        last = re.findall(r"^(?:OK|FAILED)(?: \((.*)\))?\s*$", output, re.MULTILINE)
        others = {k.strip(): int(n) for k, n in re.findall(r"([\w ]+?)=(\d+)", last[-1])} if last else {}
        named = set(re.findall(r"^(?:FAIL|ERROR): (\w+ \([\w.]+\))", output, re.MULTILINE))  # each subtest has a heading of its own
        bad = len(named) if named else others.get("failures", 0) + others.get("errors", 0)
        return max(0, int(ran[-1]) - bad - others.get("skipped", 0) - others.get("unexpected successes", 0))
    summaries = [line for line in output.splitlines() if re.search(r"\b\d+ (passed|failed|errors?|skipped)\b.* in [\d.]+s", line)]
    if summaries:  # pytest
        passed = re.search(r"\b(\d+) passed\b", summaries[-1])
        return int(passed[1]) if passed else 0
    return None


def run_one(
    project: Project,
    task: Task,
    condition: Condition,
    opts: Options,
    work: Path,
    out_dir: Path,
    runner: Runner,
    trial: int = 1,
    judge: Judge | None = None,
    review: Review | None = None,
) -> RunResult:
    result = RunResult(condition=condition.name)
    slug = f"{task.hash[:7]}-{condition.name.replace('+', '-')}" + (f"-{trial}" if trial > 1 else "")
    # The agent sees this name, and copies it into its calls: the same length for all, and no word of the condition.
    copy_dir = work / hashlib.sha256(slug.encode()).hexdigest()[:8]
    result.started = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        copy = make_copy(project, task.hash + "^", copy_dir, opts.external)
        mcp_config = work / f"{slug}.mcp.json"
        setup = prepare(copy, condition, project.context_dir, task, mcp_config, opts.python, opts.external, opts.map, opts.checks)
        result.removed, result.map_files, result.context_tokens = setup.removed, setup.map_files, setup.context_tokens
        result.tool_tokens = setup.tool_tokens
        if setup.error:
            result.error, result.error_type = setup.error, "setup"
            return result
        if opts.setup_cmd:
            code, output = _shell(opts.setup_cmd, copy.root)
            if code != 0:
                result.error, result.error_type = f"--setup failed (exit {code}): {_tail(output, 5)}", "setup"
                return result
        before = dirty_files(copy.root)

        cmd = claude_command(opts.claude, mcp_config, opts.max_turns, opts.model, opts.allow_bash, opts.max_usd, opts.effort)
        raw = runner(cmd, task.prompt, copy.root, opts.timeout_s)
        transcript = _unused(out_dir / f"{slug}.jsonl")
        transcript.write_text(raw.stdout, encoding="utf-8")
        result.transcript = str(transcript)
        result.seconds = round(raw.seconds, 1)

        stats = parse_stream(raw.stdout, copy.root, setup.tool_tokens)
        result.usage, result.cost_usd, result.turns = stats.usage, stats.cost_usd, stats.turns
        result.subtype, result.tool_calls, result.files_read, result.mcp = (
            stats.subtype, stats.tool_calls, stats.files_read, stats.mcp,
        )
        result.content_tokens = dict(analyse(transcript).tool_output_tokens)
        result.model, result.agent_version = stats.model, stats.agent_version
        result.context_tokens = stats.hook_tokens or result.context_tokens
        result.requests, result.retries, result.thinking_tokens = stats.requests, stats.retries, stats.thinking_tokens
        result.peak_context, result.hook_seconds = stats.peak_context, round(stats.hook_seconds, 1)
        result.cold_start, result.context_window, result.added_usd = stats.cold_start, stats.context_window, stats.added_usd
        result.cost_estimated = not stats.has_result and stats.cost_usd is not None
        if condition.tiffin:
            result.index_bytes = sum(f.stat().st_size for f in copy.cache_dir.rglob("*") if f.is_file())

        def failed(kind: str, why: str) -> None:
            if not result.error:  # the first reason is the one that explains the rest
                result.error, result.error_type = why, kind

        if stats.limited:
            result.limited, result.limit_resets = True, stats.limit_resets
            failed("usage_limit", "Claude's usage limit was reached")
            return result
        if condition.tiffin and stats.model and stats.mcp.get("tiffinai") not in ("connected", "pending"):
            failed("mcp", "the tiffinai MCP server failed to start")
        elif condition.tiffin and stats.hook_errors:
            failed("mcp", f"{stats.hook_errors} of Tiffin AI's hooks failed")
        refused = sorted({d for d in stats.denied if d.startswith(MCP_PREFIX)})
        if refused:  # the run did not get what its condition promises
            failed("refused", f"Claude Code refused Tiffin AI's own tools: {', '.join(refused)}")
        if raw.timed_out and stats.requests:
            failed("timeout", f"stopped after {int(opts.timeout_s)}s")
        elif raw.over_tokens:
            failed("token_cap", f"stopped at the cap of {opts.max_tokens:,} tokens")
        elif not stats.has_result:  # also one that hung before its first request: nothing the agent did
            after = f"after {int(raw.seconds)}s" if raw.timed_out else f"exit {raw.returncode}"
            failed("agent_start", f"no result from Claude Code ({after}): {_tail(raw.stderr or raw.stdout, 5)}")
        elif stats.is_error and stats.subtype not in AGENT_LIMITS:
            failed("agent_error", f"Claude Code reported an error ({stats.subtype or 'no reason given'})")

        result.edited = changes_since(before, dirty_files(copy.root))
        if not result.edited and any(d in FILE_TOOLS for d in stats.denied):
            # It got its own folder's path wrong and gave up. Leaving such runs out would drop only bad results.
            failed("lost", "the agent was refused its files (wrong path), and changed nothing")
        result.found = [f for f in task.files if f in result.edited]
        patch = transcript.with_suffix(".patch")
        save_change(copy, result.edited, patch)
        result.patch = str(patch)
        existing = [f for f in result.edited if (copy.root / f).exists()]
        if existing and project.context_dir.exists() and not opts.external:
            chunks, _errors = load_chunks(project.context_dir, project.root)
            whole = [f for rel in existing if (f := whole_file(copy, rel))]
            result.violations = [str(v) for v in check_rules(copy, chunks, whole, Approvals(project).allows).violations]
        if review:
            result.violations = review(copy, existing)
        if judge and (not result.error or result.error_type in COUNTED_FAILURES):  # what it left when it was stopped
            judge_run(result, judge, copy, task)
        elif opts.test_cmd:
            code, output = _shell(opts.test_cmd, copy.root)
            result.tests_passed = code == 0
            if code != 0:
                result.test_output = _tail(output)
        result.ok = not result.error
    except Exception as exc:  # noqa: BLE001 - one broken run must not lose the others
        result.error, result.error_type = result.error or f"{type(exc).__name__}: {exc}", "harness"
    finally:
        remove_tree(copy_dir)
    return result


def change_range(base: list[float], new: list[float], relative: bool = True) -> tuple[float, float, float]:
    """How much ``new`` differs from ``base`` (one value per task, in the same order), with a 95% range.

    The range comes from resampling the tasks (a paired bootstrap): it says how far the result could
    move with a different draw of tasks like these. Relative changes compare totals, so a task that
    cost nothing can't blow up the average. The seed is fixed: the same results give the same range.
    """

    def change(picked: list[int]) -> float:
        b, n = sum(base[i] for i in picked), sum(new[i] for i in picked)
        if relative:
            return (n - b) / b if b else 0.0
        return (n - b) / len(picked)

    rng = random.Random(0)
    every = range(len(base))
    draws = sorted(change(rng.choices(every, k=len(base))) for _ in range(2000))
    return change(list(every)), draws[49], draws[1949]


# What is compared between conditions: label, value of one run, and whether the change is relative
# (else in percentage points).
METRICS: dict[str, tuple[str, Callable[["CaseOutcome", RunResult], float | None], bool]] = {
    "cost_usd": ("cost", lambda _c, r: r.cost_usd, True),
    "tokens": ("tokens (incl. cache)", lambda _c, r: r.tokens, True),
    "seconds": ("time", lambda _c, r: r.seconds, True),
    "tool_calls": ("tool calls", lambda _c, r: r.calls, True),
    "files_found": ("edited the right files", lambda c, r: len(r.found) / len(c.files) if c.files else None, False),
    "tests_passed": ("tests passed", lambda _c, r: None if r.tests_passed is None else float(r.tests_passed), False),
    "violations": ("rules broken", lambda _c, r: len(r.violations), True),
}


def spreadsheet_safe(value: object) -> object:
    """A spreadsheet runs text that starts like a formula, and a commit message can say anything."""
    return "'" + value if isinstance(value, str) and value[:1] in ("=", "+", "-", "@") else value


@dataclass
class OutcomeReport:
    conditions: list[str]
    options: dict
    cases: list[CaseOutcome]
    results_dir: str = ""
    tasks: list[Task] = field(default_factory=list)
    rules: str = ""  # fingerprint of the .context/ the runs used
    version: str = __version__
    stopped: str = ""  # why the eval ended early, if it did
    discarded: list[dict] = field(default_factory=list)  # runs that were done again, or cut off by the usage limit

    def paired(self) -> list[CaseOutcome]:
        """Tasks (and repeats of them) with a run that counts in every condition: averages compare like with like."""
        return [c for c in self.cases if all(c.runs.get(n) and c.runs[n].counts for n in self.conditions)]

    def spent(self) -> float:
        """Every dollar the eval cost at API list prices, failed and discarded runs included."""
        runs = [r for c in self.cases for r in c.runs.values()] + [d["run"] for d in self.discarded]
        return sum(r.cost_usd or 0.0 for r in runs)

    def per_task(self, name: str, value: Callable[[CaseOutcome, RunResult], float | None]) -> dict[str, float]:
        """Each finished task's average over its repeats, so every task counts the same."""
        by_task: dict[str, list[float]] = {}
        for c in self.paired():
            v = value(c, c.runs[name])
            if v is not None:
                by_task.setdefault(c.hash, []).append(float(v))
        return {h: statistics.fmean(vs) for h, vs in by_task.items()}

    def comparison(self, name: str) -> dict[str, dict]:
        """How ``name`` differs from the first condition on each metric, with 95% ranges."""
        out: dict[str, dict] = {}
        for key, (label, value, relative) in METRICS.items():
            base, new = self.per_task(self.conditions[0], value), self.per_task(name, value)
            shared = [h for h in base if h in new]
            if len(shared) < MIN_TASKS_FOR_RANGE or (relative and not any(base[h] for h in shared)):
                continue
            change, low, high = change_range([base[h] for h in shared], [new[h] for h in shared], relative)
            out[key] = {
                "label": label, "relative": relative, "tasks": len(shared),
                "change": change, "low": low, "high": high, "clear": low > 0 or high < 0,
                "alike": all(base[h] == new[h] for h in shared),
            }
        return out

    def repeat_spread(self, name: str) -> float | None:
        """How much the cost of one task typically varies between repeats (standard deviation / mean)."""
        by_task: dict[str, list[float]] = {}
        for c in self.paired():
            by_task.setdefault(c.hash, []).append(c.runs[name].cost_usd or 0.0)
        spreads = [statistics.stdev(v) / statistics.fmean(v) for v in by_task.values() if len(v) > 1 and any(v)]
        return statistics.fmean(spreads) if spreads else None

    def setups(self) -> list[tuple[str, str]]:
        """The (model, Claude Code version) pairs the finished runs used: more than one is a warning."""
        return sorted({(r.model, r.agent_version) for c in self.cases for r in c.runs.values() if r.ok and r.model})

    def summary(self, name: str) -> dict:
        runs = [c.runs[name] for c in self.paired()]
        every = [c.runs[name] for c in self.cases if name in c.runs]
        tested = [r for r in runs if r.tests_passed is not None]

        def mean(value: Callable[[CaseOutcome, RunResult], float | None]) -> float:
            values = self.per_task(name, value)
            return statistics.fmean(values.values()) if values else 0.0

        return {
            "condition": name,
            "label": CONDITIONS[name].label,
            "tasks": len({c.hash for c in self.paired()}),
            "runs": len(runs),
            "failed_runs": sum(1 for r in every if not r.ok),
            "cost_usd": mean(lambda _c, r: r.cost_usd),
            "tokens": mean(lambda _c, r: r.tokens),
            "seconds": mean(lambda _c, r: r.seconds),
            "turns": mean(lambda _c, r: r.turns),  # Claude Code's num_turns: tool results plus one, not requests
            "requests": mean(lambda _c, r: r.requests),
            "tool_calls": mean(lambda _c, r: r.calls),
            "searches": mean(lambda _c, r: r.searches),
            "tiffin_calls": mean(lambda _c, r: r.tiffin_calls),
            "files_read": mean(lambda _c, r: len(r.files_read)),
            "files_found": mean(METRICS["files_found"][1]),
            "edited_nothing": sum(1 for r in runs if not r.edited),
            "hit_max_turns": sum(1 for r in runs if r.subtype == "error_max_turns"),
            "tests_passed": sum(1 for r in tested if r.tests_passed),
            "tests_run": len(tested),
            "violations": sum(len(r.violations) for r in runs),
        }

    def _comparison_lines(self) -> list[str]:
        """The changes again, with ranges: which ones are more than noise."""
        lines: list[str] = []
        for name in self.conditions[1:]:
            rows = self.comparison(name)
            if not rows:
                continue
            lines += ["", f"{CONDITIONS[name].label} against {CONDITIONS[self.conditions[0]].label}, with 95% ranges:"]
            for row in rows.values():
                unit = "%" if row["relative"] else " pts"
                change, low, high = (f"{100 * row[k]:+.0f}{unit}" for k in ("change", "low", "high"))
                verdict = "" if row["clear"] else "   no clear difference"
                if row["alike"]:  # resampling tasks that all came out the same can only give the same again
                    lines.append(f"  {row['label']:26}{'the same':>9}   on all {row['tasks']} tasks, too few to rule out a difference")
                    continue
                lines.append(f"  {row['label']:26}{change:>9}   ({low} to {high}){verdict}")
        if len(self.conditions) > 1 and not lines:
            lines += ["", f"Fewer than {MIN_TASKS_FOR_RANGE} tasks finished in every condition: too few to say how sure the changes are."]
        return lines

    def render(self) -> str:
        sums = [self.summary(n) for n in self.conditions]
        paired = self.paired()
        width = max([14] + [len(s["label"]) + 2 for s in sums])
        header = f"  {'per task':26}" + "".join(f"{s['label']:>{width}}" for s in sums)
        if len(sums) > 1:
            header += "   change"
        repeats = int(self.options.get("repeats") or 1)
        planned = len(self.tasks) or len({c.hash for c in self.cases})
        times = f", {repeats} times per condition" if repeats > 1 else ""
        lines = [f"Outcome eval: {planned} past changes, each replayed from its parent commit with Claude Code{times}."]
        if repeats > 1:
            lines.append(
                f"{len(paired)} of {planned * repeats} repeats, over {sums[0]['tasks']} changes, finished in every "
                "condition; the averages below use those."
            )
        else:
            lines.append(f"{len(paired)} finished in every condition; the averages below use those.")
        setups = self.setups()
        if setups:
            lines.append("Model: " + "; ".join(f"{m} (Claude Code {v})" if v else m for m, v in setups) + ".")
        if len(setups) > 1:
            lines.append("WARNING: the model or Claude Code version changed during the eval, so the runs are not comparable.")
        if self.stopped:
            lines.append(f"STOPPED EARLY: {self.stopped}")
        lines += ["", header]

        def row(label: str, key: str, fmt: Callable[[float], str], delta: bool = False) -> None:
            cells = [fmt(s[key]) for s in sums]
            line = f"  {label:26}" + "".join(f"{c:>{width}}" for c in cells)
            base = sums[0][key]
            if delta and len(sums) > 1 and base:
                line += "   " + "  ".join(f"{(s[key] - base) / base:+.0%}" for s in sums[1:])
            lines.append(line)

        def minutes(s: float) -> str:
            return f"{int(s // 60)}m {int(s % 60):02d}s"

        row("cost", "cost_usd", lambda v: f"${v:.3f}", delta=True)
        row("tokens (incl. cache)", "tokens", lambda v: f"{v:,.0f}", delta=True)
        row("time", "seconds", minutes, delta=True)
        row("requests to the model", "requests", lambda v: f"{v:.1f}", delta=True)
        row("tool calls", "tool_calls", lambda v: f"{v:.1f}", delta=True)
        row("  searches", "searches", lambda v: f"{v:.1f}", delta=True)
        if any(CONDITIONS[n].tiffin for n in self.conditions):
            row("  Tiffin AI tool calls", "tiffin_calls", lambda v: f"{v:.1f}")
        row("files read", "files_read", lambda v: f"{v:.1f}", delta=True)
        row("edited the right files", "files_found", lambda v: f"{v:.0%}")
        n = len(paired)
        row("edited nothing", "edited_nothing", lambda v: f"{int(v)}/{n}")
        row("hit the turn limit", "hit_max_turns", lambda v: f"{int(v)}/{n}")
        if any(s["tests_run"] for s in sums):
            lines.append(
                f"  {'tests passed':26}" + "".join(f"{str(s['tests_passed']) + '/' + str(s['tests_run']):>{width}}" for s in sums)
            )
        row("rules broken, all runs", "violations", lambda v: f"{int(v)}")
        lines += self._comparison_lines()
        failed = [(c, r) for c in self.cases for r in c.runs.values() if not r.ok]
        if failed:
            lines += ["", f"Runs that failed ({len(failed)}), left out of the averages unless marked:"]
            for c, r in failed[:8]:
                lines.append(f"  - {c.hash[:7]} {r.condition}: {r.error[:110]}" + (" (counts)" if r.counts else ""))
        lines += [
            "",
            "\"Edited the right files\" is the share of each change's files the agent also changed.",
        ]
        spreads = [x for x in (self.repeat_spread(n) for n in self.conditions) if x is not None]
        if spreads:
            lines.append(f"Between repeats of the same task, cost typically varied by {statistics.fmean(spreads):.0%}.")
        elif repeats == 1:
            lines.append(
                "One run per task and condition: agents vary from run to run, so treat small differences as noise "
                "(--repeat 3 measures it)."
            )
        if self.results_dir:
            lines.append(f"Every run's transcript and results.json: {self.results_dir}")
            lines.append("(`tiffinai labs report --transcript <file>` shows where one run's tokens went.)")
        return "\n".join(lines)

    def rows(self) -> list[dict]:
        """One flat row per run, failed ones included: for spreadsheets and the HTML report."""
        return [
            {
                "commit": c.hash[:7], "subject": c.subject, "repeat": c.trial, "condition": r.condition,
                "ok": r.ok, "error": r.error, "cost_usd": r.cost_usd, "tokens": r.tokens,
                **{k: r.usage.get(k, 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")},
                "seconds": r.seconds, "turns": r.turns, "tool_calls": r.calls, "searches": r.searches,
                "tiffin_calls": r.tiffin_calls, "files_in_change": len(c.files), "files_found": len(r.found),
                "files_edited": len(r.edited), "tests_passed": r.tests_passed, "violations": len(r.violations),
                "model": r.model, "claude_code": r.agent_version,
            }
            for c in self.cases for r in c.runs.values()
        ]

    def to_csv(self) -> str:
        out = io.StringIO()
        rows = self.rows()
        writer = csv.DictWriter(out, list(rows[0]) if rows else ["commit"], lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: spreadsheet_safe(v) for k, v in row.items()})
        return out.getvalue()

    def to_html(self) -> str:
        """The report as one page that needs nothing else: the summary, then every run."""
        columns = {
            "commit": "Commit", "subject": "Change", "repeat": "Repeat", "condition": "Condition", "ok": "Finished",
            "cost_usd": "Cost ($)", "tokens": "Tokens", "seconds": "Seconds", "tool_calls": "Tool calls",
            "files_found": "Right files", "files_in_change": "Files in change", "tests_passed": "Tests passed",
            "violations": "Rule violations", "error": "Error",
        }

        def cell(v: object) -> str:
            if isinstance(v, bool):
                v = "yes" if v else "no"
            elif isinstance(v, float):
                v = f"{v:.3f}"
            elif isinstance(v, int):
                v = f"{v:,}"
            return f"<td>{html.escape('' if v is None else str(v))}</td>"

        head = "".join(f"<th>{label}</th>" for label in columns.values())
        body = "\n".join("<tr>" + "".join(cell(row[k]) for k in columns) + "</tr>" for row in self.rows())
        return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Tiffin AI outcome eval</title><style>
:root {{ color-scheme: light dark }} body {{ font: 14px/1.5 system-ui, sans-serif; margin: 2rem auto; max-width: 75rem; padding: 0 1rem }}
pre {{ overflow-x: auto; font: 13px/1.5 ui-monospace, Consolas, monospace }} .wide {{ overflow-x: auto }}
table {{ border-collapse: collapse; font-variant-numeric: tabular-nums }}
th, td {{ text-align: left; padding: .3rem .75rem .3rem 0; border-bottom: 1px solid #8884; vertical-align: top }}
</style></head><body>
<h1>Tiffin AI outcome eval</h1>
<pre>{html.escape(self.render())}</pre>
<h2>Every run</h2>
<div class="wide"><table><thead><tr>{head}</tr></thead><tbody>
{body}
</tbody></table></div>
</body></html>
"""

    def to_json(self) -> str:
        data = {
            "conditions": self.conditions,
            "options": self.options,
            "tiffinai_version": self.version,
            "rules": self.rules,
            "setups": [{"model": m, "claude_code": v} for m, v in self.setups()],
            "stopped": self.stopped,
            "summary": [self.summary(n) for n in self.conditions],
            "comparison": {n: self.comparison(n) for n in self.conditions[1:]},
            "tasks": [asdict(t) for t in self.tasks],
            "cases": [asdict(c) for c in self.cases],
            "discarded": [{**d, "run": asdict(d["run"])} for d in self.discarded],
        }
        return json.dumps(data, indent=2)


def rules_fingerprint(project: Project) -> str:
    """Changes when any file under .context/ does: the rules are part of what an eval tests."""
    digest = hashlib.sha1()
    for path in sorted(project.context_dir.rglob("*")) if project.context_dir.is_dir() else []:
        if path.is_file():
            digest.update(path.relative_to(project.context_dir).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()[:12]


def _from_dict(cls, data: dict):
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in names})


def load_report(out_dir: Path) -> OutcomeReport:
    """Read a saved eval back, to resume or show it."""
    path = out_dir / "results.json"
    if not path.is_file():
        raise ValueError(f"No results.json in {out_dir}.")
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = []
    for c in data["cases"]:
        runs = {name: _from_dict(RunResult, r) for name, r in c["runs"].items()}
        cases.append(_from_dict(CaseOutcome, {**c, "runs": runs}))
    return OutcomeReport(
        conditions=data["conditions"], options=data["options"], cases=cases, results_dir=str(out_dir),
        tasks=[_from_dict(Task, t) for t in data.get("tasks", [])], rules=data.get("rules", ""),
        version=data.get("tiffinai_version", ""), stopped=data.get("stopped", ""),
        discarded=[{**d, "run": _from_dict(RunResult, d["run"])} for d in data.get("discarded", [])],
    )


def saved_evals(project: Project) -> list[Path]:
    """The folders of this project's outcome evals, newest first."""
    return sorted((p.parent for p in (project.cache_dir / "eval").glob("*/results.json")), key=lambda p: p.name, reverse=True)


def past_costs(project: Project, model: str | None = None, evals: int = 3) -> list[float]:
    """What each run cost in this project's latest evals, those the agent didn't finish included. With ``model``,
    only runs of that model: another one can cost fifty times as much."""
    costs = []
    for folder in saved_evals(project)[:evals]:
        try:
            cases = load_report(folder).cases
        except (ValueError, KeyError, TypeError):
            continue
        costs += [r.cost_usd for c in cases for r in c.runs.values() if r.counts and r.cost_usd and model in (None, r.model)]
    return costs


def typical_cost(project: Project, model: str | None = None) -> float | None:
    """What one run cost on average in this project's latest evals, to say what a new one may cost."""
    costs = past_costs(project, model)
    return statistics.fmean(costs) if costs else None


def options_of(report: OutcomeReport) -> Options:
    opts = _from_dict(Options, {"map": True, **report.options})  # before there was a choice, the map was always sent
    opts.conditions = tuple(report.conditions)
    return opts


def check_resumable(project: Project, report: OutcomeReport) -> None:
    """Refuse to mix runs made with different rules or a different Tiffin AI: that would test two things at once."""
    if not report.tasks:
        raise ValueError("That eval was saved by an older version, which didn't record its task list. Start a new one.")
    if report.version != __version__:
        raise ValueError(f"That eval ran with Tiffin AI {report.version}; this is {__version__}. Start a new one.")
    if any(CONDITIONS[n].tiffin for n in report.conditions) and report.rules != rules_fingerprint(project):
        raise ValueError(".context/ has changed since that eval started, so its runs can't be mixed with new ones. Start a new one.")


def runs_left(report: OutcomeReport) -> int:
    planned = len(report.tasks) * int(report.options.get("repeats") or 1) * len(report.conditions)
    return planned - sum(len(c.runs) for c in report.cases)


def drop_infrastructure_failures(report: OutcomeReport) -> int:
    """Take out each repeat of a task with a run that failed through no doing of the condition, so that resuming does
    it again: in every condition, as a second try for one alone would favour it. The runs stay in ``discarded``, with
    their cost: which ones were repeated, and why, is part of the result."""
    again = [c for c in report.cases if any(not r.ok and r.error_type in INFRASTRUCTURE and r.error_type != "judge" for r in c.runs.values())]
    for case in again:
        report.discarded += [{"hash": case.hash, "trial": case.trial, "run": r} for r in case.runs.values()]
        report.cases.remove(case)
    return len(again)


def run_order(conditions: tuple[str, ...], tasks: int, seed: int) -> list[list[str]]:
    """The order of the conditions on each task: random, but each goes first equally often, so that neither a warm
    cache nor a slow hour favours one. The next repeat of a task starts with the next condition."""
    rng = random.Random(seed)
    firsts = [i % len(conditions) for i in range(tasks)]
    rng.shuffle(firsts)
    orders = []
    for first in firsts:
        others = [c for i, c in enumerate(conditions) if i != first]
        rng.shuffle(others)
        orders.append([conditions[first], *others])
    return orders


@dataclass
class Budget:
    """What the runs may cost in all, over every repo of one command. A run is started only if the dearest it is
    likely to be still fits, so that the limit holds without watching."""

    limit: float
    likely: float = 0.0  # what a dear run costs, known before the first
    spent: float = 0.0
    unknown: bool = False  # a run spent something, and nothing says how much

    def refuses(self, opts: Options) -> str:
        """Why no other run may start, or ''."""
        if self.unknown:
            return f"A run was stopped and its model has no list price here, so what is left of the ${self.limit:.2f} can't be told. Pass a limit per run too."
        if self.spent + (opts.max_usd or self.likely) > self.limit:
            return f"The next run could pass the spending limit of ${self.limit:.2f}; ${self.spent:.2f} is spent."
        return ""

    def add(self, run: RunResult, opts: Options) -> None:
        cost = run.cost_usd
        if cost is None and run.requests:
            cost, self.unknown = opts.max_usd or 0.0, self.unknown or not opts.max_usd
        self.spent += cost or 0.0
        self.likely = max(self.likely, cost or 0.0)


def run_outcome(
    project: Project,
    tasks: list[Task],
    opts: Options,
    runner: Runner = run_claude,
    out_dir: Path | None = None,
    progress: Callable[[str], None] = lambda _msg: None,
    resume: OutcomeReport | None = None,
    stop: Callable[[], bool] = lambda: False,
    judge: Judge | None = None,
    review: Review | None = None,
    budget: Budget | None = None,
) -> OutcomeReport:
    """Run every task under every condition, ``opts.repeats`` times. Results are saved after each
    task, so a stopped eval keeps what it finished; ``resume`` carries on from one.

    Each repeat goes through all the tasks before the next starts, so an eval that stops early has
    covered as many tasks as it could. At Claude's usage limit the eval stops: every later run
    would fail too. That repeat of the task is done again on resume, in every condition. Runs that failed
    for another reason are kept; ``drop_infrastructure_failures`` clears those that may be done again.
    ``stop`` and ``budget`` are asked before each run.
    """
    if opts.external and (judge is None or opts.setup_cmd or opts.test_cmd or opts.allow_bash):
        raise ValueError("This is an external benchmark repo. Use `tiffinai labs bench`, which runs its code in Docker.")
    if resume:
        out_dir, tasks = Path(resume.results_dir), resume.tasks
    out_dir = out_dir or project.cache_dir / "eval" / time.strftime("outcome-%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    options = {k: v for k, v in asdict(opts).items() if k not in ("python", "claude")}
    report = resume or OutcomeReport(
        conditions=list(opts.conditions), options=options, cases=[], results_dir=str(out_dir), tasks=list(tasks),
        rules=rules_fingerprint(project),
    )
    report.stopped = ""
    cases = {(c.hash, c.trial): c for c in report.cases}
    total = len(tasks) * opts.repeats
    orders = run_order(opts.conditions, len(tasks), opts.seed)
    (out_dir / "results.json").write_text(report.to_json(), encoding="utf-8")
    # Hex only: agents misread a random name like "ba1g_5a9", and then can't open their own files.
    work = Path(tempfile.gettempdir()) / f"tiffinai-eval-{secrets.token_hex(4)}"
    work.mkdir()
    try:
        for case in report.cases if judge else []:
            for run in case.runs.values():
                if run.error_type == "judge" and run.patch:
                    judge_again(project, next(t for t in tasks if t.hash == case.hash), run, judge, work, opts.external)
        for step in range(total):
            trial, i = step // len(tasks) + 1, step % len(tasks)
            task = tasks[i]
            case = cases.get((task.hash, trial))
            if case is None:
                case = CaseOutcome(hash=task.hash, subject=task.subject, prompt=task.prompt, files=task.files, trial=trial)
                report.cases.append(case)
            k = (trial - 1) % len(opts.conditions)
            for name in orders[i][k:] + orders[i][:k]:
                if name in case.runs:
                    continue  # done before the eval was stopped
                if stop():
                    report.stopped = "You stopped it."
                    break
                if budget and (why := budget.refuses(opts)):
                    report.stopped = why
                    progress(f"    stopped: {report.stopped}")
                    break
                progress(f"[{step + 1}/{total}] {task.hash[:7]} {task.subject[:50]!r} - {name} ...")
                run = run_one(project, task, CONDITIONS[name], opts, work, out_dir, runner, trial, judge, review)
                if budget:
                    budget.add(run, opts)
                if run.limited:
                    when = f" It resets at {time.strftime('%H:%M on %d %b', time.localtime(run.limit_resets))}." if run.limit_resets else ""
                    report.stopped = f"Claude's usage limit was reached.{when}"
                    # All of this repeat is done again: a second try for one condition alone would favour it.
                    report.discarded += [{"hash": task.hash, "trial": trial, "run": r} for r in (*case.runs.values(), run)]
                    case.runs = {}
                    progress(f"    stopped: {report.stopped}")
                    break
                case.runs[name] = run
                if run.ok:
                    cost = f"${run.cost_usd:.3f}" if run.cost_usd is not None else "cost unknown"
                    progress(
                        f"    {cost}, {run.calls} tool calls, {run.seconds:.0f}s, "
                        f"edited {len(run.found)}/{len(task.files)} of the change's files"
                    )
                else:
                    progress(f"    failed: {run.error[:120]}")
                if run.error_type == "judge":  # the next runs would cost money and not be judged either
                    report.stopped = f"The tests could not be run ({run.error[:200]}). Resuming judges that run without a new one."
                    break
            case.runs = {n: case.runs[n] for n in opts.conditions if n in case.runs}
            if not case.runs:
                report.cases.remove(case)
            (out_dir / "results.json").write_text(report.to_json(), encoding="utf-8")
            if report.stopped:
                break
    finally:
        remove_tree(work)
    return report
