"""`tiffinai labs bench`: the outcome eval on other people's repos, judged by their own tests.

A suite (benchmarks/suite.yaml) lists repos, each pinned to a commit, with a Dockerfile that holds
the tools its tests need. A task is a past commit that changed both source and tests. The agent gets
the commit's message and the code from just before it; its work is right if the tests the real
commit came with then pass.

Other people's code never runs on this computer. Claude Code runs here, with file tools only, in a
copy stripped of the repo's own settings (see ``outcome.prepare``). Tests run in a Docker container
with no network, no folders of this computer, and limits on memory, CPU and time: the files go in
as a tar stream. Only building the image uses the network, inside Docker.

``verify`` checks each task first, without any agent: its tests must fail on the old code and pass
on the real change. A test that can't tell the two apart can't judge an agent either.
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import re
import shlex
import subprocess
import tarfile
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterable

import yaml

from .history import read_history
from .importer import is_importable
from .outcome import (
    CONDITIONS, INFRASTRUCTURE, NO_LFS, Options, OutcomeReport, Task, load_report, make_copy, prepare, remove_tree, runs_left, saved_evals,
    tests_that_passed,
)
from .project import CACHE_DIR, CONTEXT_DIR, Project, run_git
from .text import any_glob

DEFAULT_SUITE = Path("benchmarks") / "suite.yaml"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,60}")
COMMIT = re.compile(r"[0-9a-f]{40}")
URL = re.compile(r"https://[\w.-]+/[\w./-]+")  # only public repos over https: no ssh, files or options
MAX_TASK_FILES = 10
MIN_MESSAGE_WORDS = 4
TEST_TIMEOUT = 10 * 60
CHECKS = 3  # how often ``verify`` runs a task's tests on each side: one that doesn't always agree is flaky
AT_ONCE = 3  # containers at a time while verifying
KILLED = 137  # the exit code of a container that ran out of memory
BUILD_TIMEOUT = 30 * 60
# What people and tools add under a commit message: names and addresses, nothing about the task.
TRAILER = re.compile(r"(?im)^((co-authored-by|signed-off-by|reviewed-by|acked-by|tested-by|change-id): |thank(s| you),? (to )?[A-Z]).*$\n?")
# Messages that say nothing about what to do, so no agent could act on them.
VAGUE = re.compile(r"(?i)^(merge|revert|bump|release|version|update (pre-commit|dependenc|changelog)|fix(ing|es|ed)? (issue )?#?\d+\s*(\(#\d+\))?$)")


class BenchError(ValueError):
    """A problem to show the user as it is."""


@dataclass
class Repo:
    name: str
    url: str
    rev: str  # the newest commit the suite uses: everything is reproducible from it
    kind: str  # what it stands for in the suite, such as Django or Laravel
    source: list[str]  # globs: the files an agent is expected to change
    tests: list[str]  # globs: all test code. The real commit's version always replaces the agent's
    run: str  # the test command; {tests} becomes the task's test files
    folder: Path  # holds the Dockerfile and tasks.yaml
    runnable: list[str] = field(default_factory=list)  # globs: test files the command can run. Default: ``tests``
    all_tests: str = ""  # runs the project's whole test suite, if that is quick: did the change break anything else?

    @property
    def tasks_file(self) -> Path:
        return self.folder / "tasks.yaml"

    def tasks(self) -> list[dict]:
        """What ``verify`` wrote about each commit it accepted, and what people added: ``prompt`` and ``issue``."""
        if not self.tasks_file.is_file():
            return []
        data = yaml.safe_load(self.tasks_file.read_text(encoding="utf-8")) or {}
        tasks = list(data.get("tasks") or [])
        bad = [t["commit"] for t in tasks if not COMMIT.fullmatch(str(t["commit"]))]
        if bad:
            raise BenchError(f"{self.tasks_file}: not a full commit id: {bad[0]}")
        return tasks


def load_suite(path: Path) -> list[Repo]:
    if not path.is_file():
        raise BenchError(f"No benchmark suite at {path}. Run this in the tiffinai repo, or pass --suite.")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    repos = []
    for raw in data.get("repos") or []:
        name = str(raw.get("name"))
        try:
            repo = Repo(
                name=name, url=str(raw["url"]), rev=str(raw["rev"]), kind=str(raw["kind"]), source=list(raw["source"]),
                tests=list(raw["tests"]), run=str(raw["run"]), folder=path.parent / name, runnable=list(raw.get("runnable") or raw["tests"]),
                all_tests=str(raw.get("all_tests") or ""),
            )
        except KeyError as exc:
            raise BenchError(f"{path}: {name} has no {exc.args[0]}.") from None
        if not NAME.fullmatch(name) or not URL.fullmatch(repo.url) or not COMMIT.fullmatch(repo.rev):
            raise BenchError(f"{path}: {name} needs a simple name, an https URL and a full commit id.")
        if "{tests}" not in repo.run:
            raise BenchError(f"{path}: {name}: the run command must contain {{tests}}.")
        repos.append(repo)
    if not repos:
        raise BenchError(f"{path} lists no repos.")
    return repos


def home_dir() -> Path:
    return Path.home() / CACHE_DIR / "bench"


def clone(repo: Repo, home: Path | None = None) -> Project:
    """The repo's history on this computer, downloaded once. It has no hooks and is never checked out."""
    dest = (home or home_dir()) / "repos" / repo.name
    if not (dest / ".git").exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        # run_git gives git no stdin, so a private or missing repo fails rather than asking for a password.
        try:
            run_git(
                dest.parent, *NO_LFS, "-c", "credential.helper=", "-c", "core.askPass=", "clone", "--quiet", "--no-checkout", "--template=",
                "-c", "core.autocrlf=false", "--", repo.url, str(dest), check=True,
            )
        except RuntimeError as exc:
            raise BenchError(f"Could not download {repo.url}: {exc}") from None
    project = Project(dest.resolve())
    if not run_git(project.root, "rev-parse", "--verify", "--quiet", repo.rev + "^{commit}").strip():
        run_git(project.root, "fetch", "--quiet", "origin", repo.rev)
        if not run_git(project.root, "rev-parse", "--verify", "--quiet", repo.rev + "^{commit}").strip():
            raise BenchError(f"{repo.name}: commit {repo.rev[:12]} is not in {repo.url}.")
    return project


