"""Rules as code: run each rule's `enforce` check on what a contribution adds.

Nothing here uses AI. A `grep` rule looks for a pattern in the added lines. A `lint` or `script` rule
runs a command of the project's, and only if the caller says it may.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from .changes import FileChange
from .chunk import COMMAND_KINDS, ENFORCE_KINDS, MODES, Chunk
from .project import CONTEXT_DIR, Project
from .text import any_glob

MAX_HITS_PER_FILE = 5
OUTPUT_LINES = 15
COMMAND_LENGTH = 6_000 if os.name == "nt" else 100_000  # cmd.exe stops at 8,191 characters


@dataclass
class Violation:
    rule_id: str
    message: str
    file: str | None = None
    line: int | None = None
    trial: bool = False

    def __str__(self) -> str:
        where = ""
        if self.file:
            where = f"{self.file}:{self.line}: " if self.line else f"{self.file}: "
        return f"{where}[{self.rule_id}] {self.message}"


@dataclass
class CheckResult:
    violations: list[Violation] = field(default_factory=list)
    waiting: list[Chunk] = field(default_factory=list)  # their commands may not run, so they found nothing out
    notes: list[str] = field(default_factory=list)
    applied: list[Chunk] = field(default_factory=list)  # rules that are about the changed files

    @property
    def blocking(self) -> list[Violation]:
        return [v for v in self.violations if not v.trial]


def rule_problems(chunk: Chunk) -> list[str]:
    """Why a rule's check can't work, for the person who writes it."""
    enforce = chunk.enforce or {}
    kind = enforce.get("kind")
    if kind not in ENFORCE_KINDS:
        return [f"enforce.kind must be one of {', '.join(ENFORCE_KINDS)}"]
    problems = []
    if str(enforce.get("mode") or "block") not in MODES:
        problems.append(f"enforce.mode must be one of {', '.join(MODES)}")
    if kind in COMMAND_KINDS and not enforce.get("cmd"):
        problems.append(f"{kind} enforcement needs a cmd")
    if kind == "grep":
        if not enforce.get("pattern"):
            problems.append("grep enforcement needs a pattern")
        else:
            try:
                re.compile(str(enforce["pattern"]))
            except re.error as exc:
                problems.append(f"grep pattern is not a valid regex: {exc}")
    return problems


def targets(chunk: Chunk, changes: list[FileChange]) -> list[FileChange]:
    """The changed files a rule is about. One that names no files is about all of them, except binary ones
    and the rules themselves: a rule's own file holds the very text it forbids."""

    def is_about(change: FileChange) -> bool:
        if chunk.paths:
            return any_glob(change.path, chunk.paths)
        return not change.binary and not change.path.startswith(f"{CONTEXT_DIR}/")

    return [c for c in changes if c.path and is_about(c)]


def new_hits(pattern: re.Pattern[str], changes: list[FileChange]) -> list[tuple[FileChange, int, re.Match[str]]]:
    """Where the added lines match, leaving out what was there before: a match on a line that was edited
    in place, and a line that was moved or indented differently."""
    found: list[tuple[FileChange, int, re.Match[str]]] = []
    moved: Counter[str] = Counter()
    for change in changes:
        for hunk in change.hunks:
            old = [(m[0], line.strip()) for line in hunk.removed if (m := pattern.search(line))]
            for n, line in enumerate(hunk.added, hunk.start):
                if not (m := pattern.search(line)):
                    continue
                same = next((i for i, (text, _) in enumerate(old) if text == m[0]), None)
                if same is None:
                    found.append((change, n, m))
                else:
                    old.pop(same)
            moved.update(line for _, line in old)
    out = []
    for change, n, m in found:
        if moved[m.string.strip()] > 0:
            moved[m.string.strip()] -= 1
        else:
            out.append((change, n, m))
    return out


def _grep(chunk: Chunk, changes: list[FileChange]) -> list[Violation]:
    """``changes`` also holds files the rule is not about, so a line moved out of one is known to be old."""
    enforce = chunk.enforce or {}
    message = str(enforce.get("message") or chunk.description or "matches a forbidden pattern")
    about = {id(c) for c in targets(chunk, changes)}
    by_file: dict[str, list[int]] = {}
    for change, n, _ in new_hits(re.compile(str(enforce["pattern"])), changes):
        if id(change) in about:
            by_file.setdefault(change.path, []).append(n)
    out = []
    for path, lines in by_file.items():
        more = len(lines) - MAX_HITS_PER_FILE
        out += [Violation(chunk.id, message, path, n) for n in lines[:MAX_HITS_PER_FILE]]
        if more > 0:
            out[-1].message += f" (and on {more} more new line{'s' if more > 1 else ''} of this file)"
    return out


