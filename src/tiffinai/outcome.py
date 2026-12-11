"""`tiffinai eval outcome`: does Tiffin AI make a real agent cheaper, faster or better on this repo?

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

The pilot in the design doc compares the full context file (C1) with Tiffin AI's routed rules,
map and checks (C4): the defaults here.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable

from .checks import run_checks
from .chunk import load_chunks
from .compile import build_rules
from .history import file_weight, read_history
from .history import learn as learn_history
from .hooks import EDIT_TOOLS, _add_hook, _merge_json
from .importer import INSTRUCTION_FILES, _rules_dir_at
from .index import Index
from .project import CACHE_DIR, CONTEXT_DIR, Project, run_git
from .report import analyse
from .route import build_context

MCP_PREFIX = "mcp__tiffinai__"
SEARCH_TOOLS = ("Grep", "Glob", "LS")
# The web could hand the agent the real fix (a public repo's commit), so it is always off.
BLOCKED_TOOLS = ("WebFetch", "WebSearch")
LOCAL_INSTRUCTION_FILES = ("CLAUDE.local.md",)


@dataclass(frozen=True)
class Condition:
    name: str
    instructions: bool  # keep the repo's CLAUDE.md, AGENTS.md, .cursorrules and rule folders
    tiffin: bool  # add Tiffin AI: rules from .context/, the learned history, hooks and the MCP server
    label: str
    design: str  # the condition's id in the design doc's experiment table


CONDITIONS = {
    c.name: c
    for c in (
        Condition("full", True, False, "full context file", "C1"),
        Condition("tiffin", False, True, "Tiffin AI", "C4"),
        Condition("full+tiffin", True, True, "full file + Tiffin AI", "C2"),
        Condition("none", False, False, "no context file", "C0"),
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


# --- a private copy of the repo ------------------------------------------------------------------


def _remove_tree(path: Path) -> None:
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


def make_copy(project: Project, rev: str, dest: Path) -> Project:
    """Clone the repo into ``dest`` and check out ``rev``, keeping no later commits reachable.

    The clone borrows the repo's objects (``--shared``), so it is quick and small. Every branch,
    tag and remote is removed except one branch at ``rev``, so neither the agent nor Tiffin AI's
    history learning can see the change being tested.
    """
    run_git(project.root, "clone", "--quiet", "--shared", "--no-checkout", str(project.root), str(dest), check=True)
    branch = run_git(dest, "symbolic-ref", "--quiet", "--short", "HEAD").strip() or "main"
    run_git(dest, "checkout", "--quiet", "-B", branch, rev, check=True)
    keep = f"refs/heads/{branch}"
    for ref in run_git(dest, "for-each-ref", "--format=%(refname)").splitlines():
        if ref.strip() and ref.strip() != keep:
            run_git(dest, "update-ref", "--no-deref", "-d", ref.strip())
    run_git(dest, "remote", "remove", "origin")
    _remove_tree(dest / ".git" / "logs")  # the reflog still remembers where the clone started
    exclude = dest / ".git" / "info" / "exclude"  # Tiffin AI's cache is never part of the agent's change
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a", encoding="utf-8") as fh:
        fh.write(f"\n{CACHE_DIR}/\n")
    return Project(dest.resolve())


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


def hook_command(python: str, sub: str) -> str:
    return f'"{Path(python).as_posix()}" -m tiffinai.cli hook {sub}'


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
    error: str = ""


def prepare(
    copy: Project, condition: Condition, context_src: Path, task: Task, mcp_config: Path, python: str
) -> Setup:
    """Give the copy what ``condition`` gets, and write its MCP config to ``mcp_config``."""
    setup = Setup()
    if not condition.instructions:
        for rel in copy.tracked_files():
            if is_instruction_file(rel):
                (copy.root / rel).unlink(missing_ok=True)
                setup.removed.append(rel)

    settings = copy.root / ".claude" / "settings.json"
    if settings.exists():
        try:
            _merge_json(settings, _strip_tiffinai_hooks)
        except RuntimeError:
            pass  # not JSON: Claude Code ignores it too

    servers: dict = {}
    if condition.tiffin:
        _remove_tree(copy.context_dir)
        shutil.copytree(context_src, copy.context_dir)
        result = build_rules(copy)
        if result.errors:
            setup.error = "the rules did not build: " + "; ".join(str(e) for e in result.errors[:3])
            return setup
        with Index(copy.db_path) as index:
            learn_history(copy, index)
            context = build_context(copy, index, task.prompt)
        setup.map_files = [e.path for e in context.map]
        setup.context_tokens = context.tokens

        def add_hooks(data: dict) -> bool:
            hooks = data.setdefault("hooks", {})
            a = _add_hook(hooks, "UserPromptSubmit", hook_command(python, "prompt"))
            b = _add_hook(hooks, "PostToolUse", hook_command(python, "post-edit"), matcher=EDIT_TOOLS)
            return a or b

        _merge_json(settings, add_hooks)
        servers["tiffinai"] = {"command": python, "args": ["-m", "tiffinai.cli", "serve"]}
    mcp_config.write_text(json.dumps({"mcpServers": servers}, indent=2), encoding="utf-8")
    return setup


# --- running the agent ---------------------------------------------------------------------------


@dataclass
class RawRun:
    returncode: int
    stdout: str
    stderr: str
    seconds: float
    timed_out: bool = False


Runner = Callable[[list[str], str, Path, float], RawRun]


def find_claude(name: str) -> str | None:
    return shutil.which(name)


def claude_command(
    claude: str, mcp_config: Path, max_turns: int, model: str | None = None, allow_bash: bool = False
) -> list[str]:
    """Claude Code, headless. The task goes in on stdin, so no shell ever parses it.

    Only the MCP servers in ``mcp_config`` load (none of the user's own), edits inside the copy
    are accepted without asking, web tools are off, and commands run only with ``allow_bash``
    (blocked otherwise, whatever the user's own settings allow).
    """
    cmd = [claude, "-p", "--output-format", "stream-json", "--verbose", "--max-turns", str(max_turns)]
    cmd += ["--permission-mode", "acceptEdits"]
    if model:
        cmd += ["--model", model]
    if allow_bash:
        cmd += ["--allowedTools", "Bash"]
    cmd += ["--disallowedTools", ",".join(BLOCKED_TOOLS + (() if allow_bash else ("Bash",)))]
    cmd += ["--strict-mcp-config", "--mcp-config", str(mcp_config)]
    return cmd


def run_claude(cmd: list[str], prompt: str, cwd: Path, timeout: float) -> RawRun:
    start = time.monotonic()
    try:
        proc = subprocess.run(
            cmd, input=prompt, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return RawRun(-1, out, "", time.monotonic() - start, timed_out=True)
    except OSError as exc:
        return RawRun(-1, "", str(exc), time.monotonic() - start)
    return RawRun(proc.returncode, proc.stdout, proc.stderr, time.monotonic() - start)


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


def _rel_to(root: Path, path: str) -> str:
    p = Path(path)
    if p.is_absolute():
        try:
            return p.resolve().relative_to(root.resolve()).as_posix()
        except (ValueError, OSError):
            return p.as_posix()
    return PurePosixPath(path.replace("\\", "/")).as_posix()


def parse_stream(text: str, root: Path) -> StreamStats:
    """Read Claude Code's ``stream-json`` output: tool calls as they happen, totals at the end."""
    stats = StreamStats()
    calls: Counter[str] = Counter()
    read: list[str] = []
    for line in text.splitlines():
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        if kind == "system" and msg.get("subtype") == "init":
            for server in msg.get("mcp_servers") or []:
                if isinstance(server, dict) and server.get("name"):
                    stats.mcp[str(server["name"])] = str(server.get("status", ""))
        elif kind == "assistant":
            content = (msg.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    name = str(block.get("name") or "tool")
                    calls[name] += 1
                    path = (block.get("input") or {}).get("file_path")
                    if name == "Read" and path:
                        rel = _rel_to(root, str(path))
                        if rel not in read:
                            read.append(rel)
        elif kind == "result":
            stats.has_result = True
            stats.subtype = str(msg.get("subtype") or "")
            stats.is_error = bool(msg.get("is_error"))
            stats.turns = int(msg.get("num_turns") or 0)
            cost = msg.get("total_cost_usd", msg.get("cost_usd"))
            stats.cost_usd = float(cost) if isinstance(cost, (int, float)) else None
            usage = msg.get("usage") or {}
            stats.usage = {
                k: int(usage.get(k) or 0)
                for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
            }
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
    hash: str
    subject: str
    prompt: str
    files: list[str]
    runs: dict[str, RunResult] = field(default_factory=dict)


@dataclass
class Options:
    conditions: tuple[str, ...] = DEFAULT_CONDITIONS
    max_turns: int = 40
    model: str | None = None
    timeout_s: float = 20 * 60
    allow_bash: bool = False
    setup_cmd: str | None = None
    test_cmd: str | None = None
    claude: str = "claude"
    python: str = sys.executable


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


def run_one(
    project: Project, task: Task, condition: Condition, opts: Options, work: Path, out_dir: Path, runner: Runner
) -> RunResult:
    result = RunResult(condition=condition.name)
    slug = f"{task.hash[:7]}-{condition.name.replace('+', '-')}"
    copy_dir = work / slug
    try:
        copy = make_copy(project, task.hash + "^", copy_dir)
        mcp_config = work / f"{slug}.mcp.json"
        setup = prepare(copy, condition, project.context_dir, task, mcp_config, opts.python)
        result.removed, result.map_files, result.context_tokens = setup.removed, setup.map_files, setup.context_tokens
        if setup.error:
            result.error = setup.error
            return result
        if opts.setup_cmd:
            code, output = _shell(opts.setup_cmd, copy.root)
            if code != 0:
                result.error = f"--setup failed (exit {code}): {_tail(output, 5)}"
                return result
        before = dirty_files(copy.root)

        cmd = claude_command(opts.claude, mcp_config, opts.max_turns, opts.model, opts.allow_bash)
        raw = runner(cmd, task.prompt, copy.root, opts.timeout_s)
        transcript = out_dir / f"{slug}.jsonl"
        transcript.write_text(raw.stdout, encoding="utf-8")
        result.transcript = str(transcript)
        result.seconds = round(raw.seconds, 1)

        stats = parse_stream(raw.stdout, copy.root)
        result.usage, result.cost_usd, result.turns = stats.usage, stats.cost_usd, stats.turns
        result.subtype, result.tool_calls, result.files_read, result.mcp = (
            stats.subtype, stats.tool_calls, stats.files_read, stats.mcp,
        )
        result.content_tokens = dict(analyse(transcript).tool_output_tokens)
        if raw.timed_out:
            result.error = f"stopped after {int(opts.timeout_s)}s"
        elif not stats.has_result:
            result.error = f"no result from Claude Code (exit {raw.returncode}): {_tail(raw.stderr or raw.stdout, 5)}"
        elif stats.is_error and stats.subtype == "success":
            result.error = "Claude Code reported an error"
        if condition.tiffin and stats.mcp.get("tiffinai") == "failed":
            result.error = result.error or "the tiffinai MCP server failed to start"

        result.edited = changes_since(before, dirty_files(copy.root))
        result.found = [f for f in task.files if f in result.edited]
        existing = [f for f in result.edited if (copy.root / f).exists()]
        if existing and project.context_dir.exists():
            chunks, _errors = load_chunks(project.context_dir, project.root)
            result.violations = [str(v) for v in run_checks(copy, chunks, existing)]
        if opts.test_cmd:
            code, output = _shell(opts.test_cmd, copy.root)
            result.tests_passed = code == 0
            if code != 0:
                result.test_output = _tail(output)
        result.ok = not result.error
    except Exception as exc:  # noqa: BLE001 - one broken run must not lose the others
        result.error = result.error or f"{type(exc).__name__}: {exc}"
    finally:
        _remove_tree(copy_dir)
    return result


@dataclass
class OutcomeReport:
    conditions: list[str]
    options: dict
    cases: list[CaseOutcome]
    results_dir: str = ""

    def paired(self) -> list[CaseOutcome]:
        """Tasks every condition finished: averages compare like with like."""
        return [c for c in self.cases if all(c.runs.get(n) and c.runs[n].ok for n in self.conditions)]

    def summary(self, name: str) -> dict:
        runs = [c.runs[name] for c in self.paired()]
        every = [c.runs[name] for c in self.cases if name in c.runs]
        tested = [r for r in runs if r.tests_passed is not None]
        recalls = [len(r.found) / len(c.files) for c, r in zip(self.paired(), runs) if c.files]

        def mean(values: list[float]) -> float:
            return sum(values) / len(values) if values else 0.0

        return {
            "condition": name,
            "label": CONDITIONS[name].label,
            "tasks": len(runs),
            "failed_runs": sum(1 for r in every if not r.ok),
            "cost_usd": mean([r.cost_usd or 0.0 for r in runs]),
            "tokens": mean([r.tokens for r in runs]),
            "seconds": mean([r.seconds for r in runs]),
            "turns": mean([r.turns for r in runs]),
            "tool_calls": mean([r.calls for r in runs]),
            "searches": mean([r.searches for r in runs]),
            "tiffin_calls": mean([r.tiffin_calls for r in runs]),
            "files_read": mean([len(r.files_read) for r in runs]),
            "files_found": mean(recalls),
            "edited_nothing": sum(1 for r in runs if not r.edited),
            "hit_max_turns": sum(1 for r in runs if r.subtype == "error_max_turns"),
            "tests_passed": sum(1 for r in tested if r.tests_passed),
            "tests_run": len(tested),
            "violations": sum(len(r.violations) for r in runs),
        }

    def render(self) -> str:
        sums = [self.summary(n) for n in self.conditions]
        paired = self.paired()
        width = max([14] + [len(s["label"]) + 2 for s in sums])
        header = f"  {'per task':26}" + "".join(f"{s['label']:>{width}}" for s in sums)
        if len(sums) > 1:
            header += "   change"
        lines = [
            f"Outcome eval: {len(self.cases)} past changes, each replayed from its parent commit with Claude Code.",
            f"{len(paired)} finished in every condition; the averages below use those.",
            "",
            header,
        ]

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
        row("model turns", "turns", lambda v: f"{v:.1f}", delta=True)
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
        row("enforced-rule violations", "violations", lambda v: f"{int(v)}")
        failed = [(c, r) for c in self.cases for r in c.runs.values() if not r.ok]
        if failed:
            lines += ["", f"Runs that failed ({len(failed)}), left out of the averages:"]
            for c, r in failed[:8]:
                lines.append(f"  - {c.hash[:7]} {r.condition}: {r.error[:110]}")
        lines += [
            "",
            "\"Edited the right files\" is the share of each change's files the agent also changed.",
            "One run per task and condition: agents vary from run to run, so treat small differences as noise.",
        ]
        if self.results_dir:
            lines.append(f"Every run's transcript and results.json: {self.results_dir}")
            lines.append("(`tiffinai report --transcript <file>` shows where one run's tokens went.)")
        return "\n".join(lines)

    def to_json(self) -> str:
        data = {
            "conditions": self.conditions,
            "options": self.options,
            "summary": [self.summary(n) for n in self.conditions],
            "cases": [asdict(c) for c in self.cases],
        }
        return json.dumps(data, indent=2)


def run_outcome(
    project: Project,
    tasks: list[Task],
    opts: Options,
    runner: Runner = run_claude,
    out_dir: Path | None = None,
    progress: Callable[[str], None] = lambda _msg: None,
) -> OutcomeReport:
    """Run every task under every condition. Results are saved after each task, so a stopped
    eval keeps what it finished."""
    out_dir = out_dir or project.cache_dir / "eval" / time.strftime("outcome-%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    options = {k: v for k, v in asdict(opts).items() if k not in ("python", "claude")}
    report = OutcomeReport(conditions=list(opts.conditions), options=options, cases=[], results_dir=str(out_dir))
    work = Path(tempfile.mkdtemp(prefix="tiffinai-eval-"))
    try:
        for i, task in enumerate(tasks):
            case = CaseOutcome(hash=task.hash, subject=task.subject, prompt=task.prompt, files=task.files)
            report.cases.append(case)
            # Alternate which condition goes first, so caching or drift doesn't favour one.
            k = i % len(opts.conditions)
            order = list(opts.conditions[k:]) + list(opts.conditions[:k])
            for name in order:
                progress(f"[{i + 1}/{len(tasks)}] {task.hash[:7]} {task.subject[:50]!r} - {name} ...")
                run = run_one(project, task, CONDITIONS[name], opts, work, out_dir, runner)
                case.runs[name] = run
                if run.ok:
                    cost = f"${run.cost_usd:.3f}" if run.cost_usd is not None else "cost unknown"
                    progress(
                        f"    {cost}, {run.calls} tool calls, {run.seconds:.0f}s, "
                        f"edited {len(run.found)}/{len(task.files)} of the change's files"
                    )
                else:
                    progress(f"    failed: {run.error[:120]}")
            case.runs = {n: case.runs[n] for n in opts.conditions}
            (out_dir / "results.json").write_text(report.to_json(), encoding="utf-8")
    finally:
        _remove_tree(work)
    return report