def has_instructions(repo: Repo, project: Project) -> bool:
    """Whether the repo has a CLAUDE.md, AGENTS.md or rules of its own. Without any, the ``full`` condition adds
    nothing, and the Tiffin AI one gets no rules: only the map, if that is on, and the MCP tools."""
    return any(is_importable(n) for n in run_git(project.root, "ls-tree", "-r", "-z", "--name-only", repo.rev).split("\0") if n)


# --- tasks ---------------------------------------------------------------------------------------


def _make_task(repo: Repo, commit: dict, known: dict | None = None) -> Task | None:
    """The commit as a task. ``known``: its entry in tasks.yaml, whose ``prompt`` goes before the commit's message."""
    known = known or {}
    files = sorted(f for f in commit["files"] if any_glob(f, repo.source) and not any_glob(f, repo.tests))
    tests = [f for f in commit["files"] if any_glob(f, repo.runnable)]
    if not files or not tests or len(commit["files"]) > MAX_TASK_FILES:
        return None
    message = TRAILER.sub("", commit["subject"] + "\n\n" + commit["body"]).strip().removesuffix("---------").strip()
    return Task(
        hash=commit["hash"], subject=commit["subject"], prompt=str(known.get("prompt") or message).strip(), files=files,
        passing=list(known.get("passing") or []), issue=str(known.get("issue") or ""),
    )


def candidates(repo: Repo, project: Project, n: int) -> list[Task]:
    """The newest ``n`` commits up to the pinned one that look like good tasks: focused, described,
    and changing both source and tests."""
    found: list[Task] = []
    for commit in read_history(project, rev_range=repo.rev):
        if len(found) == n:
            break
        if VAGUE.match(commit["subject"]) or len(commit["subject"].split()) < MIN_MESSAGE_WORDS:
            continue
        task = _make_task(repo, commit)
        if task:
            found.append(task)
    return found