def _quote(path: str) -> str:
    """A file name as one argument. Contributors choose file names, so one must never become an option
    or a second command."""
    path = f"./{path}" if path.startswith("-") else path
    # cmd.exe takes single quotes for ordinary text. Windows file names can't hold a double quote.
    return f'"{path}"' if os.name == "nt" else shlex.quote(path)


def _located(project: Project, output: str, paths: list[str]) -> list[tuple[str, int, str]]:
    """The (file, line, text) of each line of a tool's output that names one of ``paths``, as most do:
    ``src/app.py:12: message`` or ``src/app.py(12): message``."""
    root = project.root.as_posix().lower() + "/"
    out = []
    for raw in output.splitlines():
        line = raw.strip().replace("\\", "/")
        if line.lower().startswith(root):
            line = line[len(root) :]
        line = line.removeprefix("./")
        for path in paths:
            if line.startswith(path) and (m := re.match(r"[:(](\d+)(?:[:,]\d+)?\)?:?\s*(.*)", line[len(path) :])):
                out.append((path, int(m[1]), m[2]))
                break
    return out


def _batches(chunk: Chunk, files: list[FileChange]) -> list[list[FileChange]]:
    """The files in groups that fit on one command line."""
    if "{files}" not in chunk.command:
        return [files]
    out: list[list[FileChange]] = [[]]
    size = 0
    for file in files:
        size += len(file.path) + 3
        if out[-1] and size > COMMAND_LENGTH:
            out.append([])
            size = len(file.path) + 3
        out[-1].append(file)
    return out


def _command(project: Project, chunk: Chunk, files: list[FileChange], timeout: int) -> tuple[list[Violation], str]:
    """What the rule's command finds, and a note about problems that were there before."""
    enforce = chunk.enforce or {}
    paths = [f.path for f in files]
    message = str(enforce.get("message") or chunk.description or f"`{chunk.command}` failed")
    output = ""
    failed = False
    for batch in _batches(chunk, files):
        cmd = chunk.command.replace("{files}", " ".join(_quote(f.path) for f in batch))
        try:
            proc = subprocess.run(
                cmd, shell=True, cwd=project.root, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return [Violation(chunk.id, f"`{chunk.command}` timed out after {timeout}s")], ""
        if proc.returncode != 0:
            failed = True
            output += proc.stdout + proc.stderr + "\n"
    if not failed:
        return [], ""
    output = output.strip()
    located = _located(project, output, paths)
    if not located:
        tail = "\n".join(output.splitlines()[-OUTPUT_LINES:])
        return [Violation(chunk.id, f"{message}\n{tail}".strip())], ""
    lines = {f.path: f.lines for f in files}
    new = [(path, n, text) for path, n, text in located if n in lines[path]]
    old = len(located) - len(new)
    per_file: Counter[str] = Counter()
    out = []
    for path, n, text in new:
        per_file[path] += 1
        if per_file[path] <= MAX_HITS_PER_FILE:
            out.append(Violation(chunk.id, f"{message}: {text}" if text else message, path, n))
    note = f"[{chunk.id}] its command also reported {old} problem{'s' if old > 1 else ''} on lines you did not change." if old else ""
    return out, note


def check(
    project: Project, chunks: list[Chunk], changes: list[FileChange], may_run: Callable[[Chunk], bool], timeout: int = 120
) -> CheckResult:
    """Run every enforced rule that is about the changed files. ``may_run`` decides, rule by rule, whether
    a command of the project's may be started on this computer."""
    result = CheckResult()
    for chunk in sorted((c for c in chunks if c.enforced), key=lambda c: c.id):
        about = targets(chunk, changes)
        if not about:
            continue
        if problems := rule_problems(chunk):
            result.notes.append(f"[{chunk.id}] was not checked: {'; '.join(problems)} ({chunk.source})")
            continue
        result.applied.append(chunk)
        if not chunk.command:
            found = _grep(chunk, changes)
        elif may_run(chunk):
            on_disk = [f for f in about if (project.root / f.path).is_file()]
            found, note = _command(project, chunk, on_disk, timeout) if on_disk else ([], "")
            if note:
                result.notes.append(note)
        else:
            result.waiting.append(chunk)
            continue
        for v in found:
            v.trial = chunk.trial
        result.violations += found
    return result