def chosen_tasks(repo: Repo, project: Project, refs: Iterable[str]) -> list[Task]:
    """The commits somebody chose, as tasks still to be verified."""
    by_hash = {c["hash"]: c for c in read_history(project, rev_range=repo.rev)}
    tasks = []
    for ref in refs:
        full = [h for h in by_hash if len(ref) >= 7 and h.startswith(ref.lower())]
        task = _make_task(repo, by_hash[full[0]]) if len(full) == 1 else None
        if not task:
            raise BenchError(f"{repo.name}: {ref} is no commit before its pinned one that changes both source and tests in at most {MAX_TASK_FILES} files.")
        tasks.append(task)
    return tasks


def verified_tasks(repo: Repo, project: Project, n: int | None = None) -> list[Task]:
    known = repo.tasks()
    if not known:
        raise BenchError(f"{repo.name} has no verified tasks yet. Run `tiffinai labs bench verify {repo.name}` first.")
    by_hash = {c["hash"]: c for c in read_history(project, rev_range=repo.rev)}
    tasks = []
    for entry in known[:n]:
        commit = str(entry["commit"])
        task = _make_task(repo, by_hash[commit], entry) if commit in by_hash else None
        if not task:
            raise BenchError(f"{repo.name}: {commit[:12]} in tasks.yaml is not a usable task of this repo.")
        tasks.append(task)
    return tasks


# --- files for the container -----------------------------------------------------------------------


def files_at(project: Project, rev: str, globs: list[str] | None = None) -> dict[str, bytes]:
    """Files of a commit, read straight from git's objects. (`git archive` would leave out files the
    repo marks export-ignore, which is often its tests.) Links and submodules are left out."""
    names, ids = [], []
    for entry in run_git(project.root, "ls-tree", "-r", "-z", rev).split("\0"):
        meta, _, name = entry.partition("\t")
        if name and meta.startswith("100") and (globs is None or any_glob(name, globs)):
            names.append(name)
            ids.append(meta.split()[2])
    if not ids:
        return {}
    out = subprocess.run(
        ["git", "cat-file", "--batch"], cwd=project.root, input="\n".join(ids).encode() + b"\n", capture_output=True, check=True
    ).stdout
    files, at = {}, 0
    for name in names:  # each object comes as "<id> blob <size>\n<content>\n"
        line_end = out.index(b"\n", at)
        size = int(out[at:line_end].split()[2])
        files[name] = out[line_end + 1 : line_end + 1 + size]
        at = line_end + size + 2
    return files


def files_in(copy: Project) -> dict[str, bytes]:
    """The files of a working copy as the agent left them, without links or what the harness added."""
    out = {}
    for rel in copy.tracked_files():
        path = copy.root / rel
        if path.is_file() and not path.is_symlink() and not rel.startswith((f"{CONTEXT_DIR}/", f"{CACHE_DIR}/", ".claude/")):
            out[rel] = path.read_bytes()
    return out


def with_real_tests(repo: Repo, project: Project, task: Task, files: dict[str, bytes]) -> dict[str, bytes]:
    """``files``, with all test code exactly as the real commit had it: an agent that edits the tests
    changes nothing."""
    kept = {name: data for name, data in files.items() if not any_glob(name, repo.tests)}
    return {**kept, **files_at(project, task.hash, repo.tests)}


def task_tests(repo: Repo, project: Project, task: Task) -> list[str]:
    changed = run_git(project.root, "show", "--format=", "--name-only", "--diff-filter=d", "-z", task.hash).split("\0")
    return sorted(f.strip() for f in changed if f.strip() and any_glob(f.strip(), repo.runnable))


def pack(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name in sorted(files):
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(files[name]), 0o644, 1
            tar.addfile(info, io.BytesIO(files[name]))
    return buffer.getvalue()


# --- Docker ----------------------------------------------------------------------------------------


def check_docker() -> None:
    try:
        proc = subprocess.run(
            ["docker", "info", "--format", "{{.OSType}}"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60
        )
    except (OSError, subprocess.TimeoutExpired):
        raise BenchError("Docker was not found. The benchmark runs other people's tests in it: install Docker and start it.") from None
    if proc.returncode != 0:
        raise BenchError("Docker is installed but not running. Start it and try again.")
    if proc.stdout.strip() != "linux":
        raise BenchError("Docker is set to Windows containers. Switch it to Linux containers.")


def image_name(repo: Repo) -> str:
    """Changes with the Dockerfile and the pinned commit, so a stale image is never used."""
    dockerfile = (repo.folder / "Dockerfile").read_bytes().replace(b"\r\n", b"\n")
    return f"tiffinai-bench/{repo.name}:{hashlib.sha256(dockerfile + repo.rev.encode()).hexdigest()[:12]}"


def build_image(repo: Repo, project: Project) -> str:
    """Build the repo's test image, unless it exists. Its Dockerfile sees the repo at the pinned commit."""
    if not (repo.folder / "Dockerfile").is_file():
        raise BenchError(f"{repo.name} has no Dockerfile in {repo.folder}.")
    image = image_name(repo)
    if subprocess.run(["docker", "image", "inspect", image], stdin=subprocess.DEVNULL, capture_output=True).returncode == 0:
        return image
    files = {k: v for k, v in files_at(project, repo.rev).items() if k != ".dockerignore"}
    files["tiffinai.Dockerfile"] = (repo.folder / "Dockerfile").read_bytes().replace(b"\r\n", b"\n")
    proc = subprocess.run(
        ["docker", "build", "--quiet", "--tag", image, "--file", "tiffinai.Dockerfile", "-"],
        input=pack(files), capture_output=True, timeout=BUILD_TIMEOUT,
    )
    if proc.returncode != 0:
        tail = "\n".join(proc.stderr.decode("utf-8", "replace").strip().splitlines()[-25:])
        raise BenchError(f"Building the test image for {repo.name} failed:\n{tail}")
    return image


def container_command(image: str, name: str, run: str, tests: list[str]) -> list[str]:
    """Run ``run`` on the files arriving as a tar on stdin, cut off from everything else."""
    script = "tar -xf - --no-same-owner && exec " + run.replace("{tests}", " ".join(shlex.quote(t) for t in tests))
    return [
        "docker", "run", "--rm", "--interactive", "--name", name, "--pull", "never",
        "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--memory", "4g", "--memory-swap", "4g", "--cpus", "2", "--pids-limit", "1024",
        image, "sh", "-c", script,
    ]


def run_tests(
    repo: Repo, image: str, files: dict[str, bytes], tests: list[str], timeout: float = TEST_TIMEOUT, command: str | None = None, again: bool = True,
) -> tuple[bool, str]:
    """Whether ``tests`` pass on ``files``, in a fresh container. ``command`` replaces the repo's own test command.
    Raises if Docker itself failed: that says nothing about the code. A container that ran out of memory gets a
    second try, as another program may have been the cause; twice, and it is the code."""
    if not tests and not command:
        raise BenchError(f"{repo.name}: no test files to run.")
    name = f"tiffinai-bench-{uuid.uuid4().hex[:12]}"
    try:
        proc = subprocess.run(container_command(image, name, command or repo.run, tests), input=pack(files), capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "kill", name], stdin=subprocess.DEVNULL, capture_output=True)
        return False, f"The tests ran for more than {int(timeout)}s."
    output = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    if proc.returncode in (125, 126, 127):  # Docker could not start it, or the image lacks the command
        raise BenchError(f"{repo.name}: the tests could not be started: {output.strip()[-600:]}")
    if proc.returncode == KILLED and again:
        return run_tests(repo, image, files, tests, timeout, command, again=False)
    return proc.returncode == 0, output


def make_judge(repo: Repo, project: Project, image: str) -> Callable[[Project, Task], tuple]:
    """(passed, output, whether the project's whole suite passes too). The last is None where that isn't known:
    the suite has no command for it, or even the real change didn't pass it here."""
    whole = {str(t["commit"]) for t in repo.tasks() if t.get("all_tests")} if repo.all_tests else set()

    def judge(copy: Project, task: Task) -> tuple:
        files = with_real_tests(repo, project, task, files_in(copy))
        passed, output = run_tests(repo, image, files, task_tests(repo, project, task))
        return passed, output, run_tests(repo, image, files, [], command=repo.all_tests)[0] if task.hash in whole else None

    return judge


# --- does the change follow the project's rules? ---------------------------------------------------------


@dataclass
class RuleCheck:
    """One of the repo's own written rules, in a form a script can check on the lines a change adds."""

    id: str
    says: str  # the rule, in the words of the repo's instructions
    files: list[str]  # globs
    forbid: re.Pattern[str] | None = None  # an added line must not match
    new_tests_have: list[re.Pattern[str]] = field(default_factory=list)  # every added test must match each
    needs_new_test: bool = False  # the change must add a test


def load_rule_checks(repo: Repo) -> list[RuleCheck]:
    """The repo's rules.yaml, if it has one. Its patterns are ours, never the repo's: they run here."""
    path = repo.folder / "rules.yaml"
    if not path.is_file():
        return []
    checks = []
    for raw in (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("rules") or []:
        forbid = re.compile(raw["forbid"]) if raw.get("forbid") else None
        have = [re.compile(p, re.IGNORECASE) for p in raw.get("new_tests_have") or []]
        check = RuleCheck(raw["id"], raw["says"], list(raw.get("files") or ["**"]), forbid, have, bool(raw.get("needs_new_test")))
        if not (forbid or have or check.needs_new_test):
            raise BenchError(f"{path}: rule {check.id} checks nothing.")
        checks.append(check)
    return checks


def needs_checks(repo: Repo, conditions: Iterable[str]) -> None:
    """Refuse a condition that promises checks in a repo without any: its runs would be the baseline under another
    name, and look like proof that checks do nothing."""
    empty = [c for c in conditions if CONDITIONS[c].enforce]
    if empty and not live_checks(repo):
        raise BenchError(f"{repo.name} has no rules.yaml with a rule the hooks can check, so {', '.join(empty)} would test nothing there.")


def default_conditions(repos: list[Repo]) -> list[str]:
    """The baseline, and what Tiffin AI can do in all of these repos: check their rules, or else send the map."""
    return ["full", "full+checks" if all(live_checks(r) for r in repos) else "full+map"]


def sent_tokens(project: Project, task: Task, condition: str, opts: Options) -> int:
    """The guidance Tiffin AI would give the agent on ``task``, estimated: for the task itself and for the files the
    real change was in, as if the agent opened them. Without the map. Starts no agent."""
    from .index import Index
    from .route import DELIVERIES, build_context

    work = Path(tempfile.mkdtemp(prefix="tiffinai-sends-"))
    try:
        copy = make_copy(project, task.hash + "^", work / "copy", external=True)
        setup = prepare(copy, CONDITIONS[condition], project.context_dir, task, work / "mcp.json", opts.python, True, False, opts.checks, learn=False)
        if setup.error:
            raise BenchError(f"{condition} can't be set up: {setup.error}")
        with Index(copy.db_path) as index:
            delivery = DELIVERIES[CONDITIONS[condition].delivery]
            return build_context(copy, index, task.prompt, files=task.files, with_map=False, guess_files=False, agent="claude", delivery=delivery).tokens
    finally:
        remove_tree(work)


def live_checks(repo: Repo) -> tuple:
    """The rules a hook can check while the agent works, for ``Options.checks``: a line that must not be added,
    and a source change that needs a test. What every new test must contain is only scored afterwards: no
    kind of rule that the hooks run can say it."""
    out: list[tuple] = []
    for r in load_rule_checks(repo):
        if r.forbid:
            out.append((r.id, r.says, tuple(r.files), r.forbid.pattern))
        elif r.needs_new_test:
            out.append((r.id, r.says, tuple(repo.source), "", tuple(r.files)))
    return tuple(out)


@dataclass
class ChangedFile:
    text: str  # as the change left it
    added: set[int]  # numbers of the lines the change added


_HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.MULTILINE)


def added_lines(diff: str) -> set[int]:
    """Line numbers a `git diff --unified=0` adds."""
    return {n for m in _HUNK.finditer(diff) for n in range(int(m[1]), int(m[1]) + int(m[2] or 1))}


def change_in_copy(copy: Project, edited: list[str]) -> dict[str, ChangedFile]:
    tracked = set(run_git(copy.root, "ls-files", "-z").split("\0"))
    out = {}
    for rel in edited:
        text = (copy.root / rel).read_text(encoding="utf-8", errors="replace")
        diff = run_git(copy.root, "diff", "--unified=0", "--no-ext-diff", "--no-textconv", "HEAD", "--", rel) if rel in tracked else None
        out[rel] = ChangedFile(text, set(range(1, len(text.splitlines()) + 1)) if diff is None else added_lines(diff))
    return out


def change_in_commit(project: Project, commit: str) -> dict[str, ChangedFile]:
    """The same for a commit in the history, to see how the repo's own authors do."""
    names = [n for n in run_git(project.root, "show", "--format=", "--name-only", "--diff-filter=d", "-z", commit).split("\0") if n.strip()]
    return {
        n.strip(): ChangedFile(
            run_git(project.root, "show", f"{commit}:{n.strip()}"),
            added_lines(run_git(project.root, "diff", "--unified=0", "--no-ext-diff", "--no-textconv", commit + "^", commit, "--", n.strip())),
        )
        for n in names
    }


_JS_TEST = re.compile(r"^\s*(?:it|test)(?:\.\w+)*\s*\(")


def _new_tests(rel: str, file: ChangedFile) -> list[tuple[int, str]]:
    """(line, source) of each test the change added: a Python test function, or an ``it(`` or ``test(`` of JavaScript,
    which runs to the next one."""
    lines = file.text.splitlines()
    if rel.endswith((".js", ".cjs", ".mjs", ".jsx", ".ts", ".cts", ".mts", ".tsx")):
        starts = [n for n, line in enumerate(lines, 1) if _JS_TEST.match(line)]
        ends = [n - 1 for n in starts[1:]] + [len(lines)]
        return [(n, "\n".join(lines[n - 1 : end])) for n, end in zip(starts, ends) if n in file.added]
    try:
        tree = ast.parse(file.text)
    except (SyntaxError, ValueError):
        return []
    return [
        (node.lineno, "\n".join(lines[node.lineno - 1 : node.end_lineno]))
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_") and node.lineno in file.added
    ]


def broken_rules(checks: list[RuleCheck], change: dict[str, ChangedFile]) -> list[str]:
    """Each rule the change breaks, once, with the first place it does."""
    broken = []
    for check in checks:
        files = {rel: f for rel, f in change.items() if any_glob(rel, check.files)}
        where = None
        for rel, f in files.items():
            if check.forbid:
                where = next((f"{rel}:{n}" for n, line in enumerate(f.text.splitlines(), 1) if n in f.added and check.forbid.search(line)), None)
            elif check.new_tests_have:
                where = next((f"{rel}:{n}" for n, body in _new_tests(rel, f) if not all(p.search(body) for p in check.new_tests_have)), None)
            if where:
                break
        if check.needs_new_test and change and not any(_new_tests(rel, f) for rel, f in files.items()):
            where = "no test added"
        if where:
            broken.append(f"{check.id} ({where})")
    return broken


def make_review(repo: Repo) -> Callable[[Project, list[str]], list[str]] | None:
    checks = load_rule_checks(repo)
    return (lambda copy, edited: broken_rules(checks, change_in_copy(copy, edited))) if checks else None


# --- checking tasks before any agent runs --------------------------------------------------------------


@dataclass
class Verdict:
    task: Task
    ok: bool
    reason: str = ""
    seconds: float = 0.0
    all_tests: bool = False  # the whole suite passes on the real change, every time


def verify_task(repo: Repo, project: Project, image: str, task: Task) -> Verdict:
    """The task's tests must fail without the real change and pass with it, ``CHECKS`` times out of ``CHECKS``."""
    start = time.monotonic()
    tests = task_tests(repo, project, task)
    after, before = files_at(project, task.hash), with_real_tests(repo, project, task, files_at(project, task.hash + "^"))

    def verdict(ok: bool, reason: str = "", whole: bool = False) -> Verdict:
        return Verdict(task, ok, reason, time.monotonic() - start, whole)

    # The commonest reasons to drop a task show the first time.
    passed, output = run_tests(repo, image, after, tests)
    if not passed:
        last = next((line for line in reversed(output.strip().splitlines()) if line.strip()), "no output")
        return verdict(False, f"its tests don't pass on the real change here: {last.strip()[:120]}")
    failed, old_output = run_tests(repo, image, before, tests)
    if failed:
        return verdict(False, "its tests already pass without the change")
    with ThreadPoolExecutor(AT_ONCE) as pool:
        more = [pool.submit(run_tests, repo, image, files, tests) for files in (after, before) for _ in range(CHECKS - 1)]
        whole = [pool.submit(run_tests, repo, image, after, [], command=repo.all_tests) for _ in range(CHECKS - 1)] if repo.all_tests else []
        results = [f.result()[0] for f in more]
        all_pass = bool(whole) and all(f.result()[0] for f in whole)
    if not all(results[: CHECKS - 1]) or any(results[CHECKS - 1 :]):
        return verdict(False, "its tests don't give the same answer every time")
    counts = [tests_that_passed(old_output), tests_that_passed(output)]
    task.passing = counts if None not in counts else []
    return verdict(True, whole=all_pass)


def verify(
    repo: Repo, project: Project, image: str, n: int, progress: Callable[[str], None] = lambda _m: None, chosen: list[Task] | None = None,
) -> list[Verdict]:
    """Check recent commits until ``n`` make good tasks, or the ``chosen`` ones."""
    verdicts: list[Verdict] = []
    for task in chosen or candidates(repo, project, n * 4):
        if sum(v.ok for v in verdicts) == n:
            break
        verdict = verify_task(repo, project, image, task)
        verdicts.append(verdict)
        progress(f"  {'ok  ' if verdict.ok else 'skip'} {task.hash[:9]} {task.subject[:70]}" + (f"\n         {verdict.reason}" if verdict.reason else ""))
    return verdicts


def _subject(repo: Repo, commit: str) -> str:
    """The subject tasks.yaml has beside a commit."""
    found = re.search(rf"{commit}[^#\n]*#\s*(.*)", repo.tasks_file.read_text(encoding="utf-8"))
    return found[1].strip() if found else ""


def save_tasks(repo: Repo, verdicts: Iterable[Verdict], add: bool = False) -> None:
    """Write tasks.yaml, or ``add`` to it. A prompt that somebody wrote for a commit stays."""
    lines = [
        "# Written by `tiffinai labs bench verify`. Each task's tests fail before the commit and pass after it,",
        "# in this folder's Docker image, every time. passing: how many of them pass before and after it.",
        "# all_tests: the project's whole suite passes after it too. Remove a task by deleting its lines.",
        "# prompt, written by hand: what the agent is asked instead of the commit's message, restated from issue.",
        "tasks:",
    ]
    old = {str(t["commit"]): t for t in repo.tasks()}
    verdicts = list(verdicts)
    if add:
        new = {v.task.hash for v in verdicts}
        kept = [t for commit, t in old.items() if commit not in new]
        subjects = {str(t["commit"]): _subject(repo, str(t["commit"])) for t in kept}
        verdicts = [
            Verdict(Task(str(t["commit"]), subjects[str(t["commit"])], "", [], passing=list(t.get("passing") or [])), True, all_tests=bool(t.get("all_tests")))
            for t in kept
        ] + verdicts
    for v in verdicts:
        entry = {"commit": v.task.hash, "passing": v.task.passing, "all_tests": v.all_tests}
        shown = ", ".join(f"{k}: {json.dumps(value)}" for k, value in entry.items() if value).replace('"', "")
        known = old.get(v.task.hash, {})
        if not (known.get("prompt") or known.get("issue")):
            lines.append(f"  - {{{shown}}}  # {' '.join(v.task.subject.split())[:90]}")
            continue
        lines.append(f"  - commit: {v.task.hash}  # {' '.join(v.task.subject.split())[:90]}")
        lines += [f"    {k}: {json.dumps(value)}" for k, value in entry.items() if value and k != "commit"]
        lines += [f"    {k}: {json.dumps(str(known[k]), ensure_ascii=False)}" for k in ("issue", "prompt") if known.get(k)]
    repo.tasks_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def fingerprint(repo: Repo, tasks: list[Task]) -> str:
    """Changes with anything that decides what a run is asked or how it is scored, so that one result never mixes two."""
    files = [repo.folder / name for name in ("Dockerfile", "rules.yaml")]
    parts = [json.dumps({**asdict(repo), "folder": ""}), json.dumps([asdict(t) for t in tasks])]
    parts += [f.read_text(encoding="utf-8") for f in files if f.is_file()]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:12]


# --- results -------------------------------------------------------------------------------------------


def latest(project: Project, unfinished: bool = False, failed: bool = False) -> OutcomeReport | None:
    """The repo's newest saved benchmark; or the newest with runs left to do, or with ``failed``, with runs that
    failed through no doing of the agent."""
    for folder in saved_evals(project):
        report = load_report(folder)
        if not report.tasks or not report.options.get("external"):
            continue
        broken = any(r.error_type in INFRASTRUCTURE for c in report.cases for r in c.runs.values())
        if not unfinished or runs_left(report) or (broken and (failed or any(r.error_type == "judge" for c in report.cases for r in c.runs.values()))):
            return report
    return None


# What must be the same for runs of several repos to be one result. The others say where a run was, or what it could spend in all.
SAME = tuple(k for k in Options.__dataclass_fields__ if k not in ("image", "checks", "protocol", "max_spend", "claude", "python", "conditions"))


def differences(reports: dict[str, OutcomeReport]) -> str:
    """Why these reports can't be added up, or ''."""
    first = next(iter(reports.values()))
    default = asdict(Options())
    for name, r in reports.items():
        different = [k for k in SAME if r.options.get(k, default[k]) != first.options.get(k, default[k])]
        different += ["conditions"] if r.conditions != first.conditions else []
        different += ["Tiffin AI version"] if r.version != first.version else []
        if different:
            return f"{name} was run with different settings ({', '.join(different)}), so the repos can't be combined."
    return ""


def combine(reports: dict[str, OutcomeReport]) -> OutcomeReport:
    """All repos as one report. Repos run under different settings can't be added up."""
    if why := differences(reports):
        raise BenchError(why)
    first = next(iter(reports.values()))
    return OutcomeReport(
        conditions=first.conditions, options=first.options, cases=[c for r in reports.values() for c in r.cases],
        tasks=[t for r in reports.values() for t in r.tasks], version=first.version, discarded=[d for r in reports.values() for d in r.discarded],
    )


def render_suite(reports: dict[str, OutcomeReport]) -> str:
    """One line per repo and condition, then everything together, or each apart if they can't be added up."""
    from .study import fill_in, render_study

    for report in reports.values():
        fill_in(report)
    width = max(len(n) for n in reports) + 2
    lines = [f"  {'repo':{width}}{'setup':28}{'finished':>10}{'solved':>10}{'cost':>10}{'time':>9}{'failed':>8}"]
    for name, report in reports.items():
        for condition in report.conditions:
            s = report.summary(condition)
            planned = len(report.tasks) * int(report.options.get("repeats") or 1)
            solved = f"{s['tests_passed']}/{s['tests_run']}"
            lines.append(
                f"  {name:{width}}{s['label']:28}{str(s['runs']) + '/' + str(planned):>10}{solved:>10}"
                f"{'$' + format(s['cost_usd'], '.3f'):>10}{format(s['seconds'], '.0f') + 's':>9}{s['failed_runs']:>8}"
            )
    lines += ["", "\"Solved\": the real commit's own tests pass on the agent's work."]
    if why := differences(reports):
        lines += ["", why[0].upper() + why[1:]]
        for name, report in reports.items():
            lines += ["", f"=== {name}", "", report.render(), "", render_study({name: report})]
    else:
        lines += ["", combine(reports).render(), "", render_study(reports)]
    return "\n".join(lines)
